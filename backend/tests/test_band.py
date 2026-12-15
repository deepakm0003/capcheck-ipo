from decimal import Decimal

from capcheck.engine.band import build_band
from capcheck.engine.working import build_working
from tests.test_working import IPO, fld, tonbo_like


def structure(*extra):
    return tonbo_like(fld("qib_portion_pct", "50", unit="percent"),
                      fld("anchor_portion_pct_of_qib", "60", unit="percent"), *extra)


def row(band, metric):
    return next(r for r in band.rows if r.metric == metric)


def test_every_price_dependent_figure_at_both_ends():
    band = build_band(IPO, structure())
    assert band.floor_price == Decimal("665.00") and band.cap_price == Decimal("700.00") and band.used == "cap"
    assert band.width_pct.quantize(Decimal("0.01")) == Decimal("5.26")
    assert {r.metric for r in band.rows} == {"market_cap", "offer_size", "pe", "full_book"}
    mcap = row(band, "market_cap")
    assert mcap.floor == Decimal("3809.25965") and mcap.cap == Decimal("4009.747000")
    assert mcap.change_pct.quantize(Decimal("0.01")) == Decimal("5.26")
    assert row(band, "full_book").floor.quantize(Decimal("0.000001")) == Decimal("566.050141")
    # Figures that do not depend on the price stay out of the band view.
    assert not any(r.metric in ("offer_pct_of_post_offer_shares", "net_offer_shares") for r in band.rows)


def test_the_cap_end_matches_the_working_the_decision_uses():
    fields = structure()
    band, cap = build_band(IPO, fields), build_working(IPO, fields, "cap")
    for r in band.rows:
        same = next(x for x in cap.metrics if x.metric == r.metric and x.period == r.period)
        assert r.cap == same.result


def test_a_figure_printed_at_the_floor_is_recomputed_and_shown_at_the_cap():
    band = build_band(IPO, structure(fld("market_cap_at_floor_million", "38092.60", unit="INR million"),
                                     fld("pe_diluted_at_floor", "74.89", unit="x")))
    mcap = row(band, "market_cap")
    assert mcap.printed_at == "both"
    floor = next(p for p in mcap.printed if p.end == "floor")
    assert floor.ok is True and floor.stated == Decimal("38092.60")
    pe = row(band, "pe")
    assert pe.printed_at == "both" and all(p.ok for p in pe.printed)
    # Offer size is printed only at the cap here, so the floor value is calculated, not printed.
    assert row(band, "offer_size").printed_at == "cap"


def test_a_wrong_printed_floor_figure_is_flagged_not_used():
    band = build_band(IPO, structure(fld("market_cap_at_floor_million", "38000.00", unit="INR million")))
    floor = next(p for p in row(band, "market_cap").printed if p.end == "floor")
    assert floor.ok is False and "mismatch" in floor.note
    assert row(band, "market_cap").floor == Decimal("3809.25965")  # the recomputed value stands


def test_missing_floor_price_is_a_gap():
    band = build_band(IPO, structure(fld("price_band_lower", None, unit="INR")))
    assert "floor price: not verified" in band.gaps
    assert row(band, "market_cap").floor is None and row(band, "market_cap").cap is not None
