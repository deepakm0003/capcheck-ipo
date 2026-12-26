"""The numbered headings of the RHP's Risk Factors chapter.

SEBI's format numbers the risk factors and prints each one's heading in bold, so the headings
are found by their own sequence: a line that starts with the next number, in bold, followed by
the heading. Each is copied as printed and cited with its page. Nothing is reworded here.

Two sets are kept: the first ten, because the issuer prints its most important risks first, and
the first heading on each theme a committee asks about (THEMES), wherever it stands in the
chapter. The field name carries the RHP's own serial number: risk_03 is risk factor 3.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from capcheck.extract.passages import Passages, _bold, _chapter, _text, line_words
from capcheck.pdf.model import Page
from capcheck.pdf.sections import SectionMap

FIRST = 10
MAX_CHARS = 700
_SERIAL = re.compile(r"^\(?(?P<n>\d{1,3})\s?[.)](?:\s+(?P<rest>.*))?$")

# theme -> (name a reader sees, words of the heading). `hard` themes report something that has
# happened; the others describe an exposure every company of the kind has.
@dataclass(frozen=True)
class Theme:
    id: str
    name: str
    hard: bool
    words: re.Pattern[str]


def _t(id_: str, name: str, hard: bool, words: str) -> Theme:
    return Theme(id_, name, hard, re.compile(words, re.I))


THEMES: tuple[Theme, ...] = (
    _t("regulator", "Action by a regulator", True,
       r"disciplinary action|"
       r"(?:action|penalt\w+|orders?|show cause)\b.{0,40}\b(?:by|from) (?:the )?(?:SEBI|RBI|stock exchanges?)"),
    _t("losses", "Past losses", True,
       r"never been profitable|history of (?:net )?loss|"
       r"\b(?:have|has)\b.{0,60}\b(?:incurred|reported|recorded|experienced|suffered)\b.{0,60}\bloss(?:es)?\b"),
    _t("cash_flow", "Negative cash flow", True, r"negative (?:net )?cash ?flows?"),
    _t("default", "Default or breach of loan terms", True,
       r"\b(?:have|has|had|been|instances? of)\b.{0,60}\b(?:breach\w*|default(?:s|ed)?|delay(?:s|ed)?)\b.{0,60}"
       r"\b(?:loans?|repay\w*|borrowings?|debt|financ\w+ (?:covenants|arrangements|agreements))"),
    _t("statutory_dues", "Delay in statutory dues or filings", True,
       r"(?:delays?|delayed|non[- ]?payment|discrepanc\w+|non[- ]?compliances?|untraceable|incorrect)\b.{0,110}"
       r"\b(?:statutory|provident fund|GST|tax|returns|filings?|RoC|company laws)|"
       r"(?:corporate|secretarial) records\b.{0,80}\b(?:untraceable|not traceable|incorrect|missing)"),
    _t("auditor", "Auditor's remarks", True,
       r"auditors?\b.{0,160}\b(?:qualif\w+|emphas[ie]s|adverse|observations?|remarks?|modif\w+)"),
    _t("litigation", "Outstanding litigation", True,
       r"outstanding (?:\w+ ){0,3}(?:litigations?|proceedings|cases|matters)|"
       r"(?:involved in|party to)\b.{0,60}\b(?:litigations?|legal|proceedings?|disputes?|cases|suits?)\b|"
       r"(?:litigations?|proceedings) against\b"),
    _t("pledge", "Promoters' shares pledged", True, r"\bpledged?\b"),
    _t("customers", "Dependence on a few customers", False,
       r"\b(?:few|certain|top|key|limited|single|major|largest|majority of our|portion of our revenue)\b"
       r"(?!.*transport).{0,120}\bcustomers\b"
       r"|\bcustomers\b.{0,60}\b(?:contribut|account)\w*"),
    _t("government", "Dependence on government orders", False,
       r"\btender|government (?:orders|contracts|budget|agencies|entities)|"
       r"\b(?:sale|revenues?)\b.{0,80}\bgovernments?\b"),
    _t("product", "Dependence on one product or segment", False,
       r"\b(?:revenues?|performance|operations)\b.{0,90}\b(?:from|on) (?:the )?"
       r"(?:sales? of|our(?! (?:revenues?|business|results|operations|financial|profitab\w+|cash)\b)) "
       r"(?!.*\b(?:customers|regions?|exports?|overseas|geograph\w+)\b)"),
    _t("suppliers", "Dependence on suppliers or raw material", False,
       r"\bsuppliers?\b|"
       r"\b(?:availability|source|supply|scarcity|prices?|procure\w*|import\w*)\b.{0,60}\braw materials?\b|"
       r"\braw materials?\b.{0,60}\b(?:availability|supply|prices?|import\w*)"),
    _t("geography", "Concentration in one region or plant", False,
       r"\bconcentrated in\b|\b(?:sales|revenues?|exports)\b.{0,80}\b(?:key states|geograph\w+|overseas)\b|"
       r"\brevenues?\b.{0,60}\bfrom (?:our )?exports?\b|"
       r"\b(?:single|one) (?:manufacturing )?(?:facility|unit|plant|location)"),
    _t("working_capital", "High working capital need", False,
       r"working capital (?:requirements|intensive|need)|require\w* (?:\w+ ){0,2}working capital|gestation period"),
    _t("related_party", "Related party transactions", False, r"related[- ]part(?:y|ies)"),
    _t("contingent", "Contingent liabilities", False, r"contingent liabilit"),
    _t("indebtedness", "Borrowings and lender covenants", False,
       r"\b(?:indebtedness|outstanding borrowings)\b|unsecured loans?"),
    _t("people", "Dependence on promoters or key people", False,
       r"^(?!.*\bbrand\b).*\b(?:depend\w*|success)\b.{0,140}"
       r"\b(?:promoters?|key managerial|senior management|personnel|KMPs?|directors?|managing director)\b"),
    _t("competition", "Competition", False,
       r"\bfaces? (?:\w+ ){0,2}competition|competitive (?:industry|market)|\bcompetition in\b|increased competition"),
    _t("licences", "Licences and approvals", False,
       r"^(?!.*\bpropert).*\b(?:obtain|renew|maintain|expired)\b.{0,100}\b(?:licen[cs]es?|approvals|permits|registrations)"
       r"|\b(?:licen[cs]es?|approvals|permits)\b.{0,60}\b(?:expired|renew)"),
)


@dataclass
class Risk:
    serial: int
    title: str
    page: Page


def theme_of(title: str) -> Theme | None:
    """The first theme whose words the heading uses; `hard` themes are listed first."""
    text = " ".join(title.split())
    return next((t for t in THEMES if t.words.search(text)), None)


def _clean(parts: Sequence[str]) -> str:
    return " ".join(" ".join(parts).split())


def risk_headings(chapter: Sequence[Page]) -> list[Risk]:
    """Bold headings numbered 1, 2, 3 ... in order. A number out of sequence (a table cell, a
    list inside a risk) is passed over, so the sequence itself is the check."""
    out: list[Risk] = []
    for page in chapter:
        rows = line_words(page)
        k = 0
        while k < len(rows):
            words = rows[k]
            m = _SERIAL.match(_text(words).strip())
            if not (m and int(m.group("n")) == len(out) + 1 and words[0].bold):
                k += 1
                continue
            rest = words[1:] if m.group("rest") else []
            if rest and not _bold(rest):
                k += 1
                continue
            parts = [m.group("rest") or ""]
            k += 1
            while k < len(rows) and _bold(rows[k]) and len(_clean(parts)) < MAX_CHARS:
                line = _text(rows[k]).strip()
                if _SERIAL.match(line) and _clean(parts):
                    break
                parts.append(line)
                k += 1
                if line.endswith((".", ".”", '."')) and k < len(rows) and not _bold(rows[k]):
                    break
            title = _clean(parts)
            if len(title.split()) >= 4 and re.search(r"[a-z]", title):
                out.append(Risk(len(out) + 1, title, page))
    return out


def select(risks: Sequence[Risk]) -> list[Risk]:
    """The first ten, plus the first heading on every other theme."""
    keep = {r.serial: r for r in risks[:FIRST]}
    seen = {t.id for r in keep.values() if (t := theme_of(r.title))}
    for r in risks[FIRST:]:
        t = theme_of(r.title)
        if t is not None and t.id not in seen:
            seen.add(t.id)
            keep[r.serial] = r
    return [keep[n] for n in sorted(keep)]


def read_risks(pages: Sequence[Page], sections: SectionMap) -> Passages:
    out = Passages()
    for r in select(risk_headings(_chapter(pages, sections, "RISK FACTORS"))):
        out.add(f"risk_{r.serial:02d}", r.title, r.page, "RISK FACTORS", f"Risk factor {r.serial}")
    return out
