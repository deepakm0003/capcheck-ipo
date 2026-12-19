import os
from decimal import Decimal
from uuid import uuid4

import pytest

from capcheck.domain.numbers import Unit
from capcheck.domain.records import Basis, Confidence, ValidationStatus
from capcheck.extract.basis import BasisStatement
from capcheck.extract.candidates import Candidate, FieldSpec, load_specs
from capcheck.extract.verify import to_records, verify
from capcheck.pdf.model import Page, Word

RHP_PATH = os.environ.get("CAPCHECK_TONBO_RHP", "../../data_pack/public/Tonbo_RHP.pdf")
_, SPECS = load_specs()
SPEC = {s.id: s for s in SPECS}


# The RHP states its basis (consolidated, no standalone years), as real RHPs do.
STATED = BasisStatement(standalone_periods=frozenset(), page=5, quote="Restated Consolidated Financial Information")


class Doc:
    """Builds pages and candidates together, so every candidate is really printed on its page."""

    def __init__(self):
        self.words: dict[int, list[Word]] = {}
        self.cands: dict[str, list[Candidate]] = {}

    def add(self, field: str, printed: str, page: int, *, period: str | None = "FY26", unit=Unit.MILLION,
            value: Decimal | None = None, placeholder: bool = False, on_page: bool = True) -> None:
        row = len(self.words.setdefault(page, []))
        bbox = (400.0, 100.0 + 15 * row, 450.0, 110.0 + 15 * row)
        if on_page:
            self.words[page].append(Word(printed, bbox, row))
        if value is None and not placeholder:
            digits = printed.replace(",", "").replace("(", "-").replace(")", "")
            value = Decimal(0) if printed == "-" else Decimal(digits)
        self.cands.setdefault(field, []).append(Candidate(
            id=f"c{len(self.cands)}{row}{page}", field=field, period=period, value=value, placeholder=placeholder,
            unit=unit, printed=printed, page=page, bbox=bbox, quote=f"{field} {printed}", section="S",
            label=field))

    def run(self, fields: list[str], basis: BasisStatement | None = STATED):
        pages = [Page(index=n - 1, width=595, height=842, words=w) for n, w in self.words.items()]
        results = verify([SPEC[f] for f in fields], self.cands, pages, basis)
        return {(r.field, r.period): r for r in results}


def test_unstated_basis_never_stays_green():
    """Without a consolidated/standalone statement, growth could mix bases: a person must look."""
    d = Doc()
    d.add("revenue_from_operations", "3,626.48", 94)
    d.add("revenue_from_operations", "3,626.48", 334)
    r = d.run(["revenue_from_operations"], basis=None)[("revenue_from_operations", "FY26")]
    assert r.confidence is Confidence.AMBER and r.status is ValidationStatus.NEEDS_REVIEW
    assert "basis: consolidated/standalone basis not stated in the document" in r.checks_failed


def test_two_locations_agree_is_green():
    d = Doc()
    d.add("revenue_from_operations", "3,626.48", 94)
    d.add("revenue_from_operations", "3,626.48", 334)
    r = d.run(["revenue_from_operations"])[("revenue_from_operations", "FY26")]
    assert r.confidence is Confidence.GREEN and r.value == Decimal("3626.48")
    assert any("2 locations" in c for c in r.checks_passed)


def test_units_compared_after_conversion():
    d = Doc()
    d.add("revenue_from_operations", "3,626.48", 94)
    d.add("revenue_from_operations", "362.648", 200, unit=Unit.CRORE)
    assert d.run(["revenue_from_operations"])[("revenue_from_operations", "FY26")].confidence is Confidence.GREEN


def test_single_location_is_amber():
    d = Doc()
    d.add("order_book", "2,790.16", 149)
    r = d.run(["order_book"])[("order_book", "FY26")]
    assert r.confidence is Confidence.AMBER and r.status is ValidationStatus.NEEDS_REVIEW


def test_conflict_is_red_and_value_left_blank():
    d = Doc()
    d.add("pat", "508.80", 94)
    d.add("pat", "580.80", 334)
    r = d.run(["pat"])[("pat", "FY26")]
    assert r.confidence is Confidence.RED and r.status is ValidationStatus.CONFLICT
    conflict = next(f for f in r.checks_failed if f.startswith("agreement:"))
    assert "p94: 508.80" in conflict and "p334: 580.80" in conflict
    record = to_records([r], SPECS, uuid4(), uuid4(), "rhp.pdf")[0]
    assert record.value is None


def test_value_not_on_page_is_rejected():
    """A candidate whose printed text is not at its cited box (e.g. an LLM invention) never counts."""
    d = Doc()
    d.add("pat", "508.80", 94)
    d.add("pat", "999.99", 334, on_page=False)
    r = d.run(["pat"])[("pat", "FY26")]
    assert r.value == Decimal("508.80") and r.confidence is Confidence.AMBER
    assert any(f.startswith("anchor:") for f in r.checks_failed)


def test_round_trip_catches_misread_value():
    d = Doc()
    d.add("pat", "508.80", 94, value=Decimal("5088.0"))
    r = d.run(["pat"])[("pat", "FY26")]
    assert r.confidence is Confidence.RED and any("round_trip" in f for f in r.checks_failed)


def test_placeholder_is_missing_with_primary_source():
    d = Doc()
    d.add("cap_price_times_face_value", "[●]", 143, period=None, unit=Unit.MULTIPLE, placeholder=True)
    r = d.run(["cap_price_times_face_value"])[("cap_price_times_face_value", None)]
    assert r.confidence is Confidence.RED and r.status is ValidationStatus.MISSING
    assert "price band advertisement" in r.note


def test_identity_confirms_single_source_values():
    d = Doc()
    d.add("revenue_from_operations", "3,626.48", 94)
    d.add("other_income", "72.91", 94)
    d.add("total_income", "3,699.39", 94)
    res = d.run(["revenue_from_operations", "other_income", "total_income"])
    for f in ("revenue_from_operations", "other_income", "total_income"):
        assert res[(f, "FY26")].confidence is Confidence.GREEN, res[(f, "FY26")].checks_failed


def test_broken_identity_demotes_to_amber():
    d = Doc()
    for page in (94, 334):
        d.add("revenue_from_operations", "3,626.48", page)
        d.add("other_income", "72.91", page)
        d.add("total_income", "3,799.39", page)  # 100 more than the parts
    r = d.run(["revenue_from_operations", "other_income", "total_income"])[("total_income", "FY26")]
    assert r.confidence is Confidence.AMBER
    assert any("total income = revenue" in f and "off by 100.00" in f for f in r.checks_failed)


def test_standalone_basis_is_cited():
    d = Doc()
    d.add("pat", "685.43", 94, period="FY24")
    d.add("pat", "685.43", 334, period="FY24")
    statement = BasisStatement(frozenset({"FY24"}), 22, "restated standalone statement ... March 31, 2024")
    r = d.run(["pat"], statement)[("pat", "FY24")]
    assert r.basis is Basis.STANDALONE and "not like-for-like" in r.note
    assert "basis: standalone (stated on page 22)" in r.checks_passed


def test_missing_field_is_red():
    r = Doc().run(["pat"])[("pat", None)]
    assert r.confidence is Confidence.RED and r.status is ValidationStatus.MISSING


def test_spec_kinds_are_known():
    assert all(isinstance(s, FieldSpec) and s.kind in {"table", "text", "basis"} for s in SPECS)


@pytest.mark.skipif(not os.path.exists(RHP_PATH), reason="Tonbo RHP not downloaded")
def test_real_rhp_verification():
    from capcheck.extract.basis import find_basis_statement
    from capcheck.extract.candidates import extract_candidates
    from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
    from capcheck.pdf.sections import locate_sections

    with PyMuPDFBackend(RHP_PATH) as backend:
        pages = [backend.read_page(i) for i in range(backend.page_count())]
    smap = locate_sections(pages)
    statement = find_basis_statement(pages, smap)
    assert statement.standalone_periods == {"FY24"} and statement.page == 22
    res = {(r.field, r.period): r for r in verify(SPECS, extract_candidates(pages, smap, SPECS), pages, statement)}

    green = [k for k, r in res.items() if r.confidence is Confidence.GREEN]
    assert len(green) >= 80
    assert res[("pat", "FY26")].value == Decimal("508.80") and res[("pat", "FY26")].confidence is Confidence.GREEN
    assert res[("pat", "Jun-2026")].value == Decimal("-177.37")
    assert res[("offer_for_sale_shares", None)].value == Decimal("12174046")
    assert res[("face_value", None)].confidence is Confidence.GREEN
    assert any("EBITDA" in c for c in res[("ebitda_reported", "FY26")].checks_passed)
    assert res[("cap_price_times_face_value", None)].status is ValidationStatus.MISSING
    assert res[("revenue_from_operations", "FY24")].basis is Basis.STANDALONE
    assert not [k for k, r in res.items() if r.status is ValidationStatus.CONFLICT]


def test_coarser_printing_agrees_after_rounding():
    d = Doc()
    d.add("cap_price_times_face_value", "78.83", 1, period=None, unit=Unit.MULTIPLE)
    d.add("cap_price_times_face_value", "78.8", 5, period=None, unit=Unit.MULTIPLE)
    r = d.run(["cap_price_times_face_value"])[("cap_price_times_face_value", None)]
    assert r.confidence is Confidence.GREEN and r.value == Decimal("78.83")  # the precise printing is kept
    assert any("agree at 1 decimal place" in c for c in r.checks_passed)


def test_record_cites_the_printing_that_holds_the_stored_value():
    """63.2 on page 1 and 63.22 on page 5: the record stores 63.22 and cites page 5, where it is printed."""
    d = Doc()
    d.add("cap_price_times_face_value", "78.8", 1, period=None, unit=Unit.MULTIPLE)
    d.add("cap_price_times_face_value", "78.83", 5, period=None, unit=Unit.MULTIPLE)
    r = d.run(["cap_price_times_face_value"])[("cap_price_times_face_value", None)]
    assert r.value == Decimal("78.83") and r.sources[0].page == 5 and r.sources[0].printed == "78.83"
    rec = to_records([r], SPECS, uuid4(), uuid4(), "rhp.pdf")[0]
    assert rec.source.page == 5 and rec.value == Decimal("78.83")


def test_two_spaced_minus_printings_agree_on_the_negative_figure():
    """"Other income - 63.22" printed twice must give -63.22 GREEN, never 63.22 with the wrong sign."""
    from capcheck.extract.candidates import extract_candidates
    from capcheck.pdf.sections import Section, SectionMap
    from capcheck.pdf.text import heading_key
    from tests.test_tables import HEADER

    def page(index: int) -> Page:
        rows = [*HEADER,
                (130, [("Revenue", 80), ("360.08", 392), ("3,626.48", 450), ("4,690.80", 500), ("4,281.89", 550)]),
                (145, [("Other", 80), ("income", 120), ("-", 360), ("63.22", 392), ("(12.10)", 450), ("5.00", 500),
                       ("7.00", 550)]),
                (160, [("Profit", 80), ("1.00", 392), ("2.00", 450), ("3.00", 500), ("4.00", 550)])]
        words = [Word(t, (x - 6 * len(t), y, x, y + 10), n) for n, (y, items) in enumerate(rows) for t, x in items]
        return Page(index=index, width=595, height=842, words=words)

    pages = [page(10), page(20)]  # the summary statements and the restated statements print the row
    titles = ["SUMMARY FINANCIAL INFORMATION", "RESTATED CONSOLIDATED FINANCIAL STATEMENTS"]
    sections = SectionMap([Section(t, heading_key(t), 2, n, n, n, True) for t, n in zip(titles, (11, 21), strict=True)],
                          2, 0)
    cands = extract_candidates(pages, sections, [SPEC["other_income"]])
    results = {(r.field, r.period): r for r in verify([SPEC["other_income"]], cands, pages, STATED)}
    r = results[("other_income", "Jun-2026")]
    assert r.value == Decimal("-63.22") and r.confidence is Confidence.GREEN
    assert {c.printed for c in r.sources} == {"-63.22"} and {c.page for c in r.sources} == {11, 21}


def test_coarser_printing_that_does_not_round_is_conflict():
    d = Doc()
    d.add("cap_price_times_face_value", "78.83", 1, period=None, unit=Unit.MULTIPLE)
    d.add("cap_price_times_face_value", "78.9", 5, period=None, unit=Unit.MULTIPLE)
    result = d.run(["cap_price_times_face_value"])[("cap_price_times_face_value", None)]
    assert result.status is ValidationStatus.CONFLICT


def _line(page_number: int, texts: list[str], span: tuple[int, int], field: str) -> tuple[Page, Candidate]:
    """A page with one printed line and a text candidate whose box covers words span[0]..span[1]."""
    words, x = [], 72.0
    for t in texts:
        words.append(Word(t, (x, 100.0, x + 6 * len(t), 110.0), 0))
        x += 6 * len(t) + 4
    page = Page(index=page_number - 1, width=595, height=842, words=words)
    printed = " ".join(texts[span[0]: span[1] + 1])
    box = (words[span[0]].bbox[0], 100.0, words[span[1]].bbox[2], 110.0)
    cand = Candidate(id=f"{field}{page_number}", field=field, period=None, value=printed, placeholder=False,
                     unit=Unit.TEXT, printed=printed, page=page_number, bbox=box, quote=printed, section="S",
                     label=field)
    return page, cand


def test_multi_word_text_anchors_whatever_the_wrapping_punctuation():
    """A name or address is anchored when its words run together inside the cited box, even
    where the page wraps them in quotes or commas the value does not carry."""
    from capcheck.extract.verify import anchor_ok

    texts = ["Registered", "Office:", "No.", "12,", "Industrial", "Area,", "Bengaluru,", "India", "Telephone"]
    page, good = _line(1, texts, (2, 7), "registered_office")
    assert anchor_ok(good, {1: page})
    bad = Candidate(**{**good.__dict__, "value": "No. 12, Bengaluru, India", "printed": "No. 12, Bengaluru, India"})
    assert not anchor_ok(bad, {1: page})  # the words are in the box, but not as one run


def test_text_printings_agree_across_case_and_punctuation():
    p1, c1 = _line(1, ["OUR", "PROMOTERS:", "ANKIT", "KUMAR,", "ARVIND", "LAKSHMIKUMAR"], (2, 5), "promoters")
    p2, c2 = _line(323, ["Our", "Promoters", "are", "Ankit", "Kumar,", "Arvind", "Lakshmikumar"], (3, 6), "promoters")
    r = verify([SPEC["promoters"]], {"promoters": [c1, c2]}, [p1, p2], None)[0]
    assert r.confidence is Confidence.GREEN and r.value == "ANKIT KUMAR, ARVIND LAKSHMIKUMAR"
    assert any(c.startswith("agreement: 2 locations") for c in r.checks_passed)
    p3, c3 = _line(400, ["Ankit", "Kumar", "and", "Cecilia"], (0, 3), "promoters")
    r = verify([SPEC["promoters"]], {"promoters": [c1, c2, c3]}, [p1, p2, p3], None)[0]
    assert r.confidence is Confidence.RED and r.status is ValidationStatus.CONFLICT and r.value is None


def test_equity_with_a_pending_issuance_line_adds_up():
    """A lender's balance sheet prints "Equity share pending for issuance" inside equity, and no
    instruments line: the sum counts the printed extra line and treats the unprinted one as 0."""
    d = Doc()
    d.add("equity_share_capital", "4,922.75", 81)
    d.add("equity_pending_issuance", "2,155.60", 81)
    d.add("other_equity", "28,618.84", 81)
    d.add("total_equity", "35,697.19", 81)
    fields = ["equity_share_capital", "equity_pending_issuance", "other_equity", "instruments_entirely_equity",
              "total_equity"]
    res = d.run(fields)
    for f in ("equity_share_capital", "other_equity", "total_equity", "equity_pending_issuance"):
        assert res[(f, "FY26")].confidence is Confidence.GREEN, (f, res[(f, "FY26")].checks_failed)


def test_an_equity_line_that_is_printed_but_left_out_never_passes():
    """Optional lines are 0 only when not printed: equity that does not add up is not confirmed,
    and the mismatch is not held against it either (the missing line may be one CapCheck does not
    know), so the values stay as single printings for a person."""
    d = Doc()
    d.add("equity_share_capital", "4,922.75", 81)
    d.add("other_equity", "28,618.84", 81)
    d.add("total_equity", "35,697.19", 81)  # 2,155.60 of pending issuance not read
    res = d.run(["equity_share_capital", "other_equity", "instruments_entirely_equity", "equity_pending_issuance",
                 "non_controlling_interest", "total_equity"])
    for f in ("equity_share_capital", "other_equity", "total_equity"):
        assert res[(f, "FY26")].confidence is Confidence.AMBER
        assert not any("identity" in c for c in res[(f, "FY26")].checks_failed)


def test_equity_with_a_non_controlling_interest_adds_up():
    d = Doc()
    d.add("equity_share_capital", "1.73", 85)
    d.add("other_equity", "868.37", 85)
    d.add("non_controlling_interest", "(30.53)", 85)
    d.add("total_equity", "839.56", 85)
    res = d.run(["equity_share_capital", "other_equity", "non_controlling_interest", "instruments_entirely_equity",
                 "equity_pending_issuance", "total_equity"])
    assert res[("total_equity", "FY26")].confidence is Confidence.GREEN


def test_total_assets_confirmed_by_total_equity_and_liabilities():
    d = Doc()
    d.add("total_assets", "1,59,338.30", 80)
    d.add("total_equity_and_liabilities", "1,59,338.30", 81)
    res = d.run(["total_assets", "total_equity_and_liabilities"])
    assert res[("total_assets", "FY26")].confidence is Confidence.GREEN


def test_a_supporting_line_the_document_does_not_print_is_not_reported_missing():
    d = Doc()
    d.add("total_assets", "1,59,338.30", 80)
    results = list(d.run(["total_assets", "total_equity_and_liabilities", "equity_pending_issuance"]).values())
    records = to_records(results, SPECS, uuid4(), uuid4(), "rhp.pdf")
    assert {r.field for r in records} == {"total_assets"}


# -- checks built on the company's own definitions ----------------------------------------------


def _profit_doc(**figures: str) -> Doc:
    d = Doc()
    for field, printed in figures.items():
        d.add(field, printed, 94)
    return d


def test_share_of_associates_profit_completes_the_profit_check():
    d = _profit_doc(total_income="1,000.00", total_expenses="900.00", share_of_associates_profit="10.00",
                    profit_before_exceptional_items_and_tax="110.00")
    res = d.run(list(d.cands))
    assert res[("total_income", "FY26")].confidence is Confidence.GREEN
    assert res[("profit_before_exceptional_items_and_tax", "FY26")].confidence is Confidence.GREEN


def test_share_of_associates_profit_printed_below_the_subtotal_is_left_out():
    d = _profit_doc(total_income="1,000.00", total_expenses="900.00", share_of_associates_profit="10.00",
                    profit_before_exceptional_items_and_tax="100.00")
    assert d.run(list(d.cands))[("total_income", "FY26")].confidence is Confidence.GREEN


def test_profit_check_still_objects_when_no_share_of_profit_is_printed():
    d = _profit_doc(total_income="1,000.00", total_expenses="900.00",
                    profit_before_exceptional_items_and_tax="110.00")
    r = d.run([*d.cands, "share_of_associates_profit"])[("total_income", "FY26")]
    assert r.confidence is not Confidence.GREEN and any("off by" in c for c in r.checks_failed)


def test_ebitda_may_include_other_income():
    d = _profit_doc(profit_before_exceptional_items_and_tax="100.00", finance_costs="20.00",
                    depreciation_amortisation="30.00", other_income="5.00", ebitda_reported="150.00")
    assert d.run(list(d.cands))[("ebitda_reported", "FY26")].confidence is Confidence.GREEN


def test_unknown_definition_of_a_company_measure_does_not_doubt_the_audited_figures():
    d = Doc()
    for page in (94, 334):
        d.add("total_income", "1,000.00", page)
        d.add("pat", "100.00", page)
        d.add("pat_margin_reported", "12.15", page, unit=Unit.PERCENT)
    res = d.run(list(d.cands))
    assert res[("pat_margin_reported", "FY26")].confidence is not Confidence.GREEN
    assert res[("pat", "FY26")].confidence is Confidence.GREEN
    assert res[("total_income", "FY26")].confidence is Confidence.GREEN


def test_profit_before_tax_is_confirmed_by_the_totals_when_no_exceptional_items_are_printed():
    d = _profit_doc(total_income="1,000.00", total_expenses="900.00", profit_before_tax="100.00")
    res = d.run(list(d.cands))
    assert {r.confidence for r in res.values()} == {Confidence.GREEN}


def test_exceptional_items_between_the_totals_and_profit_before_tax_are_not_an_error():
    d = _profit_doc(total_income="1,000.00", total_expenses="900.00", profit_before_tax="80.00")
    r = d.run(list(d.cands))[("profit_before_tax", "FY26")]
    assert r.confidence is Confidence.AMBER and not any("total expenses" in c for c in r.checks_failed)
