"""Find rings among a batch of uploaded applications.

The reviewer uploads files plus, optionally, a CSV saying which application each file belongs
to and its loan agent, employer and device. Nothing is needed beyond the files themselves:
without details, applications can still be linked by a shared forgery kit.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import PurePath

from doctrace.pipeline import Report
from doctrace.rings.graph import (
    Application,
    Cluster,
    build_graph,
    is_blank,
    match_key,
    score_clusters,
)

COLUMNS = ("file", "application", "agent", "employer", "device")
ALIASES = {
    "file": ("file", "file name", "filename", "document", "doc"),
    "application": ("application", "application id", "app id", "app", "loan id",
                    "application no", "application number"),
    "agent": ("agent", "loan agent", "agent code", "dsa", "dsa code", "agent name",
              "loan agent name", "dsa name"),
    "employer": ("employer", "employer name", "company", "company name"),
    "device": ("device", "device id", "phone id"),
}
MAX_CSV_ROWS = 5000
HEADER_SEARCH_ROWS = 10  # a title or blank rows may sit above the column names


@dataclass(frozen=True)
class Details:
    file: str
    application: str
    agent: str = ""
    employer: str = ""
    device: str = ""


def _key(kind: str, text: str) -> str:
    return match_key(kind, text)


def _clean(value: object) -> str:
    text = "".join(ch for ch in str(value if value is not None else "")
                   if unicodedata.category(ch)[0] != "C" or ch.isspace())
    text = " ".join(text.split())
    return "" if is_blank(text) else text


def file_key(name: str) -> str:
    """File names match despite folders, case and how an accent was typed (macOS differs)."""
    base = PurePath(name.replace("\\", "/")).name.strip()
    return unicodedata.normalize("NFC", base).casefold()


def _decode(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):  # Excel's "Unicode Text" export
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _column_names(row: list[str]) -> list[str]:
    return [" ".join(re.split(r"[\W_]+", h.casefold())).strip() for h in row]


def _open_sheet(text: str) -> tuple[list[str], Iterator[list[str]]]:
    """The column names and the rows below them, whichever of comma, semicolon or tab the
    sheet uses and even with a title or blank lines above the column names."""
    for delimiter in ",;\t":
        rows = csv.reader(io.StringIO(text), delimiter=delimiter)
        for _ in range(HEADER_SEARCH_ROWS):
            head = _column_names(next(rows, []))
            if any(h in ALIASES["file"] for h in head):
                return head, rows
    raise ValueError("The CSV needs a column named 'file' holding each file's name. Other "
                     "columns it can have: application, agent, employer, device.")


def read_csv(data: bytes) -> dict[str, Details]:
    """Application details by file name. Raises ValueError, in plain words, if unusable."""
    head, rows = _open_sheet(_decode(data))
    where = {c: next((i for i, h in enumerate(head) if h in ALIASES[c]), None) for c in COLUMNS}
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
    # IDs the CSV hands out are reserved, so a file without a row never lands in someone's
    # application just because its name matches
    taken = {match_key("application", d.application) for d in known.values() if d.application}
    used: Counter[str] = Counter()
    rows = []
    for name in names:
        d = known.get(file_key(name))
        app = d.application if d else ""
        if not app:  # each file is its own application unless the CSV says otherwise
            stem = PurePath(name.replace("\\", "/")).stem
            while True:
                used[stem] += 1
                app = stem if used[stem] == 1 else f"{stem} ({used[stem]})"
                if match_key("application", app) not in taken:
                    break
            taken.add(match_key("application", app))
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
    # an uploaded ID may repeat an earlier one; keep them apart, whatever else is named
    taken = {a.app_id for a in batch} | {a.app_id for a in earlier}
    mine = {a.app_id for a in batch}
    old = []
    for a in earlier:
        app_id = a.app_id
        if app_id in mine:
            app_id = f"{a.app_id} (earlier)"
            while app_id in taken:
                app_id += " (earlier)"
            taken.add(app_id)
        old.append(Application(app_id, a.dsa, a.employer, a.device, a.risk, a.dna,
                               a.wrapper_only))
    everyone = [*batch, *old]
    groups = [c for c in score_clusters(build_graph(everyone)) if mine & set(c.members)]
    for rank, c in enumerate(groups, 1):
        c.cid = rank
    return groups, everyone
