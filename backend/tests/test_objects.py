"""What the issue money is for: the RHP's own numbered list, whole and in order, or nothing."""

import pytest

from capcheck.extract.objects import object_items, read_objects
from capcheck.pdf.sections import SectionMap
from tests.test_sections import page

INTRO = "Our Company proposes to utilise the Net Proceeds towards funding the following objects:"
AFTER = "In addition, our Company expects to receive the benefits of listing."


def items(*lines: str) -> list[str]:
    return [text for text, _ in object_items([page(0, ["OBJECTS OF THE OFFER", *lines])])]


def test_a_numbered_list_is_read_whole():
    assert items(INTRO, "1. Repayment of certain borrowings availed by", "our Company; and",
                 "2. General corporate purposes.", "(collectively, the “Objects”)", AFTER) == [
        "Repayment of certain borrowings availed by our Company", "General corporate purposes"]


def test_a_number_on_its_own_line_and_a_line_that_runs_on():
    assert items(INTRO, "1.", "Setting up one new kitchen by", "Our Company;", "2.", "General corporate purposes",
                 AFTER) == ["Setting up one new kitchen by Our Company", "General corporate purposes"]


def test_a_list_inside_an_item_belongs_to_the_item():
    got = items(INTRO, "1. Capital expenditure towards", "(a) a power plant; and", "(b) a gas plant.",
                "2. General corporate purposes", AFTER)
    assert got == ["Capital expenditure towards (a) a power plant; and (b) a gas plant", "General corporate purposes"]


def test_a_list_in_a_sentence_and_a_single_purpose():
    assert items("We intend to use the Net Proceeds for the following objects: (i) working capital; and",
                 "(ii) general corporate purposes.") == ["working capital", "general corporate purposes"]
    assert items("Our Company proposes to utilise the Net Proceeds from the Fresh Issue towards augmenting our",
                 "capital base to meet onward lending (referred to herein as the “Objects”). The Objects were") == [
        "augmenting our capital base to meet onward lending"]


def test_a_table_with_amounts_gives_the_purposes_without_the_amounts():
    assert items("The Net Proceeds are proposed to be utilised in the following manner:", "Particulars", "Amount", "1",
                 "Prepayment of borrowings", "3,200.00", "2", "General corporate purposes", "[●]", "Total", "[●]") == [
        "Prepayment of borrowings", "General corporate purposes"]


@pytest.mark.parametrize("lines", [
    ("The objects of the Offer are to achieve the benefits of listing the Equity Shares.",),  # an offer for sale
    (INTRO, "The amounts will be decided later.", "1. Repayment of borrowings"),  # no list follows
    (INTRO, "2. General corporate purposes"),  # the first item is missing
])
def test_without_a_whole_list_nothing_is_read(lines):
    assert items(*lines) == []


def test_a_purpose_that_cannot_be_cited_drops_the_whole_list(monkeypatch):
    p = page(0, ["OBJECTS OF THE OFFER", INTRO])
    monkeypatch.setattr("capcheck.extract.objects._chapter", lambda *a: [p])
    monkeypatch.setattr("capcheck.extract.objects.object_items",
                        lambda c: [("OBJECTS OF THE OFFER", p), ("words not on the page", p)])
    assert read_objects([p], SectionMap([], None, 0)).results == []
