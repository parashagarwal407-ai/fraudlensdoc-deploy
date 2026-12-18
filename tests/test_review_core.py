"""Honest but unusual documents must not be accused, and edits must not slip through, on
layouts and files unlike the benchmark's. Every name, account and number is made up."""

from __future__ import annotations

import hashlib
import io
import random
import struct
import zlib
from datetime import date

import pikepdf
import pymupdf
import pytest

from bench.banks import BANKS
from bench.people import make_account, make_person
from bench.stress import patch_scan, to_scan
from doctrace import aa
from doctrace.casenote import case_note
from doctrace.checks import scan, structure
from doctrace.finding import Finding
from doctrace.money import group_indian as g
from doctrace.money import parse_amount
from doctrace.parse import ocr, pdf
from doctrace.parse.pdf import parse_pdf
from doctrace.parse.statement import parse_date, parse_statement
from doctrace.pipeline import analyze
from doctrace.score.combiner import combine

needs_ocr = pytest.mark.skipif(ocr.engine() is None, reason="OCR not installed")
SIZE = 7.5
RIGHT_HEADS = ((40, "Date"), (105, "Narration"), (372, "Debit"), (445, "Credit"), (523, "Balance"))
LEFT_HEADS = ((40, "Date"), (105, "Narration"), (332, "Debit"), (405, "Credit"), (482, "Balance"))
AMOUNT_HEADS = ((40, "Date"), (105, "Narration"), (440, "Amount"), (523, "Balance"))

# (date, narration, debit, credit)
MINI = [("01/07/2026", "SHOP", "1,500.00", ""), ("05/07/2026", "FUEL", "700.00", ""),
        ("09/07/2026", "NEFT/XKNBN12345678901/ARANYA/SALARY", "", "40,000.00"),
        ("12/07/2026", "RENT", "15,000.00", ""), ("20/07/2026", "EMI", "9,000.00", ""),
        ("25/07/2026", "GROCER", "2,000.00", "")]


def ids(findings):
    return {f.check_id for f in findings}


def account(months=3, seed=1):
    rng = random.Random(seed)
    acct = make_account(rng, BANKS["knb"], make_person(rng, "P"), date(2026, 7, 1), months)
    rows = [(r.when.strftime("%d/%m/%Y"), r.narration, g(r.debit) if r.debit else "",
             g(r.credit) if r.credit else "") for r in acct.rows]
    return rows, acct.opening


def with_balances(rows, opening, style=g):
    """Add the running balance to rows of (date, narration, debit, credit)."""
    out, bal = [], opening
    for d, n, dr, cr in rows:
        bal = round(bal - (parse_amount(dr) or 0) * bool(dr)
                    + (parse_amount(cr) if cr else 0), 2) if dr or cr else bal
        out.append((d, n, dr, cr, style(bal)))
    return out


def page_of(rows, heads=RIGHT_HEADS, above=(), opening="", below=(), per_page=45, step=13,
            single=False, extra=()) -> bytes:
    """A fictional statement. Text goes at its x; amounts are right-aligned at 390, 465, 550."""
    doc = pymupdf.open()

    def right(page, x, y, text):
        page.insert_text((x - pymupdf.get_text_length(text, fontsize=SIZE), y), text,
                         fontsize=SIZE)

    for n in range(0, max(1, len(rows)), per_page):
        page = doc.new_page(width=595, height=842)
        page.insert_text((40, 50), "Kaveri National Bank (fictional)", fontsize=10)
        y = 70
        for line in above if n == 0 else ():
            for x, t in [(40, line)] if isinstance(line, str) else line:
                page.insert_text((x, y), t, fontsize=SIZE)
            y += 12
        y += 25
        for x, t in heads:
            page.insert_text((x, y), t, fontsize=SIZE)
        y += 15
        if opening and n == 0:
            page.insert_text((105, y), "Opening Balance", fontsize=SIZE)
            right(page, 550, y, opening)
            y += step
        for row in rows[n: n + per_page]:
            d, narration, debit, credit, balance = row
            lines = narration if isinstance(narration, list) else [narration]
            mid = len(lines) // 2 if isinstance(narration, list) else 0
            for i, text in enumerate(lines):
                page.insert_text((105, y), text, fontsize=SIZE)
                if i == mid:
                    page.insert_text((40, y), d, fontsize=SIZE)
                    if single:
                        right(page, 465, y, debit or credit)
                    else:
                        right(page, 390, y, debit)
                        right(page, 465, y, credit)
                    right(page, 550, y, balance)
                y += step
        for line in below if n + per_page >= len(rows) else ():
            y += 12
            for x, t in [(40, line)] if isinstance(line, str) else line:
                page.insert_text((x, y), t, fontsize=SIZE)
    for p, x, y, t in extra:
        doc[p].insert_text((x, y), t, fontsize=SIZE)
    return doc.tobytes(garbage=3, deflate=True)


def rewrite(data: bytes, change=None, **save) -> bytes:
    with pikepdf.open(io.BytesIO(data)) as pdf:
        if change:
            change(pdf)
        out = io.BytesIO()
        pdf.save(out, **save)
    return out.getvalue()


def clean(data: bytes, **kw):
    rep = analyze(data, **kw)
    assert rep.action == "continue" and not rep.dna, [f.message for f in rep.findings]
    return rep


# ------------------------------------------------------------- honest statements, odd layouts
def drcr(value: float) -> str:
    return g(abs(value)) + ("Dr" if value < 0 else "Cr")


def drcr_apart(value: float) -> str:
    return g(abs(value)) + (" Dr" if value < 0 else " Cr")


@pytest.mark.parametrize("style", [drcr, drcr_apart, g], ids=["attached", "apart", "minus"])
@pytest.mark.parametrize("opening", [1000.0, -200000.0], ids=["dips below zero", "always owed"])
def test_overdrawn_balances_add_up(style, opening):
    rep = clean(page_of(with_balances(MINI, opening, style), opening=style(opening)))
    assert len(rep.statement.txns) == len(MINI)
    assert rep.statement.opening_balance == opening
    assert min(t.balance for t in rep.statement.txns) < 0


def test_amounts_with_attached_marker_or_symbol_do_not_crash():
    rows = [(d, n, dr and dr + "Dr", cr and cr + "Cr") for d, n, dr, cr in MINI]
    rows = [(d, n, dr, cr, b) for (d, n, dr, cr), (*_, b) in
            zip(rows, with_balances(MINI, 9000.0, drcr), strict=True)]
    rep = clean(page_of(rows, AMOUNT_HEADS, opening="9,000.00Cr", single=True))
    assert [bool(t.credit) for t in rep.statement.txns] == [bool(r[3]) for r in MINI]


def test_a_doctor_in_the_description_is_not_a_debit():
    rows = [("01/07/2026", "REFUND FROM DR LAL CLINIC", "", "500.00"), *MINI[1:4]]
    bal = with_balances(rows, 9000.0)
    marked = [(d, n, dr and dr + " DR", cr and cr + " CR", b) for d, n, dr, cr, b in bal]
    rep = clean(page_of(marked, AMOUNT_HEADS, opening="9,000.00", single=True))
    assert rep.statement.txns[0].credit == 500


def test_transactions_that_mention_closing_or_period_are_transactions():
    rows, opening = account()
    rows.insert(0, (rows[0][0], "ACCOUNT OPENING FEE", "100.00", ""))
    rows.insert(30, (rows[30][0], "LOAN CLOSING CHARGES", "590.00", ""))
    rows.insert(31, (rows[30][0], "INT FOR PERIOD 01/04/2026 TO 30/06/2026", "", "410.00"))
    rows.insert(32, (rows[30][0], "UPI/closing sale/balance", "75.00", ""))
    rep = clean(page_of(with_balances(rows, opening), opening=g(opening)))
    assert len(rep.statement.txns) == len(rows)


def test_summary_line_after_the_table():
    rows, opening = account()
    bal = with_balances(rows, opening)
    line = (f"Opening Balance : {g(opening)}   Total Debit : 1,00,000.00   "
            f"Total Credit : 90,000.00   Closing Balance : {bal[-1][4]}")
    st = clean(page_of(bal, below=[line])).statement
    assert st.opening_balance == opening and st.closing_balance == parse_amount(bal[-1][4])


def test_summary_box_above_the_table_is_not_its_header():
    bal = with_balances(MINI, 9000.0)
    box = [[(180, "Total Debit"), (300, "Total Credit"), (430, "Closing Balance")],
           [(180, "28,200.00"), (300, "40,000.00"), (430, bal[-1][4])]]
    st = clean(page_of(bal, above=box)).statement
    assert [t.debit for t in st.txns] == [parse_amount(r[2]) if r[2] else None for r in MINI]


def test_headings_to_the_left_of_their_amounts():
    st = clean(page_of(with_balances(MINI[:4], 99000.0), LEFT_HEADS)).statement
    assert [bool(t.credit) for t in st.txns] == [False, False, True, False]


def test_an_amount_inside_the_description_is_left_there():
    rows = [*MINI[:3], ("10/07/2026", "INT ON 5,000.00 DEPOSIT", "", "35.00"), *MINI[3:]]
    st = clean(page_of(with_balances(rows, 9000.0))).statement
    assert st.txns[3].credit == 35 and st.txns[3].debit is None


def test_several_rows_on_one_day_newest_first():
    rows = [("01/07/2026", f"SHOP {i}", f"{i}00.00", "") for i in range(1, 5)]
    st = clean(page_of(with_balances(rows, 5000.0)[::-1])).statement
    assert [t.debit for t in st.txns] == [100, 200, 300, 400]


def test_two_accounts_in_one_statement():
    first, opening = account()
    second, other = account(seed=2)
    a, b = with_balances(first, opening)[:20], with_balances(second, other)[:15]
    note = ("", "", "", "", "")
    rows = [*a, ("", "Closing Balance", "", "", a[-1][4]), ("", "Savings account 2", "", "", ""),
            ("", "Opening Balance", "", "", g(other)), *b, note]
    assert len(clean(page_of(rows, opening=g(opening))).statement.txns) == 35


def test_two_accounts_listed_newest_first():
    def account_rows(count, opening):
        rows = [(f"{i:02d}/07/2026", "SHOP", f"{i}00.00", "") for i in range(1, count)]
        return with_balances(rows, opening)[::-1]

    a, b = account_rows(8, 9000.0), account_rows(9, 70000.0)
    rows = [("", "Closing Balance", "", "", a[0][4]), *a, ("", "Opening Balance", "", "",
            "9,000.00"), ("", "Closing Balance", "", "", b[0][4]), *b,
            ("", "Opening Balance", "", "", "70,000.00")]
    assert len(clean(page_of(rows)).statement.txns) == 15


@pytest.mark.parametrize("newest_first", [False, True])
def test_date_printed_once_for_several_rows(newest_first):
    """A row without a date that adds up belongs to the date printed above it."""
    rows = with_balances([("01/07/2026", "A", "100.00", ""), ("01/07/2026", "B", "200.00", ""),
                          ("02/07/2026", "C", "300.00", ""), ("03/07/2026", "D", "", "900.00"),
                          ("03/07/2026", "E", "50.00", ""), ("04/07/2026", "F", "70.00", ""),
                          ("05/07/2026", "G", "80.00", "")], 5000.0)
    rows = rows[::-1] if newest_first else rows
    once = [("" if i and rows[i - 1][0] == r[0] else r[0], *r[1:]) for i, r in enumerate(rows)]
    clean(page_of(once))
    assert len(analyze(page_of(once)).statement.txns) == len(rows)
    if not newest_first:
        end = [("", "H", "30.00", "", "5,070.00"), ("", "Closing Balance", "", "", "5,070.00")]
        clean(page_of(once + end))
        end[0] = ("", "H", "30.00", "", "5,040.00")  # doesn't add up: a question, not an accusation
        assert analyze(page_of(once + end)).action == "aa_step_up"


def test_withdrawals_printed_with_a_minus():
    bal = [(d, n, dr and "-" + dr, cr, b) for d, n, dr, cr, b in
           with_balances([*MINI[:3], ("11/07/2026", "REFUND", "", "90.00"), MINI[3]], 9000.0)]
    st = clean(page_of(bal, opening="9,000.00")).statement
    assert st.txns[0].debit == 1500


@pytest.mark.parametrize("stamp", ["2026-07-{:02d}", "{0} {0:02d}/07/2026"],
                         ids=["year first", "serial number first"])
def test_edit_is_found_when_the_date_column_looks_different(stamp):
    """These tables used to be skipped in silence, edits included."""
    rows = with_balances([(stamp.format(i), "SHOP", f"{i}00.00", "") for i in range(1, 8)],
                         9000.0)
    clean(page_of(rows))
    d, n, _, cr, b = rows[3]
    rows[3] = (d, n, "4,400.00", cr, b)
    assert ids(analyze(page_of(rows)).findings) == {"integrity.running_balance"}


def test_reference_on_a_line_above_its_own_row():
    """A date centred on a three-line description: the first line belongs to the row below."""
    rows = [("01/07/2026", ["UPI/DR/612345678901", "SHOP", "PUNE"], "100.00", ""),
            ("20/07/2026", ["NEFT/XKNBN52026072012345678", "ARANYA", "PUNE"], "", "900.00"),
            ("28/07/2026", ["UPI/DR/612345678902", "SHOP", "PUNE"], "100.00", "")]
    bal = [(d, n, dr, cr, b) for (d, n, dr, cr), b in zip(
        rows, ("4,900.00", "5,800.00", "5,700.00"), strict=True)]
    clean(page_of(bal))


def test_names_and_neighbouring_numbers_are_not_bad_references():
    rows = [(d, n, dr, cr) for (d, _, dr, cr), n in zip(MINI, (
        "NEFT/KIRAN/RENT", "UPI/DR/MEDSTORE/612345678901/X", "NEFT/ROHAN/GIFT", "A", "B", "C"),
        strict=True)]
    data = page_of(with_balances(rows, 9000.0), above=["Customer ID   IFSC",
                                                      "9123456789   XKNB0001234"])
    clean(data)


def test_description_running_into_the_next_column_is_not_hidden_text():
    heads = (*RIGHT_HEADS[:2], (240, "Ref"), *RIGHT_HEADS[2:])
    rows, opening = account()
    data = page_of(with_balances(rows, opening), heads,
                   extra=[(0, 240, 110 + 13 * i, f"{i:06d}") for i in range(30)])
    assert "integrity.hidden_text" not in ids(analyze(data).findings)


def test_date_shapes():
    assert parse_date(["2026-07-01"]) == (date(2026, 7, 1), 1)
    assert parse_date(["14", "01/07/2026", "SHOP"]) == (date(2026, 7, 1), 2)  # serial number
    assert parse_date(["12", "MAR", "612345678901"]) == (None, 0)  # used to raise an error


def test_period_is_read_and_a_row_far_outside_it_is_reported():
    period = "Statement Period : 01/07/2026 to 31/07/2026"
    early = [("29/06/2026", "POS CARD PAYMENT", "10.00", ""), *MINI]  # posted days later
    rep = clean(page_of(with_balances(early, 9000.0), above=[period]))
    assert rep.statement.period == (date(2026, 7, 1), date(2026, 7, 31))
    old = [("05/05/2026", "SALARY", "", "10.00"), *MINI]
    assert "integrity.date_period" in ids(
        analyze(page_of(with_balances(old, 9000.0), above=[period])).findings)


# ------------------------------------------------------------- edits that used to slip through
def test_edited_lone_salary_next_to_an_opening_balance():
    bal = with_balances(MINI, 20000.0)
    d, n, dr, _, b = bal[2]
    bal[2] = (d, n, dr, "80,000.00", b)
    rep = analyze(page_of(bal, opening="20,000.00"))
    assert rep.action == "manual_review" and rep.findings[0].evidence["credit"] == 80000


def test_many_edited_amounts_are_questioned_not_ignored():
    rows, opening = account(months=6, seed=4)
    bal = [(d, n, dr, g(parse_amount(cr) + 20000) if "SALARY" in n else cr, b)
           for d, n, dr, cr, b in with_balances(rows, opening)]
    rep = analyze(page_of(bal, opening=g(opening)))
    assert rep.action == "aa_step_up" and ids(rep.findings) == {"integrity.running_balance"}
    assert not rep.dna  # too uncertain to count as a forger's habit


def test_a_table_read_wrongly_everywhere_is_not_accused():
    wrong = [(d, n, dr, cr, g(1000.0 * i * i)) for i, (d, n, dr, cr) in enumerate(MINI[:4])]
    clean(page_of(wrong))


def test_a_doubt_does_not_lift_the_wrapper_cap():
    wrapper = [Finding(c, "provenance", 0.9, "") for c in
               ("provenance.producer", "provenance.encryption", "provenance.creator")]
    score = combine([*wrapper, Finding("integrity.running_balance", "integrity", 0.28, "")])
    assert score.risk <= 0.5 and not score.content and not score.wrapper_only


# ------------------------------------------------------------- honest files, odd wrappers
def test_file_arranged_for_web_viewing_has_no_earlier_version():
    rows, opening = account()
    data = rewrite(page_of(with_balances(rows, opening)), linearize=True)
    assert data.count(b"%%EOF") == 2
    assert parse_pdf(data).revisions == 1
    clean(data)


def sign(path, rect=(360, 20, 560, 60)) -> None:
    """Add a visible signature the way signing software does: a second save at the end."""
    doc = pymupdf.open(path)
    page = doc[0]

    def add(obj: str) -> int:
        xref = doc.get_new_xref()
        doc.update_object(xref, obj)
        return xref

    font = add("<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>")
    look = add("<</Type/XObject/Subtype/Form/BBox[0 0 200 40]/Resources<</Font<</F0 "
               f"{font} 0 R>>>>>>")
    doc.update_stream(look, b"BT /F0 8 Tf 2 25 Td (Digitally signed by KAVERI NATIONAL BANK) Tj "
                      b"0 -12 Td (Date: 2026.10.01 09:00:00) Tj ET", new=True)
    seal = add("<</Type/Sig/Filter/Adobe.PPKLite/SubFilter/adbe.pkcs7.detached/Contents<00>>>")
    box = " ".join(map(str, rect))
    field = add(f"<</Type/Annot/Subtype/Widget/FT/Sig/T(Signature1)/F 132/Rect[{box}]"
                f"/V {seal} 0 R/AP<</N {look} 0 R>>/P {page.xref} 0 R>>")
    doc.xref_set_key(page.xref, "Annots", f"[{field} 0 R]")
    doc.xref_set_key(doc.pdf_catalog(), "AcroForm", f"<</Fields[{field} 0 R]/SigFlags 3>>")
    doc.save(path, incremental=True, encryption=pymupdf.PDF_ENCRYPT_KEEP)


def test_a_bank_signature_is_not_an_edit(docs, tmp_path):
    path = tmp_path / "signed.pdf"
    path.write_bytes(docs["genuine"].read_bytes())
    sign(path)
    assert parse_pdf(path).revisions == 2
    assert analyze(path, docs["model"]).action == "continue"


def test_a_signature_placed_over_an_amount_is_an_edit(docs, tmp_path):
    path = tmp_path / "signed.pdf"
    path.write_bytes(docs["genuine"].read_bytes())
    x0, y0, x1, y1 = parse_statement(parse_pdf(path)).txns[5].balance_bbox
    sign(path, (x0 - 90, 842 - y1 - 5, x1, 842 - y0 + 5))
    assert "integrity.revision_change" in ids(analyze(path, docs["model"]).findings)


def test_the_replaced_word_is_named_when_lines_are_tight(docs, tmp_path):
    data = page_of(with_balances(MINI, 9000.0), step=8)
    path = tmp_path / "tight.pdf"
    path.write_bytes(data)
    doc = pymupdf.open(path)
    old = next(w for w in doc[0].get_text("words") if w[4] == "31,800.00")  # a balance
    doc[0].draw_rect(pymupdf.Rect(old[:4]), color=None, fill=(1, 1, 1))
    doc[0].insert_text((old[0], old[3] - 2), "90,000.00", fontsize=SIZE)
    doc.save(path, incremental=True, encryption=pymupdf.PDF_ENCRYPT_KEEP)
    doc.close()
    first = structure.revisions(parse_pdf(path))[0]
    assert (first.evidence["old"], first.evidence["new"]) == ("31,800.00", "90,000.00")


def test_dates_in_two_time_zones():
    def stamp(modified):
        def change(pdf):
            pdf.docinfo["/CreationDate"] = "D:20261001090000+05'30'"
            pdf.docinfo["/ModDate"] = modified
        return parse_pdf(rewrite(page_of(with_balances(MINI, 9000.0)), change))

    assert structure.dates(stamp("D:20261001033000Z")) == []  # the same moment
    assert structure.dates(stamp("last week")) == []  # says nothing, so claims nothing
    assert structure.dates(stamp("D:20261001020000Z"))[0].severity == 0.5
    assert structure.dates(stamp("D:20261002033000Z"))[0].severity == 0.25


def test_damaged_files_never_crash(docs):
    pymupdf.TOOLS.mupdf_display_errors(False)
    good = docs["quickedit"].read_bytes()
    rng = random.Random(0)
    for _ in range(60):
        bad = bytearray(good)
        at = rng.randrange(len(bad))
        if rng.random() < 0.5:
            del bad[at:at + rng.randrange(1, 2000)]
        else:
            for _ in range(20):
                bad[rng.randrange(len(bad))] = rng.randrange(256)
        rep = analyze(bytes(bad), docs["model"], use_ocr=False)
        assert 0 <= rep.risk <= 1
    for junk in (b"", b"hello", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", good[:500]):
        assert analyze(junk).kind == "unreadable"


def huge_png(side: int) -> bytes:
    """A blank black-and-white picture: a few kilobytes that unpack into side x side pixels."""
    pack = zlib.compressobj(9)
    body = b"".join(pack.compress(bytes(1 + side // 8)) for _ in range(side)) + pack.flush()

    def part(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))

    head = struct.pack(">IIBBBBB", side, side, 1, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", head) + part(b"IDAT", body)
            + part(b"IEND", b""))


def test_a_small_file_that_unpacks_into_something_huge_is_refused(monkeypatch):
    crowded = pymupdf.open()
    page = crowded.new_page()
    for k in range(120):
        page.insert_text((5, 10 + 6 * k), "w " * 100, fontsize=2)
    for data in (huge_png(12000), crowded.tobytes()):
        assert len(data) < 200_000
        rep = analyze(data)
        assert rep.kind == "unreadable" and "too large to read safely" in rep.findings[0].message
    monkeypatch.setattr(pdf, "MAX_PAGES", 1)
    rows, opening = account()
    assert parse_pdf(page_of(with_balances(rows, opening))).error == pdf.TOO_LARGE


def test_cut_off_photo_does_not_crash(knb):
    data = photo(knb, 0, 60, 80)
    assert analyze(data[:400], use_ocr=False).kind == "unreadable"
    assert analyze(data[:-200], use_ocr=False).kind == "unreadable"


def test_page_footer_is_not_part_of_the_last_description(docs):
    st = parse_statement(parse_pdf(docs["genuine"]))
    assert len({t.page for t in st.txns}) > 1
    assert not any("generated" in t.narration or "Page" in t.narration for t in st.txns)


def test_wrapped_description_is_still_joined():
    rows = [(d, ["START", *n], dr, cr) for (d, _, dr, cr), n in
            zip(MINI[:3], (["A B", "C"], ["D E", "F"], ["G", "H"]), strict=True)]
    st = parse_statement(parse_pdf(page_of(with_balances(rows, 9000.0))))
    assert st.txns[0].narration == "A B C START" and st.txns[2].narration == "G H"


def test_a_file_nobody_could_read_is_never_cleared():
    blank = pymupdf.open()
    blank.new_page()
    locked = rewrite(page_of(with_balances(MINI, 9000.0)),
                     encryption=pikepdf.Encryption(user="u", owner="o"))
    for data in (blank.tobytes(), locked):
        rep = analyze(data, use_ocr=False)
        assert rep.kind == "unreadable" and rep.action == "aa_step_up" and rep.risk == 0


# ------------------------------------------------------------- payslips
EARN = [("Basic", 30000.0), ("HRA", 12000.0), ("Special Allowance", 5000.0)]
DEDUCT = [("Provident Fund", 1800.0), ("Professional Tax", 200.0), ("TDS", 500.0)]


def slip(earn=EARN, deduct=DEDUCT, net=None, net_label="Net Pay", total="Total Deductions",
         month="July 2026", rate=None) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)

    def line(y, x, label, right, value, full=None):
        page.insert_text((x, y), label, fontsize=9)
        for at, v in ((right - 70, full), (right, value)):
            if v is not None:
                page.insert_text((at - pymupdf.get_text_length(g(v), fontsize=9), y), g(v),
                                 fontsize=9)

    page.insert_text((40, 60), "PAYSLIP", fontsize=12)
    page.insert_text((40, 80), "Employer : Aranya Tech Pvt Ltd (fictional)", fontsize=9)
    page.insert_text((40, 94), f"Pay Period : {month}", fontsize=9)
    gross, ded = sum(v for _, v in earn), sum(v for _, v in deduct)
    for i, (k, v) in enumerate([*earn, ("Gross Earnings", gross)]):
        line(130 + 14 * i, 40, k, 270, v, v * rate if rate else None)
    for i, (k, v) in enumerate([*deduct, (total, ded)]):
        line(130 + 14 * i, 310, k, 550, v)
    line(260, 40, net_label, 270, gross - ded if net is None else net)
    return doc.tobytes()


@pytest.mark.parametrize("kw", [
    {"earn": [*EARN, ("Medical Allowance", 1250.0), ("LTA", 2500.0)]},
    {"deduct": [*DEDUCT, ("ESI", 300.0), ("Loan Recovery", 2000.0)], "total": "Total Deduction"},
    {"earn": [("Basic", 10000.0), ("Dearness Allowance", 4000.0), ("HRA", 4000.0)],
     "deduct": [("Provident Fund", 1680.0)]},
    {"deduct": [("Provident Fund", 1800.0), ("Professional Tax", 1250.0)]},
    {"rate": 1.1},
], ids=["other allowances", "other deductions", "PF on basic plus DA", "half-yearly tax",
        "rate and earned columns"])
def test_honest_payslips_with_lines_we_have_no_name_for(kw):
    assert clean(slip(**kw)).kind == "payslip"


def test_payslip_edits_are_still_caught():
    extra = [*EARN, ("Medical Allowance", 1250.0)]
    for kw in ({"net": 90000.0}, {"earn": extra, "net": 90000.0},
               {"net": 90000.0, "net_label": "Net Salary"}):
        assert "integrity.payslip_net" in ids(analyze(slip(**kw)).findings)


def test_payslip_is_only_matched_to_a_statement_that_covers_its_month():
    rows, opening = account()
    st = parse_statement(parse_pdf(page_of(with_balances(rows, opening))))
    clean(slip(month="May 2026"), statement=st)  # the statement starts in July
    assert analyze(slip(month="July 2026"), statement=st).action == "manual_review"
    last = analyze(slip(month="September 2026"), statement=st)  # may be paid in October
    assert last.action == "aa_step_up"


# ------------------------------------------------------------- scans and photos
@pytest.fixture(scope="module")
def knb(docs):
    path = docs["dir"] / "knb" / "core.pdf"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(docs["genuine"].read_bytes())
    return path


@needs_ocr
def test_text_added_by_a_scanner_program_is_not_trusted(knb, tmp_path):
    """A footer used to hide a scan from every check; a misread digit in the scanner's own
    invisible text used to accuse an honest applicant."""
    to_scan(knb, tmp_path / "s.pdf", 1)
    footer = pymupdf.open(tmp_path / "s.pdf")
    for page in footer:
        page.insert_text((200, 835), "Scanned with a phone", fontsize=7)
    layer = pymupdf.open(tmp_path / "s.pdf")
    with pymupdf.open(knb) as src:
        wrong = parse_statement(parse_pdf(knb)).txns[5].balance_text
        for page, real in zip(layer, src, strict=True):
            for w in real.get_text("words"):
                text = w[4][:-4] + "9" + w[4][-3:] if w[4] == wrong else w[4]
                page.insert_text((w[0], w[3] - 2), text, fontsize=7, render_mode=3)
    for doc in (footer, layer):
        rep = analyze(doc.tobytes())
        assert ids(rep.findings) == {"integrity.scan_origin"}
        assert len(rep.statement.txns) > 40


@needs_ocr
def test_scanned_payslip_is_never_cleared_or_accused(tmp_path):
    (tmp_path / "p.pdf").write_bytes(slip())
    to_scan(tmp_path / "p.pdf", tmp_path / "s.pdf", 1)
    rep = analyze(tmp_path / "s.pdf")
    assert rep.action == "aa_step_up" and ids(rep.findings) == {"integrity.scan_payslip"}


def photo(path, page, dpi, quality=0) -> bytes:
    """One page as a PNG (quality 0) or JPEG, the way an applicant would send a picture."""
    with pymupdf.open(path) as doc:
        pix = doc[page].get_pixmap(dpi=dpi, alpha=False)
    return pix.tobytes("jpg", jpg_quality=quality) if quality else pix.tobytes("png")


def test_scan_reader_joins_the_pieces_of_a_number_or_date():
    def read(text):
        quad = [(0, 0), (100, 0), (100, 10), (0, 10)]
        return [w.text for w in ocr._words([(quad, text, 0.99)], 0, 1.0)]

    assert read("51, 419.00") == ["51,419.00"]  # was read as a balance of 419.00
    assert read("3, 235 . 50") == ["3,235.50"]
    assert read("17082026") == read("17-082026") == ["17-08-2026"]
    assert read("500.00 57,092.00") == ["500.00", "57,092.00"]
    assert read("63417682") == ["63417682"]  # a reference number, not a date


def test_a_number_that_reads_differently_each_time_proves_nothing():
    assert ocr._steady([68100.0, 68100.0, 68100.0, 68100.0])
    assert ocr._steady([68100.0, 168100.0, 68100.0, 68100.0])  # one odd reading
    assert not ocr._steady([7.0, 17.0, 17.0, 17.0])
    assert not ocr._steady([442.5])  # never read again successfully


def test_reading_slips_are_told_apart_from_edits():
    assert ocr._slip(5133.0, 5833.0) == "digit"
    assert ocr._slip(11.0, 1011.0) == ocr._slip(419.0, 51419.0) == "lost"
    assert ocr._slip(194200.0, 64740.0) == ocr._slip(800.0, 410.0) == ""  # real edits


def test_picture_compression_is_not_a_pasted_number(knb):
    """JPEG leaves noise around digits by chance. With no grain on blank paper, a number
    without noise means nothing. The words are the true ones, so no OCR is involved."""
    truth = parse_pdf(knb)
    st = parse_statement(truth)
    for quality in (30, 50):
        pd = parse_pdf(photo(knb, 0, 110, quality))
        pd.words = truth.words[:1]
        assert scan.patches(pd, st) == []


@needs_ocr
@pytest.mark.parametrize(("page", "dpi", "quality"), [(0, 90, 50), (1, 90, 0), (1, 110, 0),
                                                      (1, 110, 30)])
def test_honest_low_quality_picture_is_not_accused(knb, page, dpi, quality):
    rep = analyze(photo(knb, page, dpi, quality))
    assert rep.action == "aa_step_up", [f.message for f in rep.findings]
    real = [t for t in parse_statement(parse_pdf(knb)).txns if t.page == page]
    assert len(rep.statement.txns) >= 0.6 * len(real)


@needs_ocr
def test_number_painted_on_a_clear_scan_is_still_caught(knb, tmp_path):
    for seed in (5, 6):
        patch_scan(knb, tmp_path / "s.pdf", seed, careful=seed == 6)
        assert analyze(tmp_path / "s.pdf").action in ("manual_review", "hold")


@needs_ocr
def test_scanned_pdf_edited_with_a_text_box_is_caught(knb, tmp_path):
    """One typed word used to make the file look like a text PDF with no table, so the picture
    was never read and the result was 'Continue'."""
    to_scan(knb, tmp_path / "s.pdf", 3)
    t = next(t for t in parse_statement(parse_pdf(knb)).txns
             if t.credit and t.page == 0 and t.line > 3)
    doc = pymupdf.open(tmp_path / "s.pdf")
    box = pymupdf.Rect(t.amount_bbox) + (-1, 0, 1, 0)
    doc[0].draw_rect(box, color=None, fill=(1, 1, 1))
    new = g(t.credit * 3)
    doc[0].insert_text((box.x1 - 1 - pymupdf.get_text_length(new, fontsize=7.2), box.y1 - 2),
                       new, fontsize=7.2)
    rep = analyze(doc.tobytes())
    assert rep.action == "hold"
    assert {"integrity.running_balance", "integrity.scan_patch"} <= ids(rep.findings)


def test_rows_under_a_date_printed_once_are_read_or_questioned():
    rows, opening = account()
    full = with_balances(rows, opening)
    once = [("" if i and full[i - 1][0] == r[0] else r[0], *r[1:]) for i, r in enumerate(full)]
    assert sum(not r[0] for r in once) >= 3
    bank = aa.load(aa.dump(parse_statement(parse_pdf(page_of(full, opening=g(opening))))))
    honest = analyze(page_of(once, opening=g(opening)))
    assert len(honest.statement.txns) == len(rows) and honest.action == "continue"
    assert aa.verify(honest, bank).bank_check == "matches"
    # an undated row that no longer adds up: ask, don't accuse, and don't call it missing
    at = next(i for i, r in enumerate(once) if not r[0])
    d, n, dr, cr, bal = once[at]
    raised = (d, n, g(parse_amount(dr) + 9000) if dr else "", g(parse_amount(cr) + 9000)
              if cr else "", bal)
    odd = analyze(page_of([*once[:at], raised, *once[at + 1:]], opening=g(opening)))
    assert odd.action == "aa_step_up" and ids(odd.findings) == {"integrity.not_read"}
    assert odd.findings[0].page is not None and odd.findings[0].bbox
    assert aa.verify(odd, bank).bank_check == "partly read"
    # a changed amount on a dated row is still found
    at = next(i for i, r in enumerate(once) if r[0] and r[3])
    d, n, dr, cr, bal = once[at]
    edited = [*once[:at], (d, n, dr, g(parse_amount(cr) + 20000), bal), *once[at + 1:]]
    assert aa.verify(analyze(page_of(edited, opening=g(opening))), bank).action == "hold"


def pages_as_pictures(data: bytes, pages) -> bytes:
    src, out = pymupdf.open(stream=data), pymupdf.open()
    for i in range(len(src)):
        if i in pages:
            page = out.new_page(width=595, height=842)
            page.insert_image(page.rect, pixmap=src[i].get_pixmap(dpi=100))
        else:
            out.insert_pdf(src, from_page=i, to_page=i)
    return out.tobytes()


def test_what_could_not_be_read_is_never_called_clean():
    rows, opening = account()
    full = with_balances(rows, opening)
    letter = pymupdf.open()
    letter.new_page().insert_text((50, 80), "Dear Sir, my documents are attached.")
    whole = [(r[0], r[1], *(x.split(".")[0] for x in r[2:])) for r in full]
    for data in (letter.tobytes(), page_of([(r[0][:5], *r[1:]) for r in full]), page_of(whole)):
        rep = analyze(data)
        assert rep.action == "aa_step_up" and ids(rep.findings) == {"integrity.not_read"}
        assert not rep.score.looks_edited and not rep.dna


def test_a_page_that_is_only_a_picture_is_pointed_out():
    rows, opening = account(months=4)
    full = with_balances(rows, opening)
    plain = page_of(full, opening=g(opening))
    bank = aa.load(aa.dump(parse_statement(parse_pdf(plain))))
    for n in range(len(pymupdf.open(stream=plain))):
        rep = analyze(pages_as_pictures(plain, {n}))
        assert rep.action == "aa_step_up" and ids(rep.findings) == {"integrity.not_read"}
        assert rep.findings[0].page == n
        assert aa.verify(rep, bank).bank_check == "partly read"


def test_a_cover_or_advertisement_page_is_fine():
    rows, opening = account(months=1)
    full = with_balances(rows, opening)
    closing = ([(105, "Closing Balance"), (510, full[-1][4])],)
    src = pymupdf.open(stream=page_of(full, opening=g(opening), below=closing, per_page=60))
    picture = src[0].get_pixmap(dpi=40)
    for at in (0, -1):
        doc = pymupdf.open(stream=src.tobytes())
        page = doc.new_page(at, width=595, height=842)
        page.insert_image(page.rect, pixmap=picture)
        assert analyze(doc.tobytes()).action == "continue"


def test_a_quiet_account_is_not_an_unread_one():
    rows, opening = account()
    full = with_balances(rows, opening)
    nothing = page_of([], opening=g(opening), above=("No transactions in this period",))
    for data in (nothing, page_of(full[:1], opening=g(opening)), page_of(full[:2])):
        assert analyze(data).action == "continue"


def test_a_payslip_whose_totals_cannot_be_read_is_questioned():
    doc = pymupdf.open()
    page = doc.new_page()
    for i, line in enumerate(("Salary Slip July 2026", "Basic 30000", "Gross 47000",
                              "Net Pay 44500")):
        page.insert_text((50, 80 + 20 * i), line)
    rep = analyze(doc.tobytes())
    assert rep.kind == "payslip" and rep.action == "aa_step_up"
    assert ids(rep.findings) == {"integrity.not_read"}


def test_fingerprint_is_of_the_file_that_was_sent(knb):
    data = photo(knb, 0, 100)
    assert parse_pdf(data).sha256 == parse_pdf(data).sha256 == hashlib.sha256(data).hexdigest()
    sent = knb.read_bytes()
    assert parse_pdf(sent).sha256 == hashlib.sha256(sent).hexdigest()


def test_case_note_of_an_unread_file_does_not_call_it_clean():
    note = case_note(analyze(b"%PDF-1.7 broken", name="x.pdf"))
    assert "No warning signs" not in note and "opened" in note
