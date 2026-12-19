"""The NSE bid details page: subscription by category, checked figure by figure, a newer
snapshot replacing an older one, and the "actual, as of" allotment row next to the scenarios."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest

from capcheck.domain.records import Confidence, ValidationStatus
from capcheck.engine.allotment import plan_allotment, subscription_status
from capcheck.engine.band import build_band
from capcheck.engine.working import build_working
from capcheck.exports.excel import build_ipo_working_xlsx
from capcheck.pipeline.classify import classify
from capcheck.pipeline.extraction import analyse_pdf
from capcheck.policy.engine import evaluate, load_policy
from capcheck.store.repo import IPORecord
from tests.bid_pdf import bid_pdf
from tests.helpers import new_ipo
from tests.test_excel import compile_book
from tests.test_working import IPO, fld, tonbo_like


def _read(data: bytes) -> dict:
    return {r.field: r for r in analyse_pdf(data, "nse_bid_details").results}


def test_reads_every_category_and_checks_each_times_figure():
    assert classify(bid_pdf(), "Bid Details - NSE India.pdf").doc_type == "nse_bid_details"
    got = _read(bid_pdf())
    assert got["subscription_times_qib"].value == Decimal("5.00")
    assert got["qib_shares_bid"].value == 12160045 and got["qib_shares_net_of_anchor"].value == 2432009
    assert got["subscription_times_total"].value == Decimal("2.32")
    assert got["subscription_as_of"].value == "15-Oct-2026 17:00:00"
    times = [f for f in got if f.startswith("subscription_times_")]
    assert len(times) == 7
    # Each figure is printed once; the check bid / offered is what confirms it.
    assert all(got[f].confidence is Confidence.GREEN for f in times)
    assert any(c.startswith("identity: times subscribed, QIB") for c in got["subscription_times_qib"].checks_passed)


def test_a_times_figure_that_does_not_recompute_is_sent_to_a_person():
    got = _read(bid_pdf(times_qib="5.10"))
    qib = got["subscription_times_qib"]
    assert qib.value == Decimal("5.10") and qib.confidence is Confidence.AMBER
    assert any("times subscribed, QIB" in c and "computed 5.00" in c for c in qib.checks_failed)


def _fields(times_qib: str = "5.00", confidence=Confidence.GREEN):
    status = ValidationStatus.VERIFIED if confidence is Confidence.GREEN else ValidationStatus.NEEDS_REVIEW
    sub = [fld("subscription_times_qib", times_qib, unit="x", confidence=confidence, status=status),
           fld("qib_shares_bid", "12160045", unit="count"), fld("qib_shares_net_of_anchor", "2432009", unit="count"),
           fld("subscription_times_total", "2.32", unit="x"),
           fld("total_shares_bid", "19767074", unit="count"),
           fld("total_issue_shares_ex_anchor", "8526033", unit="count")]
    stamp = fld("subscription_as_of", None)
    stamp = stamp.model_copy(update={"value": "15-Oct-2026 17:00:00", "unit": "text"})
    return [*tonbo_like(), fld("min_bid_lot", "21", unit="count"), *sub, stamp]


def _plan(fields, application="500"):
    w = build_working(IPO, fields)
    return plan_allotment(IPO, w, load_policy().rules, application_crore=Decimal(application), times=None,
                          existing_shares=Decimal(0), subscription=subscription_status(fields))


def test_actual_row_uses_the_confirmed_qib_times():
    fields = _fields()
    plan = _plan(fields)
    assert plan.subscription.as_of == "15-Oct-2026 17:00:00" and plan.subscription.qib_times == Decimal("5.00")
    a = plan.actual
    assert a.times == Decimal("5.00") and a.expected_allotment_crore == Decimal(100)
    assert a.lots == (Decimal(100) * 10**7 / 700 / 21).to_integral_value(rounding="ROUND_FLOOR")
    qib_id = next(f.id for f in fields if f.field == "subscription_times_qib")
    assert qib_id in a.metrics[0].input_record_ids  # traced to the NSE figure
    # 5x is below every scenario, so the limits are tested on it.
    assert plan.largest_expected_allotment_crore == a.value_crore
    assert [s.times for s in plan.scenarios] == [25, 50, 75, 100]


def test_an_undersubscribed_book_allots_the_application_in_full():
    plan = _plan(_fields(times_qib="0.40"))
    assert plan.actual.expected_allotment_crore == Decimal(500)


def test_an_unconfirmed_figure_gives_no_actual_row():
    plan = _plan(_fields(confidence=Confidence.AMBER))
    assert plan.actual is None and plan.subscription.qib_times is None
    assert any("not confirmed" in g for g in plan.gaps)
    assert plan.subscription.categories[0].times == Decimal("5.00")  # still shown, marked unconfirmed
    assert plan.subscription.categories[0].confirmed is False


def test_excel_actual_row_and_subscription_table_evaluate(tmp_path):
    fields = _fields()
    w = build_working(IPO, fields)
    policy = load_policy()
    plan = _plan(fields)
    ipo = IPORecord(issuer_name="Tonbo Imaging India Limited", board="mainboard", created_by="analyst", id=IPO)
    data = build_ipo_working_xlsx(ipo=ipo, documents=[], fields=fields, working=w, policy=policy,
                                  result=evaluate(IPO, w.facts, policy), facts=w.facts, generated_by="maker.1",
                                  generated_at=datetime(2026, 12, 16, tzinfo=UTC), band=build_band(IPO, fields),
                                  allotment=plan)
    wb, xl = compile_book(data, tmp_path)
    ws = wb["Allotment"]
    actual = next(r for r in range(1, ws.max_row + 1)
                  if str(ws.cell(r, 14).value or "").startswith("actual QIB subscription"))
    assert xl.evaluate(f"Allotment!B{actual}") == pytest.approx(100)
    assert xl.evaluate(f"Allotment!K{actual}") == "yes"  # the sheet's formula agrees with the engine
    head = next(r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value == "Subscription so far (NSE bid details)")
    qib = head + 3
    assert ws.cell(qib, 1).value == "QIB (net of anchor)"
    assert xl.evaluate(f"Allotment!F{qib}") == "yes"
    formulas = [f"Allotment!{c.coordinate}" for row in ws.iter_rows() for c in row
                if isinstance(c.value, str) and c.value.startswith("=")]
    assert not [a for a in formulas if isinstance(v := xl.evaluate(a), str) and v.startswith("#")]


def _upload(client, ipo_id, data, name):
    return client.post(f"/api/ipos/{ipo_id}/documents", files={"file": (name, data, "application/pdf")},
                       data={"confidentiality": "public", "source_url": "https://www.nseindia.com/bid-details"})


def test_a_newer_snapshot_replaces_the_older_one(env):
    client, repo, *_ = env
    ipo_id = new_ipo(client)
    first = _upload(client, ipo_id, bid_pdf(), "Bid Details 1700.pdf").json()
    assert first["doc_type"] == "nse_bid_details"
    client.post(f"/api/ipos/{ipo_id}/run")
    later = bid_pdf(times_qib="6.00", qib_bid="1,45,92,054", stamp="16-Oct-2026 12:00:00",
                    saved="10/16/26, 12:05 PM")
    _upload(client, ipo_id, later, "Bid Details next day.pdf")
    client.post(f"/api/ipos/{ipo_id}/run")
    latest = {f.field: f for f in repo.latest_fields(UUID(ipo_id))}
    qib = latest["subscription_times_qib"]
    assert qib.value == Decimal("6.00") and qib.status is not ValidationStatus.CONFLICT
    assert any(c.startswith("snapshot: replaces") for c in qib.checks_passed)
    assert latest["subscription_as_of"].value == "16-Oct-2026 12:00:00"
    assert not [f for f in latest.values() if f.status is ValidationStatus.CONFLICT]

    client.put(f"/api/ipos/{ipo_id}/inputs", json={"values": {"application_crore": "500"}})
    note = client.get(f"/api/ipos/{ipo_id}/note").json()
    text = str(note)
    assert "actual, NSE as of 16-Oct-2026 12:00:00" in text and "Subscription so far" in text
