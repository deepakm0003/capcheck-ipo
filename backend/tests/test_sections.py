import os

import pytest

from capcheck.pdf.model import Page, Word
from capcheck.pdf.sections import locate_sections, parse_toc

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
