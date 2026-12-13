"""A one-page statement whose revenue row uses a name the field specification does not know."""

import pymupdf

ROWS = [
    (66, [("(in", 470), ("INR", 490), ("million)", 525)]),
    (80, [("For", 430), ("the", 450), ("year", 470), ("ended", 500), ("March", 535), ("31,", 550)]),
    (104, [("2026", 450), ("2025", 500), ("2024", 550)]),
    (130, [("Revenue", 80), ("from", 105), ("contracts", 150), ("with", 175), ("customers", 225), ("3,626.48", 450),
           ("4,690.80", 500), ("4,281.89", 550)]),
    (145, [("Other", 80), ("income", 115), ("75.20", 450), ("60.10", 500), ("41.00", 550)]),
    (160, [("Total", 80), ("income", 115), ("3,701.68", 450), ("4,750.90", 500), ("4,322.89", 550)]),
]


def statement_pdf() -> bytes:
    """Page 1 is the contents page, page 2 the summary financial information."""
    doc = pymupdf.open()
    contents = doc.new_page(width=595, height=842)
    contents.insert_text((72, 60), "TABLE OF CONTENTS", fontsize=11)
    contents.insert_text((72, 90), "SUMMARY FINANCIAL INFORMATION ........................ 2", fontsize=9)
    contents.insert_text((290, 805), "1", fontsize=9)
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 50), "SUMMARY FINANCIAL INFORMATION", fontsize=11)
    page.insert_text((290, 805), "2", fontsize=9)
    for y, words in ROWS:
        for text, right in words:
            page.insert_text((right - pymupdf.get_text_length(text, fontsize=9), y), text, fontsize=9)
    return doc.tobytes()
