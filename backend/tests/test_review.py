from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from capcheck.domain.records import Confidence, Criticality, ExtractedField, SourceRef, ValidationStatus
from capcheck.review import ReviewError, approval_state, decide, make_submission, open_items, review_batch, review_field
from capcheck.store.repo import AnalystInputsRecord
from tests.helpers import new_ipo, sign_in
from tests.test_working import fld, tonbo_like

IPO = uuid4()


def amber(field="offer_expenses", value="33"):
    return fld(field, value, unit="INR", confidence=Confidence.AMBER).model_copy(update={
        "ipo_id": IPO, "status": ValidationStatus.NEEDS_REVIEW, "checks_failed": ("agreement: single location only",)})


# --- rules -----------------------------------------------------------------------------


def test_accept_and_correct_add_versions_and_never_edit():
    f = amber()
    accepted = review_field(f, user="maker.1", action="accept", expected_version=1, value=None, reason=None)
    assert accepted.id != f.id and accepted.value == f.value and accepted.created_by == "maker.1"
    assert accepted.status is ValidationStatus.VERIFIED and "confirmed by maker.1" in accepted.checks_passed[-1]
    assert f.created_by == "system"  # the original is untouched

    fixed = review_field(f, user="maker.1", action="correct", expected_version=1, value=Decimal("35"),
                         reason="page 7 prints 35 in the offer table")
    assert fixed.value == Decimal("35") and fixed.status is ValidationStatus.CORRECTED and "was 33" in fixed.note

    with pytest.raises(ReviewError, match="changed"):
        review_field(f, user="maker.1", action="accept", expected_version=2, value=None, reason=None)
    with pytest.raises(ReviewError, match="reason"):
        review_field(f, user="maker.1", action="correct", expected_version=1, value=Decimal("35"), reason="typo")
    blank = f.model_copy(update={"value": None})
    with pytest.raises(ReviewError, match="no value to accept"):
        review_field(blank, user="maker.1", action="accept", expected_version=1, value=None, reason=None)


def test_corrections_keep_the_field_kind():
    """Text stays text, a date is an ISO date, a number is a number; the wrong kind is refused."""
    text = amber("promoters", "1").model_copy(update={"value": "Arvind Kondangi Lakshmikumar", "unit": "text"})
    fixed = review_field(text, user="maker.1", action="correct", expected_version=1,
                         value="Arvind Kondangi Lakshmikumar and Ankit Kumar", reason="the cover page names both")
    assert fixed.value == "Arvind Kondangi Lakshmikumar and Ankit Kumar" and fixed.status is ValidationStatus.CORRECTED
    assert "was Arvind Kondangi Lakshmikumar" in fixed.note
    with pytest.raises(ReviewError, match="text"):
        review_field(text, user="maker.1", action="correct", expected_version=1, value="   ",
                     reason="blank is not a name")

    when = amber("offer_open_date", "1").model_copy(update={"value": "2026-10-15", "unit": "date"})
    fixed = review_field(when, user="maker.1", action="correct", expected_version=1, value="2026-10-16",
                         reason="the timetable prints the 16th")
    assert fixed.value == "2026-10-16"
    for bad in ("16 October 2026", "2026-13-01", "2026-10-5", "16/10/2026"):
        with pytest.raises(ReviewError, match="YYYY-MM-DD"):
            review_field(when, user="maker.1", action="correct", expected_version=1, value=bad, reason="wrong format")

    number = amber()
    assert review_field(number, user="maker.1", action="correct", expected_version=1, value="1,234.50",
                        reason="page 7 prints 1,234.50").value == Decimal("1234.50")
    with pytest.raises(ReviewError, match="number"):
        review_field(number, user="maker.1", action="correct", expected_version=1, value="thirty five",
                     reason="words are not a figure")
    with pytest.raises(ReviewError, match="needs the value"):
        review_field(number, user="maker.1", action="correct", expected_version=1, value=None, reason="no value given")


RHP_ID = UUID(int=7)


def on_page(f, page=146, document=RHP_ID):
    return f.model_copy(update={"source": SourceRef(document_id=document, file_name="rhp.pdf", page=page,
                                                    bbox=(0, 0, 10, 10), quote="as printed")})


def test_values_on_one_page_are_confirmed_together_each_on_its_own_record():
    a, b = on_page(amber("peer_01_nav", "90.02")), on_page(amber("peer_01_eps_basic", "10.93"))
    done = review_batch([a, b], user="maker.1", versions=[1, 1])
    assert [d.value for d in done] == [a.value, b.value] and {d.created_by for d in done} == {"maker.1"}
    assert all("confirmed by maker.1 against the document on page 146" in d.checks_passed for d in done)
    assert "the 2 values on this page" in done[0].reason and open_items(done) == []
    with pytest.raises(ReviewError, match="same page"):
        review_batch([a, on_page(b, page=147)], user="maker.1", versions=[1, 1])
    with pytest.raises(ReviewError, match="changed"):
        review_batch([a, b], user="maker.1", versions=[1, 2])
    # A value with any other problem, or a blank one, is never swept along with the rest.
    off = b.model_copy(update={"checks_failed": ("agreement: single location only", "identity: off by 3")})
    for alone in (off, b.model_copy(update={"value": None}), b.model_copy(update={"confidence": Confidence.RED})):
        with pytest.raises(ReviewError, match="decision of its own"):
            review_batch([a, alone], user="maker.1", versions=[1, 1])


def test_a_value_the_document_prints_as_na_is_not_a_review_item():
    na = on_page(amber("peer_01_ronw", "1")).model_copy(update={
        "value": None, "confidence": Confidence.RED, "status": ValidationStatus.MISSING,
        "criticality": Criticality.NON_CRITICAL, "note": "printed as NA: not stated for this peer"})
    assert open_items([na]) == []
    assert open_items([na.model_copy(update={"criticality": Criticality.CRITICAL})])  # a critical one still is
    assert open_items([na.model_copy(update={"source": None})])  # and so is one nobody found on a page


def test_accepting_twice_adds_nothing():
    first = review_field(amber(), user="maker.1", action="accept", expected_version=1, value=None, reason=None)
    again = first.model_copy(update={"version": 2})
    with pytest.raises(ReviewError, match="already confirmed"):
        review_field(again, user="maker.1", action="accept", expected_version=2, value=None, reason=None)
    # A different maker may confirm it too; the record keeps one "confirmed by" line, the latest.
    second = review_field(again, user="maker.2", action="accept", expected_version=2, value=None, reason=None)
    confirmations = [c for c in second.checks_passed if c.startswith("confirmed by")]
    assert len(confirmations) == 1 and "maker.2" in confirmations[0]


def test_submission_blocked_by_open_critical_fields_only():
    green = [f.model_copy(update={"ipo_id": IPO}) for f in tonbo_like()]
    with pytest.raises(ReviewError) as exc:
        make_submission(IPO, [*green, amber()], None, "v1", "maker.1", None)
    assert exc.value.details[0]["field"] == "offer_expenses"
    minor = amber().model_copy(update={"criticality": Criticality.NON_CRITICAL})
    sub = make_submission(IPO, [*green, minor], None, "v1", "maker.1", "ready")
    assert sub.preparers == ("maker.1",) and len(sub.snapshot_sha256) == 64
    assert open_items([*green, minor]) == [minor]  # still listed, but does not block


def test_open_critical_values_need_a_reason_to_approve_but_not_to_return():
    fields = [*[f.model_copy(update={"ipo_id": IPO}) for f in tonbo_like()], amber()]
    sub = make_submission(IPO, fields, None, "v1", "maker.1", "registrar has not confirmed it", with_open_items=True)
    state = approval_state(fields, None, "v1", sub, None)
    assert [f.field for f in state.open_critical] == ["offer_expenses"]

    def go(decision, reason):
        return decide(sub, sub, None, sub.snapshot_sha256, checker="checker.1", decision=decision, reason=reason,
                      critical_open=state.open_critical)

    for reason in (None, "fine", "          "):
        with pytest.raises(ReviewError, match="still open") as exc:
            go("approved", reason)
        assert exc.value.status == 422 and exc.value.details == [{"field": "offer_expenses"}]
    assert go("approved", "accepted for an early look").reason == "accepted for an early look"
    assert go("rejected", "settle the offer expenses first").decision == "rejected"


def test_choosing_to_send_open_values_needs_no_reason_when_none_is_critical():
    minor = amber().model_copy(update={"criticality": Criticality.NON_CRITICAL})
    sub = make_submission(IPO, [minor], None, "v1", "maker.1", None, with_open_items=True)
    assert approval_state([minor], None, "v1", sub, None).label == "Submitted: awaiting checker"


def test_checker_rules():
    fields = [f.model_copy(update={"ipo_id": IPO}) for f in tonbo_like()]
    reviewed = review_field(amber(), user="maker.2", action="accept", expected_version=1, value=None, reason=None)
    inputs = AnalystInputsRecord(ipo_id=IPO, values={"rating": "CRISIL A+"}, created_by="maker.3")
    sub = make_submission(IPO, [*fields, reviewed], inputs, "v1", "maker.1", None)
    assert sub.preparers == ("maker.1", "maker.2", "maker.3")

    def go(**kw):
        args = {"checker": "checker.1", "decision": "approved", "reason": None, **kw}
        return decide(sub, sub, None, sub.snapshot_sha256, **args)

    for preparer in sub.preparers:  # nobody who prepared any part may approve
        with pytest.raises(ReviewError, match="another checker") as exc:
            go(checker=preparer)
        assert exc.value.status == 403
    with pytest.raises(ReviewError, match="evidence changed"):
        decide(sub, sub, None, "0" * 64, checker="checker.1", decision="approved", reason=None)
    with pytest.raises(ReviewError, match="reason"):
        go(decision="rejected")
    dec = go()
    with pytest.raises(ReviewError, match="already approved by checker.1"):
        decide(sub, sub, dec, sub.snapshot_sha256, checker="checker.2", decision="approved", reason=None)

    assert approval_state([*fields, reviewed], inputs, "v1", sub, dec).state == "approved"
    changed = inputs.__class__(ipo_id=IPO, values={"rating": "CRISIL A"}, created_by="maker.3", version=2)
    stale = approval_state([*fields, reviewed], changed, "v1", sub, dec)
    assert stale.state == "stale" and stale.label.startswith("Draft")


# --- through the API -------------------------------------------------------------------


def seeded(env):
    client, repo, audit, _ = env
    ipo_id = new_ipo(client)
    repo.add_fields([f.model_copy(update={"ipo_id": UUID(ipo_id)}) for f in tonbo_like()]
                    + [amber().model_copy(update={"ipo_id": UUID(ipo_id)})], reason="test seed")
    return client, repo, audit, ipo_id


def test_maker_checker_flow(env):
    client, repo, audit, ipo_id = seeded(env)
    status = client.get(f"/api/ipos/{ipo_id}/approval").json()
    assert status["state"] == "draft" and [i["field"] for i in status["open_items"]] == ["offer_expenses"]

    blocked = client.post(f"/api/ipos/{ipo_id}/submissions", json={})
    assert blocked.status_code == 409 and blocked.json()["detail"]["open_items"][0]["field"] == "offer_expenses"

    url = f"/api/ipos/{ipo_id}/fields/offer_expenses/review"
    r = client.post(url, json={"expected_version": 1, "action": "accept"})
    assert r.status_code == 200 and r.json()["version"] == 2 and r.json()["created_by"] == "maker.1"
    assert client.post(url, json={"expected_version": 1, "action": "accept"}).status_code == 409  # stale version
    saved = client.put(f"/api/ipos/{ipo_id}/inputs",
                       json={"values": {"rating": "CRISIL A+"}, "reason": "rating letter"})
    assert saved.json()["version"] == 1

    sub = client.post(f"/api/ipos/{ipo_id}/submissions", json={"note": "ready for review"}).json()
    assert sub["preparers"] == ["maker.1"] and client.get(f"/api/ipos/{ipo_id}/approval").json()["state"] == "submitted"
    decide_url = f"/api/submissions/{sub['id']}/decision"
    assert client.post(decide_url, json={"decision": "approve"}).status_code == 403  # a maker cannot decide

    sign_in(client, "checker.1")
    assert client.post(url, json={"expected_version": 2, "action": "accept"}).status_code == 403  # checker can't edit
    assert client.post(decide_url, json={"decision": "return"}).status_code == 422  # returning needs a reason
    r = client.post(decide_url, json={"decision": "approve"})
    assert r.status_code == 201 and r.json()["decision"] == "approved"
    assert client.post(decide_url, json={"decision": "approve"}).status_code == 409
    status = client.get(f"/api/ipos/{ipo_id}/approval").json()
    assert status["state"] == "approved" and status["label"].startswith("Approved by checker.1")

    xlsx = client.post(f"/api/ipos/{ipo_id}/exports/working.xlsx")
    assert xlsx.headers["x-capcheck-approval"] == "approved"

    # Any later change makes the approval stale; outputs then say draft.
    sign_in(client, "maker.1")
    client.put(f"/api/ipos/{ipo_id}/inputs", json={"values": {"rating": "CRISIL A"}, "reason": "rating revised"})
    assert client.get(f"/api/ipos/{ipo_id}/approval").json()["state"] == "stale"
    assert client.post(f"/api/ipos/{ipo_id}/exports/working.xlsx").headers["x-capcheck-approval"] == "stale"
    actions = [e.action for e in audit.store.all()]
    assert {"field_reviewed", "inputs_saved", "submitted_for_approval", "submission_approved"} <= set(actions)
    verified = client.get("/api/audit/verify").json()
    assert verified["ok"] and verified["checkpoint"]["ok"] and verified["checkpoint"]["count"] == 1
    approved_seq = next(e.seq for e in audit.store.all() if e.action == "submission_approved")
    assert verified["checkpoint"]["seq"] == approved_seq  # signed right after the decision
    # Deleting the newest events leaves an intact chain; the signed checkpoint still catches it.
    del audit.store._events[approved_seq - 1:]
    verified = client.get("/api/audit/verify").json()
    assert not verified["ok"] and "log truncated" in verified["checkpoint"]["reason"]


def test_admin_signs_a_checkpoint_and_checkpoints_persist_to_a_file(env, tmp_path):
    from capcheck.audit.checkpoints import Checkpoints, FileSink, load_key, new_key

    client, _, audit, _ = env
    assert client.post("/api/audit/checkpoints").status_code == 403  # makers cannot
    sign_in(client, "admin.1")
    r = client.post("/api/audit/checkpoints")
    assert r.status_code == 201 and r.json()["public_key_pem"].startswith("-----BEGIN PUBLIC KEY-----")
    assert client.get("/api/audit/verify").json()["checkpoint"]["ok"]
    # The file sink appends one line per checkpoint; a new process reads the latest back.
    new_key(tmp_path / "k.pem")
    with pytest.raises(SystemExit):
        new_key(tmp_path / "k.pem")  # never overwritten
    first = Checkpoints(load_key(tmp_path / "k.pem"), FileSink(tmp_path / "cp.jsonl"))
    first.issue(audit)
    audit.record(actor="maker.1", role="maker", action="later_event", entity="ipo")
    first.issue(audit)
    again = Checkpoints(load_key(tmp_path / "k.pem"), FileSink(tmp_path / "cp.jsonl"))
    latest, result = again.verify(audit)
    assert again.sink.count() == 2 and latest.seq == len(audit.store.all()) and result.ok


def test_submitting_with_open_critical_values_needs_a_reason_from_both_people(env):
    client, _, audit, ipo_id = seeded(env)
    url = f"/api/ipos/{ipo_id}/submissions"
    assert client.get(f"/api/ipos/{ipo_id}/approval").json()["open_items"][0]["critical"] is True
    assert client.post(url, json={"note": "awaiting the price band"}).status_code == 409  # never by accident
    assert client.post(url, json={"with_open_items": True}).status_code == 422
    assert client.post(url, json={"with_open_items": True, "note": "  short  "}).status_code == 422
    sub = client.post(url, json={"with_open_items": True, "note": "offer expenses awaited from the registrar"})
    assert sub.status_code == 201

    status = client.get(f"/api/ipos/{ipo_id}/approval").json()
    assert status["state"] == "submitted" and "1 critical value still open" in status["label"]
    assert [i["field"] for i in status["open_items"]] == ["offer_expenses"]  # submitting settles nothing
    event = next(e for e in audit.store.all() if e.action == "submitted_for_approval")
    assert [x["field"] for x in event.after["open_critical"]] == ["offer_expenses"]

    sign_in(client, "checker.1")
    decide_url = f"/api/submissions/{sub.json()['id']}/decision"
    assert client.post(decide_url, json={"decision": "approve"}).status_code == 422
    r = client.post(decide_url, json={"decision": "approve", "reason": "accepted for now"})
    assert r.status_code == 201
    status = client.get(f"/api/ipos/{ipo_id}/approval").json()
    assert status["state"] == "approved" and "1 critical value still open" in status["label"]  # outputs print this
    event = next(e for e in audit.store.all() if e.action == "submission_approved")
    assert [x["field"] for x in event.after["open_critical"]] == ["offer_expenses"]


def test_checker_who_reviewed_a_field_cannot_approve(env):
    client, repo, _, ipo_id = seeded(env)
    # maker.2 reviews the field, maker.1 submits; a checker named in neither may approve.
    sign_in(client, "maker.2")
    client.post(f"/api/ipos/{ipo_id}/fields/offer_expenses/review", json={"expected_version": 1, "action": "accept"})
    sign_in(client, "maker.1")
    sub = client.post(f"/api/ipos/{ipo_id}/submissions", json={}).json()
    assert sub["preparers"] == ["maker.1", "maker.2"]


def test_machine_reread_does_not_override_a_person(env):
    from capcheck.pipeline.extraction import respect_reviews

    client, repo, _, ipo_id = seeded(env)
    client.post(f"/api/ipos/{ipo_id}/fields/offer_expenses/review",
                json={"expected_version": 1, "action": "correct", "value": "35", "reason": "offer table on page 7"})
    same = amber("offer_expenses", "35").model_copy(update={"ipo_id": UUID(ipo_id)})
    other = amber("offer_expenses", "33").model_copy(update={"ipo_id": UUID(ipo_id)})
    assert respect_reviews(repo, UUID(ipo_id), [same]) == []
    [flagged] = respect_reviews(repo, UUID(ipo_id), [other])
    assert flagged.confidence is Confidence.AMBER and "confirmed by maker.1" in flagged.checks_failed[-1]


def test_ai_text_waits_in_the_review_queue_until_a_person_accepts_it():
    from capcheck.review import reviewed_by_person

    draft = ExtractedField(ipo_id=uuid4(), field="ai_text_overview", value="The company designs imaging systems.",
                           unit="text", confidence=Confidence.AMBER, status=ValidationStatus.NEEDS_REVIEW,
                           criticality=Criticality.NON_CRITICAL, created_by="ai:gpt-test")
    assert not reviewed_by_person(draft) and open_items([draft]) == [draft]
    accepted = review_field(draft, user="maker.1", action="accept", expected_version=1, value=None, reason=None)
    assert reviewed_by_person(accepted) and open_items([accepted]) == []


def test_text_and_date_corrections_over_the_api(env):
    client, repo, _, _ = env
    ipo_id = new_ipo(client)
    base = tonbo_like()[0].model_copy(update={"ipo_id": UUID(ipo_id), "confidence": Confidence.AMBER,
                                              "status": ValidationStatus.NEEDS_REVIEW})
    repo.add_fields([base.model_copy(update={"id": uuid4(), "field": "registrar",
                                             "value": "KFin Technologies", "unit": "text"}),
                     base.model_copy(update={"id": uuid4(), "field": "offer_close_date",
                                             "value": "2026-10-19", "unit": "date"}),
                     base.model_copy(update={"id": uuid4(), "field": "min_bid_lot",
                                             "value": Decimal("21"), "unit": "count"})],
                    reason="test seed")
    url = f"/api/ipos/{ipo_id}/fields"
    body = {"expected_version": 1, "action": "correct", "reason": "the cover page prints the full name"}
    r = client.post(f"{url}/registrar/review", json={**body, "value": "KFin Technologies Limited"})
    assert r.status_code == 200 and r.json()["value"] == "KFin Technologies Limited", r.text
    r = client.post(f"{url}/offer_close_date/review", json={**body, "value": "2026-10-20"})
    assert r.status_code == 200 and r.json()["value"] == "2026-10-20"
    r = client.post(f"{url}/offer_close_date/review", json={**{**body, "expected_version": 2}, "value": "20 Oct 2026"})
    assert r.status_code == 422 and "YYYY-MM-DD" in r.text
    r = client.post(f"{url}/min_bid_lot/review", json={**body, "value": "22"})
    assert r.status_code == 200 and Decimal(r.json()["value"]) == 22
    r = client.post(f"{url}/min_bid_lot/review", json={**{**body, "expected_version": 2}, "value": "twenty-two"})
    assert r.status_code == 422 and "number" in r.text
    history = client.get(f"{url}/registrar/history").json()
    assert [h["value"] for h in history] == ["KFin Technologies", "KFin Technologies Limited"]


def test_one_page_confirmed_through_the_api(env):
    client, repo, audit, ipo_id = seeded(env)
    page = [on_page(amber(n, v)).model_copy(update={"ipo_id": UUID(ipo_id)})
            for n, v in (("peer_01_nav", "90.02"), ("peer_02_nav", "310.08"))]
    repo.add_fields(page, reason="test seed")
    url = f"/api/ipos/{ipo_id}/fields-review"
    items = [{"field": f.field, "expected_version": 1} for f in page]
    assert client.post(url, json={"items": [*items, items[0]]}).status_code == 422
    assert client.post(url, json={"items": [*items, {"field": "nothing", "expected_version": 1}]}).status_code == 404
    assert client.post(url, json={"items": [{**items[0], "expected_version": 9}, items[1]]}).status_code == 409
    assert {f.version for f in repo.latest_fields(UUID(ipo_id)) if f.field.endswith("_nav")} == {1}  # all or nothing
    r = client.post(url, json={"items": items})
    assert r.status_code == 200 and [x["version"] for x in r.json()] == [2, 2]
    events = [e for e in audit.store.all() if e.action == "field_reviewed"]
    assert [e.after["field"] for e in events[-2:]] == ["peer_01_nav", "peer_02_nav"]
    sign_in(client, "checker.1")
    assert client.post(url, json={"items": items}).status_code == 403


def test_values_the_document_does_not_print_are_confirmed_as_one_list(env):
    client, repo, audit, ipo_id = seeded(env)

    def absent(name, crit=Criticality.NON_CRITICAL):
        return amber(name, "1").model_copy(update={
            "ipo_id": UUID(ipo_id), "value": None, "source": None, "confidence": Confidence.RED,
            "criticality": crit, "checks_failed": ("no candidate found",)})

    fields = [absent("employee_trust_shares_pre"), absent("order_book"), absent("cap_price_x", Criticality.CRITICAL)]
    repo.add_fields(fields, reason="test seed")
    url = f"/api/ipos/{ipo_id}/fields-review"
    items = [{"field": f.field, "expected_version": 1} for f in fields]
    assert client.post(url, json={"items": items}).status_code == 422  # a critical value is never in the list
    r = client.post(url, json={"items": items[:2]})
    assert r.status_code == 200 and all(x["value"] is None and x["status"] == "missing" for x in r.json())
    left = {f.field for f in open_items(repo.latest_fields(UUID(ipo_id)))}
    assert "cap_price_x" in left and not {"employee_trust_shares_pre", "order_book"} & left
    events = [e for e in audit.store.all() if e.action == "field_reviewed"]
    assert [e.after["action"] for e in events[-2:]] == ["not_in_document"] * 2
