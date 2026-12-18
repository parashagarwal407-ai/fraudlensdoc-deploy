"""Does this file look like it came from the claimed bank's own statement software?

A one-class model per bank: from genuine files only, record what that bank's PDF
generator normally writes (tool names, fonts, page size, encryption, file layout).
A new file is compared with that record; anything never seen is a mismatch.

Lessons from the private genuine set are built in: some banks write a scrambled
producer value, and banks update their software, so versions are ignored.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from pathlib import Path
from typing import Any

from doctrace.finding import Finding
from doctrace.parse.pdf import ParsedDoc
from doctrace.parse.statement import IFSC_LABELLED, IFSC_RE

log = logging.getLogger(__name__)

SCRAMBLED = "<scrambled>"
_VERSION = re.compile(r"\s*(version\s*)?v?\d+(\.\d+)*([-.][0-9a-f]{6,})?", re.IGNORECASE)

CATEGORICAL = ("producer", "creator", "pdf_version", "encryption", "xref_stream", "has_xmp",
               "page_size", "page_layout")
SEVERITY = {"producer": 0.6, "creator": 0.4, "pdf_version": 0.3, "encryption": 0.45,
            "xref_stream": 0.3, "has_xmp": 0.25, "page_size": 0.4, "fonts": 0.6,
            "page_layout": 0.6}
PLAIN = {
    "producer": "The software that wrote this file ({got}) is not what {bank} uses ({want}).",
    "creator": "The creating application ({got}) differs from {bank}'s genuine files ({want}).",
    "pdf_version": "The PDF version ({got}) differs from {bank}'s genuine files ({want}).",
    "encryption": "The file's protection ({got}) differs from {bank}'s genuine files ({want}).",
    "xref_stream": "The file's internal layout differs from {bank}'s genuine files.",
    "has_xmp": "The file's extra metadata block differs from {bank}'s genuine files.",
    "page_size": "The page size ({got}) differs from {bank}'s genuine files ({want}).",
    "fonts": "Fonts never used by {bank}'s genuine files: {got}.",
    "page_layout": "The pages are put together differently from {bank}'s genuine files "
                   "({got} instead of {want}). Editing software that rewrites a page leaves "
                   "this trace even when nothing visible changes.",
}


def page_layout(pd: ParsedDoc) -> str:
    """How each page's drawing instructions are split into streams, as a category.

    'one stream', 'a few streams' or 'one stream per item'. Statement software is
    consistent about this; an editor that rewrites or appends to a page is not.
    """
    kinds = set()
    for n, words in zip(pd.streams, pd.words, strict=False):
        if n <= 1:
            kinds.add("one stream")
        elif n >= 0.3 * max(1, len(words)):
            kinds.add("one stream per item")
        else:
            kinds.add("a few streams")
    return " + ".join(sorted(kinds))


def readable(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    plain = sum(32 <= ord(ch) < 127 for ch in value)
    return value if plain / len(value) >= 0.5 else SCRAMBLED


def tool_name(value: str) -> str:
    """'ReportWriter Library version 4.1.2-ab12' -> 'ReportWriter Library'."""
    value = readable(value)
    return value if value == SCRAMBLED else _VERSION.sub("", value).strip()


def features(pd: ParsedDoc) -> dict[str, Any]:
    return {
        "producer": tool_name(pd.metadata.get("producer", "")),
        "creator": tool_name(pd.metadata.get("creator", "")),
        "pdf_version": pd.metadata.get("format", ""),
        "encryption": pd.encryption or "none",
        "xref_stream": str(pd.xref_stream),
        "has_xmp": str(bool(pd.xmp.strip())),
        "page_size": "x".join(map(str, pd.page_sizes[0])) if pd.page_sizes else "",
        "page_layout": page_layout(pd),
        "fonts": sorted(set().union(*pd.fonts)) if pd.fonts else [],
    }


def ifsc_prefixes(pd: ParsedDoc) -> set[str]:
    """Bank codes of the account's own IFSC (the one printed next to an 'IFSC' label).

    Codes found elsewhere, such as in transfer descriptions, belong to other banks.
    """
    return {m.group(1)[:4] for m in IFSC_LABELLED.finditer(pd.text())
            if IFSC_RE.fullmatch(m.group(1))}


class ProvenanceModel:
    def __init__(self, banks: dict[str, dict[str, Any]] | None = None):
        self.banks = banks or {}

    # ---- training -------------------------------------------------------------
    @classmethod
    def train(cls, samples: dict[str, list[ParsedDoc]], display: dict[str, str] | None = None
              ) -> ProvenanceModel:
        banks = {}
        for key, docs in samples.items():
            docs = [d for d in docs if d.ok]
            if len(docs) < 2:
                log.info("bank %s: fewer than 2 genuine files, not modelled", key)
                continue
            feats = [features(d) for d in docs]
            banks[key] = {
                "display": (display or {}).get(key, key),
                "n": len(docs),
                "ifsc_prefixes": sorted(set().union(*(ifsc_prefixes(d) for d in docs))),
                "categorical": {f: dict(Counter(x[f] for x in feats)) for f in CATEGORICAL},
                "fonts": sorted(set().union(*(set(x["fonts"]) for x in feats))),
            }
        return cls(banks)

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps({"banks": self.banks}, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> ProvenanceModel:
        return cls(json.loads(Path(path).read_text(encoding="utf-8"))["banks"])

    # ---- use ------------------------------------------------------------------
    def claimed_bank(self, pd: ParsedDoc) -> str | None:
        """Which known bank the document says it is from (IFSC code, then bank name)."""
        prefixes = ifsc_prefixes(pd)
        for key, bank in self.banks.items():
            if prefixes & set(bank["ifsc_prefixes"]):
                return key
        first_page = " ".join(w.text for w in pd.words[0]).lower() if pd.words else ""
        for key, bank in self.banks.items():
            # whole words only: a short bank name can hide inside other words
            if re.search(rf"\b{re.escape(bank['display'].lower())}\b", first_page):
                return key
        return None

    def check(self, pd: ParsedDoc, bank_key: str | None = None) -> list[Finding]:
        bank_key = bank_key or self.claimed_bank(pd)
        if bank_key is None or bank_key not in self.banks:
            log.info("provenance: unknown bank, check skipped")
            return []
        bank = self.banks[bank_key]
        name = bank["display"]
        got = features(pd)
        out = []
        for f in CATEGORICAL:
            seen = bank["categorical"][f]
            if got[f] not in seen:
                want = ", ".join(sorted(k or "none" for k in seen))
                out.append(Finding(
                    f"provenance.{f}", "provenance", SEVERITY[f],
                    PLAIN[f].format(got=got[f] or "none", want=want, bank=name),
                    evidence={"observed": got[f], "expected": sorted(seen), "bank": bank_key},
                ))
        new_fonts = sorted(set(got["fonts"]) - set(bank["fonts"]))
        if new_fonts:
            out.append(Finding(
                "provenance.fonts", "provenance", SEVERITY["fonts"],
                PLAIN["fonts"].format(got=", ".join(new_fonts), bank=name),
                evidence={"new_fonts": new_fonts, "bank": bank_key},
            ))
        return out
