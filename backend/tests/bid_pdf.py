"""An NSE "Bid Details" page saved from a browser as PDF, as the analyst uploads it while the
issue is open: the consolidated bid details by category (shares offered or reserved, shares bid
for, times subscribed), the page's own time stamp and the browser's print header and footer.

The shares offered are the public Tonbo category split (NSE security parameters, post anchor);
the bids are invented and round, so each times figure is arithmetic a reader can do by hand:
QIB 5.00, NII 3.00 (both halves 3.00), retail and employees 0.50, total 2.32."""

import pymupdf

FONT = 8
ROWS = [  # serial, category, offered, bid for, times
    ("1", "Qualified Institutional Buyers (QIBs)", "24,32,009", "1,21,60,045", "5.00"),
    ("1(a)", "Foreign Portfolio Investors (FPIs)", "-", "70,00,000", "-"),
    ("2", "Non Institutional Investors (NIIs)", "18,24,007", "54,72,021", "3.00"),
    ("2.1", "Non Institutional Investors (Bid amount of more than Ten Lakh Rupees)", "12,16,005", "36,48,015", "3.00"),
    ("2.2", "Non Institutional Investors (Bid amount of more than Two Lakh Rupees and up to Ten Lakh Rupees)",
     "6,08,002", "18,24,006", "3.00"),
    ("3", "Retail Individual Investors (RIIs)", "42,56,017", "21,28,008", "0.50"),
    ("4", "Employees", "14,000", "7,000", "0.50"),
    ("", "Total", "85,26,033", "1,97,67,074", "2.32"),
]


def _indian(n: int) -> str:
    """12345678 -> 1,23,45,678, as NSE prints it."""
    head, tail = str(n)[:-3], str(n)[-3:]
    groups = []
    while len(head) > 2:
        head, groups = head[:-2], [head[-2:], *groups]
    return ",".join([g for g in (head, *groups) if g] + [tail])


def _right(page: pymupdf.Page, x_right: float, y: float, text: str) -> None:
    page.insert_text((x_right - pymupdf.get_text_length(text, fontsize=FONT), y), text, fontsize=FONT)


def _chrome(page: pymupdf.Page, n: int, saved: str) -> None:
    page.insert_text((30, 20), f"{saved}    Bid Details - NSE India", fontsize=7)
    page.insert_text((30, 830), "https://www.nseindia.com/market-data/issue-information?symbol=TONBO&series=EQ"
                                f"&type=Active    {n}/2", fontsize=7)


def bid_pdf(*, times_qib: str = "5.00", stamp: str = "15-Oct-2026 17:00:00", saved: str = "10/15/26, 5:25 PM",
            qib_bid: str = "1,21,60,045") -> bytes:
    doc = pymupdf.open()
    p = doc.new_page(width=595, height=842)
    _chrome(p, 1, saved)
    p.insert_text((30, 50), "Market Watch   Issue Information   Bid Details   Demand Graph", fontsize=8)
    p.insert_text((30, 75), "Tonbo Imaging India Limited", fontsize=11)
    p.insert_text((30, 95), "Consolidated Bid Details", fontsize=10)
    p.insert_text((30, 110), f"Updated as on {stamp}", fontsize=8)
    y = 135
    for x, text in ((30, "Sr.No."), (60, "Category"), (330, "No. of shares offered/reserved"),
                    (440, "No. of shares bid for"), (500, "No. of times of total meant for the category")):
        p.insert_text((x, y), text, fontsize=6)
    qib_extra = int(qib_bid.replace(",", "")) - 12160045  # a later snapshot: more QIB bids, same elsewhere
    for serial, category, offered, bid, times in ROWS:
        y += 18
        if category.startswith("Qualified"):
            bid, times = qib_bid, times_qib
        elif category == "Total" and qib_extra:
            total = 19767074 + qib_extra
            bid, times = _indian(total), f"{total / 8526033:.2f}"
        p.insert_text((30, y), serial, fontsize=FONT)
        p.insert_text((60, y), category, fontsize=FONT if len(category) <= 40 else 4.5)
        _right(p, 400, y, offered)
        _right(p, 480, y, bid)
        _right(p, 560, y, times)
    p2 = doc.new_page(width=595, height=842)
    _chrome(p2, 2, saved)
    p2.insert_text((30, 60), "The bid details are as received from the members and are subject to change.", fontsize=8)
    return doc.tobytes()
