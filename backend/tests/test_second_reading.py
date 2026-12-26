"""The two rules that confirm a figure read once: a second printing elsewhere in the document, and
a second program reading the same ruled table. Both must refuse as readily as they confirm."""

from dataclasses import replace
from decimal import Decimal

import pymupdf
import pytest

from capcheck.domain.numbers import Unit
from capcheck.domain.records import Confidence, ValidationStatus
from capcheck.extract.basis_tables import BasisTables, PeerRow
from capcheck.extract.candidates import Candidate
from capcheck.extract.second_printing import (
    SINGLE,
    _beside_role,
    _in_its_row,
    confirm_elsewhere,
    confirm_timetable,
    settle_reading,
)
from capcheck.extract.second_reader import confirm_with_second_reader, ruled_tables
from capcheck.extract.verify import FieldResult
from capcheck.pipeline.extraction import read_pages
from tests.test_candidates import SPEC, SPECS, text_page


def result(field, value, *, period=None, page=1, bbox=(0, 0, 10, 10), unit=None, failed=(SINGLE,), printed=None):
    printed = printed or str(value)
    src = Candidate("c1", field, period, value, False, unit, printed, page, bbox, printed, "SECTION", "text")
    return FieldResult(field, period, value, unit, Confidence.AMBER, ValidationStatus.NEEDS_REVIEW, [src],
                       [], list(failed))


def again(r, *lines):
    pages = [text_page(0, ["cover"]), text_page(1, list(lines))]
    confirm_elsewhere([r], SPECS, pages, lambda n: None)
    return r.confidence is Confidence.GREEN


@pytest.mark.parametrize(("line", "ok"), [
    ("the BRLMs, i.e., Alpha Capital Limited, Beta Markets Private Limited and Gamma Limited at", True),
    ("Book Running Lead Managers Beta Markets Private Limited", True),
    ("the BRLMs, i.e., Alpha Capital Limited, and the Registrar, Beta Markets Private Limited", False),
    ("Beta Markets Private Limited lent money to our Company", False),
])
def test_a_lead_manager_is_confirmed_only_in_that_role(line, ok):
    assert again(result("brlm_2", "Beta Markets Private Limited"), line) is ok


@pytest.mark.parametrize(("line", "ok"), [
    ("Registered Office: Plot 12, Phase II, Pune 411 001, Maharashtra, India", True),
    ("The Registered Office of our Company is situated at Plot 12, Phase II, Pune - 411001, Maharashtra, India.", True),
    ("Registered Office: Plot 14, Phase II, Pune 411 001, Maharashtra, India", False),
    ("Corporate Office: Plot 12, Phase II, Pune 411 001, Maharashtra, India", False),
])
def test_an_address_needs_the_same_words_after_the_same_heading(line, ok):
    assert again(result("registered_office", "Plot 12, Phase II, Pune 411 001, Maharashtra, India"), line) is ok


def test_an_address_without_its_pin_code_may_be_cut_short_and_stays_with_a_person():
    assert not again(result("registered_office", "Plot 12, Phase II, Midc Area, Pune, India"),
                     "Registered Office: Plot 12, Phase II, Midc Area, Pune, India")


@pytest.mark.parametrize(("close", "listing", "ok"), [
    ("2026-10-20", "2026-10-23", True),  # Tuesday to Friday
    ("2026-10-22", "2026-10-27", True),  # over a weekend
    ("2026-10-20", "2026-10-26", False),
])
def test_listing_date_follows_the_closing_date(close, listing, ok):
    c = result("offer_close_date", close, failed=())
    c.confidence = Confidence.GREEN
    r = result("tentative_listing_date", listing)
    assert confirm_timetable([c, r]) == int(ok) and (r.confidence is Confidence.GREEN) is ok


def test_listing_date_is_not_confirmed_by_an_open_closing_date():
    r = result("tentative_listing_date", "2026-10-23")
    assert confirm_timetable([result("offer_close_date", "2026-10-20"), r]) == 0


def test_a_company_definition_is_noted_but_any_other_problem_stops_the_value():
    gap = "identity: NAV per share = total equity / shares outstanding (computed 9.00 vs stated 9.10)"
    r = result("nav_per_share", Decimal("9.10"), period="FY26", failed=(gap,))
    settle_reading(r)
    assert r.confidence is Confidence.GREEN and "own definition" in r.note
    r = result("nav_per_share", Decimal("9.10"), period="FY26", failed=(gap, "agreement: sources disagree"))
    settle_reading(r)
    assert r.confidence is Confidence.AMBER


def _peer_pdf() -> bytes:
    """A ruled peer table: name, P/E and NAV; the second name wraps inside its cell."""
    doc = pymupdf.open()
    p = doc.new_page(width=595, height=842)
    xs, ys = (60, 260, 360, 460), (100, 130, 160, 200)
    for x in xs:
        p.draw_line((x, ys[0]), (x, ys[-1]))
    for y in ys:
        p.draw_line((xs[0], y), (xs[-1], y))
    for x, y, t in ((65, 118, "Name of the company"), (265, 118, "P/E ratio"), (365, 118, "NAV per share"),
                    (65, 148, "Alpha Foods Limited"), (300, 148, "21.50"), (400, 148, "90.02"),
                    (65, 175, "Beta Agro"), (65, 190, "Products Limited"), (300, 182, "33.10"), (400, 182, "310.08")):
        p.insert_text((x, y), t, fontsize=9)
    return doc.tobytes()


@pytest.mark.parametrize(("field", "printed", "ok"), [
    ("peer_02_nav", "310.08", True),
    ("peer_01_nav", "310.08", False),  # the row belongs to the other peer
    ("peer_02_pe", "310.08", False),  # the column is another one
])
def test_the_second_reader_needs_the_same_digits_row_and_column(field, printed, ok):
    data = _peer_pdf()
    word = next(w for w in read_pages(data, None)[0].words if w.text == printed)
    r = result(field, Decimal(printed), bbox=word.bbox, unit=Unit.RUPEE)
    peers = [PeerRow(n, name, None, (0, 0, 1, 1), {}, 1, name, False)
             for n, name in ((1, "Alpha Foods Limited"), (2, "Beta Agro Products Limited"))]
    spec = [replace(SPEC["registrar"], id=field, kind="basis")]
    n = confirm_with_second_reader([r], spec, BasisTables(peers=peers), ruled_tables(data))
    assert n == int(ok) and (r.confidence is Confidence.GREEN) is ok


def _spread(*words):
    """A page of words at given places: (x, y, text)."""
    import pymupdf

    from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
    doc = pymupdf.open()
    pg = doc.new_page(width=595, height=842)
    for x, y, text in words:
        pg.insert_text((x, y), text, fontsize=8)
    with PyMuPDFBackend(doc.tobytes()) as b:
        return b.read_page(0)


def test_a_name_wrapped_in_its_own_column_belongs_to_the_number_of_its_row():
    p = _spread((60, 100, "Asha"), (60, 110, "Devi"), (60, 120, "Raman"), (160, 100, "Independent Director"),
                (260, 100, "00001111"), (330, 110, "12, First Cross"),
                (60, 160, "Bhanu"), (60, 170, "Kumar"), (160, 160, "Director"), (260, 160, "00002222"))
    assert _in_its_row("00001111", "Asha Devi Raman", [p], set()) == 1
    assert _in_its_row("00002222", "Asha Devi Raman", [p], set()) is None  # another person's number
    assert _in_its_row("00001111", "Asha Devi Raman Pillai", [p], set()) is None  # a longer name than printed


def test_a_company_wrapped_beside_its_role_is_that_role():
    p = _spread((60, 100, "Drafting of the publicity material"), (330, 100, "BRLMs"), (420, 100, "Alpha Capital"),
                (420, 110, "Services Limited"), (60, 110, "and advertisements"),
                (330, 150, "Registrar"), (420, 150, "Beta Share"), (420, 160, "Services Limited"))
    role = "brlms?"
    assert _beside_role("Alpha Capital Services Limited", role, [p], set()) == 1
    assert _beside_role("Beta Share Services Limited", role, [p], set()) is None
    assert _beside_role("Alpha Capital Markets Limited", role, [p], set()) is None
