"""What kind of document a PDF is, read from its own opening pages.

Rules, not a model: the offer documents and the exchange's sheets name themselves in fixed
words ("Security Parameters", "Anchor Investor Allocation Price", "price band advertisement"),
so a few phrases decide it, offline, and the same file always gets the same answer. When the
text says nothing recognisable (a scanned page, an unfamiliar file) the file name is used as a
hint and the result is marked unsure, so the person is asked to confirm the type.

An offer document's cover names the issuer in capitals on its first page, so the company's name
is read from there too: the quick check names the IPO from it before anything is stored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

import pymupdf

PAGES_READ = 3


@dataclass(frozen=True)
class Classification:
    doc_type: str
    sure: bool
    reason: str
    issuer: str | None = None  # the company named on an offer document's cover, if it reads clearly


# (doc_type, pattern on the opening text, extra condition on page count, why). Checked in order:
# the abridged prospectus cites "Red Herring Prospectus" on every page, so it comes before the RHP,
# and the price band ad discusses the basis for the offer price, so it comes before NSE ratios.
_RULES: list[tuple[str, str, int | None, str]] = [
    # Before the issue information rule: the bid details page carries the same menu.
    ("nse_bid_details", r"shares bid for|times of total meant|no\.? ?of times (subscribed|of total)",
     20, "NSE bid details page (subscription by category)"),
    ("nse_post_anchor", r"market watch.{0,800}issue information|issue information.{0,400}bid details",
     None, "NSE issue information page"),
    ("anchor_letter", r"anchor investor allocation price|allocation to anchor investors",
     20, "the issuer's letter to the exchanges on the anchor allocation"),
    ("price_band_ad", r"price band advertisement|public announcement.{0,2000}price band",
     12, "price band advertisement"),
    ("nse_ratios", r"(basis (for|of) (the )?(issue|offer) price|key ratios).{0,2000}"
                   r"(national stock exchange|nseindia)|(national stock exchange|nseindia).{0,2000}"
                   r"(basis (for|of) (the )?(issue|offer) price|key ratios)",
     20, "NSE ratios / basis of issue price"),
    ("abridged_prospectus", r"abridged prospectus", 60, "abridged prospectus"),
    # the first of the two names in the document: an RHP can mention its own draft later on
    ("drhp", r"\A(?:(?!red herring prospectus).)*draft red herring prospectus", None, "draft red herring prospectus"),
    ("rhp", r"red herring prospectus", None, "red herring prospectus"),
    ("market_snapshot", r"chittorgarh|moneycontrol|ipo ?central|investorgain|market data snapshot", None,
     "market data site"),
]

# A hint from the file name when the text is silent. Never "sure".
_NAME_HINTS: list[tuple[str, str]] = [
    ("nse_bid_details", r"bid.?details|subscription"),
    ("nse_pre_anchor", r"pre.?anchor"),
    ("nse_post_anchor", r"post.?anchor|issue.?information"),
    ("nse_ratios", r"ratio|basis.?of.?issue"),
    ("anchor_letter", r"anchor"),
    ("abridged_prospectus", r"abridged"),
    ("price_band_ad", r"price.?band|\bad\b|advert"),
    ("drhp", r"drhp"),
    ("rhp", r"rhp|prospectus"),
]


def opening_text(pdf: bytes, pages: int = PAGES_READ) -> tuple[str, int]:
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        text = " ".join(doc[i].get_text() for i in range(min(pages, doc.page_count)))
        return " ".join(text.split()).lower(), doc.page_count


def _nse_parameters(text: str) -> Classification | None:
    """NSE's 'Security Parameters' sheet comes in two editions with the same title. The post-anchor
    one states the anchor portion the net offer excludes; the pre-anchor one cannot."""
    title = re.search(r"(national stock exchange of india limited\s+)?security parameters", text[:300])
    if not title:
        return None
    head = text[: title.end() + 300]
    if re.search(r"post[\s-]*anchor", head) or re.search(r"excluding (the )?anchor portion", text):
        return Classification("nse_post_anchor", True, "reads as NSE security parameters, post anchor")
    if re.search(r"pre[\s-]*anchor", head):
        return Classification("nse_pre_anchor", True, "reads as NSE security parameters, pre anchor")
    return Classification("nse_pre_anchor", False, "NSE security parameters with no anchor figures: "
                                                    "probably the pre-anchor edition")


# Offer documents print the issuer's name on its own line in capitals on the cover.
OFFER_DOCS = {"rhp", "drhp", "abridged_prospectus", "price_band_ad"}
_COVER_NAME = re.compile(r"[A-Z0-9][A-Z0-9 &().,'\u2019\-]{3,90}\b(LIMITED|LTD\.?)")


def issuer_name(pdf: bytes) -> str | None:
    """The first line of the cover page that is a company name in capitals ("TONBO IMAGING INDIA
    LIMITED"), in title case. None when the cover has no such line (a scan, an unusual layout):
    the person then types the name."""
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        if not doc.page_count:
            return None
        for line in doc[0].get_text().splitlines():
            line = " ".join(line.split())
            if _COVER_NAME.fullmatch(line) and not line[0].isdigit():
                return re.sub(r"[A-Za-z][A-Za-z'\u2019]*", lambda m: m.group(0).capitalize(), line)
    return None


def classify(pdf: bytes, file_name: str = "") -> Classification:
    c = _classify(pdf, file_name)
    if c.doc_type in OFFER_DOCS:
        return replace(c, issuer=issuer_name(pdf))
    return c


def _classify(pdf: bytes, file_name: str) -> Classification:
    text, page_count = opening_text(pdf)
    nse = _nse_parameters(text)
    if nse:
        return nse
    for doc_type, pattern, max_pages, why in _RULES:
        if (max_pages is None or page_count <= max_pages) and re.search(pattern, text):
            return Classification(doc_type, True, f"reads as {why}")
    name = file_name.lower()
    for doc_type, pattern in _NAME_HINTS:
        if re.search(pattern, name):
            basis = "the file name only" if len(text) < 200 else "the file name; the text did not say"
            return Classification(doc_type, False, f"guessed from {basis}")
    return Classification("other", False, "not recognised; choose the type")
