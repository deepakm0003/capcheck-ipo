import os

import pytest

from capcheck.pdf.model import Page, Word
from capcheck.pdf.sections import Section, SectionMap, locate_sections, parse_toc

RHP_PATH = os.environ.get("CAPCHECK_TONBO_RHP", "../../data_pack/public/Tonbo_RHP.pdf")


def page(index: int, lines: list[str], printed: int | None = None) -> Page:
    words = [Word(w, (0, 0, 1, 1), n) for n, line in enumerate(lines) for w in line.split()]
    return Page(index=index, width=595, height=842, words=words, printed_number=printed)


def test_parse_toc_joins_wrapped_titles():
    lines = [
        "TABLE OF CONTENTS",
        "SECTION I - GENERAL ........................ 1",
        "CERTAIN CONVENTIONS, USE OF FINANCIAL INFORMATION AND",
        "CURRENCY OF PRESENTATION .................. 16",
        "SECTION II � RISK FACTORS ............... 21",
    ]
    assert parse_toc(lines) == [
        ("SECTION I - GENERAL", 1),
        ("CERTAIN CONVENTIONS, USE OF FINANCIAL INFORMATION AND CURRENCY OF PRESENTATION", 16),
        ("SECTION II � RISK FACTORS", 21),
    ]


def test_parse_toc_without_dot_leaders():
    """Some contents pages set the page number after a single space and no leader."""
    lines = ["TABLE OF CONTENTS", "SECTION I - GENERAL 1", "DEFINITIONS AND ABBREVIATIONS 1",
             "CERTAIN CONVENTIONS, USE OF FINANCIAL INFORMATION AND", "CURRENCY OF PRESENTATION 16",
             "SECTION II - RISK FACTORS 21"]
    assert parse_toc(lines) == [("SECTION I - GENERAL", 1), ("DEFINITIONS AND ABBREVIATIONS", 1),
                                ("CERTAIN CONVENTIONS, USE OF FINANCIAL INFORMATION AND CURRENCY OF PRESENTATION", 16),
                                ("SECTION II - RISK FACTORS", 21)]
    # The plain form is only used when the leader form finds almost nothing, and it never takes
    # a number that is part of the title for a page number.
    assert parse_toc(["TABLE OF CONTENTS", "RISK FACTORS ........ 21", "THE OFFER 89"]) == [("RISK FACTORS", 21)]
    assert parse_toc(["TABLE OF CONTENTS", "A 1", "B 2", "SECTION 26 112"]) == [("A", 1), ("B", 2)]


def test_contents_without_leaders_locates_sections_and_an_empty_map_warns():
    toc = ["TABLE OF CONTENTS", "SECTION I - GENERAL 1", "THE OFFER 1", "BASIS FOR OFFER PRICE 3",
           "SECTION II - FINANCIAL INFORMATION 5", "RESTATED FINANCIAL STATEMENTS 5"]
    pages = [page(0, ["Cover"]), page(1, toc)]
    body = {1: ["SECTION I - GENERAL", "THE OFFER"], 3: ["BASIS FOR OFFER PRICE"],
            5: ["SECTION II - FINANCIAL INFORMATION", "RESTATED FINANCIAL STATEMENTS"]}
    for printed in range(1, 8):
        pages.append(page(len(pages), [str(printed), *body.get(printed, ["body text"])], printed))
    m = locate_sections(pages)
    assert [s.title for s in m.sections] == [t.rsplit(" ", 1)[0] for t in toc[1:]]
    assert m.unverified == [] and m.warnings == ()
    assert (m.find("BASIS FOR OFFER PRICE").start, m.find("BASIS FOR OFFER PRICE").end) == (5, 6)

    # Entries the parser cannot read at all: an empty map, but said out loud.
    pages[1] = page(1, ["TABLE OF CONTENTS", "SECTION I - GENERAL ... page one", "THE OFFER see page 1"])
    m = locate_sections(pages)
    assert m.sections == [] and len(m.warnings) == 1 and "no chapter is located" in m.warnings[0]


def test_issue_chapters_are_found_by_their_offer_names():
    """An RHP with a fresh issue calls it "the Issue": THE ISSUE, BASIS FOR ISSUE PRICE."""
    def section(title: str, start: int) -> Section:
        from capcheck.pdf.text import heading_key
        return Section(title, heading_key(title), 2, start, start, start + 1, True)

    m = SectionMap([section("THE ISSUE", 3), section("BASIS FOR ISSUE PRICE", 5), section("ISSUE STRUCTURE", 7),
                    section("OBJECTS OF THE ISSUE", 9)], 2, 2)
    assert m.find("THE OFFER").title == "THE ISSUE"
    assert m.find("BASIS FOR OFFER PRICE").title == "BASIS FOR ISSUE PRICE"
    assert m.find("OFFER STRUCTURE").title == "ISSUE STRUCTURE"
    assert m.find("OBJECTS OF THE OFFER").title == "OBJECTS OF THE ISSUE"
    assert m.find("CAPITAL STRUCTURE") is None
    offer = SectionMap([section("THE OFFER", 3)], 2, 2)
    assert offer.find("THE ISSUE").title == "THE OFFER"


def build_doc(heading_on_page: bool = True) -> list[Page]:
    toc = ["TABLE OF CONTENTS",
           "SECTION I - GENERAL ........ 1",
           "THE OFFER ........ 1",
           "BASIS FOR OFFER PRICE ........ 3",
           "SECTION II - FINANCIAL INFORMATION ........ 5",
           "RESTATED FINANCIAL STATEMENTS ........ 5"]
    pages = [page(0, ["Cover"]), page(1, toc)]
    body = {1: ["SECTION I - GENERAL", "THE OFFER"], 3: ["BASIS FOR OFFER PRICE"],
            5: ["SECTION II - FINANCIAL INFORMATION", "RESTATED FINANCIAL STATEMENTS"]}
    for printed in range(1, 8):
        lines = body.get(printed, ["body text"])
        if printed == 3 and not heading_on_page:
            lines = ["body text"]
        pages.append(page(len(pages), [str(printed), *lines], printed))
    return pages


def test_offset_ranges_and_verification():
    m = locate_sections(build_doc())
    assert m.toc_page == 2 and m.page_offset == 2
    basis = m.find("Basis for Offer Price")
    assert (basis.start, basis.end, basis.verified) == (5, 6, True)
    assert m.find("restated financial statements").end == 9  # runs to the last page
    part = m.find("SECTION I - GENERAL")
    assert part.level == 1 and (part.start, part.end) == (3, 6)
    assert m.unverified == []


def test_missing_heading_is_flagged_not_guessed():
    m = locate_sections(build_doc(heading_on_page=False))
    basis = m.find("BASIS FOR OFFER PRICE")
    assert not basis.verified and basis.start == 5  # predicted page, marked for review
    assert m.unverified == [basis]


def test_no_toc_raises():
    with pytest.raises(ValueError, match="table of contents"):
        locate_sections([page(0, ["just a letter"], 1)])


@pytest.mark.skipif(not os.path.exists(RHP_PATH), reason="Tonbo RHP not downloaded")
def test_real_rhp_sections():
    from capcheck.pdf.pymupdf_backend import PyMuPDFBackend

    with PyMuPDFBackend(RHP_PATH) as backend:
        pages = [backend.read_page(i) for i in range(backend.page_count())]
    m = locate_sections(pages)
    assert m.page_offset == 5 and len(m.sections) == 43 and m.unverified == []
    assert (m.find("BASIS FOR OFFER PRICE").start, m.find("BASIS FOR OFFER PRICE").end) == (143, 157)
    assert (m.find("CAPITAL STRUCTURE").start, m.find("CAPITAL STRUCTURE").end) == (111, 138)
    fin = m.find("RESTATED CONSOLIDATED FINANCIAL STATEMENTS")
    assert (fin.start, fin.end) == (327, 408)
    assert m.find("MANAGEMENT'S DISCUSSION AND ANALYSIS").title.endswith("RESULTS OF OPERATIONS")


def test_parse_toc_with_the_page_number_on_its_own_line():
    """Some contents pages are set so that the leader, the page number or both are separate lines."""
    lines = ["TABLE OF CONTENTS", "SECTION I", "-", "GENERAL......................1",
             "DEFINITIONS AND ABBREVIATIONS", "......................", "1",
             "CERTAIN", "CONVENTIONS, CURRENCY OF PRESENTATION, USE OF FINANCIAL",
             "INFORMATION AND MARKET DATA................", "16",
             "FORWARD LOOKING STATEMENTS.................", "20"]
    assert parse_toc(lines) == [
        ("SECTION I - GENERAL", 1),
        ("DEFINITIONS AND ABBREVIATIONS", 1),
        ("CERTAIN CONVENTIONS, CURRENCY OF PRESENTATION, USE OF FINANCIAL INFORMATION AND MARKET DATA", 16),
        ("FORWARD LOOKING STATEMENTS", 20)]


def test_the_issue_chapter_is_not_taken_for_offer_related_information():
    """"The Offer" without its filler word is also in "Offer Related Information"."""
    def chapter(title: str, start: int) -> Section:
        return Section(title, title, 2, start, start, start + 1, True)
    smap = SectionMap([chapter("THE ISSUE", 69), chapter("SECTION IX OFFER RELATED INFORMATION", 367)], 5, 0)
    assert smap.find("THE OFFER").start == 69
