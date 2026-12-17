"""Find rings among a batch of uploaded applications.

The reviewer uploads files plus, optionally, a CSV saying which application each file belongs
to and its loan agent, employer and device. Nothing is needed beyond the files themselves:
without details, applications can still be linked by a shared forgery kit.
"""

from __future__ import annotations

import csv
import io
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePath

from doctrace.pipeline import Report
from doctrace.rings.graph import Application, Cluster, build_graph, score_clusters

COLUMNS = ("file", "application", "agent", "employer", "device")
ALIASES = {
    "file": ("file", "file name", "filename", "document", "doc"),
    "application": ("application", "application id", "app id", "app", "loan id"),
    "agent": ("agent", "loan agent", "agent code", "dsa", "dsa code"),
    "employer": ("employer", "employer name", "company"),
    "device": ("device", "device id", "phone id"),
}
BLANK = {"", "-", "na", "n/a", "none", "nil", "null", "nan", "unknown", "not given"}
MAX_CSV_ROWS = 5000


@dataclass(frozen=True)
class Details:
    file: str
    application: str
    agent: str = ""
    employer: str = ""
    device: str = ""


def _key(kind: str, text: str) -> str:
    """Agents and employers match despite case, spaces and punctuation ('DSA 7', 'dsa-7').
    Device and application IDs must match exactly, apart from case."""
    text = text.casefold()
    if kind in ("agent", "employer"):
        return re.sub(r"[\s!-/:-@\[-`{-~]+", "", text) or text
    return text


def _clean(value: object) -> str:
    text = " ".join(str(value if value is not None else "").split())
    return "" if text.casefold() in BLANK else text


def file_key(name: str) -> str:
    return PurePath(name.replace("\\", "/")).name.strip().casefold()


def read_csv(data: bytes) -> dict[str, Details]:
    """Application details by file name. Raises ValueError, in plain words, if unusable."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    rows = csv.reader(io.StringIO(text))
    head = [" ".join(re.split(r"[\W_]+", h.casefold())).strip() for h in next(rows, [])]
    where = {c: next((i for i, h in enumerate(head) if h in ALIASES[c]), None) for c in COLUMNS}
    if where["file"] is None:
        raise ValueError("The CSV needs a column named 'file' holding each file's name. Other "
                         "columns it can have: application, agent, employer, device.")
    out: dict[str, Details] = {}
    for n, row in enumerate(rows):
        if n >= MAX_CSV_ROWS:
            raise ValueError(f"The CSV has more than {MAX_CSV_ROWS} rows. Split the batch.")
        got = {c: _clean(row[i]) if i is not None and i < len(row) else ""
               for c, i in where.items()}
        if got["file"]:
            out[file_key(got["file"])] = Details(**got)
    return out


def starting_details(names: list[str], known: dict[str, Details]) -> list[Details]:
    """One row per uploaded file: from the CSV if it lists the file, otherwise left blank."""
    used: Counter[str] = Counter()
    rows = []
    for name in names:
        d = known.get(file_key(name))
        app = d.application if d else ""
        if not app:  # each file is its own application unless the CSV says otherwise
            stem = PurePath(name).stem
            used[stem] += 1
            app = stem if used[stem] == 1 else f"{stem} ({used[stem]})"
        rows.append(Details(name, app, *((d.agent, d.employer, d.device) if d else ())))
    return rows


def applications(details: list[Details], reports: list[Report],
                 earlier: Iterable[Application] = ()) -> list[Application]:
    """Merge files into applications. An application's riskiest file speaks for it."""
    spelling: dict[tuple[str, str], str] = {}

    def same(kind: str, value: str) -> str:
        value = _clean(value)
        return spelling.setdefault((kind, _key(kind, value)), value) if value else ""

    for a in earlier:
        for kind, value in (("agent", a.dsa), ("employer", a.employer), ("device", a.device)):
            same(kind, value)
    out: dict[str, Application] = {}
    for d, rep in zip(details, reports, strict=True):
        app_id = same("application", d.application) or d.file
        agent, employer, device = (same(k, getattr(d, k)) for k in ("agent", "employer", "device"))
        a = out.setdefault(app_id, Application(app_id, agent, employer, device, -1.0))
        a.dsa, a.employer, a.device = a.dsa or agent, a.employer or employer, a.device or device
        if rep.risk > a.risk:
            a.risk, a.dna = rep.risk, set(rep.dna)
            a.wrapper_only = bool(rep.score and rep.score.wrapper_only)
    return list(out.values())


def find_rings(batch: list[Application], earlier: list[Application], link_earlier: bool
               ) -> tuple[list[Cluster], list[Application]]:
    """Groups that hold at least one application from the batch, and the applications compared.

    Earlier applications always tell large employers from little-known ones. They join the
    groups only when `link_earlier` is set.
    """
    if not link_earlier:
        seen = Counter(a.employer for a in earlier)
        return score_clusters(build_graph(batch, seen)), batch
    # an uploaded ID may repeat an earlier one; keep them apart
    mine = {a.app_id for a in batch}
    old = [Application(f"{a.app_id} (earlier)" if a.app_id in mine else a.app_id, a.dsa,
                       a.employer, a.device, a.risk, a.dna, a.wrapper_only) for a in earlier]
    everyone = [*batch, *old]
    groups = [c for c in score_clusters(build_graph(everyone)) if mine & set(c.members)]
    for rank, c in enumerate(groups, 1):
        c.cid = rank
    return groups, everyone
