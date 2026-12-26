"""Figures one document prints once, settled by arithmetic over verified figures elsewhere."""

from decimal import Decimal
from types import SimpleNamespace

from capcheck.domain.records import Confidence, ValidationStatus
from capcheck.pipeline.settle import SINGLE, settle
from tests.test_working import IPO, fld


def once(name, value, unit="INR million", failed=(SINGLE,)):
    return fld(name, value, unit=unit, confidence=Confidence.AMBER).model_copy(update={
        "status": ValidationStatus.NEEDS_REVIEW, "checks_failed": failed})


BASE = [fld("post_offer_shares", "57282100", unit="count"), fld("price_band_upper", "700", unit="INR"),
        fld("price_band_lower", "665", unit="INR"), fld("offer_for_sale_shares", "12174046", unit="count")]


def run(stored, new):
    return {f.field: f for f in settle(SimpleNamespace(latest_fields=lambda _: stored), IPO, new)}


def test_a_market_value_that_equals_shares_times_price_is_verified():
    got = run(BASE, [once("market_cap_at_cap_million", "40097.47")])["market_cap_at_cap_million"]
    assert got.confidence is Confidence.GREEN and got.status is ValidationStatus.VERIFIED and not got.checks_failed
    assert "shares after the offer x cap price" in got.checks_passed[-1] and got.value == Decimal("40097.47")


def test_the_last_digit_must_match_and_nothing_else_may_be_wrong():
    for wrong in (once("market_cap_at_cap_million", "40097.48"),
                  once("market_cap_at_cap_million", "40097.47", failed=(SINGLE, "unit: not stated"))):
        assert run(BASE, [wrong])["market_cap_at_cap_million"].confidence is Confidence.AMBER


def test_an_open_or_missing_input_settles_nothing():
    target = once("market_cap_at_cap_million", "40097.47")
    assert run(BASE[1:], [target])["market_cap_at_cap_million"].confidence is Confidence.AMBER
    unsure = [BASE[0], once("price_band_upper", "700", unit="INR")]
    assert run(unsure, [target])["market_cap_at_cap_million"].confidence is Confidence.AMBER
    offer = once("offer_size_at_cap_million", "8521.83")
    assert run(BASE, [offer])["offer_size_at_cap_million"].confidence is Confidence.GREEN
    reserved = [*BASE, once("employee_reservation_shares", "14285", unit="count")]  # still open
    assert run(reserved, [offer])["offer_size_at_cap_million"].confidence is Confidence.AMBER


def test_a_later_document_completes_the_sum_and_a_person_s_value_is_left_alone():
    target = once("market_cap_at_floor_million", "38092.60")
    assert run([BASE[0], target], [BASE[2]])["market_cap_at_floor_million"].confidence is Confidence.GREEN
    by_person = target.model_copy(update={"created_by": "maker.1"})
    assert "market_cap_at_floor_million" not in run([BASE[0], by_person], [BASE[2]])


def test_settling_an_earlier_document_s_value_makes_a_new_record():
    from capcheck.store.repo import InMemoryRepository
    repo = InMemoryRepository()
    repo.add_fields([BASE[0], once("market_cap_at_floor_million", "38092.60")], reason="read")
    saved = repo.add_fields(settle(repo, IPO, [BASE[2]]), reason="read")  # raised on PostgreSQL: the id was reused
    done = next(f for f in saved if f.field == "market_cap_at_floor_million")
    first = repo.field_history(IPO, "market_cap_at_floor_million", None)[0]
    assert done.version == 2 and done.supersedes_id == first.id and done.id != first.id
