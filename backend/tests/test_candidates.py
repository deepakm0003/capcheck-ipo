import os
from decimal import Decimal

import pytest

from capcheck.domain.numbers import Unit
from capcheck.domain.records import Confidence
from capcheck.extract.candidates import clean_label, extract_candidates, load_specs
from capcheck.pdf.model import Page, Word
from capcheck.pdf.sections import Section, SectionMap
from tests.test_tables import HEADER, layout

RHP_PATH = os.environ.get("CAPCHECK_TONBO_RHP", "../../data_pack/public/Tonbo_RHP.pdf")
VERSION, SPECS = load_specs()
SPEC = {s.id: s for s in SPECS}


def section(title: str, start: int, end: int) -> Section:
    from capcheck.pdf.text import heading_key

    return Section(title, heading_key(title), 2, start, start, end, True)


def text_page(index: int, lines: list[str]) -> Page:
    words = []
    for n, line in enumerate(lines):
        x = 72.0
        for token in line.split():
            words.append(Word(token, (x, 100 + 14 * n, x + 6 * len(token), 110 + 14 * n), n))
            x += 6 * len(token) + 4
    return Page(index=index, width=595, height=842, words=words)


@pytest.mark.parametrize(
    ("raw", "clean"),
    [("7 PAT(7) ₹ million", "PAT"), ("1 Revenue from Operations(1) ₹ million", "Revenue from Operations"),
     ("-Short Term Borrowings", "Short Term Borrowings"), ("Revenue from Operations 28", "Revenue from Operations"),
     ("10 ROE %(10) %", "ROE %")],
)
def test_clean_label(raw, clean):
    assert clean_label(raw) == clean


def test_table_and_text_candidates_carry_location():
    pnl = layout([*HEADER,
                  (130, [("Revenue", 80), ("from", 105), ("Operations", 160), ("360.08", 392), ("3,626.48", 450),
                         ("4,690.80", 500), ("4,281.89", 550)]),
                  (145, [("Other", 80), ("Income", 120), ("13.16", 392), ("72.91", 450), ("53.10", 500),
                         ("37.07", 550)]),
                  (160, [("Total", 80), ("Income", 120), ("373.24", 392), ("3,699.39", 450), ("4,743.90", 500),
                         ("4,318.96", 550)])])
    pnl = Page(index=1, width=pnl.width, height=pnl.height, words=pnl.words)
    offer = text_page(2, ["Offer for Sale (2) Up to 12,174,046 Equity Shares of face value of ₹2 each",
                          "The Offer Price is [●] times the face value at the higher end"])
    smap = SectionMap([section("SUMMARY FINANCIAL INFORMATION", 2, 2), section("THE OFFER", 3, 3),
                       section("BASIS FOR OFFER PRICE", 3, 3)], 1, 0)
    found = extract_candidates([text_page(0, ["cover"]), pnl, offer], smap,
                               [SPEC["revenue_from_operations"], SPEC["offer_for_sale_shares"],
                                SPEC["cap_price_times_face_value"]])

    revenue = {c.period: c for c in found["revenue_from_operations"]}
    assert revenue["FY26"].value == Decimal("3626.48") and revenue["FY26"].unit is Unit.MILLION
    assert revenue["FY26"].printed == "3,626.48" and revenue["FY26"].page == 2
    assert "Revenue from Operations" in revenue["FY26"].quote

    ofs = found["offer_for_sale_shares"][0]
    assert ofs.value == Decimal("12174046") and ofs.unit is Unit.COUNT and ofs.page == 3
    assert ofs.bbox[0] > 72  # points at the number, not the start of the line

    price = found["cap_price_times_face_value"][0]
    assert price.placeholder and price.value is None  # not disclosed in the RHP, never guessed


def test_candidate_ids_are_stable_and_unique():
    page = text_page(0, ["Offer for Sale of 12,174,046 Equity Shares"])
    smap = SectionMap([section("THE OFFER", 1, 1)], 1, 0)
    a = extract_candidates([page], smap, [SPEC["offer_for_sale_shares"]])
    b = extract_candidates([page], smap, [SPEC["offer_for_sale_shares"]])
    assert [c.id for c in a["offer_for_sale_shares"]] == [c.id for c in b["offer_for_sale_shares"]]


@pytest.mark.skipif(not os.path.exists(RHP_PATH), reason="Tonbo RHP not downloaded")
def test_real_rhp_candidates():
    from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
    from capcheck.pdf.sections import locate_sections

    with PyMuPDFBackend(RHP_PATH) as backend:
        pages = [backend.read_page(i) for i in range(backend.page_count())]
    found = extract_candidates(pages, locate_sections(pages), SPECS)

    def values(field, period=None):
        return {(c.page, c.value) for c in found[field] if c.period == period}

    assert values("revenue_from_operations", "FY26") == {(94, Decimal("3626.48")), (334, Decimal("3626.48")),
                                                       (149, Decimal("3626.48"))}
    assert values("pat", "Jun-2026") == {(94, Decimal("-177.37")), (334, Decimal("-177.37")),
                                         (149, Decimal("-177.37"))}
    assert values("offer_for_sale_shares") == {(89, Decimal("12174046")), (111, Decimal("12174046"))}
    assert values("post_offer_shares") == {(89, Decimal("57282100"))}
    assert all(c.placeholder for c in found["cap_price_times_face_value"])


def test_whole_line_text_field_takes_the_line_as_printed():
    page = text_page(0, ["EXAMPLE LIMITED", "OUR PROMOTERS: ANIL KUMAR AND BINA SHAH", "Registered Office: here"])
    found = extract_candidates([page], SectionMap([], 1, 0), [SPEC["promoters"]])
    (c,) = found["promoters"]
    assert c.value == "ANIL KUMAR AND BINA SHAH" and c.unit is Unit.TEXT and c.printed == c.value
    assert c.bbox[1] > 100  # the box is on the second line, at the value


def test_text_values_keep_their_words_and_dates_become_iso():
    from capcheck.extract.candidates import bare, loose_key

    page = text_page(0, ["Corporate Identity Number: U12345KA2003PLC012345 and a certificate of incorporation",
                         "Our Company was originally incorporated as \"Example Private Limited\" under the Act",
                         "pursuant to a certificate of incorporation dated December 18, 2003 issued by the RoC"])
    smap = SectionMap([section("GENERAL INFORMATION", 1, 1), section("HISTORY AND CERTAIN CORPORATE MATTERS", 1, 1)],
                      1, 0)
    found = extract_candidates([page], smap, [SPEC["cin"], SPEC["original_name"], SPEC["incorporation_date"]])
    assert found["cin"][0].value == "U12345KA2003PLC012345"
    assert found["original_name"][0].value == "Example Private Limited"
    assert found["incorporation_date"][0].value == "2003-12-18" and found["incorporation_date"][0].unit is Unit.DATE
    assert loose_key("ANKIT KUMAR, ARVIND LAKSHMIKUMAR") == loose_key("Ankit Kumar, Arvind Lakshmikumar")
    assert loose_key("No. 12, Industrial Area, Bengaluru") == loose_key("No 12 Industrial Area Bengaluru")
    assert bare("\"Sarnoff,") == "Sarnoff" and bare("(Limited)") == "Limited" and bare("India.") == "India"


def test_fresh_issue_shares_is_zero_when_the_offer_is_stated_to_be_only_an_offer_for_sale():
    from capcheck.extract.basis import BasisStatement
    from capcheck.extract.verify import verify

    stated = BasisStatement(standalone_periods=frozenset(), page=5, quote="Restated Consolidated")
    pure_ofs = [text_page(88, ["The following table summarises details of the Offer:",
                               "Offer(1)(2) The Offer comprises: Offer for Sale (2) Up to 12,174,046 Equity Shares",
                               "of face value of ₹2 each, aggregating to ₹[●] million"]),
                text_page(475, ["The Offer comprises of an Offer for Sale by the Selling Shareholders."])]
    sections = SectionMap([section("THE OFFER", 89, 90), section("TERMS OF THE OFFER", 476, 477)], 2, 0)
    cands = extract_candidates(pure_ofs, sections, [SPEC["fresh_issue_shares"], SPEC["offer_for_sale_shares"]])
    assert [(c.page, c.printed, c.value, c.stated_zero) for c in cands["fresh_issue_shares"]] == [
        (89, "Offer for Sale", Decimal(0), True), (476, "Offer for Sale", Decimal(0), True)]
    assert [c.value for c in cands["offer_for_sale_shares"]] == [Decimal("12174046")]
    r = {x.field: x for x in verify([SPEC["fresh_issue_shares"]], cands, pure_ofs, stated)}["fresh_issue_shares"]
    assert r.value == 0 and r.confidence is Confidence.GREEN and r.sources[0].page == 89

    # A fresh issue: its count, and never a stated zero from the sentence that names both.
    both = [text_page(88, ["The Issue comprises of a Fresh Issue of up to 5,000,000 Equity Shares and an Offer",
                           "for Sale of up to 1,000,000 Equity Shares. Fresh Issue(1) Up to 5,000,000 Equity Shares",
                           "of face value of ₹2 each"])]
    sections = SectionMap([section("THE ISSUE", 89, 89)], 2, 0)
    cands = extract_candidates(both, sections, [SPEC["fresh_issue_shares"]])
    assert [(c.value, c.stated_zero) for c in cands["fresh_issue_shares"]] == [(Decimal("5000000"), False)] * 2

    # Sized in rupees: [●], not disclosed; and nothing stated at all: nothing extracted.
    placeholder = [text_page(88, ["Fresh Issue(1) Up to [●] Equity Shares of face value of ₹2 each"])]
    cands = extract_candidates(placeholder, SectionMap([section("THE OFFER", 89, 89)], 2, 0),
                               [SPEC["fresh_issue_shares"]])
    assert [c.placeholder for c in cands["fresh_issue_shares"]] == [True]
    silent = [text_page(88, ["The Offer comprises of 1,000,000 Equity Shares offered by the Selling Shareholders"])]
    assert extract_candidates(silent, SectionMap([section("THE OFFER", 89, 89)], 2, 0),
                              [SPEC["fresh_issue_shares"]])["fresh_issue_shares"] == []


def test_issue_wording_matches_the_offer_patterns():
    """An RHP with a fresh issue says "Issue" where Tonbo says "Offer"."""
    pages = [text_page(0, ["Bid/Issue opens on Wednesday, October 14, 2026",
                           "Bid/Issue closes on Friday, October 16, 2026",
                           "Registrar to the Issue KFin Technologies Limited"]),
             text_page(88, ["Equity Shares outstanding after the Issue 57,282,100 Equity Shares",
                            "not less than 75% of the Net Issue shall be available for allocation on a proportionate",
                            "basis to Qualified Institutional Buyers"]),
             text_page(142, ["The Issue Price is 350 times the face value of the Equity Shares"])]
    sections = SectionMap([section("THE ISSUE", 89, 89), section("BASIS FOR ISSUE PRICE", 143, 143),
                           section("ISSUE STRUCTURE", 89, 89)], 2, 0)
    fields = ["offer_open_date", "offer_close_date", "post_offer_shares", "qib_portion_pct",
              "cap_price_times_face_value"]
    cands = extract_candidates(pages, sections, [SPEC[f] for f in fields])
    got = {f: [c.value for c in cands[f]] for f in fields}
    assert got["offer_open_date"] == ["2026-10-14"] and got["offer_close_date"] == ["2026-10-16"]
    assert got["post_offer_shares"] == [Decimal("57282100")] and got["qib_portion_pct"] == [Decimal("75")]
    assert got["cap_price_times_face_value"] == [Decimal("350")]


def test_peer_pe_is_not_read_from_the_price_to_book_list_below_it():
    """Two lists print the same words: Highest / Lowest / Average. Only the one under the P/E
    heading gives the peer P/E figures."""
    from capcheck.extract.candidates import _matches, load_specs
    from capcheck.pdf.model import Page, Word
    _, specs = load_specs()
    spec = {s.id: s for s in specs}
    text = ("C. Industry Peer Group P/E ratio: Particulars P/E ratio Highest 20.07 Lowest 8.04 Average 14.52 "
            "Notes: (1) The industry average has been calculated as the arithmetic average P/E. "
            "D. Industry Peer Group Price/Book (P/B) ratio: Particulars P/B ratio Highest 2.02 Lowest 0.94 "
            "Average 1.30 Notes:")
    words = [Word(t, (10.0 * i, 100.0, 10.0 * i + 8, 110.0), 0) for i, t in enumerate(text.split())]
    page = Page(index=130, width=595, height=842, words=words)
    for fid, want in (("peer_pe_highest", "20.07"), ("peer_pe_lowest", "8.04"), ("peer_average_pe", "14.52")):
        got = {str(c.value) for c in _matches(spec[fid], page, "BASIS FOR OFFER PRICE", text, 0)}
        assert got == {want}, (fid, got)
