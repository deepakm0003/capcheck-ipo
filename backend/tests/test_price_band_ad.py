import os
from decimal import Decimal

import pytest

from capcheck.domain.numbers import Unit
from capcheck.domain.records import Confidence
from capcheck.pdf.text import clean

AD_PATH = os.environ.get("CAPCHECK_TONBO_AD", "../../data_pack/public/Tonbo_Price_Band_Ad.pdf")


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    [("`665.00", "₹665.00"), ("` 2 each", "₹ 2 each"), ("(` in million)", "(₹ in million)"),
     ("(in ` million)", "(in ₹ million)"), ("`[●] million", "₹[●] million"), ("use `code` here", "use `code` here")],
)
def test_rupee_backtick(raw, cleaned):
    assert clean(raw) == cleaned


@pytest.mark.skipif(not os.path.exists(AD_PATH), reason="Tonbo price band advertisement not downloaded")
def test_real_price_band_ad():
    from capcheck.pipeline.extraction import analyse_pdf

    with open(AD_PATH, "rb") as fh:
        analysis = analyse_pdf(fh.read(), "price_band_ad")
    r = {res.field: res for res in analysis.results}
    assert r["price_band_lower"].value == Decimal("665.00") and r["price_band_upper"].value == Decimal("700.00")
    assert r["price_band_upper"].confidence is Confidence.GREEN
    assert r["cap_price_times_face_value"].value == Decimal("350.00")
    assert r["min_bid_lot"].value == Decimal("21")
    assert r["market_cap_at_cap_million"].value == Decimal("40097.47")
    assert r["market_cap_at_cap_million"].unit is Unit.MILLION  # read from the caption, not assumed
    assert r["offer_size_at_cap_million"].value == Decimal("8520.92")
    assert r["pe_diluted_at_cap"].value == Decimal("78.83") and r["pe_diluted_at_cap"].confidence is Confidence.GREEN
    assert not [f for f, res in r.items() if res.confidence is Confidence.RED]
