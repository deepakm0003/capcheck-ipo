"""The issuer, offer and share-capital facts and the verbatim passages the IC note reads,
on a synthetic RHP whose every figure is invented (tests/issuer_pdf.py)."""

from decimal import Decimal

import pytest

from capcheck.domain.records import Confidence, ValidationStatus
from capcheck.pipeline.extraction import analyse_pdf
from tests.issuer_pdf import issuer_pdf


@pytest.fixture(scope="module")
def r():
    analysis = analyse_pdf(issuer_pdf(), "rhp")
    return {x.field: x for x in analysis.results if x.period is None}


def pages(result):
    return sorted({c.page for c in result.sources})


def test_issuer_facts_are_read_from_the_cover_and_confirmed_in_the_chapters(r):
    assert r["incorporation_date"].value == "2003-12-18" and pages(r["incorporation_date"]) == [1, 8]
    assert r["original_name"].value == "Example Imaging Private Limited"
    assert r["registered_office"].value == "No. 12, Industrial Area, Bengaluru 560 100, Karnataka, India"
    assert r["corporate_office"].value == "Unit 4, Tech Park, Bengaluru 560 100, Karnataka, India"
    assert r["cin"].value == "U12345KA2003PLC012345" and pages(r["cin"]) == [1, 4]
    assert r["company_secretary"].value == "Asha Rao" and pages(r["company_secretary"]) == [1, 9]
    for name in ("incorporation_date", "original_name", "registered_office", "corporate_office", "cin",
                 "company_secretary", "designated_stock_exchange", "registrar", "brlm_1"):
        assert r[name].confidence is Confidence.GREEN, name
    # the whole cover line, as printed, in capitals
    assert r["promoters"].value == "ANIL KUMAR AND BINA SHAH" and r["promoters"].confidence is Confidence.AMBER


def test_offer_parties_and_listing(r):
    assert r["brlm_1"].value == "Alpha Capital Limited" and pages(r["brlm_1"]) == [3, 4]
    beta = r["brlm_2"]  # one reading, and the definition of the lead managers names it again
    assert beta.value == "Beta Securities Limited" and beta.confidence is Confidence.GREEN
    assert any("same role on page 3" in c for c in beta.checks_passed)
    assert r["registrar"].value == "KFin Technologies Limited" and pages(r["registrar"]) == [3, 4]
    assert r["listing_exchanges"].value == "BSE Limited and National Stock Exchange of India Limited"
    assert r["designated_stock_exchange"].value == "NSE" and pages(r["designated_stock_exchange"]) == [1, 11]
    assert r["tentative_listing_date"].value == "2027-01-12" and r["tentative_listing_date"].unit.value == "date"
    # the RHP prints [●] for the underwriters: blank, flagged, never guessed
    assert r["underwriters"].value is None and r["underwriters"].status is ValidationStatus.MISSING


def test_share_capital_and_shareholding(r):
    assert r["paid_up_capital_pre_offer"].value == Decimal("2000000.00")
    assert r["paid_up_capital_post_offer"].value == Decimal("2500000.00")
    assert r["promoter_group_shares_pre"].value == Decimal("200000")
    assert r["promoter_group_pct_pre"].value == Decimal("20.00")
    assert r["public_shares_pre"].value == Decimal("790000") and r["public_pct_pre"].value == Decimal("79.00")
    assert r["employee_trust_shares_pre"].value == Decimal("10000")
    # the promoters' own holding: the Capital Structure total and the Promoters chapter agree
    assert r["promoters_shares_pre"].value == Decimal("150000") and pages(r["promoters_shares_pre"]) == [5, 10]
    assert r["promoters_pct_pre"].value == Decimal("15.00") and r["promoters_pct_pre"].confidence is Confidence.GREEN


def test_passages_are_verbatim_first_paragraphs_with_their_page(r):
    expected = {
        "passage_overview": (7, "We design and build thermal imaging systems"),
        "passage_strengths": (7, "We hold a leading position"),
        "passage_strategies": (7, "We intend to grow sales"),
        "passage_products": (7, "Our products include thermal cameras"),
        "passage_objects": (6, "The Offer comprises a Fresh Issue"),
        "passage_history": (8, "Our Company was originally incorporated"),
    }
    for name, (page, start) in expected.items():
        x = r[name]
        assert x.value.startswith(start) and pages(x) == [page], name
        assert x.confidence is Confidence.GREEN and any(c.startswith("verbatim") for c in x.checks_passed)
        assert x.sources[0].quote.startswith(start) and x.sources[0].bbox[2] > x.sources[0].bbox[0]
    # cut at a sentence end, never mid-word, and bold sub-headings are not part of a paragraph
    assert r["passage_overview"].value.endswith(".") and "OUR STRENGTHS" not in r["passage_overview"].value


def test_strengths_and_strategies_are_the_bold_subheadings(r):
    assert r["strength_01"].value == "Leading position in a growing market"
    assert r["strength_02"].value == "Experienced management team with a track record"
    assert "strength_03" not in r  # the figure caption (digits) and OUR STRATEGIES end the list
    assert r["strategy_01"].value == "Expand our presence in export markets"
    assert r["strategy_02"].value == "Invest in research and development"
    assert "strategy_03" not in r
    assert r["strength_01"].note == "as printed under 'OUR STRENGTHS'"


def test_directors_with_din_from_two_chapters(r):
    assert r["director_01_name"].value == "Anil Kumar"
    assert r["director_01_designation"].value == "Managing Director"
    assert r["director_01_profile"].value.startswith("Anil Kumar is the Managing Director of our Company. He holds")
    assert r["director_01_din"].value == "01234567" and pages(r["director_01_din"]) == [4, 9]
    assert r["director_01_din"].confidence is Confidence.GREEN
    assert r["director_02_name"].value == "Bina Shah"
    assert r["director_02_designation"].value == "Non-Executive Director"
    assert r["director_02_din"].value == "07654321"
    assert "director_03_name" not in r  # the company secretary's sentence is above the heading


def test_promoters_from_their_own_chapter(r):
    assert r["promoter_01_name"].value == "Anil Kumar" and pages(r["promoter_01_name"]) == [10]
    assert r["promoter_01_profile"].value.startswith("Anil Kumar, aged 50 years, is the Managing Director")
    assert "complete profile" not in r["promoter_01_profile"].value
    assert r["promoter_02_name"].value == "Bina Shah"
    assert r["promoter_02_profile"].value.startswith("Bina Shah, aged 48 years")
    assert "promoter_03_name" not in r


def test_nothing_is_written_by_a_model():
    analysis = analyse_pdf(issuer_pdf(), "rhp")
    for x in analysis.results:
        for c in x.sources:
            assert c.printed and c.page >= 1
    assert all(s.kind == "passage" for s in analysis.specs if s.id.startswith(("passage_", "director_")))
