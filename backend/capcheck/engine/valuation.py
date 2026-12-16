"""Valuation: the issuer's multiples at both ends of the price band, against its listed peers.

Everything is Decimal with lineage. Only usable inputs (GREEN, or confirmed by a person) feed
a calculation; anything else is a gap, and the metric carries an exception instead of a
number. Peers come from the RHP's own peer table (Basis for Offer Price), read cell by cell.

Where the RHP prints a figure code can recompute (the peer average, highest and lowest P/E;
the P/E at either end of the band in the price band advertisement), both are shown and a
mismatch is a check for a person, never silently fixed.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from decimal import Decimal, localcontext
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from capcheck.domain.records import Basis, CalculatedMetric, ExtractedField
from capcheck.engine import metrics as m
from capcheck.engine.metrics import Input
from capcheck.engine.working import PRICE_POINTS, StatedCheck, _Fields, _missing, _stated, usable

PEER_CELLS = ("name", "basis", "revenue", "face_value", "price", "pe", "eps_basic", "eps_diluted", "ronw", "nav")
_STUB = re.compile(r"^([A-Z][a-z]{2})-(\d{4})$")
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
FY_END_MONTH = 3  # March: the year end the period labels (FY26) already assume
HUNDRED = Decimal(100)


class Fact(BaseModel):
    """A field as the page shows it, with the record to open on the review page."""

    model_config = ConfigDict(frozen=True)

    value: str
    unit: str | None
    period: str | None
    field_id: UUID
    confidence: str
    usable: bool


class Peer(BaseModel):
    model_config = ConfigDict(frozen=True)

    index: int
    name: Fact | None
    basis: Fact | None
    revenue: Fact | None
    face_value: Fact | None
    price: Fact | None
    pe: Fact | None
    eps_basic: Fact | None
    eps_diluted: Fact | None
    ronw: Fact | None
    nav: Fact | None
    pb: CalculatedMetric | None  # closing price / NAV per share
    not_stated: list[str] = []  # cells the RHP prints as NA


class PricePoint(BaseModel):
    model_config = ConfigDict(frozen=True)

    point: str  # floor | cap
    price: Fact | None
    metrics: list[CalculatedMetric]


class Valuation(BaseModel):
    model_config = ConfigDict(frozen=True)

    ipo_id: UUID
    available: bool
    latest_fy: str | None
    stub: str | None
    stub_months: int | None
    cagr_span: str | None  # e.g. "FY25-FY26": the same-basis years the CAGR covers
    peers: list[Peer]
    metrics: list[CalculatedMetric]  # price-independent: annualised EPS, CAGR, peer medians
    points: list[PricePoint]
    checks: list[StatedCheck]
    gaps: list[str]

    def metric(self, name: str, point: str | None = None) -> CalculatedMetric | None:
        pool = self.metrics if point is None else next((p.metrics for p in self.points if p.point == point), [])
        return next((x for x in pool if x.metric == name), None)


def _fact(f: ExtractedField | None) -> Fact | None:
    if f is None or f.value is None:
        return None
    return Fact(value=str(f.value), unit=f.unit, period=f.period, field_id=f.id, confidence=f.confidence.value,
                usable=usable(f))


def stub_months(period: str) -> int | None:
    """Months from the financial year start to the end of a stub period: Jun-2026 -> 3."""
    mt = _STUB.match(period)
    if not mt or mt.group(1) not in _MONTHS:
        return None
    months = (_MONTHS.index(mt.group(1)) + 1 - FY_END_MONTH) % 12
    return months or 12


def _cagr(ipo_id: UUID, metric: str, field_name: str, start: Input, end: Input, years: int,
          span: str) -> CalculatedMetric:
    formula = f"(({field_name} {end.period} ÷ {field_name} {start.period}) ^ (1 ÷ {years}) − 1) × 100"
    inputs = {"start": start, "end": end, "years": Input(Decimal(years), None)}
    if start.value <= 0 or end.value <= 0:
        return CalculatedMetric(ipo_id=ipo_id, metric=metric, result=None, formula=formula,
                                inputs={k: v.value for k, v in inputs.items()},
                                input_record_ids=(start.record_id, end.record_id), period=span, unit="percent",
                                exception="CAGR not defined: the start or end value is zero or negative")

    def fn(v: dict[str, Decimal]) -> Decimal:
        with localcontext() as ctx:
            ctx.prec = 34
            return ((v["end"] / v["start"]) ** (Decimal(1) / v["years"]) - 1) * HUNDRED

    out = m.calculate(ipo_id=ipo_id, metric=metric, unit="percent", formula=formula, inputs=inputs, fn=fn)
    return out.model_copy(update={"period": span})


def _median(values: Sequence[Decimal]) -> Decimal:
    s = sorted(values)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def _same_basis_run(fs: _Fields, annual: Sequence[str]) -> list[str]:
    """The longest run of consecutive full years ending at the latest one whose basis is the
    same (or not stated), so a CAGR never spans a standalone-to-consolidated change."""
    run: list[str] = []
    for fy in reversed(annual):
        if run:
            a, b = fs.basis(fy), fs.basis(run[0])
            if a is not None and b is not None and a is not b:
                break
        run.insert(0, fy)
    return run


def analyse_valuation(ipo_id: UUID, fields: Iterable[ExtractedField], *,
                      expected_pat_next_fy_crore: Decimal | None = None) -> Valuation:
    fields = list(fields)
    fs = _Fields(fields)
    annual, stubs = fs.periods()
    latest = annual[-1] if annual else None
    stub = stubs[-1] if stubs else None
    months = stub_months(stub) if stub else None
    by = fs.by_key
    metrics: list[CalculatedMetric] = []
    checks: list[StatedCheck] = []

    # --- peers, from the RHP peer table ---------------------------------------------------
    peers: list[Peer] = []
    for i in range(1, 100):
        prefix = f"peer_{i:02d}_"
        cells = {c: by.get((prefix + c, None)) for c in PEER_CELLS}
        if all(f is None for f in cells.values()):
            break
        price, nav = fs.input(prefix + "price"), fs.input(prefix + "nav")
        pb = (m.price_to_book(ipo_id, price, nav).model_copy(update={"metric": prefix + "pb"})
              if price and nav else None)
        peers.append(Peer(index=i, **{c: _fact(f) for c, f in cells.items()}, pb=pb,
                          not_stated=[c for c, f in cells.items() if f is not None and f.value is None
                                      and f.status.value == "missing"]))
    peer_pe = {p.index: fs.input(f"peer_{p.index:02d}_pe") for p in peers}
    usable_pe = {i: v for i, v in peer_pe.items() if v is not None}
    peer_pb = {p.index: Input(p.pb.result, None) for p in peers if p.pb and p.pb.result is not None}
    median_pe = median_pb = None
    if usable_pe:
        ids = tuple(v.record_id for v in usable_pe.values() if v.record_id)
        values = [v.value for v in usable_pe.values()]
        median_pe = CalculatedMetric(
            ipo_id=ipo_id, metric="peer_median_pe", result=_median(values),
            formula=f"median of the {len(values)} peers' P/E in the RHP peer table",
            inputs={f"peer_{i:02d}_pe": v.value for i, v in usable_pe.items()}, input_record_ids=ids, unit="x")
        mean_pe = CalculatedMetric(
            ipo_id=ipo_id, metric="peer_mean_pe", result=sum(values) / len(values),
            formula=f"arithmetic mean of the {len(values)} peers' P/E", inputs=dict(median_pe.inputs),
            input_record_ids=ids, unit="x")
        metrics += [median_pe, mean_pe]
        if len(usable_pe) == len(peers):  # every peer's P/E is usable: the stated figures can be reproduced
            checks += [
                _stated("peer average P/E", mean_pe.result, None, by.get(("peer_average_pe", None)),
                        "arithmetic mean of the peers' P/E"),
                _stated("highest peer P/E", max(values), None, by.get(("peer_pe_highest", None)),
                        "largest P/E in the peer table"),
                _stated("lowest peer P/E", min(values), None, by.get(("peer_pe_lowest", None)),
                        "smallest P/E in the peer table"),
            ]
        else:
            fs.gaps.append("peer average P/E: not every peer's P/E is usable, so the stated average is not checked")
    if peer_pb:
        median_pb = CalculatedMetric(
            ipo_id=ipo_id, metric="peer_median_pb", result=_median([v.value for v in peer_pb.values()]),
            formula=f"median of the {len(peer_pb)} peers' price / NAV per share",
            inputs={f"peer_{i:02d}_pb": v.value for i, v in peer_pb.items()}, unit="x")
        metrics.append(median_pb)

    # --- annualised EPS for the stub period --------------------------------------------------
    eps_latest = fs.input("eps_diluted", latest) if latest else None
    eps_stub = fs.input("eps_diluted", stub) if stub else None
    annualised: CalculatedMetric | None = None
    if eps_stub is not None and months:
        annualised = m.calculate(
            ipo_id=ipo_id, metric="eps_annualised", unit="INR",
            formula=f"diluted EPS {stub} × 12 ÷ {months} (annualised: {months} months to the stub date)",
            inputs={"eps_diluted_stub": eps_stub, "months": Input(Decimal(months), None)},
            fn=lambda v: v["eps_diluted_stub"] * 12 / v["months"]).model_copy(update={"period": stub})
        metrics.append(annualised)
    elif stub:
        metrics.append(_missing(ipo_id, "eps_annualised", "diluted EPS stub × 12 ÷ months", "INR", stub,
                                f"diluted EPS {stub}"))

    # --- CAGR over the same-basis full years ending at the latest ---------------------------
    run = _same_basis_run(fs, annual)
    span = f"{run[0]}-{run[-1]}" if len(run) >= 2 else None
    if len(run) >= 2:
        years = len(run) - 1
        for metric, name in (("revenue_cagr", "revenue_from_operations"), ("ebitda_cagr", "ebitda_reported"),
                             ("pat_cagr", "pat")):
            a, b = fs.input(name, run[0], crore=True), fs.input(name, run[-1], crore=True)
            if a is not None and b is not None:
                metrics.append(_cagr(ipo_id, metric, name.replace("_", " "), a, b, years, span))
    if len(run) < len(annual):
        fs.gaps.append(f"CAGR from {annual[0]}: not calculated, {annual[0]} is on a different basis "
                       f"({(fs.basis(annual[0]) or Basis.NOT_APPLICABLE).value}) from the later years")
    elif len(annual) < 2:
        fs.gaps.append("CAGR: fewer than two full financial years")

    # --- at the floor and at the cap ----------------------------------------------------------
    post = fs.input("post_offer_shares")
    nav_period = next((p for p in (stub, latest) if p and (f := by.get(("nav_per_share", p))) and usable(f)), None)
    nav = fs.input("nav_per_share", nav_period) if nav_period else None
    if nav is None:
        fs.gaps.append("nav_per_share: not usable for the stub or the latest full year")
    lt = fs.input("long_term_borrowings", latest, crore=True) if latest else None
    st = fs.input("short_term_borrowings", latest, crore=True) if latest else None
    cash = fs.input("cash_and_bank_balances", latest, crore=True) if latest else None
    ebitda = fs.input("ebitda_reported", latest, crore=True) if latest else None
    peer_avg = fs.input("peer_average_pe")
    # Forward book, as the bank's own working builds it: net worth now, plus what a fresh issue
    # raises, plus the analyst's expected profit for the next year. An offer for sale raises
    # nothing for the company, so its fresh issue proceeds are zero.
    eq_period = next((p for p in (stub, latest) if p and (f := by.get(("total_equity", p))) and usable(f)), None)
    equity = fs.input("total_equity", eq_period, crore=True) if eq_period else None
    pre = fs.input("issued_capital_shares")
    fresh_shares = (Input(post.value - pre.value, None) if post and pre and post.value >= pre.value else None)
    forward_gaps = [g for g, missing in (
        ("total equity for the stub or the latest full year", equity is None),
        ("pre- and post-offer shares (for the fresh issue)", fresh_shares is None),
        ("the expected PAT for the next financial year (analyst input)", expected_pat_next_fy_crore is None))
        if missing]
    if forward_gaps:
        fs.gaps.append("forward price to book: needs " + ", ".join(forward_gaps))
    points: list[PricePoint] = []
    for point, field_name in PRICE_POINTS.items():
        price = fs.input(field_name)
        out: list[CalculatedMetric] = []
        if price is None:
            points.append(PricePoint(point=point, price=None, metrics=[]))
            continue
        mcap = (m.market_cap_crore(ipo_id, post, price) if post else
                _missing(ipo_id, "market_cap", "post_issue_shares * price / 1e7", "INR crore", None,
                         "post-offer shares"))
        out.append(mcap)
        pe = (m.price_to_earnings(ipo_id, price, eps_latest) if eps_latest else
              _missing(ipo_id, "pe", "price / diluted_eps", "x", latest, f"diluted EPS {latest}"))
        out.append(pe.model_copy(update={"period": latest}))
        if annualised is not None and annualised.result is not None:
            if annualised.result <= 0:
                out.append(CalculatedMetric(
                    ipo_id=ipo_id, metric="pe_annualised", result=None, formula="price / annualised diluted EPS",
                    inputs={"price": price.value, "eps_annualised": annualised.result},
                    input_record_ids=(price.record_id,) if price.record_id else (), period=stub, unit="x",
                    exception="P/E not meaningful: the annualised EPS is zero or negative (a loss in the stub period)"))
            else:
                out.append(m.calculate(
                    ipo_id=ipo_id, metric="pe_annualised", unit="x", formula="price / annualised diluted EPS",
                    inputs={"price": price, "eps_annualised": Input(annualised.result, None)},
                    fn=lambda v: v["price"] / v["eps_annualised"]).model_copy(update={"period": stub}))
        if nav is not None:
            out.append(m.price_to_book(ipo_id, price, nav).model_copy(update={"period": nav_period}))
        if not forward_gaps and mcap.result is not None:
            book = m.calculate(
                ipo_id=ipo_id, metric="forward_book", unit="INR crore",
                formula="total equity + fresh issue shares × price / 1e7 + expected PAT next FY",
                inputs={"total_equity": equity, "fresh_issue_shares": fresh_shares, "price": price,
                        "expected_pat_next_fy": Input(expected_pat_next_fy_crore, None)},
                fn=lambda v: v["total_equity"] + v["fresh_issue_shares"] * v["price"] / m.CRORE
                + v["expected_pat_next_fy"]).model_copy(update={"period": eq_period})
            out.append(book)
            if book.result is not None and book.result > 0:
                out.append(m.calculate(
                    ipo_id=ipo_id, metric="pb_forward", unit="x", formula="market cap / forward book",
                    inputs={"market_cap": Input(mcap.result, None), "forward_book": Input(book.result, None)},
                    fn=lambda v: v["market_cap"] / v["forward_book"]).model_copy(update={"period": eq_period}))
            else:
                out.append(CalculatedMetric(
                    ipo_id=ipo_id, metric="pb_forward", result=None, formula="market cap / forward book",
                    inputs={}, input_record_ids=(), period=eq_period, unit="x",
                    exception="forward price to book not meaningful: the forward book is zero or negative"))
        if mcap.result is not None and lt is not None and st is not None and cash is not None:
            ev = m.calculate(
                ipo_id=ipo_id, metric="ev", unit="INR crore",
                formula="market cap + long-term borrowings + short-term borrowings − cash and bank balances",
                inputs={"market_cap": Input(mcap.result, None), "long_term_borrowings": lt,
                        "short_term_borrowings": st, "cash_and_bank_balances": cash},
                fn=lambda v: (v["market_cap"] + v["long_term_borrowings"] + v["short_term_borrowings"]
                              - v["cash_and_bank_balances"])).model_copy(update={"period": latest})
            out.append(ev)
            if ebitda is not None and ev.result is not None:
                if ebitda.value <= 0:
                    out.append(CalculatedMetric(
                        ipo_id=ipo_id, metric="ev_ebitda", result=None, formula="EV / EBITDA",
                        inputs={"ev": ev.result, "ebitda": ebitda.value}, input_record_ids=(ebitda.record_id,),
                        period=latest, unit="x", exception="EV/EBITDA not meaningful: EBITDA is zero or negative"))
                else:
                    out.append(m.calculate(
                        ipo_id=ipo_id, metric="ev_ebitda", unit="x", formula="EV / EBITDA",
                        inputs={"ev": Input(ev.result, None), "ebitda": ebitda},
                        fn=lambda v: v["ev"] / v["ebitda"]).model_copy(update={"period": latest}))
        else:
            out.append(_missing(ipo_id, "ev", "market cap + borrowings − cash", "INR crore", latest,
                                "post-offer shares, borrowings and cash for the latest full year"))
        if pe.result is not None:
            pe_in = Input(pe.result, None)
            if median_pe is not None and median_pe.result:
                out.append(m.calculate(
                    ipo_id=ipo_id, metric="pe_vs_peer_median", unit="percent",
                    formula="(P/E ÷ peer median P/E − 1) × 100: positive is a premium, negative a discount",
                    inputs={"pe": pe_in, "peer_median_pe": Input(median_pe.result, None)},
                    fn=lambda v: (v["pe"] / v["peer_median_pe"] - 1) * HUNDRED).model_copy(update={"period": latest}))
            if peer_avg is not None and peer_avg.value:
                out.append(m.calculate(
                    ipo_id=ipo_id, metric="pe_vs_peer_average", unit="percent",
                    formula="(P/E ÷ the RHP's stated peer average P/E − 1) × 100",
                    inputs={"pe": pe_in, "peer_average_pe": peer_avg},
                    fn=lambda v: (v["pe"] / v["peer_average_pe"] - 1) * HUNDRED).model_copy(update={"period": latest}))
        checks.append(_stated(f"P/E at {point} price", pe.result, None, by.get((f"pe_diluted_at_{point}", None)),
                              f"{point} price / diluted EPS {latest}"))
        points.append(PricePoint(point=point, price=_fact(by.get((field_name, None))), metrics=out))

    available = bool(peers) or any(p.metrics for p in points)
    return Valuation(ipo_id=ipo_id, available=available, latest_fy=latest, stub=stub, stub_months=months,
                     cagr_span=span, peers=peers, metrics=metrics, points=points, checks=checks,
                     gaps=sorted(set(fs.gaps)))

