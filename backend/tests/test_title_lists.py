"""Strengths and strategies: the bold titles of a list, whole, and nothing else. All text is invented."""

from __future__ import annotations

import pytest

from capcheck.extract.passages import LISTS, _find_heading, _subheadings
from capcheck.pdf.model import Page, Word

BODY = "Our Company sells pumps in many states and has done so for years."


def page(n: int, *lines: tuple) -> Page:
    """Each line is (text, top) or (text, top, {"x": left, "size": points, "plain": True})."""
    words = []
    for number, (text, top, *extra) in enumerate(lines):
        how = extra[0] if extra else {}
        x, size = how.get("x", 72.0), how.get("size", 10.0)
        for token in text.split(" "):
            width = how.get("wide", 5.0) * len(token)
            words.append(Word(token, (x, top, x + width, top + size),
            number, size=size, bold=not how.get("plain")))
            x += width + 3
    return Page(index=n - 1, width=595.0, height=842.0, words=words)


def titles(prefix: str, *pages: Page) -> list[str]:
    _, _, heading, until = next(row for row in LISTS if row[0] == prefix)
    at = _find_heading(pages, heading)
    assert at is not None
    return [title for title, _ in _subheadings(pages, at, until)]


def plain(top: float) -> tuple:
    return (BODY, top, {"plain": True})


def test_a_title_over_two_lines_is_joined():
    first = "Long record of supplying pumps to farms and towns with service teams"
    p = page(1, ("OUR STRENGTHS", 50), plain(70), (first, 100, {"wide": 7.0}),
             ("across every district we serve", 111), plain(125),
             ("OUR STRATEGIES", 200))
    assert titles("strength", p) == [f"{first} across every district we serve"]


@pytest.mark.parametrize("marker", ["•", "\uf0b7", "a)", "3."])
def test_a_bullet_or_number_beside_a_title_is_not_a_table(marker):
    p = page(1, ("OUR STRENGTHS", 50), (marker, 100),
             ("Experienced team of pump engineers", 100, {"x": 90.0}), plain(115),
             ("OUR STRATEGIES", 200))
    assert titles("strength", p) == ["Experienced team of pump engineers"]


def test_the_number_printed_in_the_title_line_is_dropped():
    p = page(1, ("OUR STRENGTHS", 50), ("b) Wide network of trained dealers", 100), plain(115),
             ("OUR STRATEGIES", 200))
    assert titles("strength", p) == ["Wide network of trained dealers"]


def test_table_headings_and_cut_labels_are_not_titles():
    p = page(1, ("OUR STRENGTHS", 50), ("Name of the customer", 90),
             ("Share of all sales made", 90, {"x": 300.0}),
             plain(105), ("(₹ in millions, except for %)", 130), plain(145),
             ("Restated profit for the", 170), plain(185),
             ("Low cost of making pumps", 210), plain(225), ("OUR STRATEGIES", 300))
    assert titles("strength", p) == ["Low cost of making pumps"]


def test_the_bold_part_of_a_quoted_reference_is_not_a_title():
    p = page(1, ("OUR STRATEGIES", 50), ("Open a second factory for pumps", 80), plain(95),
             ("For more, see the section titled “Objects of the", 120, {"plain": True}),
             ("Offer - Funding of the second factory", 132), ("” on page 81.", 144, {"plain": True}),
             ("OUR PRODUCTS", 200))
    assert titles("strategy", p) == ["Open a second factory for pumps"]


def test_the_strengths_end_where_the_strategies_begin_in_any_case():
    p = page(1, ("Our Strengths", 50), ("Trusted name among pump buyers", 80), plain(95),
             ("Our Strategies", 130),
             ("Sell pumps in two more states", 160), plain(175), ("OUR PRODUCTS", 220))
    assert titles("strength", p) == ["Trusted name among pump buyers"]
    assert titles("strategy", p) == ["Sell pumps in two more states"]


def test_small_captions_do_not_outvote_the_titles():
    small = {"size": 8.0}
    p = page(1, ("OUR STRENGTHS", 50), ("Steady growth in pump sales", 80), plain(95),
             ("Pumps sold in each state", 120, small),
             plain(135), ("Pumps sold in each year", 160, small), plain(175), ("OUR STRATEGIES", 220))
    assert titles("strength", p) == ["Steady growth in pump sales"]


def test_a_running_header_does_not_end_the_list_but_a_long_pause_does():
    head = ("BLUE PUMPS LIMITED", 20)
    pages = [page(1, head, ("OUR STRATEGIES", 50), ("Open a second factory for pumps", 80), plain(95)),
             page(2, head, ("Train more dealers every year", 80), plain(95)), page(3, head, plain(95)),
                  page(4, head, plain(95)),
             page(5, head, plain(95)), page(6, head, ("Water supply to the factory", 80), plain(95))]
    assert titles("strategy", *pages) == ["Open a second factory for pumps", "Train more dealers every year"]
