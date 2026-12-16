"""Excel IPO Working.

The workbook is a second, independent implementation of the working: every figure on the
Working sheet is a live Excel formula over the cited values on the Sources sheet, and the
Reconciliation sheet compares each formula with the Decimal engine's result. Formula cells
carry the engine's value as their cached result, so the file shows numbers in viewers that
do not recalculate; Excel recalculates on open.

Colours follow the usual model convention: blue = value taken from a document, black =
formula, green = link to another sheet, yellow fill = input typed by a person.
"""

from __future__ import annotations

import io
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

import xlsxwriter
from xlsxwriter.utility import xl_col_to_name, xl_rowcol_to_cell

from capcheck.domain.numbers import Unit, convert
from capcheck.domain.records import (
    CalculatedMetric,
    ComplianceStatus,
    Confidence,
    Criticality,
    ExtractedField,
    ValidationStatus,
)
from capcheck.engine.allotment import DEFAULT_TIMES, AllotmentPlan, LimitResult, LimitsBook
from capcheck.engine.anchor import AnchorAnalysis
from capcheck.engine.band import PriceBand
from capcheck.engine.valuation import Valuation
from capcheck.engine.working import MONEY_UNITS, PRICE_POINTS, Working, usable
from capcheck.note.names import METRICS
from capcheck.policy.engine import Policy, PolicyFacts, PolicyResult
from capcheck.store.repo import DocumentRecord, IPORecord

FONT = "Arial"
NOT_VERIFIED = "not verified"
DISCLAIMER = (
    "Working paper to support the bank's investment process. It is not investment advice and makes no "
    "recommendation to subscribe. Extracted figures cite the page they come from; formulas recalculate when "
    "the file is opened in Excel. Policy rules are draft until confirmed by a checker."
)

# Line items on the Working sheet: (field, label). Money is shown in INR crore.
FINANCIAL_ROWS = [
    ("revenue_from_operations", "Revenue from operations"),
    ("other_income", "Other income"),
    ("total_income", "Total income"),
    ("total_expenses", "Total expenses"),
    ("ebitda_reported", "EBITDA (as defined in the RHP)"),
    ("finance_costs", "Finance costs"),
    ("depreciation_amortisation", "Depreciation and amortisation"),
    ("profit_before_tax", "Profit before tax"),
    ("pat", "Profit after tax"),
    ("equity_share_capital", "Equity share capital"),
    ("other_equity", "Other equity"),
    ("total_equity", "Total equity"),
    ("long_term_borrowings", "Long-term borrowings"),
    ("short_term_borrowings", "Short-term borrowings"),
    ("cash_and_bank_balances", "Cash and bank balances"),
]


METRICS_WORDS = {
    "market_cap": "price x post-offer shares / 1 crore",
    "pe": "price / diluted EPS of the latest full year",
    "forward_book": "total equity + (post-offer - pre-offer shares) x price / 1 crore + expected PAT next year",
    "pb_forward": "market cap / forward book (the bank's method)",
    "pe_annualised": "price / (stub diluted EPS x 12 / months); not meaningful when the stub is a loss",
    "pb": "price / NAV per share",
    "ev": "market capitalisation + long-term and short-term borrowings - cash and bank balances",
    "ev_ebitda": "enterprise value / EBITDA as reported; not meaningful when EBITDA is not positive",
    "pe_vs_peer_median": "P/E / peer median P/E - 1 (positive = premium)",
    "pe_vs_peer_average": "P/E / the RHP's stated peer average P/E - 1",
}

METRIC_LABELS = {k: v[0] for k, v in METRICS.items()}


def ref(sheet: str, row: int, col: int) -> str:
    return f"'{sheet}'!{xl_rowcol_to_cell(row, col, row_abs=True, col_abs=True)}"


def num(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


def _guard(expr: str, refs: Sequence[str], *, positive: Sequence[str] = ()) -> str:
    """Formula that only calculates when every input is a number (and denominators > 0),
    mirroring the engine, which refuses unverified inputs and non-positive denominators."""
    out = expr
    for d in positive:
        out = f'IF({d}<=0,"n/a: denominator <= 0",{out})'
    return f'=IF(COUNT({",".join(refs)})={len(refs)},{out},"input {NOT_VERIFIED}")'


@dataclass
class _Formats:
    wb: Any

    def __post_init__(self) -> None:
        base = {"font_name": FONT, "font_size": 10, "valign": "top"}

        def f(**kw: Any) -> Any:
            return self.wb.add_format({**base, **kw})

        self.text = f()
        self.wrap = f(text_wrap=True)
        self.title = f(bold=True, font_size=14)
        self.subtitle = f(italic=True, font_color="#555555")
        self.section = f(bold=True, font_size=11, bottom=1)
        self.header = f(bold=True, bg_color="#D9E1F2", border=1, text_wrap=True)
        self.label = f()
        self.bold = f(bold=True)
        self.missing = f(italic=True, font_color="#C00000")
        self.note = f(italic=True, font_color="#555555", text_wrap=True)
        # number formats: zero shows as "-", negatives in brackets
        crore = '#,##0.00;(#,##0.00);"-"'
        self.fmt = {
            "crore": crore, "count": '#,##0;(#,##0);"-"', "rupee": '#,##0.00;(#,##0.00);"-"',
            "percent": '0.00%;(0.00%);"-"', "multiple": '0.00"x";(0.00"x");"-"', "raw": "General",
        }
        self.cache: dict[tuple[str, str], Any] = {}

    def num(self, kind: str, colour: str = "black", fill: str | None = None, bold: bool = False) -> Any:
        key = (kind, f"{colour}{fill}{bold}")
        if key not in self.cache:
            props: dict[str, Any] = {"font_name": FONT, "font_size": 10, "num_format": self.fmt[kind],
                                     "font_color": {"blue": "#0000FF", "green": "#008000"}.get(colour, "#000000")}
            if fill:
                props["bg_color"] = fill
            if bold:
                props["bold"] = True
            self.cache[key] = self.wb.add_format(props)
        return self.cache[key]

    def status(self, value: str) -> Any:
        fill = {"GREEN": "#C6EFCE", "pass": "#C6EFCE", "yes": "#C6EFCE", "AMBER": "#FFEB9C", "conditional": "#FFEB9C",
                "manual_review": "#FFEB9C", "Medium": "#FFEB9C", "monitoring": "#DDEBF7", "RED": "#FFC7CE",
                "fail": "#FFC7CE",
                "NO": "#FFC7CE", "High": "#FFC7CE"}.get(value)  # nosec B105 - cell colours, not passwords
        key = ("status", str(fill))
        if key not in self.cache:
            props = {"font_name": FONT, "font_size": 10}
            if fill:
                props["bg_color"] = fill
            self.cache[key] = self.wb.add_format(props)
        return self.cache[key]

    def input(self, kind: str = "raw") -> Any:
        return self.num(kind, "blue", fill="#FFFF00")


def _kind(unit: str | None) -> str:
    return {"count": "count", "INR": "rupee", "x": "multiple", "percent": "raw"}.get(unit or "", "rupee")


@dataclass
class _Source:
    row: int
    field: ExtractedField

    @property
    def usable(self) -> bool:
        return usable(self.field)

    @property
    def money(self) -> bool:
        return self.field.unit in {u.value for u in MONEY_UNITS}

    def value_ref(self, crore: bool = False) -> str:
        """The value in INR crore (amounts) or as printed (prices per share, counts, ratios)."""
        if crore and not self.money:
            raise ValueError(f"{self.field.field} is not an amount of money")
        return ref("Sources", self.row, 7 if crore else 4)

    def cached(self, crore: bool = False) -> float | None:
        if self.field.value is None or isinstance(self.field.value, str):
            return None
        value = Decimal(self.field.value)
        return float(convert(value, Unit(self.field.unit), Unit.CRORE)) if crore else float(value)


class _Book:
    def __init__(self, ipo: IPORecord, documents: Sequence[DocumentRecord], fields: Sequence[ExtractedField],
                 working: Working, policy: Policy, result: PolicyResult, facts: PolicyFacts,
                 generated_by: str, generated_at: datetime, allotment: AllotmentPlan | None = None,
                 limits: Sequence[LimitResult] = (), limits_book: LimitsBook | None = None,
                 oversubscription_times: Sequence[Decimal] | None = None, anchor: AnchorAnalysis | None = None,
                 band: PriceBand | None = None, valuation: Valuation | None = None):
        self.band = band
        self.band_cells: dict[str, str | None] = {}
        self.ipo, self.documents, self.working, self.policy, self.result = ipo, documents, working, policy, result
        self.anchor = anchor
        self.valuation = valuation
        # Valuation sheet formulas to reconcile: (label, metric, cell address, cached value)
        self.val_cells: list[tuple[str, CalculatedMetric, str, float | str | None]] = []
        self.facts, self.generated_by, self.generated_at = facts, generated_by, generated_at
        self.allotment, self.limits, self.limits_book = allotment, list(limits), limits_book
        self.times = list(oversubscription_times or DEFAULT_TIMES)
        self.offer_cells: dict[str, str | None] = {}
        self.offered_cell: str | None = None  # Working sheet: fresh issue + offer for sale
        self.fields = sorted(fields, key=lambda f: (f.field, f.period or ""))
        self.docs_by_id = {d.id: d for d in documents}
        self.buffer = io.BytesIO()
        # Text from documents and uploads is written as text: a quote that starts with "=" must never
        # become a live formula or link (spreadsheet formula injection). Formulas use write_formula.
        self.wb = xlsxwriter.Workbook(self.buffer, {"in_memory": True, "strings_to_numbers": False,
                                                    "strings_to_formulas": False, "strings_to_urls": False})
        self.wb.set_properties({"title": f"IPO Working - {ipo.issuer_name}", "author": "CapCheck IPO",
                                "comments": "Generated from cited, verified fields. Not investment advice."})
        self.f = _Formats(self.wb)
        self.sources: dict[tuple[str, str | None], _Source] = {}
        self.cells: dict[tuple[str, str | None], tuple[str, float | str | None]] = {}  # metric -> (ref, cached)
        self.checks_rows: list[int] = []
        # Sheet order as the reader sees it; Sources is written first because others link to it.
        self.ws = {name: self.wb.add_worksheet(name) for name in
                   ["Cover", "Working", "Price band", "Valuation", "Reconciliation", "Policy", "Allotment",
                    "Anchor book", "Exceptions",
                    "Conflicts", "Sources"]}

    # --- Sources --------------------------------------------------------------------

    def write_sources(self) -> None:
        ws, f = self.ws["Sources"], self.f
        ws.write(0, 0, "Sources: every value read from the documents, with the page and words it came from", f.title)
        ws.write(1, 0, "Blue values are as printed. Only GREEN values, or values a person has confirmed, are used "
                       "on the Working sheet.", f.subtitle)
        headers = ["Ref", "Field", "Period", "Basis", "Value as printed", "Unit", "Rupees per unit",
                   "Value (INR crore)", "Confidence", "Status", "Document", "Page", "Quote", "Checks passed",
                   "Checks failed / note", "Version", "Record ID"]
        widths = [6, 30, 10, 13, 16, 13, 14, 16, 11, 12, 26, 6, 60, 40, 50, 8, 38]
        for c, (h, w) in enumerate(zip(headers, widths, strict=True)):
            ws.write(3, c, h, f.header)
            ws.set_column(c, c, w)
        for i, fld in enumerate(self.fields):
            r = 4 + i
            src = _Source(r, fld)
            self.sources[(fld.field, fld.period)] = src
            ws.write(r, 0, f"S{i + 1}", f.text)
            ws.write(r, 1, fld.field, f.text)
            ws.write(r, 2, fld.period or "", f.text)
            ws.write(r, 3, fld.basis.value, f.text)
            if fld.value is None:
                ws.write(r, 4, "[●]" if fld.status is ValidationStatus.MISSING else NOT_VERIFIED, f.missing)
            elif isinstance(fld.value, str):  # a date (ISO) or a name, as printed
                ws.write_string(r, 4, fld.value, f.num("raw", "blue"))
            else:
                ws.write_number(r, 4, float(Decimal(fld.value)), f.num(_kind(fld.unit), "blue"))
            ws.write(r, 5, fld.unit or "", f.text)
            if src.money:
                ws.write_number(r, 6, float(convert(Decimal(1), Unit(fld.unit), Unit.RUPEE)), f.num("count", "blue"))
                e, g = xl_rowcol_to_cell(r, 4), xl_rowcol_to_cell(r, 6)
                ws.write_formula(r, 7, f'=IF(ISNUMBER({e}),{e}*{g}/10^7,"")', f.num("crore"),
                                 src.cached(crore=True) if fld.value is not None else "")
            ws.write(r, 8, fld.confidence.value, f.status(fld.confidence.value))
            ws.write(r, 9, fld.status.value, f.text)
            if fld.source:
                ws.write(r, 10, fld.source.file_name, f.text)
                ws.write_number(r, 11, fld.source.page, f.text)
                ws.write(r, 12, fld.source.quote[:500], f.text)
            ws.write(r, 13, "; ".join(fld.checks_passed), f.text)
            ws.write(r, 14, "; ".join([*fld.checks_failed, *([fld.note] if fld.note else [])]), f.text)
            ws.write_number(r, 15, fld.version, f.text)
            ws.write(r, 16, str(fld.id), f.text)
        ws.freeze_panes(4, 2)
        ws.autofilter(3, 0, 3 + max(1, len(self.fields)), len(headers) - 1)

    # --- Working --------------------------------------------------------------------

    def _link(self, ws: Any, r: int, c: int, name: str, period: str | None, kind: str) -> str | None:
        """Write a link to a source value; returns the cell address, or None if not usable."""
        src = self.sources.get((name, period))
        if src is None or not src.usable:
            state = "not in documents" if src is None else (
                "[●] in document" if src.field.status is ValidationStatus.MISSING else
                f"{src.field.confidence.value}: {NOT_VERIFIED}")
            ws.write(r, c, state, self.f.missing)
            return None
        crore = kind == "crore"
        if crore and not src.money:
            ws.write(r, c, "no money unit stated", self.f.missing)
            return None
        ws.write_formula(r, c, f"={src.value_ref(crore)}", self.f.num(kind, "green"), src.cached(crore))
        return xl_rowcol_to_cell(r, c)

    def _formula(self, ws: Any, r: int, c: int, expr: str, refs: Sequence[str | None], kind: str,
                 cached: float | str | None, positive: Sequence[str] = ()) -> str:
        if any(x is None for x in refs):
            ws.write(r, c, f"input {NOT_VERIFIED}", self.f.missing)
        else:
            ws.write_formula(r, c, _guard(expr, refs, positive=positive), self.f.num(kind), cached
                             if cached is not None else f"input {NOT_VERIFIED}")
        return xl_rowcol_to_cell(r, c)

    def _offer_employee(self):
        from capcheck.engine.working import offer_shares
        return offer_shares(self.ipo.id, self.fields).employee

    def _engine(self, metric: str, period: str | None = None) -> CalculatedMetric | None:
        return next((m for m in self.working.metrics if m.metric == metric and m.period == period), None)

    def _cached(self, metric: str, period: str | None = None, *, fraction: bool = False) -> float | str | None:
        m = self._engine(metric, period)
        if m is None:
            return None
        if m.result is None:
            return m.exception
        return float(m.result / 100) if fraction else float(m.result)

    def write_working(self) -> None:
        ws, f, w = self.ws["Working"], self.f, self.working
        ws.set_column(0, 0, 44)
        ws.set_column(1, 6, 15)
        ws.set_column(7, 7, 62)
        ws.write(0, 0, f"IPO Working: {self.ipo.issuer_name}", f.title)
        ws.write(1, 0, f"Money in INR crore unless stated. Price point: {w.price_point} price. Green cells link to "
                       "the Sources sheet; black cells are formulas.", f.subtitle)

        # Offer block
        r = 3
        ws.write(r, 0, "Offer", f.section)
        ws.write_row(r, 1, ["Value", "Unit", "", "", "", "", "How it is calculated"], f.bold)
        offer_rows = [
            ("price_band_lower", "Price band: floor (INR per share)", "rupee", "INR"),
            ("price_band_upper", "Price band: cap (INR per share)", "rupee", "INR"),
            ("face_value", "Face value (INR per share)", "rupee", "INR"),
            ("post_offer_shares", "Post-offer equity shares", "count", "shares"),
            ("offer_for_sale_shares", "Offer for sale (shares)", "count", "shares"),
            ("employee_reservation_shares", "Employee reservation (shares)", "count", "shares"),
            ("employee_discount", "Employee discount (INR per share)", "rupee", "INR"),
        ]
        cell: dict[str, str | None] = {}
        no_reservation = ("employee_reservation_shares", None) not in self.sources
        for name, label, kind, unit in offer_rows:
            r += 1
            ws.write(r, 0, label, f.label)
            ws.write(r, 2, unit, f.text)
            assumed = name == "employee_reservation_shares" and no_reservation or (
                name == "employee_discount" and ("employee_discount", None) not in self.sources)
            if assumed:  # an RHP without a reservation says nothing: none, taken as 0, for a person to confirm
                ws.write_number(r, 1, 0, f.input(kind))
                cell[name] = xl_rowcol_to_cell(r, 1)
                ws.write(r, 7, "none found in the documents, taken as 0 (confirm)", f.note)
                continue
            cell[name] = self._link(ws, r, 1, name, None, kind)
            src = self.sources.get((name, None))
            if src and src.field.source:
                ws.write(r, 7, f"{src.field.source.file_name}, page {src.field.source.page}", f.note)
        # Fresh issue as the documents state it, else post-offer less pre-offer shares; the shares
        # offered are the fresh issue plus the offer for sale (as in the engine).
        r += 1
        ws.write(r, 0, "Fresh issue (shares)", f.label)
        ws.write(r, 2, "shares", f.text)
        if ("fresh_issue_shares", None) in self.sources:
            cell["fresh"] = self._link(ws, r, 1, "fresh_issue_shares", None, "count")
            src = self.sources[("fresh_issue_shares", None)]
            if src.field.source:
                ws.write(r, 7, f"{src.field.source.file_name}, page {src.field.source.page}", f.note)
        else:
            ws.write(r + 1, 0, "Pre-offer equity shares", f.label)
            ws.write(r + 1, 2, "shares", f.text)
            pre = self._link(ws, r + 1, 1, "issued_capital_shares", None, "count")
            post_ = cell["post_offer_shares"]
            cell["fresh"] = self._formula(ws, r, 1, f"{post_}-{pre}", [post_, pre], "count",
                                          self._cached("fresh_issue_shares"))
            ws.write(r, 7, "not stated in the documents: post-offer shares - pre-offer shares", f.note)
            if cell["fresh"] and post_ and pre:
                self.cells[("fresh_issue_shares", None)] = (cell["fresh"], self._cached("fresh_issue_shares"))
            else:
                cell["fresh"] = None
            r += 1
        r += 1
        ws.write(r, 0, "Shares offered (fresh issue + offer for sale)", f.bold)
        ws.write(r, 2, "shares", f.text)
        fresh_, ofs_ = cell["fresh"], cell["offer_for_sale_shares"]
        cell["offered"] = self._formula(ws, r, 1, f"{fresh_}+{ofs_}", [fresh_, ofs_], "count",
                                        self._cached("offered_shares"))
        if fresh_ and ofs_:
            self.cells[("offered_shares", None)] = (cell["offered"], self._cached("offered_shares"))
            self.offered_cell = cell["offered"]
        else:
            cell["offered"] = None
        latest = w.annual_periods[-1] if w.annual_periods else None
        r += 1
        ws.write(r, 0, f"Diluted EPS {latest or ''} (INR)", f.label)
        cell["eps"] = self._link(ws, r, 1, "eps_diluted", latest, "rupee")
        ws.write(r, 2, "INR", f.text)
        r += 1
        ws.write(r, 0, f"Price used ({w.price_point} price)", f.bold)
        price_src = cell[PRICE_POINTS[w.price_point]]
        if price_src:
            ws.write_formula(r, 1, f"={price_src}", f.num("rupee", bold=True), num(w.price))
            cell["price"] = xl_rowcol_to_cell(r, 1)
        else:
            ws.write(r, 1, f"input {NOT_VERIFIED}", f.missing)
            cell["price"] = None
        ws.write(r, 2, "INR", f.text)

        p, post, ofs = cell["price"], cell["post_offer_shares"], cell["offered"]
        emp, disc, eps, fv = cell["employee_reservation_shares"], cell["employee_discount"], cell["eps"], cell[
            "face_value"]
        derived = [
            ("market_cap", None, "Market capitalisation at price used", f"{post}*{p}/10^7", [post, p], "crore",
             "INR crore", "post-offer shares x price / 1 crore", (), False),
            ("offer_size", None, "Offer size, net of employee discount", f"({ofs}*{p}-{emp}*{disc})/10^7",
             [ofs, p, emp, disc], "crore", "INR crore",
             "(offer shares x price - employee shares x discount) / 1 crore", (), False),
            ("offer_pct_of_post_offer_shares", None, "Offer as % of post-offer shares", f"{ofs}/{post}",
             [ofs, post], "percent", "%", "offer shares / post-offer shares", (post,), True),
            ("pe", latest, f"P/E at price used (diluted EPS {latest})", f"{p}/{eps}", [p, eps], "multiple", "x",
             "price / diluted EPS", (eps,), False),
        ]
        for metric, period, label, expr, refs, kind, unit, how, positive, fraction in derived:
            r += 1
            ws.write(r, 0, label, f.bold if metric == "market_cap" else f.label)
            addr = self._formula(ws, r, 1, expr, refs, kind, self._cached(metric, period, fraction=fraction),
                                 positive=[x for x in positive if x])
            self.cells[(metric, period)] = (addr, self._cached(metric, period, fraction=fraction))
            ws.write(r, 2, unit, f.text)
            ws.write(r, 7, how, f.note)
        r += 1
        ws.write(r, 0, "Price as multiple of face value", f.label)
        self._formula(ws, r, 1, f"{p}/{fv}", [p, fv], "multiple",
                      num(self.facts.price / Decimal(self.sources[("face_value", None)].field.value))
                      if p and fv and self.facts.price else None, positive=[fv] if fv else [])
        ws.write(r, 2, "x", f.text)

        # Offer structure and full book
        r += 2
        ws.write(r, 0, "Offer structure and full book", f.section)
        for name, label, kind, unit in [
            ("qib_portion_pct", "QIB portion (% of the net offer)", "raw", "%"),
            ("anchor_portion_pct_of_qib", "Anchor portion (most allowed, % of QIB portion)", "raw", "%"),
            ("min_bid_lot", "Bid lot (shares)", "count", "shares"),
        ]:
            r += 1
            ws.write(r, 0, label, f.label)
            cell[name] = self._link(ws, r, 1, name, None, kind)
            ws.write(r, 2, unit, f.text)
            src = self.sources.get((name, None))
            if src and src.field.source:
                ws.write(r, 7, f"{src.field.source.file_name}, page {src.field.source.page}", f.note)
        qib, anc = cell["qib_portion_pct"], cell["anchor_portion_pct_of_qib"]
        rows_ = [
            ("net_offer_shares", "Net offer (shares)", "{ofs}-{emp}", ["ofs", "emp"], "count", "shares",
             "shares offered - employee reservation"),
            ("qib_portion_shares", "QIB portion (shares)", "{net}*{qib}/100", ["net", "qib"], "count", "shares",
             "net offer x QIB %"),
            ("anchor_portion_shares", "Anchor portion (shares, most allowed)", "{qibs}*{anc}/100", ["qibs", "anc"],
             "count", "shares", "QIB portion x anchor %; an actual anchor allocation can only be smaller"),
            ("full_book_shares", "Full book (shares)", "{net}-{ancs}", ["net", "ancs"], "count", "shares",
             "net offer - anchor portion"),
            ("full_book", "Full book at price used", "{fbs}*{p}/10^7", ["fbs", "p"], "crore", "INR crore",
             "the largest application the book takes outside the anchor round"),
        ]
        refs_: dict[str, str | None] = {"ofs": ofs, "emp": emp, "qib": qib, "anc": anc, "p": p}
        short = {"net_offer_shares": "net", "qib_portion_shares": "qibs", "anchor_portion_shares": "ancs",
                 "full_book_shares": "fbs"}
        for metric, label, expr, needs, kind, unit, how in rows_:
            r += 1
            ws.write(r, 0, label, f.bold if metric == "full_book" else f.label)
            refs = [refs_.get(n) for n in needs]
            addr = self._formula(ws, r, 1, expr.format(**{k: v or "" for k, v in refs_.items()}), refs, kind,
                                 self._cached(metric))
            if all(refs):
                self.cells[(metric, None)] = (addr, self._cached(metric))
            refs_[short.get(metric, metric)] = addr if all(refs) else None
            ws.write(r, 2, unit, f.text)
            ws.write(r, 7, how, f.note)
        self.offer_cells = {"price": p, "post": post, "fv": fv, "lot": cell["min_bid_lot"],
                            "full_book": refs_.get("full_book")}
        self.band_cells = {"floor": cell["price_band_lower"], "cap": cell["price_band_upper"], "post": post,
                           "ofs": ofs, "emp": emp, "disc": disc, "eps": eps, "fbs": refs_.get("fbs")}

        # Financials block
        r += 2
        periods = [*w.annual_periods, *[s for s in sorted(self.facts.stub_pat_crore)]]
        periods = periods or ["-"]
        ws.write(r, 0, "Financials (INR crore)", f.section)
        for j, period in enumerate(periods):
            ws.write(r, 1 + j, period, f.header)
        ws.write(r, 7, "Source", f.bold)
        r += 1
        ws.write(r, 0, "Basis", f.label)
        basis_cells: dict[str, str] = {}
        for j, period in enumerate(periods):
            bases = {fl.basis.value for fl in self.fields if fl.period == period and fl.basis.value != "n/a"}
            ws.write(r, 1 + j, bases.pop() if len(bases) == 1 else "not stated", f.text)
            basis_cells[period] = xl_rowcol_to_cell(r, 1 + j)
        line: dict[tuple[str, str], str | None] = {}
        for name, label in FINANCIAL_ROWS:
            if not any((name, p_) in self.sources for p_ in periods):
                continue
            r += 1
            ws.write(r, 0, label, f.label)
            for j, period in enumerate(periods):
                line[(name, period)] = self._link(ws, r, 1 + j, name, period, "crore")
            src = next((self.sources[(name, p_)] for p_ in periods if (name, p_) in self.sources), None)
            if src and src.field.source:
                ws.write(r, 7, f"{src.field.source.file_name}, page {src.field.source.page}", f.note)

        r += 2
        ws.write(r, 0, "Ratios (full financial years)", f.section)
        for j, period in enumerate(w.annual_periods):
            ws.write(r, 1 + j, period, f.header)
        ratios = [
            ("pat_margin", "PAT margin (PAT / revenue from operations)", "pat", "revenue_from_operations"),
            ("ebitda_margin", "EBITDA margin (EBITDA / revenue from operations)", "ebitda_reported",
             "revenue_from_operations"),
            ("ronw", "Return on net worth (PAT / total equity)", "pat", "total_equity"),
        ]
        for metric, label, top, bottom in ratios:
            r += 1
            ws.write(r, 0, label, f.label)
            for j, fy in enumerate(w.annual_periods):
                a, b = line.get((top, fy)), line.get((bottom, fy))
                cached = self._cached(metric, fy, fraction=True)
                addr = self._formula(ws, r, 1 + j, f"{a}/{b}", [a, b], "percent", cached, positive=[b] if b else [])
                self.cells[(metric, fy)] = (addr, cached)
        r += 1
        ws.write(r, 0, "Debt to equity ((long + short borrowings) / equity)", f.label)
        for j, fy in enumerate(w.annual_periods):
            lt, st, eq = (line.get((n, fy)) for n in ("long_term_borrowings", "short_term_borrowings", "total_equity"))
            cached = self._cached("debt_to_equity", fy)
            addr = self._formula(ws, r, 1 + j, f"({lt}+{st})/{eq}", [lt, st, eq], "multiple", cached,
                                 positive=[eq] if eq else [])
            self.cells[("debt_to_equity", fy)] = (addr, cached)
        for metric, name, label in (("revenue_growth", "revenue_from_operations", "Revenue growth"),
                                    ("pat_growth", "pat", "PAT growth")):
            r += 1
            ws.write(r, 0, f"{label} (on the previous year, same basis only)", f.label)
            for j, fy in enumerate(w.annual_periods):
                if j == 0:
                    ws.write(r, 1, "-", f.text)
                    continue
                prev = w.annual_periods[j - 1]
                a, b = line.get((name, fy)), line.get((name, prev))
                period = f"{prev}-{fy}"
                cached = self._cached(metric, period, fraction=True)
                if a is None or b is None:
                    ws.write(r, 1 + j, f"input {NOT_VERIFIED}", f.missing)
                    addr = xl_rowcol_to_cell(r, 1 + j)
                else:
                    ba, bb = basis_cells[fy], basis_cells[prev]
                    inner = _guard(f"({a}-{b})/{b}", [a, b], positive=[b])[1:]
                    ws.write_formula(r, 1 + j, f'=IF({ba}<>{bb},"n/c: basis differs",{inner})', f.num("percent"),
                                     cached if cached is not None else "")
                    addr = xl_rowcol_to_cell(r, 1 + j)
                self.cells[(metric, period)] = (addr, cached)

        # Document figures recomputed
        r += 2
        ws.write(r, 0, "Figures the documents print, recomputed", f.section)
        ws.write_row(r, 1, ["Recomputed", "Document", "Tolerance", "Agrees", "", "", "How it is recomputed"], f.bold)
        cap, floor = cell["price_band_upper"], cell["price_band_lower"]
        specs = [
            ("Market cap at cap price", "market_cap_at_cap_million", lambda g: f"{post}*{cap}/{g}", [post, cap]),
            ("Market cap at floor price", "market_cap_at_floor_million", lambda g: f"{post}*{floor}/{g}",
             [post, floor]),
            ("Offer size at cap price", "offer_size_at_cap_million", lambda g: f"({ofs}*{cap}-{emp}*{disc})/{g}",
             [ofs, cap, emp, disc]),
            ("P/E at cap price", "pe_diluted_at_cap", lambda g: f"{cap}/{eps}", [cap, eps]),
            ("Cap price as multiple of face value", "cap_price_times_face_value", lambda g: f"{cap}/{fv}", [cap, fv]),
        ]
        engine_checks = {c.name.lower(): c for c in w.checks}
        for name, stated_field, build, refs in specs:
            stated = self.sources.get((stated_field, None))
            if stated is None:
                continue
            r += 1
            ws.write(r, 0, name, f.label)
            g = ref("Sources", stated.row, 6) if stated.money else "1"
            check = engine_checks.get(name.lower())
            kind = "crore" if stated.money else "multiple"
            self._formula(ws, r, 1, build(g), refs, kind, num(check.computed) if check else None)
            if stated.usable or stated.field.value is not None:
                ws.write_formula(r, 2, f"={ref('Sources', stated.row, 4)}", f.num(kind, "green"),
                                 float(Decimal(stated.field.value)))
            else:
                ws.write(r, 2, NOT_VERIFIED, f.missing)
            places = max(0, -Decimal(stated.field.value).as_tuple().exponent) if stated.field.value is not None else 2
            ws.write_number(r, 3, 0.5 * 10 ** -places, f.num("raw", "blue"))
            b_, c_, d_ = (xl_rowcol_to_cell(r, k) for k in (1, 2, 3))
            agrees = ("yes" if check and check.ok else "NO") if check and check.ok is not None else "not compared"
            ws.write_formula(r, 4, f'=IF(AND(ISNUMBER({b_}),ISNUMBER({c_})),IF(ABS({b_}-{c_})<={d_},"yes","NO"),'
                                   f'"not compared")', f.status(agrees), agrees)
            self.checks_rows.append(r)
            unit = stated.field.unit or ""
            ws.write(r, 7, f"in the document's unit ({unit}); tolerance is half the last printed digit", f.note)
        ws.freeze_panes(3, 1)

    # --- Reconciliation -------------------------------------------------------------

    def write_reconciliation(self) -> None:
        ws, f = self.ws["Reconciliation"], self.f
        ws.write(0, 0, "Reconciliation: Excel formulas against the CapCheck calculation engine", f.title)
        ws.write(1, 0, "Two independent implementations of the same working. Every row should agree.", f.subtitle)
        widths = [32, 12, 12, 16, 16, 14, 10, 52, 40, 80]
        headers = ["Metric", "Period", "Unit", "Engine result", "Excel result", "Difference", "Agrees",
                   "Engine formula", "Engine exception", "Input records"]
        for c, (h, wd) in enumerate(zip(headers, widths, strict=True)):
            ws.write(4, c, h, f.header)
            ws.set_column(c, c, wd)
        r = 4
        rows: list[tuple[str, CalculatedMetric, str, str, float | str | None]] = []
        for m in self.working.metrics:
            key = (m.metric, m.period)
            if key in self.cells:
                rows.append((m.metric, m, "Working", *self.cells[key]))
        rows += [(label, m, "Valuation", addr, cached) for label, m, addr, cached in self.val_cells]
        for label, m, sheet, addr, cached in rows:
            r += 1
            fraction = m.unit == "percent"
            kind = {"INR crore": "crore", "percent": "percent", "x": "multiple"}.get(m.unit, "raw")
            ws.write(r, 0, label, f.text)
            ws.write(r, 1, m.period or "", f.text)
            ws.write(r, 2, m.unit, f.text)
            if m.result is not None:
                ws.write_number(r, 3, float(m.result / 100 if fraction else m.result), f.num(kind, "blue"))
            else:
                ws.write(r, 3, "not calculated", f.missing)
            ws.write_formula(r, 4, f"='{sheet}'!{addr}", f.num(kind, "green"), cached if cached is not None else "")
            d, e = xl_rowcol_to_cell(r, 3), xl_rowcol_to_cell(r, 4)
            ws.write_formula(r, 5, f'=IF(AND(ISNUMBER({d}),ISNUMBER({e})),{e}-{d},"")', f.num("raw"),
                             0 if m.result is not None else "")
            ws.write_formula(r, 6, f'=IF(ISNUMBER({d}),IF(ISNUMBER({e}),IF(ABS({e}-{d})<=1E-9*MAX(1,ABS({d})),'
                                   f'"yes","NO"),"NO"),IF(ISNUMBER({e}),"NO","yes"))', f.status("yes"), "yes")
            ws.write(r, 7, m.formula, f.text)
            ws.write(r, 8, m.exception or "", f.text)
            ws.write(r, 9, ", ".join(str(i) for i in m.input_record_ids), f.text)
        last = max(r, 5)
        ws.write(2, 0, "Rows that disagree", f.bold)
        ws.write_formula(2, 1, f'=COUNTIF(G6:G{last + 1},"NO")', f.num("count", bold=True), 0)
        ws.write(3, 0, "Rows compared", f.label)
        ws.write_formula(3, 1, f'=COUNTIF(A6:A{last + 1},"?*")', f.num("count"), r - 4)
        ws.freeze_panes(5, 1)

    # --- Valuation ------------------------------------------------------------------

    def write_valuation(self) -> None:
        """Multiples at both ends of the band and the peer table, as live formulas over Sources."""
        ws, f, v = self.ws["Valuation"], self.f, self.valuation
        ws.set_column(0, 0, 46)
        ws.set_column(1, 13, 14)
        ws.set_column(14, 14, 60)
        ws.write(0, 0, "Valuation: the issuer at the floor and cap prices against its listed peers", f.title)
        ws.write(1, 0, "Green cells link to the Sources sheet; black cells are formulas; blue cells are as printed. "
                       "A ratio on a loss or a zero denominator is shown as not meaningful, never as a number.",
                 f.subtitle)
        if v is None or not v.available:
            ws.write(3, 0, "No valuation inputs yet: the RHP's Basis for Offer Price has not been read.", f.missing)
            return
        latest, stub = v.latest_fy, v.stub

        def link(r: int, c: int, name: str, period: str | None, kind: str) -> str | None:
            return self._link(ws, r, c, name, period, kind)

        def source_note(r: int, name: str, period: str | None = None) -> None:
            src = self.sources.get((name, period))
            if src and src.field.source:
                ws.write(r, 14, f"{src.field.source.file_name}, page {src.field.source.page}", f.note)

        def register(label: str, m: CalculatedMetric | None, addr: str) -> None:
            if m is None:
                return
            cached: float | str | None = m.exception if m.result is None else (
                float(m.result / 100) if m.unit == "percent" else float(m.result))
            self.val_cells.append((label, m, addr, cached))

        # Inputs
        r = 3
        ws.write(r, 0, "Inputs", f.section)
        ws.write_row(r, 1, ["Value", "Unit"], f.bold)
        ws.write(r, 14, "Source", f.bold)
        cell: dict[str, str | None] = {}
        inputs = [
            ("price_band_lower", None, "Floor price (INR per share)", "rupee", "INR"),
            ("price_band_upper", None, "Cap price (INR per share)", "rupee", "INR"),
            ("post_offer_shares", None, "Post-offer equity shares", "count", "shares"),
            ("eps_diluted", latest, f"Diluted EPS {latest} (INR)", "rupee", "INR"),
            ("eps_diluted", stub, f"Diluted EPS {stub} (INR, not annualised)", "rupee", "INR"),
            ("long_term_borrowings", latest, f"Long-term borrowings {latest}", "crore", "INR crore"),
            ("short_term_borrowings", latest, f"Short-term borrowings {latest}", "crore", "INR crore"),
            ("cash_and_bank_balances", latest, f"Cash and bank balances {latest}", "crore", "INR crore"),
            ("ebitda_reported", latest, f"EBITDA {latest} (as reported)", "crore", "INR crore"),
            ("peer_average_pe", None, "Peer average P/E, as the RHP states it", "multiple", "x"),
            ("peer_pe_highest", None, "Highest peer P/E, as the RHP states it", "multiple", "x"),
            ("peer_pe_lowest", None, "Lowest peer P/E, as the RHP states it", "multiple", "x"),
        ]
        pb_cap = v.metric("pb", "cap") or v.metric("pb", "floor")
        nav_period = pb_cap.period if pb_cap else None
        if nav_period:
            inputs.insert(5, ("nav_per_share", nav_period, f"NAV per share {nav_period} (INR)", "rupee", "INR"))
        fwd = v.metric("forward_book", "cap") or v.metric("forward_book", "floor")
        eq_period = fwd.period if fwd else None
        if fwd:  # the bank's forward book: total equity, the fresh issue and the analyst's expected PAT
            inputs += [("total_equity", eq_period, f"Total equity {eq_period}", "crore", "INR crore"),
                       ("issued_capital_shares", None, "Pre-offer equity shares", "count", "shares")]
        for name, period, label, kind, unit in inputs:
            if period is None and name in ("eps_diluted",):
                continue
            r += 1
            ws.write(r, 0, label, f.label)
            cell[f"{name}|{period}"] = link(r, 1, name, period, kind)
            ws.write(r, 2, unit, f.text)
            source_note(r, name, period)
        r += 1
        ws.write(r, 0, f"Months in the stub period {stub or ''}", f.label)
        if v.stub_months:
            ws.write_number(r, 1, v.stub_months, f.num("count", "blue"))
            cell["months"] = xl_rowcol_to_cell(r, 1)
        else:
            ws.write(r, 1, "no stub period", f.missing)
            cell["months"] = None
        ws.write(r, 2, "months", f.text)
        ws.write(r, 14, "from the stub period label; the financial year ends in March", f.note)
        cell["pat_next"] = None
        if fwd:
            r += 1
            ws.write(r, 0, "Expected PAT for the next year (analyst)", f.label)
            ws.write_number(r, 1, float(fwd.inputs["expected_pat_next_fy"]), f.input("crore"))
            ws.write(r, 2, "INR crore", f.text)
            ws.write(r, 14, "an analyst's figure, typed in the inputs; never computed", f.note)
            cell["pat_next"] = xl_rowcol_to_cell(r, 1)

        # Peers
        r += 2
        ws.write(r, 0, "Peers (RHP, Basis for Offer Price)", f.section)
        heads = ["Basis", "Revenue (as printed)", "Face value", "Closing price", "P/E", "EPS basic", "EPS diluted",
                 "RoNW %", "NAV per share", "P/E recomputed", "Agrees", "Price / NAV"]
        ws.write_row(r, 1, heads, f.header)
        first_peer = r + 1
        for pr in v.peers:
            r += 1
            prefix = f"peer_{pr.index:02d}_"
            name = self.sources.get((prefix + "name", None))
            ws.write(r, 0, f"{pr.index}. {name.field.value if name and name.field.value else 'name not read'}",
                     f.label)
            basis = self.sources.get((prefix + "basis", None))
            ws.write(r, 1, str(basis.field.value) if basis and basis.field.value else "", f.text)
            cols = {}
            for c, (key, kind) in enumerate((("revenue", "rupee"), ("face_value", "rupee"), ("price", "rupee"),
                                             ("pe", "multiple"), ("eps_basic", "rupee"), ("eps_diluted", "rupee"),
                                             ("ronw", "raw"), ("nav", "rupee")), start=2):
                src = self.sources.get((prefix + key, None))
                if src is not None and src.field.value is None and src.field.status is ValidationStatus.MISSING:
                    ws.write(r, c, "NA in RHP", f.missing)
                    cols[key] = None
                else:
                    cols[key] = link(r, c, prefix + key, None, kind)
            price, eps, pe, nav = cols["price"], cols["eps_diluted"], cols["pe"], cols["nav"]
            self._formula(ws, r, 10, f"{price}/{eps}", [price, eps], "multiple",
                          float(Decimal(self.sources[(prefix + "price", None)].field.value)
                                / Decimal(self.sources[(prefix + "eps_diluted", None)].field.value))
                          if price and eps else None, positive=[eps] if eps else [])
            k_, j_ = xl_rowcol_to_cell(r, 10), xl_rowcol_to_cell(r, 5)  # recomputed vs printed P/E
            agrees = "yes" if price and eps and pe else "not compared"
            ws.write_formula(r, 11, f'=IF(AND(ISNUMBER({k_}),ISNUMBER({j_})),IF(ABS({k_}-{j_})<=0.005,"yes","NO"),'
                                    f'"not compared")', f.status("yes"), agrees)
            addr = self._formula(ws, r, 12, f"{price}/{nav}", [price, nav], "multiple",
                                 float(pr.pb.result) if pr.pb and pr.pb.result is not None else None,
                                 positive=[nav] if nav else [])
            if pr.pb is not None:
                register(f"{prefix}pb", pr.pb, addr)
            source_note(r, prefix + "pe")
        last_peer = r
        pe_col = f"{xl_rowcol_to_cell(first_peer, 5)}:{xl_rowcol_to_cell(last_peer, 5)}"
        pb_col = f"{xl_rowcol_to_cell(first_peer, 12)}:{xl_rowcol_to_cell(last_peer, 12)}"

        def median(rng: str) -> str:
            n = f"COUNT({rng})"
            return (f'IF({n}=0,"no peer values",IF(MOD({n},2)=1,SMALL({rng},({n}+1)/2),'
                    f"(SMALL({rng},{n}/2)+SMALL({rng},{n}/2+1))/2))")

        stats = [
            ("peer_median_pe", "Peer median P/E", median(pe_col), "multiple", None),
            ("peer_mean_pe", "Peer average P/E, recalculated",
             f'IF(COUNT({pe_col})=0,"no peer values",AVERAGE({pe_col}))', "multiple", "peer_average_pe"),
            ("peer_max_pe", "Highest peer P/E, recalculated", f'IF(COUNT({pe_col})=0,"no peer values",MAX({pe_col}))',
             "multiple", "peer_pe_highest"),
            ("peer_min_pe", "Lowest peer P/E, recalculated", f'IF(COUNT({pe_col})=0,"no peer values",MIN({pe_col}))',
             "multiple", "peer_pe_lowest"),
            ("peer_median_pb", "Peer median price / NAV", median(pb_col), "multiple", None),
        ]
        for metric, label, expr, kind, stated in stats:
            r += 1
            ws.write(r, 0, label, f.label)
            m = v.metric(metric)
            cached = float(m.result) if m and m.result is not None else None
            ws.write_formula(r, 1, f"={expr}", f.num(kind), cached if cached is not None else "")
            cell[metric] = xl_rowcol_to_cell(r, 1)
            if m is not None:
                register(metric, m, cell[metric])
            if stated:
                st = cell.get(f"{stated}|None")
                ws.write(r, 2, "stated in the RHP:", f.note)
                if st:
                    ws.write_formula(r, 3, f"={st}", f.num(kind, "green"))
                    a_, b_ = cell[metric], xl_rowcol_to_cell(r, 3)
                    ws.write_formula(r, 4, f'=IF(AND(ISNUMBER({a_}),ISNUMBER({b_})),'
                                            f'IF(ABS({a_}-{b_})<=0.005,"yes","NO"),"not compared")', f.status("yes"),
                                     "yes")
                else:
                    ws.write(r, 3, NOT_VERIFIED, f.missing)
            ws.write(r, 14, "from the peer rows above; the engine uses only verified peer values", f.note)

        # Annualised EPS and CAGR (price-independent)
        r += 2
        ws.write(r, 0, "Growth and annualised earnings", f.section)
        eps_stub, months = cell.get(f"eps_diluted|{stub}"), cell.get("months")
        r += 1
        ws.write(r, 0, f"Diluted EPS {stub or 'stub'} annualised (x 12 / months)", f.label)
        ann = v.metric("eps_annualised")
        addr = self._formula(ws, r, 1, f"{eps_stub}*12/{months}", [eps_stub, months], "rupee",
                             float(ann.result) if ann and ann.result is not None else None,
                             positive=[months] if months else [])
        cell["eps_annualised"] = addr if eps_stub and months else None
        ws.write(r, 2, "INR", f.text)
        register("eps_annualised", ann, addr)
        span = v.cagr_span
        if span:
            start, end = span.split("-", 1)
            years = int(end[2:]) - int(start[2:])
            ws.write(r + 1, 14, f"CAGR over {span}: {years} year{'s' if years != 1 else ''} on the same basis", f.note)
            for metric, name, label in (("revenue_cagr", "revenue_from_operations", "Revenue CAGR"),
                                        ("ebitda_cagr", "ebitda_reported", "EBITDA CAGR"),
                                        ("pat_cagr", "pat", "PAT CAGR")):
                r += 1
                ws.write(r, 0, f"{label} {span}", f.label)
                a = link(r, 3, name, start, "crore")
                b = link(r, 4, name, end, "crore")
                ws.write(r, 2, "%", f.text)
                m = v.metric(metric)
                cached = m.exception if m and m.result is None else (float(m.result / 100) if m else None)
                addr = self._formula(ws, r, 1, f"(({b}/{a})^(1/{years})-1)", [a, b], "percent", cached,
                                     positive=[a, b] if a and b else [])
                register(metric, m, addr)
        else:
            r += 1
            ws.write(r, 0, "CAGR", f.label)
            ws.write(r, 1, "n/c: fewer than two full years on one basis", f.missing)

        # At the floor and at the cap
        r += 2
        ws.write(r, 0, "At the floor and at the cap", f.section)
        ws.write_row(r, 1, ["Floor", "Cap", "Unit"], f.header)
        post, eps_l = cell.get("post_offer_shares|None"), cell.get(f"eps_diluted|{latest}")
        nav = cell.get(f"nav_per_share|{nav_period}") if nav_period else None
        lt, st_, cash = (cell.get(f"{n}|{latest}") for n in ("long_term_borrowings", "short_term_borrowings",
                                                             "cash_and_bank_balances"))
        ebitda = cell.get(f"ebitda_reported|{latest}")
        med, avg = cell.get("peer_median_pe"), cell.get("peer_average_pe|None")
        ann_c = cell.get("eps_annualised")
        rows_ = [
            ("market_cap", "Market capitalisation (INR crore)", "{p}*{post}/10^7", ["p", "post"], "crore", ()),
            ("pe", f"P/E on {latest} diluted EPS", "{p}/{eps}", ["p", "eps"], "multiple", ("eps",)),
            ("pe_annualised", f"P/E on annualised {stub} EPS", "{p}/{ann}", ["p", "ann"], "multiple", ("ann",)),
            ("pb", f"Price to book (NAV {nav_period})", "{p}/{nav}", ["p", "nav"], "multiple", ("nav",)),
            ("ev", "Enterprise value (INR crore)", "{mcap}+{lt}+{st}-{cash}", ["mcap", "lt", "st", "cash"], "crore",
             ()),
            ("ev_ebitda", f"EV / EBITDA {latest}", "{ev}/{ebitda}", ["ev", "ebitda"], "multiple", ("ebitda",)),
            ("forward_book", f"Forward book (equity {eq_period} + fresh issue + expected PAT)",
             "{eq}+({post}-{pre})*{p}/10^7+{pat}", ["eq", "post", "pre", "p", "pat"], "crore", ()),
            ("pb_forward", "Price to forward book", "{mcap}/{fb}", ["mcap", "fb"], "multiple", ("fb",)),
            ("pe_vs_peer_median", "P/E premium (discount) to the peer median", "({pe}/{med}-1)", ["pe", "med"],
             "percent", ("med",)),
            ("pe_vs_peer_average", "P/E premium (discount) to the RHP's peer average", "({pe}/{avg}-1)",
             ["pe", "avg"], "percent", ("avg",)),
        ]
        if not fwd:
            rows_ = [x for x in rows_ if x[0] not in ("forward_book", "pb_forward")]
        for metric, label, expr, needs, kind, positive in rows_:
            r += 1
            ws.write(r, 0, label, f.label)
            ws.write(r, 3, {"crore": "INR crore", "multiple": "x", "percent": "%"}[kind], f.text)
            for c, point in ((1, "floor"), (2, "cap")):
                refs_: dict[str, str | None] = {
                    "p": cell.get(f"{PRICE_POINTS[point]}|None"), "post": post, "eps": eps_l, "ann": ann_c, "nav": nav,
                    "lt": lt, "st": st_, "cash": cash, "ebitda": ebitda, "med": med, "avg": avg,
                    "mcap": cell.get(f"market_cap@{point}"), "ev": cell.get(f"ev@{point}"),
                    "pe": cell.get(f"pe@{point}"), "eq": cell.get(f"total_equity|{eq_period}"),
                    "pre": cell.get("issued_capital_shares|None"), "pat": cell.get("pat_next"),
                    "fb": cell.get(f"forward_book@{point}")}
                refs = [refs_.get(n) for n in needs]
                m = v.metric(metric, point)
                cached = (None if m is None else m.exception if m.result is None else
                          float(m.result / 100) if m.unit == "percent" else float(m.result))
                if metric in ("pe_annualised", "ev_ebitda") and all(refs):
                    d = refs_[positive[0]]
                    inner = _guard(expr.format(**{k: x or "" for k, x in refs_.items()}), [x for x in refs if x])[1:]
                    ws.write_formula(r, c, f'=IF(ISNUMBER({d}),IF({d}<=0,"n/m: not positive",{inner}),{inner})',
                                     f.num(kind), cached if cached is not None else "")
                    addr = xl_rowcol_to_cell(r, c)
                else:
                    addr = self._formula(ws, r, c, expr.format(**{k: x or "" for k, x in refs_.items()}), refs, kind,
                                         cached, positive=[refs_[n] for n in positive if refs_.get(n)])
                cell[f"{metric}@{point}"] = addr if all(refs) else None
                register(f"{metric} ({point} price)", m, addr)
            ws.write(r, 14, METRICS_WORDS.get(metric, ""), f.note)
        ws.freeze_panes(3, 1)

    # --- Policy ---------------------------------------------------------------------

    def write_policy(self) -> None:
        ws, f, res, facts = self.ws["Policy"], self.f, self.result, self.facts
        ws.write(0, 0, "Investment policy checks", f.title)
        state = (f"confirmed by {self.policy.confirmed_by}" if self.policy.confirmed
                 else "DRAFT: rules not yet confirmed by a checker")
        ws.write(1, 0, f"Policy {self.policy.version}; {state}", f.subtitle)
        ws.write(2, 0, "Conclusion", f.bold)
        ws.write(2, 1, res.conclusion, f.status("fail" if "breach" in res.conclusion else "manual_review"))
        ws.set_column(0, 0, 34)
        ws.set_column(1, 1, 44)
        ws.set_column(2, 9, 16)
        ws.set_column(10, 10, 60)

        ws.write(4, 0, "Inputs typed by the analyst (not in the offer documents)", f.section)
        inputs = [("Credit rating", facts.rating, "raw"), ("Rating outlook", facts.rating_outlook, "raw"),
                  ("Free float after the offer (%)", facts.free_float_pct, "raw"),
                  ("Bank's existing shares (exposure book)", facts.bank_existing_shares, "count"),
                  ("Proposed allotment (INR crore)", facts.proposed_allotment_crore, "crore"),
                  ("Group exposure (INR crore, exposure book)", facts.group_existing_exposure_crore, "crore"),
                  ("Acquisition price (INR)", facts.acquisition_price, "rupee"),
                  ("Current price (INR)", facts.current_price, "rupee")]
        input_cell: dict[str, str] = {}
        for i, (label, value, kind) in enumerate(inputs):
            r = 5 + i
            ws.write(r, 0, label, f.label)
            if isinstance(value, Decimal):
                ws.write_number(r, 1, float(value), f.input(kind))
            else:
                ws.write(r, 1, value or "", f.input())
            input_cell[label] = xl_rowcol_to_cell(r, 1)

        top = 5 + len(inputs) + 1
        headers = ["Rule", "Description", "Clause", "Threshold", "Limit", "Actual (engine)", "Status (engine)",
                   "Live check", "Headroom (INR crore)", "Binding", "Reason"]
        for c, h in enumerate(headers):
            ws.write(top, c, h, f.header)
        mcap = self.cells.get(("market_cap", None), (None, None))[0]
        pat_cells = [self.cells.get(("pat_margin", fy)) for fy in self.working.annual_periods]
        params = {r_["id"]: r_.get("params", {}) for r_ in self.policy.rules}
        for i, t in enumerate(res.tests):
            r = top + 1 + i
            ws.write(r, 0, t.rule_id, f.text)
            ws.write(r, 1, t.description, f.wrap)
            ws.write(r, 2, t.clause, f.text)
            ws.write(r, 3, t.threshold, f.wrap)
            ws.write(r, 5, t.actual or "", f.wrap)
            ws.write(r, 6, t.status.value, f.status(t.status.value))
            p = params.get(t.rule_id, {})
            limit = xl_rowcol_to_cell(r, 4)
            live = None
            if t.rule_id == "min_market_cap" and "min" in p:
                ws.write_number(r, 4, float(Decimal(p["min"])), f.num("crore", "blue"))
                if mcap:
                    m_ = f"'Working'!{mcap}"
                    live = f'=IF(ISNUMBER({m_}),IF({m_}>={limit},"pass","fail"),"manual_review")'
            elif t.rule_id == "min_free_float" and "min" in p:
                ws.write_number(r, 4, float(Decimal(p["min"])), f.num("raw", "blue"))
                c_ = input_cell["Free float after the offer (%)"]
                live = f'=IF(ISNUMBER({c_}),IF({c_}>={limit},"pass","fail"),"manual_review")'
            elif t.rule_id == "profitability_3y" and pat_cells:
                years = int(p.get("years", 3))
                pats = [self.sources.get(("pat", fy)) for fy in self.working.annual_periods[-years:]]
                stubs = [self.sources.get(("pat", s)) for s in sorted(self.facts.stub_pat_crore)]
                if len(pats) == years and all(s and s.usable for s in pats):
                    refs = ",".join(s.value_ref(crore=True) for s in pats)
                    stub = ",".join(s.value_ref(crore=True) for s in stubs if s and s.usable)
                    tail = f'IF(MIN({stub})<0,"conditional","pass")' if stub else '"pass"'
                    live = f'=IF(COUNT({refs})={years},IF(MIN({refs})>0,{tail},"fail"),"manual_review")'
            if live:
                ws.write_formula(r, 7, live, f.status(t.status.value), t.status.value)
            else:
                ws.write(r, 7, "engine only", f.note)
            if t.headroom_crore is not None:
                ws.write_number(r, 8, float(t.headroom_crore), f.num("crore"))
            ws.write(r, 9, "binding" if t.binding else "", f.text)
            ws.write(r, 10, t.reason, f.wrap)
        ws.write(top + len(res.tests) + 2, 0, "Headroom is a formula on the bank's limits, not a bid suggestion.",
                 f.note)

    # --- Price band -------------------------------------------------------------------

    def write_price_band(self) -> None:
        """Each price-dependent figure at the floor and the cap, as live formulas on the Working
        sheet's verified inputs, checked against the engine; then the figures documents print."""
        ws, f, band = self.ws["Price band"], self.f, self.band
        ws.set_column(0, 0, 44)
        ws.set_column(1, 6, 16)
        ws.set_column(7, 7, 60)
        ws.write(0, 0, "Price band: every price-based figure at both ends", f.title)
        ws.write(1, 0, "The decision uses the upper band (cap). Sources often publish at the lower band (floor); "
                       "both ends are calculated here from the same verified inputs.", f.subtitle)
        c = {k: (f"'Working'!{v}" if v else None) for k, v in self.band_cells.items()}
        if band is None:
            ws.write(3, 0, "Price band not calculated.", f.note)
            return
        ws.write(3, 0, "Lower band, floor (INR per share)", f.label)
        ws.write(4, 0, "Upper band, cap (INR per share): used", f.bold)
        ends = {}
        for r, key, value in ((3, "floor", band.floor_price), (4, "cap", band.cap_price)):
            if c[key]:
                ws.write_formula(r, 1, f"={c[key]}", f.num("rupee", "green"), num(value))
                ends[key] = xl_rowcol_to_cell(r, 1)
            else:
                ws.write(r, 1, f"input {NOT_VERIFIED}", f.missing)
                ends[key] = None
        ws.write(5, 0, "Band width (%)", f.label)
        self._formula(ws, 5, 1, f"({ends['cap']}-{ends['floor']})/{ends['floor']}", [ends["cap"], ends["floor"]],
                      "percent", float(band.width_pct / 100) if band.width_pct is not None else None,
                      positive=[ends["floor"]] if ends["floor"] else [])

        templates = {
            "market_cap": ("{post}*{P}/10^7", ["post"], "crore", "post-offer shares x price / 1 crore"),
            "offer_size": ("({ofs}*{P}-{emp}*{disc})/10^7", ["ofs", "emp", "disc"], "crore",
                           "(offer shares x price - employee shares x discount) / 1 crore"),
            "pe": ("{P}/{eps}", ["eps"], "multiple", "price / diluted EPS"),
            "full_book": ("{fbs}*{P}/10^7", ["fbs"], "crore", "full book shares x price / 1 crore"),
        }
        top = 7
        headers = ["Figure", "Lower band", "Upper band (used)", "Change", "Engine: lower", "Engine: upper", "Agrees",
                   "How it is calculated"]
        for j, h in enumerate(headers):
            ws.write(top, j, h, f.header)
        r = top
        for row in band.rows:
            r += 1
            label = METRIC_LABELS.get(row.metric, row.metric.replace("_", " ").capitalize())
            ws.write(r, 0, f"{label}{' ' + row.period if row.period else ''} ({row.unit})", f.label)
            t = templates.get(row.metric)
            kind = t[2] if t else "raw"
            live = {}
            for col, end, engine in ((1, "floor", row.floor), (2, "cap", row.cap)):
                if t is None:
                    ws.write(r, col, num(engine) if engine is not None else "", f.num(kind))
                    live[end] = None
                    continue
                refs = {k: c.get(k) for k in t[1]}
                expr = t[0].format(P=ends[end] or "", **{k: v or "" for k, v in refs.items()})
                live[end] = self._formula(ws, r, col, expr, [ends[end], *refs.values()], kind,
                                          num(engine) if engine is not None else None,
                                          positive=[x for x in (refs.get("eps"),) if x])
            if live.get("floor") and live.get("cap") and row.floor is not None and row.cap is not None:
                lo, hi = live["floor"], live["cap"]
                ws.write_formula(r, 3, f"=IF(AND(ISNUMBER({lo}),ISNUMBER({hi}),{lo}<>0),({hi}-{lo})/{lo},\"\")",
                                 f.num("percent"), float(row.change_pct / 100) if row.change_pct is not None else "")
            for col, engine in ((4, row.floor), (5, row.cap)):
                if engine is not None:
                    ws.write_number(r, col, float(engine), f.num(kind, "blue"))
            if t is not None:
                checks = []
                pairs = ((live.get("floor"), xl_rowcol_to_cell(r, 4)), (live.get("cap"), xl_rowcol_to_cell(r, 5)))
                for lv, ev in pairs:
                    if lv:
                        checks.append(f"IF(ISNUMBER({ev}),IF(ISNUMBER({lv}),ABS({lv}-{ev})<=1E-9*MAX(1,ABS({ev})),"
                                      f"FALSE),NOT(ISNUMBER({lv})))")
                if checks:
                    ws.write_formula(r, 6, f'=IF(AND({",".join(checks)}),"yes","NO")', f.status("yes"), "yes")
            ws.write(r, 7, t[3] if t else row.formula, f.note)

        r += 2
        ws.write(r, 0, "Figures the documents print at one end of the band", f.section)
        r += 1
        for j, h in enumerate(["Figure", "End", "Printed", "Unit", "Recomputed (same unit)", "Agrees", "", "Source"]):
            ws.write(r, j, h, f.header)
        any_printed = False
        for row in band.rows:
            for pr in row.printed:
                any_printed = True
                r += 1
                label = METRIC_LABELS.get(row.metric, row.metric.replace("_", " ").capitalize())
                ws.write(r, 0, label, f.label)
                ws.write(r, 1, "lower band" if pr.end == "floor" else "upper band", f.text)
                ws.write(r, 2, num(pr.stated) if pr.stated is not None else "", f.num("raw", "blue"))
                ws.write(r, 3, pr.unit, f.text)
                ws.write(r, 4, num(pr.computed) if pr.computed is not None else "", f.num("raw"))
                status = "" if pr.ok is None else ("yes" if pr.ok else "NO")
                ws.write(r, 5, status, f.status(status or "manual_review"))
                ws.write(r, 7, f"{pr.file_name or 'document'}, page {pr.page or '?'}"
                               f"{'' if pr.ok is not False else '; ' + pr.note}", f.note)
        if not any_printed:
            ws.write(r + 1, 0, "No document prints these figures at a named end of the band.", f.note)

    # --- Allotment and limits ----------------------------------------------------------

    def _write_subscription(self, ws, r: int, sub) -> int:
        """The book as the NSE bid details page showed it, with times recomputed live."""
        f = self.f
        ws.write(r, 0, "Subscription so far (NSE bid details)", f.section)
        ws.write(r + 1, 0, f"As of {sub.as_of or 'time not stated'} ({sub.as_of_basis or 'no time stamp'}); "
                           f"{sub.file_name or ''}. It changes until the issue closes: upload a newer copy to update.",
                 f.note)
        for c, h in enumerate(["Category", "Shares offered", "Shares bid for", "Times (printed)",
                               "Times (bid / offered)", "Agrees", "Confirmed", "Page"]):
            ws.write(r + 2, c, h, f.header)
        for i, cat in enumerate(sub.categories):
            row = r + 3 + i
            ws.write(row, 0, cat.category, f.text)
            for col, v in ((1, cat.offered_shares), (2, cat.bid_shares)):
                if v is None:
                    ws.write(row, col, "not read", f.missing)
                else:
                    ws.write_number(row, col, float(v), f.num("count", "blue"))
            if cat.times is None:
                ws.write(row, 3, "not read", f.missing)
            else:
                ws.write_number(row, 3, float(cat.times), f.num("raw", "blue"))
            b, o, t, x = (xl_rowcol_to_cell(row, c) for c in (2, 1, 3, 4))
            live = (cat.bid_shares / cat.offered_shares if cat.bid_shares is not None and cat.offered_shares
                    else None)
            ws.write_formula(row, 4, _guard(f"{b}/{o}", [b, o], positive=[o]), f.num("raw"), num(live))
            agrees = ("" if live is None or cat.times is None
                      else ("yes" if abs(live.quantize(Decimal("0.01")) - cat.times) <= Decimal("0.01") else "NO"))
            ws.write_formula(row, 5, f'=IF(AND(ISNUMBER({x}),ISNUMBER({t})),IF(ABS(ROUND({x},2)-{t})<=0.01,'
                                     f'"yes","NO"),"")', f.status(agrees or "manual_review"), agrees)
            ws.write(row, 6, "yes" if cat.confirmed else "awaiting review",
                     f.status("yes" if cat.confirmed else "manual_review"))
            ws.write(row, 7, cat.source.page if cat.source else "", f.text)
        return r + 3 + len(sub.categories)

    def write_allotment(self) -> None:
        ws, f, plan = self.ws["Allotment"], self.f, self.allotment
        ws.set_column(0, 0, 40)
        ws.set_column(1, 12, 15)
        ws.set_column(13, 13, 15)
        ws.write(0, 0, "Application, expected allotment and exposure limits", f.title)
        ws.write(1, 0, "Yellow cells are analyst inputs. Oversubscription multiples are scenarios, not forecasts. "
                       "Nothing here suggests an amount to apply for.", f.subtitle)
        oc = {k: (f"'Working'!{v}" if v else None) for k, v in self.offer_cells.items()}

        def link(r: int, label: str, target: str | None, kind: str, cached: Decimal | None) -> str | None:
            ws.write(r, 0, label, f.label)
            if target is None:
                ws.write(r, 1, f"input {NOT_VERIFIED}", f.missing)
                return None
            ws.write_formula(r, 1, f"={target}", f.num(kind, "green"), num(cached))
            return xl_rowcol_to_cell(r, 1)

        def inp(r: int, label: str, value: Decimal | None, kind: str) -> str:
            ws.write(r, 0, label, f.label)
            if value is None:
                ws.write_blank(r, 1, None, f.input(kind))
            else:
                ws.write_number(r, 1, float(value), f.input(kind))
            return xl_rowcol_to_cell(r, 1)

        def const(r: int, label: str, value: Decimal | None, kind: str, note: str) -> str | None:
            ws.write(r, 0, label, f.label)
            ws.write(r, 7, note, f.note)
            if value is None:
                ws.write(r, 1, "not in policy", f.missing)
                return None
            ws.write_number(r, 1, float(value), f.num(kind, "blue"))
            return xl_rowcol_to_cell(r, 1)

        def calc(r: int, label: str, expr: str, refs: Sequence[str | None], kind: str, cached: Any,
                 note: str = "", positive: Sequence[str] = ()) -> str | None:
            ws.write(r, 0, label, f.label)
            ws.write(r, 7, note, f.note)
            if any(x is None for x in refs):
                ws.write(r, 1, f"input {NOT_VERIFIED}", f.missing)
                return None
            ws.write_formula(r, 1, _guard(expr, refs, positive=positive), f.num(kind),
                             "" if cached is None else cached)
            return xl_rowcol_to_cell(r, 1)

        fb_metric = next((m for m in self.working.metrics if m.metric == "full_book"), None)
        w_in = self.working.inputs
        ws.write(3, 0, "Application", f.section)
        app = inp(4, "Application (INR crore)", plan.application_crore if plan else None, "crore")
        fb = link(5, "Full book (INR crore)", oc.get("full_book"), "crore", fb_metric.result if fb_metric else None)
        ws.write(6, 0, "Within the full book?", f.label)
        if fb:
            within = "" if not plan or plan.within_full_book is None else ("yes" if plan.within_full_book else "NO")
            ws.write_formula(6, 1, f'=IF(AND(ISNUMBER({app}),ISNUMBER({fb})),IF({app}<={fb},"yes","NO"),"")',
                             f.status(within or "manual_review"), within)
        price = link(7, "Price used (INR per share)", oc.get("price"), "rupee", self.facts.price)
        lot = link(8, "Bid lot (shares)", oc.get("lot"), "count", w_in["min_bid_lot"].value
                   if w_in.get("min_bid_lot") else None)
        fv = link(9, "Face value (INR per share)", oc.get("fv"), "rupee",
                  w_in["face_value"].value if w_in.get("face_value") else None)
        post = link(10, "Post-offer shares", oc.get("post"), "count", self.facts.post_issue_shares)
        existing = inp(11, "Bank's existing shares (exposure book)", self.facts.bank_existing_shares, "count")
        hold = const(12, "Holding limit (% of post-issue shares)", plan.holding_limit_pct if plan else None, "raw",
                     "from the policy rules")
        calc(13, "Holding limit (shares)", f"{post}*{hold}/100", [post, hold], "count",
             num(plan.holding_limit_shares) if plan else None)
        sl = const(14, "Stop-loss (% below the issue price)", plan.stop_loss_pct if plan else None, "raw",
                   "from the policy rules")
        slps = calc(15, "Stop-loss per share (INR)", f"{price}*{sl}/100", [price, sl], "rupee",
                    num(plan.stop_loss_per_share) if plan else None, "price x stop-loss %")
        calc(16, "Stop-loss trigger price (INR)", f"{price}-{slps}", [price, slps], "rupee",
             num(plan.stop_loss_trigger_price) if plan else None, "price - stop-loss per share")

        # Statutory limit: the lesser of 30% of the company's paid-up capital and 30% of the bank's
        # paid-up capital and reserves, both at paid-up (face) value.
        book = self.limits_book
        paid_up = calc(17, "Company paid-up capital, post-issue (INR crore)", f"{post}*{fv}/10^7", [post, fv],
                       "crore", num(plan.company_paid_up_crore) if plan else None, "post-offer shares x face value")
        bank_cr = inp(18, "Bank's paid-up capital and reserves (INR crore)",
                      book.capital_and_reserves_crore if book else None, "crore")
        stat_pct = const(19, "Statutory holding limit (%)", plan.statutory_limit_pct if plan else None, "raw",
                         plan.statutory_clause if plan else "")
        ws.write(20, 0, "Statutory holding limit (INR crore, paid-up value)", f.label)
        ws.write(20, 7, "the lesser of 30% of the company's paid-up capital and 30% of the bank's "
                        "paid-up capital and reserves", f.note)
        stat = None
        if paid_up and stat_pct:
            ws.write_formula(20, 1, f"=IF(ISNUMBER({bank_cr}),MIN({paid_up},{bank_cr}),{paid_up})*{stat_pct}/100",
                             f.num("crore"), num(plan.statutory_limit_crore) if plan and plan.statutory_limit_crore
                             is not None else "")
            stat = xl_rowcol_to_cell(20, 1)
        else:
            ws.write(20, 1, f"input {NOT_VERIFIED}", f.missing)
        cof_pct = inp(21, "Cost of funds (% a year)", plan.cost_of_funds_pct if plan else None, "raw")
        days = inp(22, "Days the bid money is blocked (issue close to refund)", plan.days_blocked if plan else None,
                   "count")
        ws.write(23, 0, "Cost of funds while blocked (INR crore)", f.label)
        ws.write(23, 7, "application x rate x days / 365", f.note)
        ws.write_formula(23, 1, f'=IF(AND(ISNUMBER({app}),ISNUMBER({cof_pct}),ISNUMBER({days})),'
                                f'{app}*{cof_pct}/100*{days}/365,"")', f.num("crore"),
                         num(plan.cost_of_funds_crore) if plan and plan.cost_of_funds_crore is not None else "")

        top = 25
        ws.write(top, 0, "Expected allotment by QIB oversubscription", f.section)
        headers = ["Times subscribed", "Expected allotment (INR cr)", "Lots (whole)", "Shares", "Value (INR cr)",
                   "Face value (INR lakh)", "% of post-issue", "Holding with existing", "Below holding limit?",
                   "Engine value (INR cr)", "Agrees", "Paid-up value with existing (INR cr)",
                   "Within statutory limit?"]
        for c, h in enumerate(headers):
            ws.write(top + 1, c, h, f.header)
        scen = {s.times: s for s in (plan.scenarios if plan else [])}
        sub = plan.subscription if plan else None
        rows = [(Decimal(t), scen.get(Decimal(t)), None) for t in self.times]
        if plan and plan.actual:
            label = (f"actual QIB subscription, as of {sub.as_of or 'time not stated'} "
                     f"({sub.file_name or 'NSE bid details'})" if sub else "actual QIB subscription")
            rows.append((plan.actual.times, plan.actual, label))
        ws.write(top + 1, 13, "Row", f.header)
        for i, (t, s_, actual_label) in enumerate(rows):
            r = top + 2 + i
            if actual_label:  # from the NSE page, not an input
                ws.write_number(r, 0, float(t), f.num("raw", "green"))
                ws.write(r, 13, actual_label, f.note)
            else:
                ws.write_number(r, 0, float(t), f.input("raw"))
                ws.write(r, 13, "scenario", f.note)
            a0 = xl_rowcol_to_cell(r, 0)
            cells = [xl_rowcol_to_cell(r, c) for c in range(13)]
            if None in (price, lot, post):
                ws.write(r, 1, f"input {NOT_VERIFIED}", f.missing)
                continue
            ws.write_formula(r, 1, _guard(f"{app}/MAX({a0},1)", [app, a0], positive=[a0]), f.num("crore"),
                             num(s_.expected_allotment_crore) if s_ else "")
            ws.write_formula(r, 2, _guard(f"ROUNDDOWN({cells[1]}*10^7/{price}/{lot},0)", [cells[1], price, lot],
                                          positive=[price, lot]), f.num("count"), num(s_.lots) if s_ else "")
            ws.write_formula(r, 3, _guard(f"{cells[2]}*{lot}", [cells[2], lot]), f.num("count"),
                             num(s_.shares) if s_ else "")
            ws.write_formula(r, 4, _guard(f"{cells[3]}*{price}/10^7", [cells[3], price]), f.num("crore"),
                             num(s_.value_crore) if s_ else "")
            if fv:
                ws.write_formula(r, 5, _guard(f"{cells[3]}*{fv}/10^5", [cells[3], fv]), f.num("rupee"),
                                 num(s_.face_value_lakh) if s_ else "")
            ws.write_formula(r, 6, _guard(f"{cells[3]}/{post}", [cells[3], post], positive=[post]),
                             f.num("percent"), float(s_.pct_of_post_issue / 100) if s_ and s_.pct_of_post_issue
                             is not None else "")
            ws.write_formula(r, 7, _guard(f"({existing}+{cells[3]})/{post}", [existing, cells[3], post],
                                          positive=[post]), f.num("percent"),
                             float(s_.holding_pct / 100) if s_ and s_.holding_pct is not None else "")
            ok = "" if not s_ or s_.holding_ok is None else ("yes" if s_.holding_ok else "NO")
            if hold:
                ws.write_formula(r, 8, f'=IF(ISNUMBER({cells[7]}),IF({cells[7]}<{hold}/100,"yes","NO"),"")',
                                 f.status(ok or "manual_review"), ok)
            if s_ and s_.value_crore is not None:
                ws.write_number(r, 9, float(s_.value_crore), f.num("crore", "blue"))
            e, x = cells[9], cells[4]
            ws.write_formula(r, 10, f'=IF(ISNUMBER({e}),IF(ISNUMBER({x}),IF(ABS({x}-{e})<=1E-9*MAX(1,ABS({e})),'
                                    f'"yes","NO"),"NO"),IF(ISNUMBER({x}),"NO","yes"))', f.status("yes"), "yes")
            if fv:
                ws.write_formula(r, 11, _guard(f"({existing}+{cells[3]})*{fv}/10^7", [existing, cells[3], fv]),
                                 f.num("crore"), num(s_.paid_up_value_crore) if s_ and s_.paid_up_value_crore
                                 is not None else "")
            if stat:
                st = "" if not s_ or s_.statutory_ok is None else ("yes" if s_.statutory_ok else "NO")
                ws.write_formula(r, 12, f'=IF(ISNUMBER({cells[11]}),IF({cells[11]}<={stat},"yes","NO"),"")',
                                 f.status(st or "manual_review"), st)
        r = top + 2 + len(rows)
        ws.write(r, 0, "The policy's holding and group-exposure checks use the largest expected allotment "
                       "(the lowest multiple, the actual subscription included) unless the analyst types an "
                       "allotment. A book under 1x allots the application in full.", f.note)
        if sub:
            r = self._write_subscription(ws, r + 2, sub)

        r += 2
        ws.write(r, 0, "Exposure limits (the bank's limits book)", f.section)
        ws.write(r + 1, 0, f"As of {book.as_of or 'date not stated'}; {book.source or 'source not stated'}"
                 if book else "No limits book entered: add it in the analyst inputs.", f.note)
        bases = {}
        for j, (key, label) in enumerate([("net_worth", "Net worth (INR crore)"),
                                           ("capital_and_reserves", "Paid-up capital and reserves (INR crore)"),
                                           ("capital_funds", "Capital funds, Tier I + II (INR crore)")]):
            if key == "capital_and_reserves":  # one input cell, used by the statutory limit above too
                ws.write(r + 2 + j, 0, label, f.label)
                ws.write_formula(r + 2 + j, 1, f'=IF(ISNUMBER({bank_cr}),{bank_cr},"")', f.num("crore", "green"),
                                 num(book.capital_and_reserves_crore) if book and book.capital_and_reserves_crore
                                 is not None else "")
                bases[key] = xl_rowcol_to_cell(r + 2 + j, 1)
                continue
            bases[key] = inp(r + 2 + j, label, getattr(book, f"{key}_crore") if book else None, "crore")
        # The regulatory capital-market limits in the policy file are a percentage of Tier 1 capital,
        # an analyst input rather than a limits-book figure.
        tier1 = next((x.base_crore for x in self.limits if x.basis == "Tier 1 capital"), None)
        bases["tier1"] = inp(r + 5, "Tier 1 capital (INR crore)", tier1, "crore")
        top = r + 7
        headers = ["Limit", "Kind", "Applies to", "Basis", "% of basis", "Limit (INR cr)", "Current exposure",
                   "Available", "This application", "Room after", "Status (live)", "Status (engine)", "Clause"]
        for c, h in enumerate(headers):
            ws.write(top, c, h, f.header)
        lines = {ln.id: ln for ln in (book.lines if book else [])}
        for i, res in enumerate(self.limits):
            r = top + 1 + i
            ln = lines.get(res.id)
            c = [xl_rowcol_to_cell(r, k) for k in range(13)]
            ws.write(r, 0, res.name, f.text)
            ws.write(r, 1, res.kind, f.text)
            ws.write(r, 2, ln.applies_to if ln else "all", f.text)
            ws.write(r, 3, res.basis, f.text)
            ws.write_number(r, 4, float(res.pct), f.input("raw"))
            base = bases[ln.basis] if ln else bases["tier1"] if res.basis == "Tier 1 capital" else None
            if base is None:  # a limit whose base is not on this sheet: the engine's figure, no formula
                ws.write(r, 5, num(res.limit_crore) if res.limit_crore is not None else "", f.num("crore"))
            else:
                ws.write_formula(r, 5, _guard(f"{base}*{c[4]}/100", [base, c[4]]), f.num("crore"),
                                 num(res.limit_crore) if res.limit_crore is not None else "")
            if res.current_exposure_crore is None:
                ws.write_blank(r, 6, None, f.input("crore"))
            else:
                ws.write_number(r, 6, float(res.current_exposure_crore), f.input("crore"))
            ws.write_formula(r, 7, _guard(f"{c[5]}-{c[6]}", [c[5], c[6]]), f.num("crore"),
                             num(res.available_crore) if res.available_crore is not None else "")
            ws.write_formula(r, 8, f"={app}", f.num("crore"), num(res.application_crore)
                             if res.application_crore is not None else "")
            ws.write_formula(r, 9, _guard(f"{c[7]}-{c[8]}", [c[7], c[8]]), f.num("crore"),
                             num(res.after_application_crore) if res.after_application_crore is not None else "")
            if res.status == "not_applicable":
                ws.write(r, 10, "not_applicable", f.text)
            else:
                ws.write_formula(r, 10, f'=IF(ISNUMBER({c[9]}),IF({c[9]}>=0,"pass","fail"),"manual_review")',
                                 f.status(res.status), res.status)
            ws.write(r, 11, res.status, f.status(res.status))
            ws.write(r, 12, res.clause or "", f.text)
        ws.write(top + 2 + len(self.limits), 0, "Room after = limit - current exposure - this application. "
                 "A formula on the bank's limits, not a bid suggestion.", f.note)

    # --- Exceptions and conflicts ---------------------------------------------------

    # --- Anchor book ----------------------------------------------------------------

    def write_anchor_book(self) -> None:
        """The allocation letter's rows with live formulas: the book, concentration and the
        category split recomputed from the rows, the letter's own totals linked from Sources,
        and the RHP's anchor portion as the bound. Engine values sit in blue with an Agrees
        column, like the Allotment sheet."""
        ws, f, an = self.ws["Anchor book"], self.f, self.anchor
        ws.set_column(0, 0, 5)
        ws.set_column(1, 1, 62)
        ws.set_column(2, 2, 22)
        ws.set_column(3, 11, 16)
        ws.write(0, 0, "Anchor book: the allocation letter, recomputed", f.title)
        ws.write(1, 0, "Green cells link to the Sources sheet, black cells are formulas, blue cells are the engine's "
                       "values with an Agrees column. Categories are the letter's own sub-tables; nothing is inferred "
                       "from a name.", f.subtitle)
        if an is None or not an.available:
            ws.write(3, 1, "No anchor allocation letter has been read for this IPO.", f.missing)
            return
        engine = {m.metric: m for m in an.metrics if m.period is None}
        first = 34  # first investor row (0-based); the summary ends at row 31, the titles sit at 33
        last = first + len(an.investors) - 1
        col = {name: xl_col_to_name(c) for name, c in
               (("cat", 2), ("shares", 3), ("pct", 4), ("printed", 5), ("price", 7), ("amount", 8))}
        rng = {k: f"${v}${first + 1}:${v}${last + 1}" for k, v in col.items()}

        def agrees(r: int, x: str | None, metric: str, *, fraction: bool = False) -> None:
            m = engine.get(metric)
            if m is None or m.result is None:
                return
            ws.write_number(r, 4, float(m.result / 100 if fraction else m.result),
                            f.num("percent" if fraction else "raw", "blue"))
            e = xl_rowcol_to_cell(r, 4)
            if x:
                ws.write_formula(r, 5, f'=IF(ISNUMBER({x}),IF(ABS({x}-{e})<=1E-9*MAX(1,ABS({e})),"yes","NO"),"NO")',
                                 f.status("yes"), "yes")

        def link(r: int, label: str, name: str, kind: str, note: str = "") -> str | None:
            ws.write(r, 1, label, f.label)
            ws.write(r, 6, note, f.note)
            src = self.sources.get((name, None))
            if src is None or not src.usable:
                ws.write(r, 3, f"input {NOT_VERIFIED}", f.missing)
                return None
            crore = kind == "crore"
            ws.write_formula(r, 3, f"={src.value_ref(crore)}", f.num(kind, "green"), src.cached(crore) or "")
            return xl_rowcol_to_cell(r, 3)

        def calc(r: int, label: str, expr: str, refs: Sequence[str | None], kind: str, metric: str | None = None,
                 note: str = "", fraction: bool = False) -> str | None:
            ws.write(r, 1, label, f.label)
            ws.write(r, 6, note, f.note)
            if any(x is None for x in refs):
                ws.write(r, 3, f"input {NOT_VERIFIED}", f.missing)
                return None
            m = engine.get(metric) if metric else None
            cached = "" if m is None or m.result is None else float(m.result / 100 if fraction else m.result)
            ws.write_formula(r, 3, _guard(expr, [x for x in refs if x]) if refs else f"={expr}", f.num(kind), cached)
            x = xl_rowcol_to_cell(r, 3)
            if metric:
                agrees(r, x, metric, fraction=fraction)
            return x

        ws.write(3, 1, "The letter", f.section)
        for c, h in enumerate(["", "", "", "Value", "Engine", "Agrees", "Note"]):
            ws.write(3, c, h, f.header) if h else None
        link(4, "Allocation date", "anchor_allocation_date", "raw")
        price = link(5, "Allocation price (INR per share)", "anchor_allocation_price", "rupee")
        stated = link(6, "Shares allocated, as the letter states", "anchor_shares_allocated", "count")
        stated_amt = link(7, "Total amount, as the letter states (INR crore)", "anchor_total_amount", "crore")

        ws.write(9, 1, "Recomputed from the rows", f.section)
        total = calc(10, "Anchor book (shares): sum of the rows", f"SUM({rng['shares']})", [], "count",
                     "anchor_book_shares")
        ws.write(11, 1, "Agrees with the letter's total?", f.label)
        if total and stated:
            ws.write_formula(11, 3, f'=IF({total}={stated},"yes","NO")', f.status("yes"), "yes")
        crore = calc(12, "Anchor book (INR crore): shares x price / 1,00,00,000", f"{total}*{price}/10^7",
                     [total, price], "crore", "anchor_book_crore")
        ws.write(13, 1, "Agrees with the letter's total amount?", f.label)
        if crore and stated_amt:
            ws.write_formula(13, 3, f'=IF(ABS({crore}-{stated_amt})<=1E-6,"yes","NO")', f.status("yes"), "yes")
        calc(14, "Anchor investors (rows)", f"COUNT({rng['shares']})", [], "count", "anchor_investor_count")
        for r, n, word in ((15, 5, "Five"), (17, 10, "Ten")):
            if len(an.investors) < n:  # LARGE(range, n) has nothing to pick: the engine skips it too
                rows = (f"{word} largest allocations (shares)", f"{word} largest, share of the book")
                for i, label in enumerate(rows):
                    ws.write(r + i, 1, label, f.label)
                    ws.write(r + i, 3, f"fewer than {n} rows", f.missing)
                continue
            top = calc(r, f"{word} largest allocations (shares)",
                       "+".join(f"LARGE({rng['shares']},{i})" for i in range(1, n + 1)), [], "count",
                       f"anchor_top{n}_shares")
            calc(r + 1, f"{word} largest, share of the book", f"{top}/{total}", [top, total], "percent",
                 f"anchor_top{n}_pct", fraction=True)
        r = 19
        for cat in an.category_split:
            sh = calc(r, f"{cat.name} (shares)", f'SUMIF({rng["cat"]},"{cat.category}",{rng["shares"]})', [], "count",
                      f"anchor_{cat.category}_shares", "investors the letter lists under this category")
            calc(r + 1, f"{cat.name}, share of the book", f"{sh}/{total}", [sh, total], "percent",
                 f"anchor_{cat.category}_pct", fraction=True)
            r += 2

        ws.write(25, 1, "Against the RHP", f.section)
        ws.write(26, 1, "Shares offered, fresh issue + offer for sale (Working sheet)", f.label)
        offered = None
        if self.offered_cell:
            ws.write_formula(26, 3, f"=Working!{self.offered_cell}", f.num("count", "green"),
                             self._cached("offered_shares"))
            offered = xl_rowcol_to_cell(26, 3)
        else:
            ws.write(26, 3, f"input {NOT_VERIFIED}", f.missing)
        ws.write(27, 1, "Employee reservation (Working sheet)", f.label)
        employee = None
        emp_cell = self.band_cells.get("emp") if hasattr(self, "band_cells") else None
        if emp_cell:
            ws.write_formula(27, 3, f"=Working!{emp_cell}", f.num("count", "green"),
                             float(offer_emp.value) if (offer_emp := self._offer_employee()) else "")
            employee = xl_rowcol_to_cell(27, 3)
        else:
            ws.write(27, 3, f"input {NOT_VERIFIED}", f.missing)
        qib = link(28, "QIB portion, % of the net offer (RHP)", "qib_portion_pct", "raw")
        anc = link(29, "Anchor portion, % of the QIB portion (RHP)", "anchor_portion_pct_of_qib", "raw")
        allowed = calc(30, "Anchor portion the RHP allows (shares)", f"({offered}-{employee})*{qib}/100*{anc}/100",
                       [offered, employee, qib, anc], "count", "anchor_allowed_shares")
        ws.write(31, 1, "Anchor allocation within the RHP's anchor portion?", f.label)
        if total and allowed:
            within = next((c for c in an.checks if c.name.startswith("anchor allocation within")), None)
            ws.write_formula(31, 3, f'=IF({total}<={allowed},"yes","NO")',
                             f.status("yes" if within and within.ok else "NO"), "yes" if within and within.ok else "NO")

        # One row per anchor investor. Shares, printed share, price and amount link to Sources.
        hr = first - 1
        headers = ["#", "Anchor investor", "Category (letter)", "Shares", "Share of the book", "Share as printed",
                   "Agrees", "Price (INR)", "Amount (INR)", "Shares x price", "Agrees", "Name confidence"]
        for c, h in enumerate(headers):
            ws.write(hr, c, h, f.header)
        for i, inv in enumerate(an.investors):
            r = first + i
            ws.write_number(r, 0, inv.serial, f.text)
            ws.write_string(r, 1, str(inv.name.value) if inv.name else NOT_VERIFIED, f.text)
            ws.write_string(r, 2, str(inv.category.value) if inv.category else "", f.text)
            conf = inv.name.confidence if inv.name else ""
            ws.write_string(r, 11, conf, f.status(conf))
            cells = {}
            for key, c, kind in (("shares", 3, "count"), ("pct", 5, "percent"), ("price", 7, "rupee"),
                                 ("amount", 8, "rupee")):
                fact = getattr(inv, "pct_stated" if key == "pct" else key)
                src = self.sources.get((f"anchor_investor_{inv.serial:03d}_{key}", None))
                if fact is None or src is None or not src.usable:
                    ws.write(r, c, NOT_VERIFIED, f.missing)
                    cells[key] = None
                    continue
                if key == "pct":  # printed as a percentage: shown as a fraction so the cell format reads 6.84%
                    ws.write_formula(r, c, f"={src.value_ref()}/100", f.num("percent", "green"),
                                     float(fact.value) / 100 if isinstance(fact.value, Decimal) else "")
                else:
                    ws.write_formula(r, c, f"={src.value_ref()}", f.num(kind, "green"), src.cached() or "")
                cells[key] = xl_rowcol_to_cell(r, c)
            sh, pr, am, pc = cells["shares"], cells["price"], cells["amount"], cells["pct"]
            if sh and total:
                ws.write_formula(r, 4, f"={sh}/{total}", f.num("percent"),
                                 float(inv.share_pct.result / 100) if inv.share_pct and inv.share_pct.result else "")
                if pc:
                    own = xl_rowcol_to_cell(r, 4)
                    ws.write_formula(r, 6, f'=IF(ABS(ROUND({own}*100,2)-{pc}*100)<=0.011,"yes","NO")',
                                     f.status("yes"), "yes")
            if sh and pr:
                ws.write_formula(r, 9, f"={sh}*{pr}", f.num("rupee"),
                                 float(inv.shares.value * inv.price.value) if inv.shares and inv.price else "")
                if am:
                    ws.write_formula(r, 10, f'=IF(ABS({xl_rowcol_to_cell(r, 9)}-{am})<=1E-6,"yes","NO")',
                                     f.status("yes"), "yes")
        ws.write(last + 2, 1, "Category rules (from the letter, never from a name):", f.bold)
        for i, (k, v) in enumerate(an.classification_rules.items()):
            ws.write(last + 3 + i, 1, f"{k}: {v}", f.note)
        ws.freeze_panes(first, 2)

    def exceptions(self) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []

        def add(severity: str, category: str, item: str, period: str | None, detail: str, source: str,
                action: str, owner: str) -> None:
            rows.append({"severity": severity, "category": category, "item": item, "period": period or "",
                         "detail": detail, "source": source, "action": action, "owner": owner})

        # Fields a calculation needed but could not use, and printed figures code reproduced.
        blocking = {tuple(g.split(":")[0].split(" ", 1)) for g in self.working.gaps if "not extracted" not in g}
        corroborated = {c.stated_field_id: c.name for c in self.working.checks if c.ok}
        for fl in self.fields:
            if usable(fl):
                continue
            where = f"{fl.source.file_name} p{fl.source.page}" if fl.source else ""
            critical = fl.criticality is Criticality.CRITICAL or (fl.field, *([fl.period] if fl.period else []),
                                                                   ) in blocking
            detail = "; ".join([*fl.checks_failed, *([fl.note] if fl.note else [])])
            if fl.status is ValidationStatus.CONFLICT:
                add("High", "Sources disagree", fl.field, fl.period, detail, where,
                    "Checker to decide which source is right (see Conflicts)", "Checker")
            elif fl.status is ValidationStatus.MISSING:
                add("Medium" if critical else "Low", "Not disclosed ([●])", fl.field, fl.period, detail, where,
                    "Take from the primary source named in the note", "Analyst")
            elif fl.confidence is Confidence.RED:
                add("High" if critical else "Medium", "Value not verified", fl.field, fl.period, detail, where,
                    "Checker to read the cited page and enter the value with a reason", "Checker")
            elif fl.id in corroborated:
                add("Low", "Single source, reproduced by calculation", fl.field, fl.period,
                    f"{detail}; recomputed from verified fields and matches ({corroborated[fl.id]})", where,
                    "Checker to confirm against the cited page", "Checker")
            else:
                blocks = " It blocks a calculation." if (fl.field, *([fl.period] if fl.period else [])) in blocking \
                    else ""
                add("Medium" if critical else "Low", "Awaiting review", fl.field, fl.period, detail, where,
                    f"Checker to confirm against the cited page.{blocks}", "Checker")
        for gap in self.working.gaps:
            if gap.endswith("not extracted"):
                name, _, rest = gap.partition(":")
                add("Low", "Not found in the documents", name, None, rest.strip(), "",
                    "Analyst to locate the figure or mark it not applicable", "Analyst")
        for m in self.working.metrics:
            if m.exception and not m.exception.startswith("input not verified"):
                add("Medium", "Metric not calculated", m.metric, m.period, m.exception, "",
                    "Reviewer to note in the IC note; no number is shown", "Analyst")
        for c in self.working.checks:
            if c.ok is False:
                add("High", "Recomputed figure differs from document", c.name, None, c.note, "",
                    "Checker to reconcile before the working is used", "Checker")
        if self.valuation is not None:
            for c in self.valuation.checks:
                if c.ok is False:
                    add("High", "Recomputed figure differs from document", c.name, None, c.note, "",
                        "Checker to reconcile before the valuation is used", "Checker")
            for m in [*self.valuation.metrics, *(x for pt in self.valuation.points for x in pt.metrics)]:
                if m.exception and not m.exception.startswith("input not verified"):
                    add("Medium", "Valuation metric not calculated", m.metric, m.period, m.exception, "",
                        "Reviewer to note in the IC note; no number is shown", "Analyst")
        for t in self.result.tests:
            if t.status in {ComplianceStatus.FAIL, ComplianceStatus.MANUAL_REVIEW, ComplianceStatus.CONDITIONAL}:
                sev = "High" if t.status is ComplianceStatus.FAIL else "Medium"
                add(sev, f"Policy: {t.status.value}", t.rule_id, None, t.reason, t.clause,
                    "Reviewer decision recorded in the IC note", "Checker")
        order = {"High": 0, "Medium": 1, "Low": 2}
        return sorted(rows, key=lambda x: order[x["severity"]])

    def write_exceptions(self) -> int:
        ws, f = self.ws["Exceptions"], self.f
        rows = self.exceptions()
        ws.write(0, 0, "Exception report: what needs a person before this working is used", f.title)
        ws.write(1, 0, "Resolution and sign-off columns are for the reviewer.", f.subtitle)
        headers = ["#", "Severity", "Category", "Item", "Period", "Detail", "Source", "Action", "Owner", "Status",
                   "Resolution", "Resolved by"]
        widths = [5, 10, 30, 30, 12, 70, 26, 50, 10, 10, 40, 14]
        for c, (h, wd) in enumerate(zip(headers, widths, strict=True)):
            ws.write(3, c, h, f.header)
            ws.set_column(c, c, wd)
        for i, x in enumerate(rows):
            r = 4 + i
            ws.write_number(r, 0, i + 1, f.text)
            ws.write(r, 1, x["severity"], f.status(x["severity"]))
            for c, key in enumerate(["category", "item", "period", "detail", "source", "action", "owner"], start=2):
                ws.write(r, c, x[key], f.wrap if key in {"detail", "action"} else f.text)
            ws.write(r, 9, "open", f.text)
            ws.write_blank(r, 10, None, f.input())
            ws.write_blank(r, 11, None, f.input())
        if not rows:
            ws.write(4, 0, "No exceptions.", f.bold)
        ws.freeze_panes(4, 0)
        ws.autofilter(3, 0, 3 + max(1, len(rows)), len(headers) - 1)
        return len(rows)

    def write_conflicts(self) -> int:
        ws, f = self.ws["Conflicts"], self.f
        ws.write(0, 0, "Conflict register: places where sources disagree", f.title)
        ws.write(1, 0, "A value in conflict is withheld (shown as not verified) until a checker resolves it.",
                 f.subtitle)
        headers = ["#", "Field", "Period", "What disagrees", "Value used", "Status", "Resolution", "Resolved by",
                   "Date"]
        widths = [5, 30, 12, 80, 24, 10, 40, 14, 12]
        for c, (h, wd) in enumerate(zip(headers, widths, strict=True)):
            ws.write(3, c, h, f.header)
            ws.set_column(c, c, wd)
        rows: list[tuple[str, str, str, ExtractedField | None]] = []
        for fl in self.fields:
            what = next((x for x in fl.checks_failed if x.startswith("agreement: sources disagree")), None)
            if fl.status is ValidationStatus.CONFLICT or (fl.readings and fl.created_by != "system"):
                what = re.sub(r"^agreement:\s*", "", what or "; ".join(fl.checks_failed))
                if fl.status is ValidationStatus.CONFLICT and fl.readings and fl.note:
                    what += f". {fl.note}"  # the ranked suggestion: exchange, then offer documents
                rows.append((fl.field, fl.period or "", what, fl))
        for c in self.working.checks:
            if c.ok is False:
                rows.append((c.name, "", f"calculation vs document: {c.note}", None))
        for c in (self.valuation.checks if self.valuation else []):
            if c.ok is False:
                rows.append((c.name, "", f"valuation vs document: {c.note}", None))
        for a in (self.anchor.checks if self.anchor else []):
            if a.ok is False:
                kind = "expected" if a.relation == "=" else "bound"
                rows.append((a.name, "", f"anchor book: computed {a.computed} {a.unit}, {kind} {a.relation} "
                                         f"{a.stated}; {a.note}", None))
        for i, (name, period, what, fl) in enumerate(rows):
            r = 4 + i
            ws.write_number(r, 0, i + 1, f.text)
            ws.write(r, 1, name, f.text)
            ws.write(r, 2, period, f.text)
            ws.write(r, 3, what, f.wrap)
            if fl is not None and fl.status is not ValidationStatus.CONFLICT and fl.value is not None:
                src = f" ({fl.source.file_name} p{fl.source.page})" if fl.source else ""
                ws.write(r, 4, f"{fl.value} {fl.unit or ''}".strip() + src, f.wrap)
                ws.write(r, 5, "resolved", f.status("pass"))
                ws.write(r, 6, fl.reason or "", f.wrap)
                ws.write(r, 7, fl.created_by, f.text)
                ws.write(r, 8, fl.created_at.date().isoformat(), f.text)
                continue
            ws.write(r, 4, "none until resolved", f.missing)
            ws.write(r, 5, "open", f.status("fail"))
            for c in (6, 7, 8):
                ws.write_blank(r, c, None, f.input())
        if not rows:
            agreed = sum(1 for fl in self.fields if any(x.startswith("agreement:") for x in fl.checks_passed))
            matched = sum(1 for c in self.working.checks if c.ok)
            ws.write(4, 1, "No conflicts found.", f.bold)
            ws.write(5, 1, f"{agreed} values were found in two or more places and agreed; {matched} figures the "
                           "documents print were recomputed and matched.", f.text)
        self.open_conflicts = sum(1 for *_, fl in rows if fl is None or fl.status is ValidationStatus.CONFLICT)
        return len(rows)

    # --- Cover ----------------------------------------------------------------------

    def write_cover(self, n_exceptions: int, n_conflicts: int) -> None:
        ws, f = self.ws["Cover"], self.f
        ws.set_column(0, 0, 30)
        ws.set_column(1, 1, 40)
        ws.set_column(2, 5, 16)
        ws.write(0, 0, f"IPO Working: {self.ipo.issuer_name}", f.title)
        ws.write(1, 0, "Prepared by CapCheck IPO. AI reads, code calculates, a person decides.", f.subtitle)
        info = [("Board", self.ipo.board), ("Generated at (UTC)", self.generated_at.strftime("%Y-%m-%d %H:%M")),
                ("Generated by", self.generated_by), ("Price point", f"{self.working.price_point} price"),
                ("Policy", self.policy.version), ("Policy conclusion", self.result.conclusion),
                ("Approval", getattr(self, "approval", "Draft: not submitted for approval"))]
        for i, (k, v) in enumerate(info):
            ws.write(3 + i, 0, k, f.bold)
            ws.write(3 + i, 1, v, f.text)
        r = 3 + len(info) + 1
        ws.write(r, 0, "Documents", f.section)
        for c, h in enumerate(["File", "Type", "Pages", "SHA-256 (first 16)", "Uploaded by"]):
            ws.write(r + 1, c, h, f.header)
        for i, d in enumerate(self.documents):
            ws.write_row(r + 2 + i, 0, [d.file_name, d.doc_type, d.page_count, d.sha256[:16], d.uploaded_by], f.text)
        r = r + 3 + len(self.documents)
        counts = {c: sum(1 for fl in self.fields if fl.confidence is c) for c in Confidence}
        ws.write(r, 0, "Status", f.section)
        status_rows = [
            ("Fields GREEN / AMBER / RED", f"{counts[Confidence.GREEN]} / {counts[Confidence.AMBER]} / "
                                           f"{counts[Confidence.RED]}", None),
            ("Excel vs engine disagreements", "='Reconciliation'!B3", 0),
            ("Open exceptions", f"=COUNTIF('Exceptions'!J5:J{5 + max(n_exceptions, 1)},\"open\")", n_exceptions),
            ("Open conflicts", f"=COUNTIF('Conflicts'!F5:F{5 + max(n_conflicts, 1)},\"open\")",
             getattr(self, "open_conflicts", n_conflicts)),
        ]
        for i, (k, v, cached) in enumerate(status_rows):
            ws.write(r + 1 + i, 0, k, f.bold)
            if isinstance(v, str) and v.startswith("="):
                ws.write_formula(r + 1 + i, 1, v, f.num("count", "green"), cached)
            else:
                ws.write(r + 1 + i, 1, v, f.text)
        r += len(status_rows) + 2
        ws.write(r, 0, "Legend", f.section)
        legend = [(f.num("raw", "blue"), "Blue", "value as printed in a document (Sources sheet)"),
                  (f.num("raw"), "Black", "formula"),
                  (f.num("raw", "green"), "Green", "link to another sheet"),
                  (f.input(), "Yellow", "typed by a person (analyst inputs, resolutions)")]
        for i, (fmt, name, meaning) in enumerate(legend):
            ws.write(r + 1 + i, 0, name, fmt)
            ws.write(r + 1 + i, 1, meaning, f.text)
        r += len(legend) + 2
        ws.merge_range(r, 0, r + 2, 5, DISCLAIMER, f.note)
        ws.activate()

    def build(self) -> bytes:
        self.write_sources()
        self.write_working()
        self.write_price_band()
        self.write_valuation()
        self.write_reconciliation()
        self.write_policy()
        self.write_allotment()
        self.write_anchor_book()
        n_exc = self.write_exceptions()
        n_con = self.write_conflicts()
        self.write_cover(n_exc, n_con)
        self.wb.close()
        return self.buffer.getvalue()


def build_ipo_working_xlsx(*, ipo: IPORecord, documents: Sequence[DocumentRecord], fields: Sequence[ExtractedField],
                           working: Working, policy: Policy, result: PolicyResult, facts: PolicyFacts,
                           generated_by: str, generated_at: datetime,
                           approval: str = "Draft: not submitted for approval",
                           allotment: AllotmentPlan | None = None, limits: Sequence[LimitResult] = (),
                           limits_book: LimitsBook | None = None,
                           oversubscription_times: Sequence[Decimal] | None = None,
                           anchor: AnchorAnalysis | None = None, band: PriceBand | None = None,
                           valuation: Valuation | None = None) -> bytes:
    book = _Book(ipo, documents, fields, working, policy, result, facts, generated_by, generated_at,
                 allotment, limits, limits_book, oversubscription_times, anchor, band, valuation)
    book.approval = approval
    return book.build()
