"""The anchor track record: counted from a cited file, never invented, always beside the whole sample."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from capcheck.engine.track_record import MIN_IPOS, PastIPO, house_of, load_history, outcome, track_record


def past(i, gain, anchors, mf=None):
    return PastIPO(company=f"Co {i}", listed=date(2024, 1, i + 1), issue_price=Decimal(100),
                   opening_price=Decimal(100 + gain), anchors=anchors, sources=["https://example.com/s"],
                   change_pct=(Decimal(gain), None, None), index_pct=(Decimal(12), None, None), mf_share_pct=mf)


def book(*rows, usable=True):
    return SimpleNamespace(investors=[SimpleNamespace(
        usable=usable, name=SimpleNamespace(value=n), share_pct=SimpleNamespace(result=Decimal(p))) for n, p in rows])


@pytest.mark.parametrize(("printed", "house"), [
    ("SBI INFRASTRUCTURE FUND", "SBI Mutual Fund"),
    ("SBI LIFE INSURANCE COMPANY LIMITED", "SBI Life Insurance"),
    ("ICICI PRUDENTIAL SMALLCAP FUND", "ICICI Prudential Mutual Fund"),
    ("ICICI PRUDENTIAL LIFE INSURANCE COMPANY LIMITED", "ICICI Prudential Life Insurance"),
    ("KOTAK MAHINDRA LIFE INSURANCE COMPANY LTD", "Kotak Mahindra Life Insurance"),
    ("KOTAK MAHINDRA TRUSTEE CO LTD A/C KOTAK SERVICES FUND", "Kotak Mutual Fund"),
    ("NIPPON LIFE INDIA TRUSTEE LTD- A/C NIPPON INDIA VALUE FUND", "Nippon India Mutual Fund"),
    ("SBI GENERAL INSURANCE COMPANY LIMITED", None),
    ("HDFC BANK LIMITED", None),
    ("THE PRUDENTIAL ASSURANCE COMPANY LIMITED", None),
])
def test_a_scheme_counts_under_its_house(printed, house):
    assert house_of(printed) == house


def test_schemes_of_one_house_are_added_and_compared_with_the_whole_sample():
    history = tuple([past(i, 10 + i, ["SBI Mutual Fund"]) for i in range(MIN_IPOS)] + [past(9, -20, ["Nomura"])])
    r = track_record(book(("SBI INFRASTRUCTURE FUND", "6"), ("SBI MAGNUM FUND", "4"), ("NOMURA FUNDS IRELAND", "3")),
                     history)
    sbi, nomura = r.houses
    assert (sbi.house, sbi.book_pct) == ("SBI Mutual Fund", Decimal(10))
    assert (sbi.outcome.ipos, sbi.outcome.rose, sbi.outcome.median_gain_pct) == (5, 5, Decimal(12))
    assert nomura.outcome is None  # one IPO is not a record
    assert (r.sample.ipos, r.sample.rose) == (6, 5)
    assert r.book_pct_covered == Decimal(10)


def test_unverified_rows_and_unknown_houses_give_no_record():
    history = tuple(past(i, 5, ["SBI Mutual Fund"]) for i in range(6))
    assert not track_record(book(("SBI INFRASTRUCTURE FUND", "6"), usable=False), history).available
    assert not track_record(book(("HELIOS SMALL CAP FUND", "6")), history).available


def test_the_mutual_fund_split_needs_enough_ipos():
    few = tuple(past(i, i, ["Nomura"], mf=Decimal(30 + i)) for i in range(2 * MIN_IPOS - 1))
    assert track_record(book(), few).mf_above is None
    enough = (*few, past(20, 40, ["Nomura"], mf=Decimal(60)))
    r = track_record(book(), enough)
    assert r.mf_above.ipos + r.mf_below.ipos == 10


def test_nothing_known_only_after_this_issue_opens_is_counted():
    history = tuple(past(i, 10, ["SBI Mutual Fund"]) for i in range(8))  # listed 1 to 8 January 2024
    r = track_record(book(("SBI INFRASTRUCTURE FUND", "6")), history, as_of=date(2024, 2, 5))
    assert r.sample.ipos == 8
    assert r.sample.after(30).ipos == 5  # 30 days after 1 to 5 January had passed before 5 February
    early = track_record(book(("SBI INFRASTRUCTURE FUND", "6")), history, as_of=date(2024, 1, 4))
    assert early.sample.ipos == 3 and early.houses[0].outcome is None


def test_the_gap_to_the_index_and_its_range():
    o = outcome([past(i, g, ["Nomura"]) for i, g in enumerate((2, 10, 20, 30))])
    h = o.after(30)
    assert (h.ipos, h.rose, h.compared, h.beat_index) == (4, 4, 4, 2)
    assert h.median_change_pct == Decimal(15) and h.median_vs_index == Decimal(3)
    assert Decimal(14) < h.beat_low_pct < Decimal(16) and Decimal(84) < h.beat_high_pct < Decimal(86)
    assert o.after(90) is None  # no figure, no result


def test_every_past_ipo_is_filed_once_and_its_anchors_are_cited():
    history = load_history()
    known = [i for i in history if i.anchors]
    assert len(history) >= 300 and len(known) >= 100
    assert len({(i.company, i.listed) for i in history}) == len(history)
    assert {i.listed.year for i in history} == {2023, 2024, 2025, 2026}
    for i in history:
        assert i.issue_price > 0 and i.opening_price > 0 and i.filed_in >= 1
        assert all((c is None) or -100 < c < 1000 for c in i.change_pct), i.company
    for i in known:
        assert i.sources and all(u.startswith("https://") for u in i.sources) and i.sector
        assert len(i.anchors) == len(set(i.anchors)) and all(house_of(a) == a for a in i.anchors), i.company
