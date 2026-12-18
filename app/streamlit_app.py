"""FraudLensDoc reviewer app.

    streamlit run app/streamlit_app.py

Runs fully offline. Uploaded files are processed in memory on this machine only.
Demo data comes from fictional banks (python -m bench.generate --seed 7).
"""

from __future__ import annotations

import contextlib
import csv
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import networkx as nx
import pandas as pd
import plotly.graph_objects as go
import pymupdf
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from doctrace import aa  # noqa: E402
from doctrace.casenote import case_note  # noqa: E402
from doctrace.checks import income  # noqa: E402
from doctrace.export import (  # noqa: E402
    STATUS_LABELS,
    UNCHECKED,
    markdown_safe,
    statement_for,
    status,
    summary_row,
    to_csv_bytes,
    to_record,
)
from doctrace.money import format_inr  # noqa: E402
from doctrace.parse.pdf import parse_pdf  # noqa: E402
from doctrace.parse.statement import parse_statement  # noqa: E402
from doctrace.pipeline import Report, analyze  # noqa: E402
from doctrace.provenance.fingerprint import ProvenanceModel  # noqa: E402
from doctrace.rings import batch  # noqa: E402
from doctrace.rings.graph import (  # noqa: E402
    Application,
    build_graph,
    explain,
    place,
    score_clusters,
)
from doctrace.router import EXPLAIN, LABELS, RING_HOLD, route  # noqa: E402
from doctrace.score import learned  # noqa: E402
from doctrace.security.audit import (  # noqa: E402
    FOLDER_SETTING,
    AuditLog,
    LogChanged,
    checkpoint_for,
)
from doctrace.security.auth import Accounts  # noqa: E402

OUT = ROOT / "bench" / "out"
# Fingerprints of real banks, made by `python -m bench.evaluate_private --save-model`.
# Git-ignored; never published. Used only when present on this machine.
PRIVATE_MODEL = ROOT / "data" / "private" / "model.json"
# Sign-in is required as soon as an account exists (python -m doctrace.security.auth add NAME).
ACCOUNTS = ROOT / "var" / "accounts.json"
# The checkpoint lives outside the project folder, so removing the newest decisions shows.
DECISIONS = ROOT / "var" / "decisions.jsonl"
LOG = AuditLog(DECISIONS, checkpoint_for(DECISIONS))
CHECK_NAMES = {"integrity": "Document check", "provenance": "Bank fingerprint",
               "ring": "Ring", "bank": "Bank's own record"}
ICONS = {"continue": "🟢", "aa_step_up": "🟠", "manual_review": "🔴", "hold": "🟣",
         "locked": "🔒", "unreadable": "⚠️", "no_text": "⚪"}
COLOURS = {"continue": "#2e7d32", "aa_step_up": "#b26a00", "manual_review": "#c62828",
           "hold": "#6a1b9a"}
RISK_BAR = st.column_config.ProgressColumn(min_value=0.0, max_value=1.0, format="%.2f")
MAX_BATCH = 100  # documents per batch on the Rings page
ORDER = {"hold": 0, "manual_review": 1, "aa_step_up": 2, "continue": 3}
SAMPLES = {
    "Genuine statement (Kaveri National Bank)": ("genuine", None),
    "Edited: white box over an amount, new amount typed on top": ("edited", "overlay"),
    "Edited: amount removed and retyped, file rewritten": ("edited", "redact"),
    "Edited carefully: amount AND every later balance fixed": ("edited", "careful"),
    "Rebuilt from scratch with a fake-statement tool": ("rebuilt", None),
    "Payslip with net pay raised (checked against its statement)": ("payslip_edited", "net_only"),
    "A statement from a forgery ring (looks clean on its own)": ("ring", None),
}

st.set_page_config(page_title="FraudLensDoc", page_icon="🔎", layout="wide")


@st.cache_resource(show_spinner=False)
def ensure_demo_data() -> None:
    """Build the fictional-bank demo data once per server if it's missing (fresh cloud host)."""
    if (OUT / "analysis.json").exists():
        return
    from bench import bundle

    if bundle.unpack(OUT):  # a prebuilt copy made by this same code: seconds, not minutes
        return
    import subprocess

    with st.spinner("First start: generating the fictional-bank demo data (about 2 minutes)…"):
        # Separate processes: the benchmark uses a process pool, which can't start inside Streamlit.
        # sys.executable as it is: resolving the link can leave the virtual environment, and its
        # packages with it. A cloud host may not install this project as a package, so the
        # processes are also told where its code is (found by Parash on the hosted app).
        python = sys.executable
        code = [str(ROOT / "src"), str(ROOT), os.environ.get("PYTHONPATH", "")]
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, code))}
        try:
            if not (OUT / "manifest.csv").exists():
                subprocess.run(
                    [python, "-m", "bench.generate", "--seed", "7"],
                    cwd=ROOT,
                    check=True,
                    timeout=900,
                    env=env,
                )
            subprocess.run(
                [python, "-m", "bench.evaluate"], cwd=ROOT, check=True, timeout=900, env=env
            )
        except (OSError, subprocess.SubprocessError):
            st.error("Demo data could not be prepared. Check the application installation and "
                     "try starting it again.")
            st.stop()


ensure_demo_data()


# ---------------------------------------------------------------------------- data
@st.cache_resource
def load_model() -> ProvenanceModel | None:
    """Fictional-bank fingerprints, plus private real-bank ones if this machine has them."""
    banks: dict = {}
    for path in (OUT / "model.json", PRIVATE_MODEL):
        if path.exists():
            banks.update(ProvenanceModel.load(path).banks)
    return ProvenanceModel(banks) if banks else None


@st.cache_resource
def stream_apps() -> list[Application]:
    """The simulated stream of earlier applications, with each document's risk and DNA."""
    stream, analysis = load_stream()
    return [Application(a["app_id"], a["dsa"], a["employer"], a["device"],
                        analysis[a["doc"]]["risk"], set(analysis[a["doc"]]["dna"]),
                        analysis[a["doc"]].get("doubt_only", False))
            for a in stream]


def demo_ready() -> bool:
    if (OUT / "model.json").exists():
        return True
    st.warning("Demo data not found. Run `python -m bench.generate --seed 7` and "
               "`python -m bench.evaluate`, then reload.")
    return False


def bank_names() -> dict[str, str]:
    model = load_model()
    return {k: b["display"] for k, b in model.banks.items()} if model else {}


@st.cache_data
def load_manifest() -> list[dict]:
    return list(csv.DictReader(open(OUT / "manifest.csv", encoding="utf-8")))


@st.cache_data
def load_stream() -> tuple[list[dict], dict]:
    stream = list(csv.DictReader(open(OUT / "stream.csv", encoding="utf-8")))
    analysis_path = OUT / "analysis.json"
    if not analysis_path.exists():
        from bench import evaluate
        evaluate.main()
    return stream, json.loads(analysis_path.read_text(encoding="utf-8"))


def badge(action: str, big: bool = True) -> str:
    size = "1.15rem" if big else "0.85rem"
    return (f"<span style='background:{COLOURS[action]};color:white;padding:4px 12px;"
            f"border-radius:12px;font-size:{size};font-weight:600'>{LABELS[action]}</span>")


def render_page(data: bytes, password: str | None, page_no: int, boxes: list) -> bytes:
    doc = pymupdf.open(stream=data, filetype="pdf")
    if doc.needs_pass and password:
        doc.authenticate(password)
    page = doc[page_no]
    for bbox in boxes:
        r = pymupdf.Rect(bbox) + (-3, -2, 3, 2)
        page.draw_rect(r, color=(0.85, 0, 0), width=1.6, overlay=True)
    png = page.get_pixmap(dpi=130).tobytes("png")
    doc.close()
    return png


# ---------------------------------------------------------------------------- views
def show_report(rep: Report, key: str) -> None:
    """Action, reasons with evidence boxed on the page, and what the reviewer can do next."""
    if rep.score is None:
        return
    c1, c2, c3, c4 = st.columns([1.6, 0.8, 1.6, 0.8])
    c1.markdown(f"**Suggested action**<br>{badge(rep.action)}", unsafe_allow_html=True)
    c2.metric("Risk", f"{rep.risk:.2f}")
    c3.markdown("Bank<br><span style='font-size:1.5rem;line-height:1.9'>"
                f"{bank_names().get(rep.bank or '', 'Not recognised')}</span>",
                unsafe_allow_html=True)
    c4.metric("Checked in", f"{rep.seconds:.2f}s")
    st.caption(EXPLAIN[rep.action] + " The reviewer decides; nothing is rejected automatically.")
    missed = [f for f in rep.findings if f.check_id == "integrity.not_read"]
    if missed and not rep.bank_check:
        st.warning("**Not everything here could be checked.** " + markdown_safe(missed[0].message))
    if rep.bank_check == "matches":
        st.success("Every transaction matches the bank's own record. That settles the doubts "
                   "about the transactions. Check the name and account number too.")
    elif rep.bank_check == "rows match":
        st.warning("Every amount matches the bank's own record, but something else here couldn't "
                   "be settled by it. See the evidence below.")
    elif rep.bank_check == "partly covered":
        st.info("No difference from the bank's record was found, but that record covers only "
                "part of this statement's dates, so this isn't a full match.")
    elif rep.bank_check == "other account":
        st.warning("The bank data shares almost no rows with this document. It's probably for "
                   "another account or period, so nothing was concluded from it.")
    elif rep.bank_check == "partly read":
        st.info("No difference from the bank's record was found, but some rows here couldn't "
                "be read, so this isn't a full match.")
    if rep.score.wrapper_only and not rep.bank_check:
        st.info("Only the file's wrapper differs; nothing in its content looks changed. Removing "
                "a password or forwarding a file does this too, so ask for a fresh copy rather "
                "than suspecting the applicant.")
    if rep.kind == "statement" and rep.bank is None and not rep.parsed.ocr:
        st.info("The bank wasn't recognised, so the check that the bank's own system made this "
                "file was skipped. The other checks still ran.")

    left, right = st.columns([1.05, 1])
    with left:
        st.subheader("Why")
        shown = [(f, s) for f, s in rep.score.reasons if f.severity >= 0.05]
        if not shown:
            st.success("No warning signs found.")
        for f, share in shown:
            where = f" · page {f.page + 1}" if f.page is not None else ""
            st.markdown(f"**{markdown_safe(f.message)}**  \n"
                        f"<span style='color:#5b6472;font-size:0.85rem'>"
                        f"{CHECK_NAMES[f.layer]}{where} · adds {share:.2f} to the risk · "
                        f"{f.check_id}</span>", unsafe_allow_html=True)
        listed = {id(f) for f, _ in shown}
        more = [f for f in rep.findings if f.severity >= 0.2 and id(f) not in listed]
        if more:
            with st.expander(f"{len(more)} more like these"):
                st.markdown("\n".join(f"- {markdown_safe(f.message)}" for f in more[:40]))
        facts(rep)
    with right:
        if rep.parsed.ok and rep.parsed.page_count:
            marked = sorted({f.page for f in rep.findings if f.bbox and f.page is not None})
            options = list(range(rep.parsed.page_count))
            default = marked[0] if marked else 0
            page_no = st.selectbox("Page", options, index=options.index(default),
                                   format_func=lambda p: f"Page {p + 1}"
                                   + ("  (evidence here)" if p in marked else ""),
                                   key=f"page_{key}")
            boxes = [rep.parsed.printed(page_no, f.bbox) for f in rep.findings
                     if f.bbox and f.page == page_no]
            st.image(render_page(rep.parsed.data, rep.parsed.password_used, page_no, boxes),
                     caption="Red boxes show where the evidence is." if boxes else None,
                     width="stretch")


def facts(rep: Report) -> None:
    """Supporting detail under the reasons: income, the learned second opinion, forgery DNA."""
    if rep.statement and rep.statement.readable:
        inc = income.read(rep.statement)
        line = f"{len(rep.statement.txns)} transactions read and rechecked."
        if inc.usual:
            line += (f" {len(inc.credits)} salary credit(s), usually "
                     f"**{format_inr(inc.usual)}**.")
        st.markdown(line)
    if rep.kind == "statement" and not rep.parsed.ocr and rep.bank_check != "differs":
        second = learned.opinion(rep.findings)
        if second:
            p, why = second
            with st.expander(f"Second opinion from machine learning: score {p:.2f} out of 1"):
                st.markdown("CatBoost, trained on fictional forgeries, weighing the same "
                            "evidence. A higher score means more like the forgeries it was trained "
                            "on; it isn't the chance that this file is forged. It advises; it "
                            "never changes the suggested action.")
                if why:
                    st.dataframe(pd.DataFrame(
                        [{"Evidence": k, "Push (SHAP)": round(v, 2)} for k, v in why]),
                        hide_index=True, width="stretch")
    if rep.dna:
        st.markdown("**Forgery DNA** (traces that link this document to others made the "
                    "same way): " + ", ".join(f"`{t.replace('`', '')}`" for t in sorted(rep.dna)))


def bank_record_panel(rep: Report, key: str) -> Report:
    """The Account Aggregator step-up: compare with the bank's own data."""
    if rep.kind != "statement" or rep.statement is None or not rep.statement.readable:
        return rep
    with st.expander("Compare with the bank's own record (Account Aggregator)"):
        st.caption("Upload the deposit data received through the Account Aggregator network "
                   "(JSON). Live data needs a regulated lender; for the fictional banks, the "
                   "Live challenge page supplies a simulated response.")
        up = st.file_uploader("Account Aggregator data", type=["json"], key=f"aa_{key}")
        if up is not None:
            try:
                return aa.verify(rep, aa.load(up.getvalue()))
            except ValueError as exc:
                st.error(str(exc))
    return rep


def decision_panel(rep: Report, key: str, ring: str = "") -> None:
    """Case note, findings download and the reviewer's recorded decision."""
    st.subheader("Finish the case")
    note = case_note(rep, bank_names().get(rep.bank or "", ""), ring)
    c1, c2 = st.columns(2)
    c1.download_button("Download case note", note, f"{Path(rep.name).stem}_case_note.md",
                       "text/markdown", key=f"note_{key}", width="stretch")
    c2.download_button("Download findings (JSON)",
                       json.dumps(to_record(rep, bank_names()), indent=2, ensure_ascii=False),
                       f"{Path(rep.name).stem}_findings.json", "application/json",
                       key=f"json_{key}", width="stretch")
    with st.form(f"decide_{key}"):
        choice = st.radio("Your decision", list(LABELS), index=list(LABELS).index(rep.action),
                          format_func=LABELS.get, horizontal=True)
        why = st.text_input("Reason (required if you disagree with the suggestion)",
                            help="Don't enter names or account numbers.")
        if st.form_submit_button("Record decision", type="primary"):
            if choice != rep.action and not why.strip():
                st.error("Add a reason, because this differs from the suggested action.")
            else:
                who = st.session_state.get("user", "demo reviewer")
                sha = rep.parsed.sha256
                same = (who, sha, rep.action, choice, why.strip())
                last = st.session_state.get("last_decision")
                if last and last[0] == same:  # a second click on the same button
                    st.info(f"Already recorded as entry {last[1]} in the decision log.")
                else:
                    try:
                        if not LOG.path.exists():  # a new log: nothing to trust yet
                            with contextlib.suppress(FileExistsError, OSError):
                                LOG.initialize_checkpoint()
                        e = LOG.record(who, sha, rep.action, choice, why.strip())
                    except LogChanged:
                        st.error("Not recorded. Decisions recorded earlier were removed or "
                                 "changed, so new ones are paused. The Decision log page "
                                 "says what to do.")
                    else:
                        st.session_state["last_decision"] = (same, e["n"])
                        st.success(f"Recorded as entry {e['n']} in the decision log.")


def ring_panel(rep: Report, key: str, details: dict[str, str] | None = None) -> str:
    """Where this document would sit among earlier applications. Returns the same finding in
    plain words for the case note ("" when nothing is linked)."""
    st.subheader("Compare with earlier applications")
    if not (OUT / "stream.csv").exists() or rep.score is None:
        st.caption("No earlier applications on this machine.")
        return ""
    apps = stream_apps()
    st.caption(f"Earlier applications: the simulated stream of {len(apps)} fictional loan "
               "applications. Add this application's details to check shared agents, "
               "employers and devices too; the forgery kit is compared either way.")
    c1, c2, c3 = st.columns(3)
    d = details or {}
    dsa = c1.text_input("Loan agent (DSA) code", d.get("dsa", ""), key=f"dsa_{key}",
                        placeholder="e.g. DSA-07")
    employer = c2.text_input("Employer", d.get("employer", ""), key=f"emp_{key}")
    device = c3.text_input("Device ID", d.get("device", ""), key=f"dev_{key}")
    new = Application("THIS-UPLOAD", dsa.strip() or "(new agent)",
                      employer.strip() or "(new employer)", device.strip() or "(new device)",
                      rep.risk, set(rep.dna), not rep.score.looks_edited)
    group, links = place(new, apps)
    if not links:
        st.success("No links to earlier applications: no shared forgery kit, device or "
                   "little-known employer.")
        return ""
    by_id = {a.app_id: a for a in apps}
    kinds = {"kit": "same forgery kit", "device": "same device", "employer": "same employer"}
    rows = [{"Application": other,
             "Shared": "; ".join(f"{kinds[v.split(':', 1)[0]]} ({v.split(':', 1)[1]})"
                                 for v in values),
             "Their suggested action": LABELS[route(by_id[other].risk)]}
            for other, values in links]
    st.markdown(f"Linked directly to **{len(links)}** earlier application(s):")
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch",
                 height=min(300, 38 + 35 * len(rows)))
    text = (f"Linked directly to {len(links)} earlier application(s) in the simulated stream: "
            + ", ".join(other for other, _ in links[:10]) + ("…" if len(links) > 10 else "")
            + ".")
    if group is None:
        return text
    if new.app_id in group.loose:
        note = (f"This application shares only one thing with a group of {group.size} (ring score "
                f"{group.score:.2f}), and its own document doesn't look edited. That isn't enough "
                "to count it as part of the group, so the suggested action stays the same.")
        st.info(note)
        st.plotly_chart(group_figure(group, [*apps, new]), width="stretch", key=f"fig_{key}")
        return f"{text} {note}"
    before, after = route(rep.risk), route(rep.risk, group.score)
    line = (f"Together they form a group of **{group.size}** with ring score "
            f"**{group.score:.2f}**: {explain(group)}")
    text += (f" Together they form a group of {group.size} with ring score {group.score:.2f}: "
             f"{explain(group)}")
    if group.score >= RING_HOLD:
        st.error(line + (f" On its own this file would be '{LABELS[before]}'; as part of this "
                         f"group the suggested action is **{LABELS[after]}**."
                         if after != before else ""))
    else:
        st.info(line + f" That's below the {RING_HOLD} line, so the group alone doesn't "
                       "change the suggested action.")
    if group.score >= RING_HOLD and after != before:
        text += (f" On its own this file would be '{LABELS[before]}'; as part of this group the "
                 f"suggested action is '{LABELS[after]}'.")
    st.plotly_chart(group_figure(group, [*apps, new]), width="stretch", key=f"fig_{key}")
    return text


def page_upload() -> None:
    model = load_model()
    st.header("Check documents")
    st.markdown("Add bank statements or payslips: PDFs, scans or photos. Each gets a suggested "
                "action and the reasons, boxed on the page. Files are checked in memory by "
                "the machine running this app and never saved. On a shared demo, use fictional "
                "documents only.")
    files = st.file_uploader("Statements and payslips", type=["pdf", "jpg", "jpeg", "png"],
                             accept_multiple_files=True)
    c1, c2 = st.columns(2)
    pw_text = c1.text_input(
        "Password, if the PDFs are locked", type="password",
        help="Banks often lock e-statements with a password. Separate several with commas.")
    names = bank_names()
    choice = c2.selectbox("Bank the applicant says it's from",
                          ["Read it from the document", *names.values()],
                          help="Used to compare the file with that bank's genuine statements.")
    claimed = next((k for k, v in names.items() if v == choice), None)
    if model is None:
        st.caption("No bank fingerprints on this machine, so that check is skipped.")
    if not files:
        st.info("No file yet. To try it first, open **Sample documents**.")
        return

    passwords = tuple(p.strip() for p in pw_text.split(",") if p.strip())
    cache = st.session_state.setdefault("reports", {})
    fresh: dict = {}

    def check(data: bytes, name: str, pair=None, pair_id: str = "") -> Report:
        key = (hashlib.sha256(data).hexdigest(), name, passwords, claimed, pair_id)
        if key not in cache:
            cache[key] = analyze(data, model, passwords=list(passwords), statement=pair,
                                 name=name, bank=claimed)
        fresh[key] = cache[key]
        return cache[key]

    with st.spinner(f"Checking {len(files)} file(s). Scans take a few seconds each."):
        reports = [check(f.getvalue(), f.name) for f in files]
        # A payslip is checked against a bank statement uploaded with it.
        statements = [r for r in reports if r.kind == "statement" and r.statement]
        paired: dict[str, str] = {}
        if statements:
            for i, (f, r) in enumerate(zip(files, reports, strict=True)):
                if r.kind == "payslip":
                    pair = statement_for(r, statements)
                    reports[i] = check(f.getvalue(), f.name, pair.statement, pair.name)
                    paired[f.name] = pair.name
    st.session_state["reports"] = fresh  # forget files that were removed

    by_status = [status(r) for r in reports]
    if any(s == "locked" for s in by_status):
        st.warning("Some files are locked. Enter the password above to check them.")
    if paired:
        st.caption("Each payslip was checked against an uploaded statement: " + "; ".join(
            f"{n} with {s}" for n, s in paired.items()) + ".")

    rows = [summary_row(r, names) for r in reports]
    for row, s in zip(rows, by_status, strict=True):
        row["Suggested action"] = f"{ICONS[s]} {row['Suggested action']}"
    pick = 0
    if len(reports) > 1:
        df = pd.DataFrame(rows)
        df["Pages"] = df["Pages"].astype("Int64")  # whole numbers, also in the CSV
        action_counts(by_status.count)
        st.dataframe(df, hide_index=True, width="stretch", column_config={"Risk": RISK_BAR})
        st.download_button("Download summary (CSV)", to_csv_bytes(df), "summary.csv", "text/csv")
        order = sorted(range(len(reports)), key=lambda i: -reports[i].risk)
        pick = st.selectbox("Open a file", order, format_func=lambda i: f"{rows[i]['File']}  ·  "
                            f"{rows[i]['Suggested action']}")
    st.divider()
    rep = reports[pick]
    s = status(rep)
    if s in UNCHECKED:
        st.warning(f"{ICONS[s]} {STATUS_LABELS[s]}. " + rep.findings[0].message)
        return
    # keyed by the file's content, so a typed detail, page or reason never carries over to
    # whichever file lands in the same position next
    key = f"upload_{rep.parsed.sha256[:10]}"
    slot = st.container()
    rep = bank_record_panel(rep, key)
    with slot:
        show_report(rep, key)
    ring_text = ring_panel(rep, key)
    decision_panel(rep, key, ring_text)


def action_counts(count) -> None:
    cols = st.columns(4)
    for col, key in zip(cols, ["hold", "manual_review", "aa_step_up", "continue"], strict=True):
        col.markdown(f"{badge(key, False)}<br><b style='font-size:1.6rem'>{count(key)}</b>",
                     unsafe_allow_html=True)


@st.cache_data
def challenge_files() -> dict[str, str]:
    """Genuine fictional statements to hand out. Narmada's aren't protected, so any editor
    opens them."""
    rows = [r["file"] for r in load_manifest() if r["set"] == "genuine" and r["split"] == "test"
            and r["bank"] == "nfb"]
    return {f"Statement {i}": f for i, f in enumerate(rows[:6], 1)}


@st.cache_resource(show_spinner=False)
def challenge_truths() -> list[tuple]:
    """The handed-out statements as the bank would report them (simulated Account Aggregator
    data), read once instead of on every click."""
    return [(t, aa.load(aa.dump(t))) for t in
            (parse_statement(parse_pdf(OUT / f)) for f in challenge_files().values())]


def page_challenge() -> None:
    st.header("Live challenge: try to fool it")
    if not demo_ready():
        return
    files = challenge_files()
    c1, c2, c3 = st.columns(3)
    with c1:
        st.markdown("**1. Take a genuine statement**")
        pick = st.selectbox("Fictional bank, fictional person", list(files))
        original = (OUT / files[pick]).read_bytes()
        st.download_button("Download the PDF", original, "challenge_statement.pdf",
                           "application/pdf", type="primary", width="stretch")
    with c2:
        st.markdown("**2. Change anything**")
        st.markdown("Use any PDF editor. Raise the salary, fix the balances if you like, or "
                    "print it and take a photo.")
    with c3:
        st.markdown("**3. Bring it back**")
        up = st.file_uploader("Your version", type=["pdf", "jpg", "jpeg", "png"], key="challenge")
    if up is None:
        return
    key = hashlib.sha256(up.getvalue() + up.name.encode()).hexdigest()
    if st.session_state.get("challenge_key") != key:
        with st.spinner("Checking"):
            st.session_state["challenge_rep"] = analyze(up.getvalue(), load_model(), name=up.name)
        st.session_state["challenge_key"] = key
    rep = st.session_state["challenge_rep"]
    st.divider()
    if status(rep) in UNCHECKED:
        st.warning(STATUS_LABELS[status(rep)] + ". " + rep.findings[0].message)
        return
    # whichever statement was handed out, find the one this file came from
    truths = challenge_truths()
    shared = [aa.overlap(rep.statement, t[1]) if rep.statement else 0.0 for t in truths]
    truth = truths[shared.index(max(shared))][1]
    settle = st.toggle("Compare with the bank's own record (simulated Account Aggregator reply)",
                       help="In real use this comes from the bank, with the applicant's consent.")
    if settle:
        alone = rep.action
        rep = aa.verify(rep, truth)
        if rep.bank_check == "differs" and alone == "continue":
            st.error("The file alone looked clean. The bank's own record shows what was changed. "
                     "This is why doubts go to an Account Aggregator check.")
    show_report(rep, f"challenge_{key[:10]}")
    ring_panel(rep, f"challenge_{key[:10]}")


def page_samples() -> None:
    st.header("Sample documents")
    if not demo_ready():
        return
    st.markdown("Documents from the fictional benchmark banks, with the answer key shown.")
    label = st.selectbox("Sample", list(SAMPLES))
    set_name, kind = SAMPLES[label]
    pair, details = None, None
    if set_name == "ring":
        stream, _ = load_stream()
        # a clean-looking member of the first ring, shown without its own application
        app = next(a for a in stream if a["truth"] == "ring-clean")
        row = {"file": app["doc"]}
        details = {k: app[k] for k in ("dsa", "employer", "device")}
        st.caption(f"Answer key: this is a member of simulated {app['ring']}. Its own document "
                   "looks clean; the application details below (filled in from its form) "
                   "link it to the ring.")
    else:
        row = next(r for r in load_manifest() if r["set"] == set_name and r["split"] == "test"
                   and (kind is None or r["kind"] == kind) and r["bank"] in ("knb", ""))
        if set_name.startswith("payslip"):
            pair = parse_statement(parse_pdf(OUT / row["pair"]))
    if set_name == "edited":
        st.caption(f"Answer key (hidden from the checks): page {int(row['page']) + 1}, "
                   f"{row['old']} → {row['new']}.")
    data = (OUT / row["file"]).read_bytes()
    rep = analyze(data, load_model(), statement=pair, name=row["file"])
    show_report(rep, f"sample_{label}")
    ring_panel(rep, f"sample_{label}", details)


def page_rings() -> None:
    st.header("Rings")
    mine, simulated = st.tabs(["Upload a batch", "Simulated stream"])
    with mine:
        batch_rings()
    with simulated:
        stream_rings()


@st.cache_resource(show_spinner="Making the fictional batch…")
def sample_batch() -> tuple[list[tuple[str, bytes]], bytes, dict[str, str]]:
    """The ready-made batch: its files, the same files zipped, and the answer key."""
    from bench import batch as maker

    if not (maker.DIR / "answers.csv").exists():
        maker.build()
    answers = {r["application"]: maker.STORIES[r["story"]]
               for r in csv.DictReader(open(maker.DIR / "answers.csv", encoding="utf-8"))}
    return [(f.name, f.read_bytes()) for f in maker.files()], maker.as_zip(), answers


def batch_rings() -> None:
    """Find rings among the reviewer's own files."""
    st.markdown("Upload several applications together to see which of them are connected. Add a "
                "CSV with the columns `file`, `application`, `agent`, `employer` and `device`, or "
                "type those details in the table below. Files are checked in memory and never "
                "saved. On a shared demo, use fictional documents only.")
    files, zipped, answers = sample_batch()
    c1, c2 = st.columns([1, 1], vertical_alignment="center")
    use_sample = c1.toggle("Use the ready-made batch of 14 fictional applications")
    c2.download_button("Download that batch (ZIP)", zipped, "fraudlens-batch.zip",
                       "application/zip")
    if not use_sample:
        ups = st.file_uploader("Statements, payslips and one CSV",
                               type=["pdf", "jpg", "jpeg", "png", "csv"],
                               accept_multiple_files=True, key="batch")
        files = [(u.name, u.getvalue()) for u in ups]
    sheets = [f for f in files if f[0].lower().endswith(".csv")]
    docs = [f for f in files if f not in sheets]
    if not docs:
        st.info("No documents yet. Upload at least two, or switch on the ready-made batch.")
        return
    if len(docs) > MAX_BATCH:
        st.error(f"That's {len(docs)} documents. This page takes up to {MAX_BATCH} at a time.")
        return
    known: dict[str, batch.Details] = {}
    for name, data in sheets:
        try:
            known |= batch.read_csv(data)
        except (ValueError, csv.Error) as e:
            st.error(f"{name} couldn't be used. {e}")
    missing = sorted(d.file for k, d in known.items()
                     if k not in {batch.file_key(n) for n, _ in docs})
    if missing:
        st.warning(f"The CSV lists {len(missing)} file(s) that weren't uploaded: "
                   f"{', '.join(missing[:5])}{'…' if len(missing) > 5 else ''}")

    pw = "" if use_sample else st.text_input(
        "Password, if the PDFs are locked", type="password", key="batch_pw",
        help="Separate several with commas.")
    passwords = tuple(p.strip() for p in pw.split(",") if p.strip())
    cache = st.session_state.setdefault("batch_reports", {})
    fresh: dict = {}

    def check(name: str, data: bytes, pair: Report | None = None) -> Report:
        key = (hashlib.sha256(data).hexdigest(), name, passwords, pair.name if pair else "")
        if key not in cache:
            cache[key] = analyze(data, load_model(), passwords=list(passwords), name=name,
                                 statement=pair.statement if pair else None)
        fresh[key] = cache[key]
        return cache[key]

    bar = st.progress(0.0, "Checking the documents…")
    reports = []
    for i, (name, data) in enumerate(docs, 1):
        reports.append(check(name, data))
        bar.progress(i / len(docs), f"Checked {i} of {len(docs)} documents")
    bar.empty()

    start = batch.starting_details([n for n, _ in docs], known)
    with st.expander("Application details (you can edit these)", expanded=not known):
        # a new set of files or a new CSV starts a new table
        table_key = hashlib.sha256(repr(start).encode()).hexdigest()[:12]
        edited = st.data_editor(
            pd.DataFrame([vars(d) for d in start]), hide_index=True, width="stretch",
            key=f"details_{table_key}", disabled=["file"],
            column_config={"file": "File", "application": "Application", "agent": "Loan agent",
                           "employer": "Employer", "device": "Device ID"})
        st.caption("Files with the same application ID are treated as one application. Leave "
                   "unknown details blank: blanks never link anyone.")
    details = [batch.Details(**{k: "" if pd.isna(v) else str(v) for k, v in r.items()})
               for r in edited.to_dict("records")]
    # a payslip is checked against the statement in the same application
    def app_of(d: batch.Details) -> str:
        return (d.application.strip() or d.file).casefold()

    statements = {app_of(d): r for d, r in zip(details, reports, strict=True)
                  if r.kind == "statement" and r.statement}
    reports = [check(n, data, statements[app_of(d)])
               if r.kind == "payslip" and app_of(d) in statements else r
               for (n, data), d, r in zip(docs, details, reports, strict=True)]
    st.session_state["batch_reports"] = fresh  # forget files that were removed

    unread = [f"{r.name} ({STATUS_LABELS[status(r)].lower()})" for r in reports
              if status(r) in UNCHECKED]
    if unread:
        st.warning("Not checked: " + ", ".join(unread) + ". They can still be linked by the "
                   "details in the table.")

    earlier = stream_apps() if (OUT / "stream.csv").exists() else []
    link = bool(earlier) and st.toggle(
        f"Also look for links to the {len(earlier)} earlier applications (simulated)")
    apps = batch.applications(details, reports, earlier)
    groups, everyone = batch.find_rings(apps, earlier, link)
    rings = [c for c in groups if c.score >= RING_HOLD]
    mine = {a.app_id for a in apps}
    in_ring = {m: c for c in rings for m in c.members if m in mine}
    beside = {m: c for c in rings for m in c.loose if m in mine}
    alone = sum(route(a.risk) == "continue" for a in apps if a.app_id in in_ring)

    st.subheader("Result")
    if rings:
        found = "1 suspected ring" if len(rings) == 1 else f"{len(rings)} suspected rings"
        others = sum(m not in mine for c in rings for m in c.members)
        st.error(f"**{found}**, with {len(in_ring)} of your {len(apps)} applications."
                 + (f" {alone} of them looked clean when checked alone." if alone else "")
                 + (f" It also reaches {others} earlier applications." if others else ""))
        if beside:
            st.info(f"{len(beside)} more of your applications share only one thing with a "
                    "suspected ring, such as a phone, and their documents don't look edited. They "
                    "aren't counted in it, and their suggested action stays the same.")
    elif len(apps) < 2:
        st.info("One application can't form a ring. Add more, or compare with the earlier ones.")
    else:
        st.success(f"No ring found among your {len(apps)} applications."
                   + (" Some are connected, but not strongly enough to act on." if groups else ""))
    # an application is "not checked" only when none of its files could be read
    checked = {app_of(d) for d, r in zip(details, reports, strict=True)
               if status(r) not in UNCHECKED}
    unchecked = {app_of(d) for d in details} - checked
    rows = []
    for a in apps:
        c = in_ring.get(a.app_id)
        own, final = route(a.risk), route(a.risk, c.score if c else None)
        skipped = a.app_id.casefold() in unchecked
        rows.append({"Application": a.app_id,
                     "Document risk": None if skipped else max(a.risk, 0.0),
                     "Checked alone": ("⚪ Not checked" if skipped
                                       else f"{ICONS[own]} {LABELS[own]}"),
                     "Suggested action": ("⚪ Not checked" if skipped and not c
                                          else f"{ICONS[final]} {LABELS[final]}"),
                     "Ring": f"Group {c.cid}" if c else "1 link only" if a.app_id in beside else "",
                     **({"Answer key": answers.get(a.app_id, "")} if use_sample else {}),
                     "Loan agent": a.dsa, "Employer": a.employer, "Device ID": a.device})
    df = pd.DataFrame(sorted(rows, key=lambda r: (not r["Ring"].startswith("Group"), not r["Ring"],
                                                  -(r["Document risk"] or 0))))
    st.dataframe(df, hide_index=True, width="stretch", height=min(560, 38 + 35 * len(df)),
                 column_config={"Document risk": RISK_BAR})
    st.download_button("Download results (CSV)", to_csv_bytes(df), "batch-results.csv", "text/csv")
    if not groups:
        return
    st.subheader("The network")
    # the labels are the options, so the box never shows a group's old size or score
    labels = [f"Group {g.cid}: {g.size} applications, ring score {g.score:.2f}"
              + (" (suspected ring)" if g.score >= RING_HOLD else "") for g in groups]
    c = groups[labels.index(st.selectbox("Show group", labels, key="batch_group"))]
    if c.score >= RING_HOLD:
        st.markdown(explain(c))
    else:
        st.markdown(f"{explain(c)} The score is below the {RING_HOLD} line, so this link alone "
                    "doesn't change anyone's suggested action.")
    st.plotly_chart(group_figure(c, everyone), width="stretch", key="fig_batch")


def stream_rings() -> None:
    if not demo_ready():
        return
    apps = stream_apps()
    g = build_graph(apps)
    clusters = score_clusters(g)
    st.markdown(f"**{len(apps)} loan applications** from a simulated stream (fictional people, "
                "agents and employers). Applications are linked by shared **devices**, shared "
                "**forgery kits** (DNA) and **little-known employers**. Groups are ranked by "
                f"coordination; groups scoring **{RING_HOLD}+** go on hold.")
    table = pd.DataFrame([{
        "Rank": c.cid, "Score": c.score, "Applications": c.size,
        "Flagged": "🚩" if c.score >= RING_HOLD else "", "Why": explain(c)} for c in clusters[:12]])
    st.dataframe(table, hide_index=True, width="stretch")
    choice = st.selectbox("Show group", [c.cid for c in clusters[:12]],
                          format_func=lambda i: f"#{i} (score {clusters[i - 1].score:.2f})")
    c = clusters[choice - 1]
    st.plotly_chart(group_figure(c, apps), width="stretch", key="fig_rings")
    family = next((cl for cl in clusters if cl.parts["shared_device"] and
                   cl.parts["documents_with_warnings"] == 0 and cl.size >= 3), None)
    if family:
        st.info(f"Group #{family.cid} is {family.size} applications sharing one phone with clean "
                f"documents (a family). It scores {family.score:.2f}, below the {RING_HOLD} "
                "line: sharing a device alone doesn't make a ring.")


def group_figure(c, apps: list[Application]) -> go.Figure:
    by_id = {a.app_id: a for a in apps}
    h = nx.Graph()
    for m in [*c.members, *c.loose]:
        a = by_id[m]
        h.add_node(m, kind="app", action=route(a.risk))
        shared = [("Agent", a.dsa), ("Device", a.device), ("Employer", a.employer),
                  *(("Kit", t[5:]) for t in a.dna if t.startswith("tool:"))]
        for kind, value in shared:
            if value:  # a blank detail is unknown, not shared
                h.add_edge(m, f"{kind} {value}")
    # keep only what connects at least two applications
    for n in [n for n in h if h.nodes[n].get("kind") != "app"]:
        if h.degree(n) < 2:
            h.remove_node(n)
    pos = nx.spring_layout(h, seed=7, k=0.9)
    ex, ey = [], []
    for u, v in h.edges():
        ex += [pos[u][0], pos[v][0], None]
        ey += [pos[u][1], pos[v][1], None]
    fig = go.Figure(go.Scatter(x=ex, y=ey, mode="lines", line={"color": "#bbb", "width": 1},
                               showlegend=False, hoverinfo="skip"))
    apps_n = [n for n in h if h.nodes[n].get("kind") == "app"]
    ents = [n for n in h if h.nodes[n].get("kind") != "app"]
    fig.add_trace(go.Scatter(
        x=[pos[n][0] for n in apps_n], y=[pos[n][1] for n in apps_n], mode="markers+text",
        text=apps_n, textposition="bottom center",
        marker={"size": 18, "color": [COLOURS[h.nodes[n]["action"]] for n in apps_n],
                # hollow: only one link to the group, so not counted in it
                "symbol": ["circle-open" if n in c.loose else "circle" for n in apps_n],
                "line": {"width": 3}},
        hovertext=[f"{n}: {LABELS[h.nodes[n]['action']]} (document risk {by_id[n].risk:.2f})"
                   + (", one link only: not counted in the group" if n in c.loose else "")
                   for n in apps_n], hoverinfo="text", name="Applications"))
    fig.add_trace(go.Scatter(
        x=[pos[n][0] for n in ents], y=[pos[n][1] for n in ents], mode="markers+text",
        text=ents, textposition="top center", marker={"size": 12, "symbol": "diamond",
                                                       "color": "#455a64"},
        hoverinfo="text", name="Shared agent / device / employer / kit"))
    xs, ys = [p[0] for p in pos.values()], [p[1] for p in pos.values()]
    px, py = 0.15 * (max(xs) - min(xs) or 1), 0.1 * (max(ys) - min(ys) or 1)  # room for labels
    fig.update_layout(height=520, showlegend=True, margin={"l": 0, "r": 0, "t": 10, "b": 0},
                      xaxis={"visible": False, "range": [min(xs) - px, max(xs) + px]},
                      yaxis={"visible": False, "range": [min(ys) - py, max(ys) + py]},
                      plot_bgcolor="white", legend={"orientation": "h"})
    return fig


def page_queue() -> None:
    st.header("Review queue")
    if not demo_ready():
        return
    stream, analysis = load_stream()
    apps = stream_apps()
    clusters = score_clusters(build_graph(apps))
    ring_of = {m: c for c in clusters for m in c.members}
    rows = []
    for a, s in zip(apps, stream, strict=True):
        c = ring_of.get(a.app_id)
        action = route(a.risk, c.score if c else None)
        top = max(analysis[s["doc"]]["findings"], key=lambda f: f["severity"], default=None)
        rows.append({"Application": a.app_id, "Suggested action": LABELS[action],
                     "_order": ORDER[action], "Document risk": round(a.risk, 2),
                     "Group": f"#{c.cid} ({c.score:.2f})" if c and c.score >= RING_HOLD else "",
                     "Agent": a.dsa, "Employer": a.employer,
                     "Main reason": top["message"] if top and top["severity"] >= 0.2 else ""})
    df = pd.DataFrame(rows).sort_values(["_order", "Document risk"], ascending=[True, False])
    counts = df["Suggested action"].value_counts()
    action_counts(lambda key: counts.get(LABELS[key], 0))
    pick = st.multiselect("Show", list(LABELS.values()), default=list(LABELS.values())[1:])
    st.dataframe(df[df["Suggested action"].isin(pick)].drop(columns="_order"), hide_index=True,
                 width="stretch", height=520,
                 column_config={"Document risk": RISK_BAR})
    st.caption("Simulated application stream. Ring membership can raise a clean-looking "
               "application to manual review or hold.")


def page_results() -> None:
    st.header("Measured results")
    shown = False
    for name in ("results.md", "stress.md", "learned.md"):
        if (OUT / name).exists():
            text = (OUT / name).read_text(encoding="utf-8")
            text = re.sub(r"^## ", "#### ", text, flags=re.MULTILINE)
            st.markdown(re.sub(r"^# ", "### ", text, flags=re.MULTILINE))
            shown = True
    if not shown:
        st.warning("Run `python -m bench.evaluate` first.")


def page_log() -> None:
    st.header("Decision log")
    st.markdown("Each entry is locked to the one before it, so changing an old decision shows. "
                "A checkpoint kept outside the project folder also shows if the newest entries "
                "are removed or the whole log is rebuilt. The log stores the file's fingerprint "
                "and the decision, never the document.")
    rows, broken, checkpoint = LOG.entries(), LOG.verify(), LOG.verify_checkpoint()
    if broken:
        st.error(f"Entry {broken} or the one before it was changed or damaged after it was "
                 "recorded.")
    if checkpoint is False:
        st.error("The log no longer matches its checkpoint: decisions recorded earlier were "
                 "removed or changed. New decisions are paused until a lead looks into it.")
        st.caption("Once it's been looked into, move the checkpoint file to a safe place as "
                   f"evidence, then start a new checkpoint here: `{LOG.checkpoint_path}`")
    if not rows:
        if not broken and checkpoint is not False:
            st.info("No decisions yet. Record one at the end of a document check.")
        return
    if not broken and checkpoint is not False:  # no all-clear next to a red warning
        if checkpoint:
            st.success(f"{len(rows)} entries, each fitting the one before, and none removed "
                       f"since the checkpoint. Latest seal: {LOG.head[:16]}")
        else:
            st.success(f"{len(rows)} entries, each fitting the one before. Latest seal: "
                       f"{LOG.head[:16]}")
    covered = LOG.checkpoint_entries
    if checkpoint and covered is not None and covered < len(rows):
        st.caption(f"The checkpoint covers entries 1 to {covered}. "
                   + ("It moves on once the damaged entry is dealt with." if broken
                      else "It catches up with the next decision."))
    if checkpoint is None:
        st.warning("No checkpoint yet, so removing the newest entries wouldn't show.")
        may_start = not ACCOUNTS.exists() or st.session_state.get("role") == "lead"
        if may_start and not broken:
            st.caption("Starting a checkpoint trusts the log as it is now, so look through the "
                       "entries first.")
            if st.button("Start the checkpoint", type="primary"):
                try:
                    LOG.initialize_checkpoint()
                except (RuntimeError, FileExistsError, OSError) as exc:
                    st.error(f"Could not start the checkpoint: {exc}")
                else:
                    st.rerun()
        elif not may_start:
            st.caption("A lead can start one here.")
    st.caption("Neither the seal nor the checkpoint proves who made an entry, and someone who "
               "can change both files on this computer could still hide a change. To keep "
               f"checkpoints on another drive, set {FOLDER_SETTING}.")
    if st.session_state.get("role") == "reviewer":
        rows = [r for r in rows if r["user"] == st.session_state["user"]]
    st.dataframe(pd.DataFrame([{
        "#": r["n"], "When (UTC)": r["at"][:16].replace("T", " "), "Reviewer": r["user"],
        "File fingerprint": r["file_sha256"][:12], "Suggested": LABELS.get(r["suggested"]),
        "Decision": LABELS.get(r["decision"]), "Reason": r["note"]} for r in reversed(rows)]),
        hide_index=True, width="stretch")


def sign_in() -> bool:
    """True when the visitor may use the app.

    With no account file the app is an open demo, as on a fresh install or a judge's copy of
    the repository; adding the first account turns sign-in on. An account file that exists but
    is empty or damaged keeps the app closed. Someone who can delete the file can reopen the
    demo, but they could also change the decision log, so that is a limit of running on one
    computer (docs/LIMITS.md)."""
    if not ACCOUNTS.exists():
        st.session_state.pop("user", None)  # signed in before the accounts were removed
        st.session_state.pop("role", None)
        return True
    try:
        accounts = Accounts.require_provisioned(ACCOUNTS)
    except (OSError, ValueError):
        st.session_state.pop("user", None)
        st.session_state.pop("role", None)
        st.error("Reviewer access is unavailable. An administrator must provision or repair "
                 "the account store.")
        return False

    user_in_session = st.session_state.get("user")
    role_in_session = st.session_state.get("role")
    if (isinstance(user_in_session, str) and isinstance(role_in_session, str)
            and accounts.users.get(user_in_session, {}).get("role") == role_in_session):
        return True
    st.session_state.pop("user", None)
    st.session_state.pop("role", None)

    _, mid, _ = st.columns([1, 1.2, 1])
    with mid, st.form("sign_in"):
        st.header("FraudLensDoc")
        user = st.text_input("Name")
        password = st.text_input("Password", type="password")
        code = st.text_input("6-digit code from your authenticator app", max_chars=6)
        if st.form_submit_button("Sign in", type="primary", width="stretch"):
            try:
                role = accounts.sign_in(user.strip(), password, code)
            except (OSError, ValueError):
                st.session_state.pop("user", None)
                st.session_state.pop("role", None)
                st.error("Reviewer access is unavailable. Contact an administrator.")
                return False
            if role:
                st.session_state.update(user=user.strip(), role=role)
                st.rerun()
            st.error("Those details don't match, or the code was already used. After five tries "
                     "the account locks for five minutes.")
    return False


def sidebar() -> None:
    with st.sidebar:
        st.markdown("### FraudLensDoc")
        st.caption("Was the file edited? Did the bank really make it? Is it part of a ring?")
        if st.session_state.get("user"):
            st.caption(f"Signed in as {st.session_state['user']} ({st.session_state['role']})")
            if st.button("Sign out"):
                st.session_state.clear()
                st.rerun()
        elif not ACCOUNTS.exists():
            st.caption("Open demo: sign-in turns on when the first reviewer account is added.")


# ---------------------------------------------------------------------------- page
if sign_in():
    pages = [st.Page(page_upload, title="Check documents", icon=":material/upload_file:",
                     default=True),
             st.Page(page_challenge, title="Live challenge", icon=":material/edit_document:"),
             st.Page(page_samples, title="Sample documents", icon=":material/folder_open:"),
             st.Page(page_rings, title="Rings", icon=":material/hub:"),
             st.Page(page_queue, title="Review queue", icon=":material/checklist:"),
             st.Page(page_log, title="Decision log", icon=":material/verified_user:"),
             st.Page(page_results, title="Measured results", icon=":material/monitoring:")]
    nav = st.navigation(pages)
    sidebar()
    nav.run()
