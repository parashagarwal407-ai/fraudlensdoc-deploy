"""Batch upload on the Rings page: find the ring, leave honest people alone."""

from __future__ import annotations

import csv
import random
import unicodedata

import pymupdf
import pytest

from bench import batch as maker
from bench.banks import BANKS
from bench.generate import genuine
from bench.people import EMPLOYERS, make_person
from doctrace.parse.pdf import parse_pdf
from doctrace.pipeline import analyze
from doctrace.provenance.fingerprint import ProvenanceModel
from doctrace.rings import batch
from doctrace.rings.dna import dna_tokens
from doctrace.rings.graph import Application, build_graph, score_clusters
from doctrace.router import RING_HOLD


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("batch")
    folder = maker.build(tmp / "b")
    # fingerprints of the fictional banks, learned from other people's statements
    rng, train = random.Random(1), {}
    for key in BANKS:
        for i in range(4):
            genuine(key, make_person(rng, f"M{i}"), tmp / f"{key}{i}.pdf", rng)
            train.setdefault(key, []).append(parse_pdf(tmp / f"{key}{i}.pdf"))
    model = ProvenanceModel.train(train, {k: b.name for k, b in BANKS.items()})
    *pdfs, sheet = maker.files(folder)
    details = batch.starting_details([p.name for p in pdfs], batch.read_csv(sheet.read_bytes()))
    reports = [analyze(p, model) for p in pdfs]
    story = {r["application"]: r["story"] for r in csv.DictReader(open(folder / "answers.csv"))}
    return details, reports, story


def test_ready_made_batch_finds_the_ring_and_nobody_else(made):
    details, reports, story = made
    # earlier applications show which employers are large, as in the app
    earlier = [Application(f"E{i}", "DSA-99", EMPLOYERS[i % len(EMPLOYERS)][0], f"X{i}", 0.0)
               for i in range(20 * len(EMPLOYERS))]
    groups, _ = batch.find_rings(batch.applications(details, reports, earlier), earlier, False)
    rings = [c for c in groups if c.score >= RING_HOLD]
    assert len(rings) == 1
    assert set(rings[0].members) == {a for a, s in story.items() if s.startswith("ring")}
    family = {a for a, s in story.items() if s == "family"}
    assert any(family == set(c.members) and c.score < RING_HOLD for c in groups)


def test_without_any_details_the_kit_still_links(made):
    details, reports, story = made
    blank = batch.starting_details([d.file for d in details], {})
    groups, _ = batch.find_rings(batch.applications(blank, reports), [], False)
    forged = {d.file.removesuffix(".pdf") for d in details if story[d.application] == "ring"}
    assert [set(c.members) for c in groups] == [forged]


def test_honest_agent_using_one_program_is_not_a_ring(docs, tmp_path):
    """Eight honest files that one agent passed through the same program (README, layer 3)."""
    now, before = [], []
    for i in range(8):
        path = tmp_path / f"{i}.pdf"
        with pymupdf.open(docs["genuine"]) as doc:
            meta = {k: v for k, v in doc.metadata.items() if k not in ("format", "encryption")}
            doc.set_metadata({**meta, "producer": "HandyPDF Compress 3.1"})
            doc.save(path, garbage=3, deflate=True, encryption=pymupdf.PDF_ENCRYPT_NONE)
        rep = analyze(path, docs["model"])
        assert rep.score.wrapper_only and not rep.dna
        who = (f"H{i}", "DSA-1", f"Employer {i}", f"D{i}", rep.risk)
        now.append(Application(*who, rep.dna, not rep.score.looks_edited))
        before.append(Application(*who, dna_tokens(rep.parsed, rep.findings)))  # the old rule
    assert score_clusters(build_graph(now)) == []
    (old,) = score_clusters(build_graph(before))
    assert old.size == 8 and old.score == 0.55 >= RING_HOLD


def test_blank_details_never_link():
    apps = [Application(f"A{i}", "", "", "", 0.9) for i in range(4)]
    assert score_clusters(build_graph(apps)) == []


def test_large_employer_is_known_from_earlier_applications():
    apps = [Application(f"A{i}", "DSA-1", "Big Employer", f"D{i}", 0.0) for i in range(3)]
    earlier = [Application(f"E{i}", "DSA-2", "Big Employer", f"X{i}", 0.0) for i in range(20)]
    assert batch.find_rings(apps, [], False)[0]
    assert not batch.find_rings(apps, earlier, False)[0]


def test_repeated_application_id_stays_separate_from_an_earlier_one():
    new = [Application("A1", "DSA-1", "", "D1", 0.0)]
    earlier = [Application("A1", "DSA-2", "", "D1", 0.0)]
    (group,), _ = batch.find_rings(new, earlier, True)
    assert group.members == ["A1", "A1 (earlier)"]


def test_csv_is_read_whatever_the_heading_style():
    sheet = batch.read_csv("﻿File Name,DSA_Code,Employer,Device ID\n"
                           "a.pdf,dsa 7,Om Textiles,N/A\n".encode())
    d = sheet["a.pdf"]
    assert (d.agent, d.employer, d.device, d.application) == ("dsa 7", "Om Textiles", "", "")
    with pytest.raises(ValueError, match="file"):
        batch.read_csv(b"name,agent\nx,y\n")
    assert batch.read_csv(b"file,agent\nshort.pdf\n")["short.pdf"].agent == ""


def test_spelling_differences_still_match(made):
    _, reports, _ = made
    rows = [batch.Details("a", "A", "DSA-7", "Om  Textiles", "D-11"),
            batch.Details("b", "B", "dsa 7", "om textiles.", "D1-1")]
    a, b = batch.applications(rows, reports[:2])
    assert a.dsa == b.dsa and a.employer == b.employer and a.device != b.device


def test_one_application_with_two_files_uses_the_riskier(made):
    details, reports, story = made
    bad = next(r for d, r in zip(details, reports, strict=True) if story[d.application] == "ring")
    good = next(r for d, r in zip(details, reports, strict=True)
                if story[d.application] == "family")
    rows = [batch.Details("a", "APP"), batch.Details("b", "APP", "DSA-1")]
    (app,) = batch.applications(rows, [good, bad])
    assert app.risk == bad.risk and app.dna == bad.dna and app.dsa == "DSA-1"


def test_csv_with_semicolons_tabs_or_a_title_row():
    rows = [["file", "application", "agent", "employer", "device"],
            ["a.pdf", "A1", "DSA 7", "Om Textiles", "D1"]]
    semicolons = "\n".join(";".join(r) for r in rows)
    tabs = "\n".join("\t".join(r) for r in rows)
    excel_text = tabs.encode("utf-16")  # Excel's "Unicode Text" export
    titled = "Batch of 1 file\n\n" + "\n".join(",".join(r) for r in rows)
    for data in (semicolons.encode(), tabs.encode(), excel_text, titled.encode()):
        d = batch.read_csv(data)["a.pdf"]
        assert (d.application, d.agent, d.employer, d.device) == (
            "A1", "DSA 7", "Om Textiles", "D1")
    assert batch.read_csv(b"File,Agent Name\na.pdf,DSA 1\n")["a.pdf"].agent == "DSA 1"


def test_placeholder_words_are_blank_whatever_the_punctuation():
    for word in ("N/A", "N.A.", "n.a", "NA.", "--", "\u2014", "Not Applicable", "TBD", "?", "nil"):
        assert batch._clean(word) == "", word
    assert batch._clean("Nandi Agro\x00 Works") == "Nandi Agro Works"


def test_file_names_match_however_the_accent_was_typed():
    name = "R\u00e9sum\u00e9-\u0928\u092e\u0938\u094d\u0924\u0947.pdf"
    sheet = batch.read_csv(("file,agent\n" + unicodedata.normalize("NFD", name)
                            + ",DSA 1\n").encode())
    (row,) = batch.starting_details([unicodedata.normalize("NFC", name)], sheet)
    assert row.agent == "DSA 1"


def test_a_file_without_a_csv_row_never_joins_someone_elses_application():
    sheet = batch.read_csv(b"file,application\nx.pdf,y\n")
    rows = batch.starting_details(["x.pdf", "y.pdf", "y.png"], sheet)
    ids = [r.application for r in rows]
    assert ids[0] == "y" and len(set(ids)) == 3
    again = batch.starting_details(["a.pdf", "a (2).pdf", "a.png"], {})
    assert len({r.application for r in again}) == 3


def test_earlier_id_that_is_already_taken_gets_a_fresh_name():
    new = [Application("A1", "DSA-1", "", "D1", 0.0)]
    earlier = [Application("A1", "DSA-2", "", "D1", 0.0),
               Application("A1 (earlier)", "DSA-3", "", "D1", 0.0)]
    (group,), everyone = batch.find_rings(new, earlier, True)
    assert len(group.members) == 3 and len({a.app_id for a in everyone}) == 3
