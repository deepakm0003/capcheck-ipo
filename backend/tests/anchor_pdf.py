"""Synthetic anchor allocation letter and NSE post-anchor sheet, laid out like the real ones.

The letter's allocation table breaks across two pages with its column titles repeated, one
name wraps onto a second line, and the mutual fund scheme and life insurer sub-tables repeat
the rows they cover. Every figure is consistent (amount = shares x price, shares of the book
at two decimals, TOTAL rows add up) unless a test asks for a broken row."""

from decimal import Decimal

import pymupdf

PRICE = Decimal("700.00")
# serial, name lines, shares, share of the book as printed
INVESTORS = [
    (1, ["ALPHA MUTUAL FUND - ALPHA SMALLCAP FUND"], "1,00,000", "33.33%"),
    (2, ["ALPHA MUTUAL FUND - ALPHA FLEXI CAP FUND"], "60,000", "20.00%"),
    (3, ["BETA LIFE INSURANCE COMPANY LIMITED"], "50,000", "16.67%"),
    (4, ["GAMMA GLOBAL FUNDS -", "GAMMA INDIA EQUITY PORTFOLIO"], "50,000", "16.67%"),
    (5, ["DELTA INVESTMENTS PTE. LTD."], "40,000", "13.33%"),
]
MF_ROWS, INSURER_ROWS = [1, 2], [3]
TOTAL_SHARES, TOTAL_AMOUNT = "3,00,000", "21,00,00,000.00"

_X = {"serial": 36, "name": 60, "shares": 345, "pct": 426, "price": 496, "amount": 557}  # right edges for numbers
_HEADERS = {
    "anchor": "Name of the Anchor Investor", "mutual_fund": "Name of the Mutual Fund scheme",
    "life_insurer": "Name of the Life Insurance Company",
}


def _amount(shares: str) -> str:
    value = Decimal(shares.replace(",", "")) * PRICE
    return indian(value)


def indian(value: Decimal) -> str:
    """Indian digit grouping with two decimals, as the letter prints amounts."""
    whole, frac = f"{value:.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ",".join([*groups, tail]) + "." + frac


def _right(page, x_right: float, y: float, text: str, size: float) -> None:
    page.insert_text((x_right - pymupdf.get_text_length(text, fontsize=size), y), text, fontsize=size)


def _header(page, y: float, kind: str) -> float:
    lines = [
        [("S.", 36), (_HEADERS[kind], 60), ("Equity Shares", 300), ("Equity Shares", 370), ("Bid Price /", 440),
         ("Total", 510)],
        [("No.", 36), ("Allocated", 300), ("allocated as a %", 370), ("Allocation Price", 440), ("Amount (Rs.)", 510)],
        [("of Anchor", 370), ("(Rs. per Share)", 440)],
        [("Investor Portion", 370)],
    ]
    for words in lines:
        for text, x in words:
            page.insert_text((x, y), text, fontsize=7)
        y += 10
    return y + 4


def _row(page, y: float, serial: int, names: list[str], shares: str, pct: str, amount: str | None = None) -> float:
    page.insert_text((_X["serial"], y), f"{serial}.", fontsize=8)
    for i, name in enumerate(names):
        page.insert_text((_X["name"], y + 11 * i), name, fontsize=8)
    _right(page, _X["shares"], y, shares, 8)
    _right(page, _X["pct"], y, pct, 8)
    _right(page, _X["price"], y, f"{PRICE}", 8)
    _right(page, _X["amount"], y, amount or _amount(shares), 8)
    return y + 11 * len(names) + 4


def _total(page, y: float, shares: str, pct: str, amount: str) -> float:
    page.insert_text((_X["name"], y), "TOTAL", fontsize=8)
    _right(page, _X["shares"], y, shares, 8)
    _right(page, _X["pct"], y, pct, 8)
    _right(page, _X["amount"], y, amount, 8)
    return y + 18


def _text(page, y: float, text: str) -> float:
    page.insert_text((60, y), text, fontsize=9)
    return y + 12 * (text.count("\n") + 1) + 6


def letter_pdf(*, wrong_amount_row: int | None = None, break_after: int = 3) -> bytes:
    """The allocation letter: sentences, the main table over two pages, then the sub-tables."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    y = _text(page, 60, "Date: October 14, 2026")
    y = _text(page, y, "Sub: Allocation to Anchor Investors in the initial public offer of Example Imaging Limited")
    y = _text(page, y, "The Committee of the Board, at its meeting held on October 14, 2026, approved the\n"
                       "allocation of 3,00,000 Equity Shares in aggregate, to Anchor Investors at the\n"
                       "Anchor Investor Allocation Price of Rs. 700.00/- per Equity Share (including share\n"
                       "premium of Rs. 698.00/- per Equity Share), as set out below.")
    y = _header(page, y + 6, "anchor")
    for serial, names, shares, pct in INVESTORS[:break_after]:
        amount = None
        if serial == wrong_amount_row:
            amount = indian(Decimal(shares.replace(",", "")) * PRICE + 1)
        y = _row(page, y, serial, names, shares, pct, amount)
    page = doc.new_page(width=595, height=842)
    y = _header(page, 60, "anchor")
    for serial, names, shares, pct in INVESTORS[break_after:]:
        amount = None
        if serial == wrong_amount_row:
            amount = indian(Decimal(shares.replace(",", "")) * PRICE + 1)
        y = _row(page, y, serial, names, shares, pct, amount)
    y = _total(page, y, TOTAL_SHARES, "100.00%", TOTAL_AMOUNT)
    y = _text(page, y, "Out of the total allocation of 3,00,000 Equity Shares to the Anchor Investors, 1,60,000\n"
                       "Equity Shares (i.e. 53.33% of the total allocation to Anchor Investors) were allocated\n"
                       "to 1 domestic Mutual Funds applied through a total of 2 schemes, as set out below.")
    y = _header(page, y, "mutual_fund")
    mf_shares = Decimal(0)
    for i, serial in enumerate(MF_ROWS, start=1):
        _, names, shares, pct = INVESTORS[serial - 1]
        mf_shares += Decimal(shares.replace(",", ""))
        y = _row(page, y, i, [" ".join(names)], shares, pct)
    y = _total(page, y, indian(mf_shares)[:-3], "53.33%", indian(mf_shares * PRICE))
    y = _text(page, y, "Further, 50,000 Equity Shares (i.e. 16.67% of the total allocation to Anchor Investors)\n"
                       "were allocated to 1 Life Insurance Companies (through 1 schemes), as set out below.")
    y = _header(page, y, "life_insurer")
    ins_shares = Decimal(0)
    for i, serial in enumerate(INSURER_ROWS, start=1):
        _, names, shares, pct = INVESTORS[serial - 1]
        ins_shares += Decimal(shares.replace(",", ""))
        y = _row(page, y, i, [" ".join(names)], shares, pct)
    _total(page, y, indian(ins_shares)[:-3], "16.67%", indian(ins_shares * PRICE))
    return doc.tobytes()


def nse_pdf(*, price_upper: str = "700", open_date: str = "15-Oct-2026") -> bytes:
    """The NSE 'Security Parameters (Post Anchor)' sheet: issue terms on page 1, the category
    split in shares on page 2."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    y = 60
    for line in [
        "Security Parameters (Post Anchor): Example Imaging Limited",
        f"Issue Period {open_date} to 19-Oct-2026",
        "QIB and NIB Closure Date & Time 19-Oct-2026 16:00",
        f"Price Range Rs. 665 to Rs. {price_upper} per Equity Share",
        "Face Value Rs. 2 per Equity Share",
        "Bid Lot 21 Equity shares and in multiples thereof",
        "Discount Rs. 65 per Equity Share to Eligible Employees",
        "Offer for Sale of up to 1,21,74,046 Equity Shares",
        "Employee Reservation Portion of up to 14,000 Equity Shares",
        "Anchor reservation portion of 3,00,000 Equity Shares",
        f"Higher end of the Price Band of Rs. {price_upper}",
    ]:
        page.insert_text((60, y), line, fontsize=9)
        y += 14
    page = doc.new_page(width=595, height=842)
    y = 60
    for line in [
        "Category Allocation Equity Shares",
        "1 QIB Not more than 50% of the Net Issue 57,80,022 Equity Shares",
        "NIB 2 18,24,007 Equity Shares",
        "NIB (Above 10 12,16,005 Equity Shares",
        "NIB (Rs. 200001 to 6,08,002 Rs. 1000000)",
        "3 Retail 42,56,017 21 Equity Shares",
        "4 Eligible Up to 14,000 21 Equity Shares",
        "Total Issue Size 1,18,74,046 (1+2+3+4) Equity Shares",
        "Maximum Bid Quantity for QIB 85,12,014 Equity Shares",
        "Maximum Bid Quantity for NIB 60,80,004 Equity Shares",
    ]:
        page.insert_text((60, y), line, fontsize=9)
        y += 14
    return doc.tobytes()
