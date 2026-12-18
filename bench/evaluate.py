"""Measure FraudLensDoc on FraudLensDoc-Bench and the simulated application stream.

    python -m bench.evaluate

Prints the metrics table and writes bench/out/results.md and bench/out/analysis.json.
Every number names its data set. Ring results come from a simulated stream.
"""

from __future__ import annotations

import csv
import json
import statistics
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from doctrace.parse.pdf import parse_pdf
from doctrace.parse.statement import parse_statement
from doctrace.pipeline import analyze
from doctrace.provenance.fingerprint import ProvenanceModel
from doctrace.rings.graph import Application, build_graph, explain, score_clusters
from doctrace.router import RING_HOLD, route

OUT = Path("bench/out")
BENCH = "FraudLensDoc-Bench v0.2 (fictional banks, generated, seed 7)"
STREAM = "Simulated application stream (fictional, seed 7)"
METADATA_ONLY = {"integrity.editor_metadata", "integrity.dates", "provenance.producer",
                 "provenance.creator"}

_model: ProvenanceModel | None = None


def _init() -> None:
    global _model
    _model = ProvenanceModel.load(OUT / "model.json")


def summarize(rel: str, pair: str = "") -> dict:
    statement = parse_statement(parse_pdf(OUT / pair)) if pair else None
    rep = analyze(OUT / rel, _model, statement=statement)
    return {
        "file": rel, "kind": rep.kind, "bank": rep.bank, "risk": rep.risk, "action": rep.action,
        "seconds": rep.seconds, "dna": sorted(rep.dna),
        "doubt_only": bool(rep.score and not rep.score.looks_edited),
        "findings": [{"check_id": f.check_id, "severity": f.severity, "page": f.page,
                      "message": f.message} for f in rep.findings],
    }


def _run(jobs: list[tuple[str, str]]) -> dict[str, dict]:
    with ProcessPoolExecutor(initializer=_init) as ex:
        results = list(ex.map(summarize, [j[0] for j in jobs], [j[1] for j in jobs],
                              chunksize=8))
    return {r["file"]: r for r in results}


def pct(a: int, b: int) -> str:
    return f"{a}/{b} ({100 * a / b:.0f}%)" if b else "0/0"


def flagged(r: dict) -> bool:
    return r["action"] != "continue"


def ids(r: dict) -> set[str]:
    return {f["check_id"] for f in r["findings"] if f["severity"] >= 0.2}


def main() -> None:
    t0 = time.time()
    manifest = list(csv.DictReader(open(OUT / "manifest.csv", encoding="utf-8")))
    stream = list(csv.DictReader(open(OUT / "stream.csv", encoding="utf-8")))
    test = [r for r in manifest if r["split"] == "test"]
    jobs = [(r["file"], r["pair"] if r["set"].startswith("payslip") else "") for r in test]
    jobs += [(a["doc"], "") for a in stream if a["doc"] not in {j[0] for j in jobs}]
    res = _run(jobs)
    by_set: dict[str, list[tuple[dict, dict]]] = {}
    for r in test:
        by_set.setdefault(r["set"], []).append((r, res[r["file"]]))

    lines: list[str] = []

    def out(s: str = "") -> None:
        print(s)
        lines.append(s)

    gen, edt, reb = by_set["genuine"], by_set["edited"], by_set["rebuilt"]
    out(f"# FraudLensDoc: results\n\nData: {BENCH}. Test split only; the provenance model "
        "was trained on the separate training split.\n")
    out("## Documents\n")
    out("| Measure | Full pipeline | Metadata-only baseline | Running-balance-only baseline |")
    out("|---|---|---|---|")
    meta = lambda r: bool(ids(r) & METADATA_ONLY)  # noqa: E731
    bal = lambda r: "integrity.running_balance" in ids(r)  # noqa: E731
    for label, rows in (("Edited statements flagged", edt), ("Rebuilt fakes flagged", reb)):
        out(f"| {label} | {pct(sum(flagged(x) for _, x in rows), len(rows))} | "
            f"{pct(sum(meta(x) for _, x in rows), len(rows))} | "
            f"{pct(sum(bal(x) for _, x in rows), len(rows))} |")
    out(f"| Genuine statements wrongly flagged | {pct(sum(flagged(x) for _, x in gen), len(gen))}"
        f" | {pct(sum(meta(x) for _, x in gen), len(gen))} | "
        f"{pct(sum(bal(x) for _, x in gen), len(gen))} |")

    out("\n## Edited statements by editing method\n")
    out("| Method | Flagged | Hold or manual review | Pointed to the edited amount |")
    out("|---|---|---|---|")
    for kind, label in (("overlay", "White box + retyped, saved on top"),
                        ("redact", "Removed + retyped, file rewritten"),
                        ("careful", "Retyped AND all later balances fixed, metadata copied")):
        rows = [(m, x) for m, x in edt if m["kind"] == kind]
        strong = sum(x["action"] in ("manual_review", "hold") for _, x in rows)
        located = sum(any(f["page"] == int(m["page"]) and (m["new"] in f["message"]
                                                          or m["old"] in f["message"])
                          for f in x["findings"]) for m, x in rows)
        out(f"| {label} | {pct(sum(flagged(x) for _, x in rows), len(rows))} | "
            f"{pct(strong, len(rows))} | {pct(located, len(rows))} |")
    prov = sum(any(f["check_id"].startswith("provenance.") for f in x["findings"])
               for _, x in reb)
    out(f"\nRebuilt fakes failing the provenance check: {pct(prov, len(reb))}.")

    ps_g, ps_e = by_set["payslip"], by_set["payslip_edited"]
    out("\n## Payslips (each checked against its own bank statement)\n")
    out(f"- Genuine payslips wrongly flagged: {pct(sum(flagged(x) for _, x in ps_g), len(ps_g))}")
    for mode, label in (("net_only", "net pay raised only"),
                        ("consistent", "basic, gross and net raised together")):
        rows = [(m, x) for m, x in ps_e if m["kind"] == mode]
        out(f"- Edited payslips, {label}: {pct(sum(flagged(x) for _, x in rows), len(rows))} "
            "flagged")

    secs = [x["seconds"] for x in res.values()]
    out(f"\nTime per document: median {statistics.median(secs):.2f}s, "
        f"slowest {max(secs):.2f}s (one laptop CPU core).")

    # ---- rings -------------------------------------------------------------------
    apps = [Application(a["app_id"], a["dsa"], a["employer"], a["device"],
                        res[a["doc"]]["risk"], set(res[a["doc"]]["dna"]),
                        res[a["doc"]]["doubt_only"]) for a in stream]
    truth = {a["app_id"]: a for a in stream}
    clusters = score_clusters(build_graph(apps))
    hot = [c for c in clusters if c.score >= RING_HOLD]
    in_hot = {m for c in hot for m in c.members}
    ring_ids = sorted({a["ring"] for a in stream if a["ring"]})
    found = 0
    for ring in ring_ids:
        members = {k for k, a in truth.items() if a["ring"] == ring}
        if any(len(members & set(c.members)) >= len(members) / 2 for c in hot):
            found += 1
    ring_members = [k for k, a in truth.items() if a["ring"]]
    clean = [k for k, a in truth.items() if a["truth"] == "ring-clean"]
    genuine_apps = [k for k, a in truth.items() if a["truth"].startswith("genuine")]
    family = [k for k, a in truth.items() if a["truth"] == "genuine-family"]
    single = {a.app_id: route(a.risk) != "continue" for a in apps}
    out(f"\n## Rings\n\nData: {STREAM}: {len(stream)} applications, {len(ring_ids)} rings of 7 "
        "(5 forged documents and 2 clean documents each; one ring's edits leave almost no "
        "tool trace), 30 unrelated lone forgers, and one family of 3 sharing a phone. "
        "All labels are simulated.\n")
    out("| Measure | With rings | Single-document scoring only |")
    out("|---|---|---|")
    out(f"| Rings found (a flagged group holds at least half the ring) | {found}/{len(ring_ids)} "
        "| not applicable |")
    def share(keys: list[str], test) -> str:
        return pct(sum(test(k) for k in keys), len(keys))

    out(f"| Ring applications flagged | {share(ring_members, lambda k: k in in_hot or single[k])}"
        f" | {share(ring_members, single.get)} |")
    out(f"| Ring members with clean documents flagged | {share(clean, in_hot.__contains__)}"
        f" | {share(clean, single.get)} |")
    out(f"| Genuine applications inside flagged groups | "
        f"{share(genuine_apps, in_hot.__contains__)} | - |")
    family_flagged = "yes" if any(k in in_hot for k in family) else "no"
    out(f"| Family sharing a phone flagged as a ring | {family_flagged} | - |")
    out(f"| Groups flagged (score >= {RING_HOLD}) | {len(hot)} | - |")
    out("\nTop groups:")
    for c in clusters[:6]:
        rings = {truth[m]["ring"] or truth[m]["truth"] for m in c.members}
        truth_note = ", ".join(sorted(rings))
        out(f"- #{c.cid} score {c.score:.2f}: {explain(c)} [simulated truth: {truth_note}]")
    out(f"\nEvaluation took {time.time() - t0:.0f}s.")

    (OUT / "results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (OUT / "analysis.json").write_text(json.dumps(res), encoding="utf-8")


if __name__ == "__main__":
    main()
