"""The anchor backtest: only what was known before an IPO opened may score it."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from capcheck.engine.track_record import PastIPO
from capcheck.evaluation.backtest import WARM_UP, anchor_score, chance, forward_test, rank_correlation, report

D0 = date(2024, 1, 1)


def ipo(day: int, gain: int, *anchors: str, name: str = "") -> PastIPO:
    return PastIPO(company=name or f"IPO {day}", listed=D0 + timedelta(days=day), issue_price=Decimal(100),
                   opening_price=Decimal(100 + gain), anchors=list(anchors), sources=["https://example.org"])


def test_rank_correlation():
    assert rank_correlation([1, 2, 3, 4], [10, 20, 30, 99]) == pytest.approx(1)
    assert rank_correlation([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1)
    assert rank_correlation([1, 1, 1], [1, 2, 3]) is None  # nothing to order by
    assert chance([1, 2, 3, 4, 5, 6, 7, 8], [1, 2, 3, 4, 5, 6, 7, 8], 1.0) < 0.01


def test_the_score_uses_only_ipos_listed_before_that_day():
    past = [ipo(d, 10, "House A") for d in range(WARM_UP)]
    new = ipo(200, 50, "House A")
    later = [ipo(300 + d, 90, "House A") for d in range(40)]
    day = D0 + timedelta(days=190)
    assert anchor_score(new, [*past, new, *later], day) == 10
    assert anchor_score(new, past[:-1], day) is None  # too little history
    assert anchor_score(ipo(200, 5, "House B"), past, day) is None  # a house without a record


def test_a_record_that_does_predict_is_found_and_reported():
    history = [ipo(d, 30 + d % 3 if d % 2 else 1 + d % 3, "Good" if d % 2 else "Poor") for d in range(120)]
    first = forward_test(history)[0]
    assert first["ipos"] > 50 and first["correlation"] > 0.8 and first["by_chance"] < 0.01
    text, data = report(history)
    assert data["anchors_known"] == 120 and "| Good | 60 | 60 of 60 |" in text and "## Limits" in text
