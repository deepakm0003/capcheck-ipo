"""A four-page RHP-like document whose Basis for Offer Price chapter carries the tables the
valuation reads: EPS, RoNW and NAV by date (with weights), the peer P/E statistics, and the
peer comparison table with a wrapped name, an NA cell and the issuer's own row.

Page 1 is the contents page, pages 2-3 the chapter, page 4 the next chapter. Every figure is
invented and round, so each check in the tests is arithmetic a reader can do by hand."""

import pymupdf

FONT = 8


def _right(page: pymupdf.Page, x_right: float, y: float, text: str) -> None:
    page.insert_text((x_right - pymupdf.get_text_length(text, fontsize=FONT), y), text, fontsize=FONT)


def _left(page: pymupdf.Page, x: float, y: float, text: str) -> None:
    page.insert_text((x, y), text, fontsize=FONT)


def _number(page: pymupdf.Page, n: int) -> None:
    page.insert_text((415, 580), str(n), fontsize=9)


def basis_pdf(*, gamma_pe: str = "30.00", nav_jun: str = "50.00") -> bytes:
    doc = pymupdf.open()
    w, h = 842, 595  # landscape, so the ten-column peer table fits on one line of headings

    contents = doc.new_page(width=w, height=h)
    contents.insert_text((72, 60), "TABLE OF CONTENTS", fontsize=11)
    contents.insert_text((72, 90), "BASIS FOR OFFER PRICE ........................ 2", fontsize=9)
    contents.insert_text((72, 105), "OTHER MATTERS ................................ 4", fontsize=9)
    _number(contents, 1)

    p = doc.new_page(width=w, height=h)
    p.insert_text((72, 40), "BASIS FOR OFFER PRICE", fontsize=11)
    _number(p, 2)
    # Basic and diluted EPS, with the weights the RHP applies
    y = 70
    _left(p, 40, y, "Financial Year")
    _left(p, 200, y, "Basic EPS (₹)")
    _left(p, 300, y, "Diluted EPS (₹)")
    _left(p, 400, y, "Weight")
    for y, label, basic, diluted, weight in ((82, "June 30, 2026", "-1.50", "-1.50", "-"),
                                             (94, "March 31, 2026", "12.00", "10.00", "3"),
                                             (106, "March 31, 2025", "9.00", "8.00", "2"),
                                             (118, "March 31, 2024", "6.00", "5.00", "1")):
        _left(p, 40, y, label)
        _right(p, 250, y, basic)
        _right(p, 355, y, diluted)
        _right(p, 425, y, weight)
    _left(p, 40, 130, "Weighted Average")
    _right(p, 250, 130, "10.00")  # (12 x 3 + 9 x 2 + 6 x 1) / 6
    _right(p, 355, 130, "8.50")  # (10 x 3 + 8 x 2 + 5 x 1) / 6
    # Return on net worth
    y = 160
    _left(p, 40, y, "Financial Year")
    _left(p, 200, y, "RoNW (%)")
    _left(p, 300, y, "Weight")
    for y, label, ronw, weight in ((172, "June 30, 2026", "-2.00", "-"), (184, "March 31, 2026", "15.00", "3"),
                                   (196, "March 31, 2025", "12.00", "2"), (208, "March 31, 2024", "9.00", "1")):
        _left(p, 40, y, label)
        _right(p, 235, y, ronw)
        _right(p, 330, y, weight)
    _left(p, 40, 220, "Weighted Average")
    _right(p, 235, 220, "13.00")  # (15 x 3 + 12 x 2 + 9 x 1) / 6
    # Net asset value per share
    _left(p, 40, 250, "Particulars")
    _left(p, 200, 250, "Amount (₹)")
    _left(p, 40, 262, "As on June 30, 2026")
    _right(p, 245, 262, nav_jun)
    _left(p, 40, 274, "As on March 31, 2026")
    _right(p, 245, 274, "48.00")
    # Industry peer group P/E ratio: a sentence and a small table, as RHPs print it
    _left(p, 40, 300, "Industry Peer Group P/E ratio: the highest P/E ratio is 40.00 and the lowest P/E ratio is "
                      "20.00, and the average P/E ratio is 30.00.")
    _left(p, 40, 312, "Particulars")
    _left(p, 200, 312, "P/E ratio")
    for y, label, value in ((324, "Highest", "40.00"), (336, "Lowest", "20.00"), (348, "Average", "30.00")):
        _left(p, 40, y, label)
        _right(p, 240, y, value)
    # Comparison with listed industry peers
    _left(p, 40, 380, "Comparison with listed industry peers")
    y = 400
    for x, text in ((40, "Name of the company"), (175, "Consolidated/"), (290, "Revenue from"), (390, "Face value"),
                    (460, "Closing price"), (545, "P/E"), (590, "EPS Basic"), (650, "EPS Diluted"), (720, "RoNW"),
                    (770, "NAV per")):
        _left(p, x, y, text)
    for x, text in ((175, "Standalone"), (290, "operations"), (390, "(₹)"), (460, "(₹)"), (545, "(x)"), (590, "(₹)"),
                    (650, "(₹)"), (720, "(%)"), (770, "share (₹)")):
        _left(p, x, 412, text)
    _left(p, 290, 424, "(₹ in million)")
    rows = [
        (444, "Our Company*", "Consolidated", "3,626.48", "2", "[●]", "[●]", "12.00", "10.00", "15.00", "48.00"),
        (460, "Alpha Defence Systems", "Consolidated", "5,000.00", "10", "400.00", "40.00", "10.00", "10.00", "NA",
         "100.00"),
        (472, "Limited", None, None, None, None, None, None, None, None, None),  # the name wraps
        (488, "Beta Electronics Limited", "Standalone", "8,000.00", "1", "300.00", "20.00", "15.00", "15.00", "12.50",
         "80.00"),
        (504, "Gamma Microwave Limited", "Consolidated", "6,000.00", "2", "150.00", gamma_pe, "5.00", "5.00", "NA",
         "60.00"),
    ]
    for y, name, basis, *cells in rows:
        _left(p, 40, y, name)
        if basis:
            _left(p, 175, y, basis)
        for x_right, text in zip((335, 425, 505, 560, 625, 690, 745, 810), cells, strict=True):
            if text:
                _right(p, x_right, y, text)
    _left(p, 40, 524, "Source for our Company: Restated Consolidated Financial Statements for the financial year "
                      "ended March 31, 2026.")
    _left(p, 40, 536, "Notes: P/E is the closing price divided by diluted EPS. NA: not available.")

    kpi = doc.new_page(width=w, height=h)
    kpi.insert_text((72, 40), "Comparison of key performance indicators with listed industry peers", fontsize=10)
    _left(kpi, 40, 70, "Alpha Defence Systems Limited: revenue growth and margins as reported.")
    _left(kpi, 40, 82, "Beta Electronics Limited: revenue growth and margins as reported.")
    _number(kpi, 3)

    other = doc.new_page(width=w, height=h)
    other.insert_text((72, 40), "OTHER MATTERS", fontsize=11)
    _number(other, 4)
    return doc.tobytes()
