from decimal import Decimal
from uuid import uuid4

import pytest

from capcheck.domain.records import Basis, Confidence, ExtractedField, ValidationStatus
from capcheck.engine.working import build_working

IPO = uuid4()


def fld(name, value, period=None, unit=None, *, confidence=Confidence.GREEN, basis=Basis.NOT_APPLICABLE,
        status=ValidationStatus.VERIFIED, created_by="system"):
    return ExtractedField(ipo_id=IPO, field=name, value=None if value is None else Decimal(value), period=period,
                          unit=unit, confidence=confidence, status=status, basis=basis, created_by=created_by)


def tonbo_like(*replacements: ExtractedField):
    """Figures shaped like the Tonbo documents (RHP in INR million, price band ad)."""
    c = Basis.CONSOLIDATED
    rows = [
        fld("price_band_upper", "700.00", unit="INR"), fld("price_band_lower", "665.00", unit="INR"),
        fld("post_offer_shares", "57282100", unit="count"), fld("offer_for_sale_shares", "12174046", unit="count"),
        fld("issued_capital_shares", "57282100", unit="count"),
        fld("employee_reservation_shares", "14000", unit="count"), fld("employee_discount", "65", unit="INR"),
        fld("face_value", "2", unit="INR"),
        fld("market_cap_at_cap_million", "40097.47", unit="INR million"),
        fld("offer_size_at_cap_million", "8520.92", unit="INR million"),
        fld("pe_diluted_at_cap", "78.83", unit="x"), fld("cap_price_times_face_value", "350.00", unit="x"),
        fld("eps_diluted", "8.88", "FY26", "INR", basis=c),
        fld("revenue_from_operations", "3200.00", "FY25", "INR million", basis=c),
        fld("revenue_from_operations", "3626.48", "FY26", "INR million", basis=c),
        fld("revenue_from_operations", "2900.00", "FY24", "INR million", basis=Basis.STANDALONE),
        fld("pat", "685.43", "FY24", "INR million", basis=Basis.STANDALONE),
        fld("pat", "727.57", "FY25", "INR million", basis=c), fld("pat", "508.80", "FY26", "INR million", basis=c),
        fld("pat", "-177.37", "Jun-2026", "INR million", basis=c),
        fld("total_equity", "5531.50", "FY26", "INR million", basis=c),
        fld("long_term_borrowings", "0", "FY26", "INR million", basis=c),
        fld("short_term_borrowings", "300.00", "FY26", "INR million", basis=c),
    ]
    by = {(r.field, r.period): r for r in rows}
    for r in replacements:
        by[(r.field, r.period)] = r
    return list(by.values())


def metric(w, name, period=None):
    return next(m for m in w.metrics if m.metric == name and (period is None or m.period == period))


def test_offer_metrics_and_document_figures_reproduce():
    w = build_working(IPO, tonbo_like())
    assert metric(w, "market_cap").result == Decimal("4009.747")
    assert metric(w, "offer_size").result.quantize(Decimal("0.0001")) == Decimal("852.0922")
    assert not [c for c in w.checks if c.ok is False]
    assert {c.name for c in w.checks if c.ok} >= {"market cap at cap price", "offer size at cap price",
                                                  "cap price as multiple of face value"}
    mcap = next(c for c in w.checks if c.name == "market cap at cap price")
    assert mcap.computed == Decimal("40097.47") and mcap.unit == "INR million"  # compared in the stated unit
    assert w.facts.market_cap_crore == Decimal("4009.747") and w.facts.price == Decimal("700.00")
    assert list(w.facts.annual_pat_crore) == ["FY24", "FY25", "FY26"]
    assert w.facts.stub_pat_crore == {"Jun-2026": Decimal("-17.737")}


def test_every_metric_keeps_its_input_records():
    fields = tonbo_like()
    w = build_working(IPO, fields)
    ids = {f.id for f in fields}
    mcap = metric(w, "market_cap")
    assert len(mcap.input_record_ids) == 2 and set(mcap.input_record_ids) <= ids


def test_floor_price_point():
    w = build_working(IPO, tonbo_like(), price_point="floor")
    assert w.price == Decimal("665.00") and metric(w, "market_cap").result == Decimal("3809.25965")
    with pytest.raises(ValueError):
        build_working(IPO, tonbo_like(), price_point="mid")


def test_amber_field_is_a_gap_until_a_person_confirms_it():
    amber = fld("employee_discount", "65", unit="INR", confidence=Confidence.AMBER,
                status=ValidationStatus.NEEDS_REVIEW)
    w = build_working(IPO, tonbo_like(amber))
    assert metric(w, "offer_size").result is None and "employee_discount: AMBER, awaiting review" in w.gaps
    confirmed = amber.model_copy(update={"created_by": "checker.1", "version": 2})
    w = build_working(IPO, tonbo_like(confirmed))
    assert metric(w, "offer_size").result is not None and not [g for g in w.gaps if "employee_discount" in g]


def test_placeholder_price_blocks_offer_metrics():
    missing = fld("price_band_upper", None, confidence=Confidence.RED, status=ValidationStatus.MISSING)
    w = build_working(IPO, tonbo_like(missing))
    assert metric(w, "market_cap").exception.startswith("input not verified")
    assert "price_band_upper: printed as [●]" in w.gaps and w.facts.market_cap_crore is None


def test_growth_across_bases_is_not_calculated():
    w = build_working(IPO, tonbo_like())
    cross = metric(w, "pat_growth", "FY24-FY25")
    assert cross.result is None and "standalone" in cross.exception
    same = metric(w, "pat_growth", "FY25-FY26")
    assert same.result.quantize(Decimal("0.01")) == Decimal("-30.07")


def test_mismatch_with_stated_figure_is_reported_not_fixed():
    wrong = fld("market_cap_at_cap_million", "40100.00", unit="INR million")
    w = build_working(IPO, tonbo_like(wrong))
    check = next(c for c in w.checks if c.name == "market cap at cap price")
    assert check.ok is False and "mismatch of -2.53" in check.note
    assert metric(w, "market_cap").result == Decimal("4009.747")  # code's figure stands, flagged for review


def test_nil_borrowings_give_debt_to_equity():
    w = build_working(IPO, tonbo_like())
    assert metric(w, "debt_to_equity", "FY26").result.quantize(Decimal("0.0001")) == Decimal("0.0542")


# --- the offer, for IPOs other than a pure offer for sale -------------------------------------

def fresh_issue_ipo(*, stated: bool = False, employee: bool = True):
    """Tonbo's figures with a fresh issue of 2,717,900 shares added on top of the offer for sale."""
    rows = [r for r in tonbo_like(fld("post_offer_shares", "60000000", unit="count"))
            if employee or r.field not in ("employee_reservation_shares", "employee_discount")]
    if stated:
        rows.append(fld("fresh_issue_shares", "2717900", unit="count"))
    return rows


@pytest.mark.parametrize("stated", [False, True])
def test_the_fresh_issue_is_part_of_the_offer(stated):
    w = build_working(IPO, fresh_issue_ipo(stated=stated))
    assert metric(w, "offered_shares").result == Decimal("14891946")  # 2,717,900 fresh + 12,174,046 for sale
    assert metric(w, "offer_size").result == Decimal("1042.34522")  # (14,891,946 x 700 - 14,000 x 65) / 1e7
    assert metric(w, "net_offer_shares").result == Decimal("14877946")
    derived = [m for m in w.metrics if m.metric == "fresh_issue_shares"]
    assert bool(derived) is not stated  # derived as post - pre only when the documents do not state it
    if derived:
        assert derived[0].result == Decimal("2717900") and "not stated" in derived[0].formula


def test_a_pure_offer_for_sale_adds_no_fresh_shares():
    w = build_working(IPO, tonbo_like())
    assert metric(w, "fresh_issue_shares").result == 0
    assert metric(w, "offered_shares").result == Decimal("12174046")


def test_unknown_fresh_issue_leaves_the_offer_blank_rather_than_guessing():
    rows = [r for r in tonbo_like() if r.field != "issued_capital_shares"]
    w = build_working(IPO, rows)
    assert metric(w, "offered_shares").result is None and metric(w, "offer_size").result is None
    assert any(g.startswith("fresh issue shares: not stated") for g in w.gaps)


def test_no_employee_reservation_is_taken_as_none_and_flagged():
    w = build_working(IPO, fresh_issue_ipo(employee=False))
    assert metric(w, "offer_size").result == Decimal("1042.43622")  # 14,891,946 x 700 / 1e7, no discount
    assert metric(w, "net_offer_shares").result == Decimal("14891946")
    assert "employee reservation: none found in the documents, taken as 0 (confirm)" in w.gaps
    printed_as_placeholder = fld("employee_reservation_shares", None, unit="count", confidence=Confidence.RED,
                                 status=ValidationStatus.MISSING)
    w2 = build_working(IPO, tonbo_like(printed_as_placeholder))
    assert metric(w2, "offer_size").result is None  # printed as [●]: blank, never 0


def test_stub_periods_are_ordered_by_date():
    w = build_working(IPO, tonbo_like(fld("pat", "-50.00", "Sep-2025", "INR million", basis=Basis.CONSOLIDATED)))
    assert list(w.facts.stub_pat_crore) == ["Sep-2025", "Jun-2026"]  # not alphabetical
    from capcheck.engine.working import _Fields
    assert _Fields([fld("pat", "1", p, "INR million") for p in ("Sep-2025", "Jun-2026", "Dec-2025")]).periods()[1] \
        == ["Sep-2025", "Dec-2025", "Jun-2026"]
