import hashlib
import io
import os
from decimal import Decimal
from uuid import UUID, uuid4

import openpyxl
import pytest

from tests.helpers import new_ipo, sign_in, upload
from tests.test_excel import compile_book
from tests.test_upload_checks import make_pdf
from tests.test_working import fld, tonbo_like

RHP_PATH = os.environ.get("CAPCHECK_TONBO_RHP", "../../data_pack/public/Tonbo_RHP.pdf")
AD_PATH = os.environ.get("CAPCHECK_TONBO_AD", "../../data_pack/public/Tonbo_Price_Band_Ad.pdf")


def test_health(env):
    client, *_ = env
    assert client.get("/health").json()["status"] == "ok"
    mode = client.get("/api/ai-mode").json()
    assert mode["ai_mode"] == "deterministic_only" and "key" not in str(mode).lower()


def test_ipo_lifecycle(env):
    client, _, audit, _ = env
    r = client.post("/api/ipos", json={"issuer_name": "Tonbo Imaging India Limited"})
    assert r.json()["created_by"] == "maker.1"
    assert client.get(f"/api/ipos/{r.json()['id']}").json()["issuer_name"] == "Tonbo Imaging India Limited"
    event = audit.store.all()[-1]
    assert (event.actor, event.role) == ("maker.1", "maker")
    assert client.get(f"/api/ipos/{uuid4()}").status_code == 404


def test_upload_registers_and_sanitises(env):
    client, _, _, tmp_path = env
    ipo_id = new_ipo(client)
    r = upload(client, ipo_id, make_pdf(2, javascript=True), name="../../Tonbo RHP.pdf")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["page_count"] == 2 and body["file_name"] == "Tonbo RHP.pdf"
    assert "/OpenAction" in body["active_content_removed"]
    assert (tmp_path / "sanitised" / f"{body['sha256']}.pdf").exists()
    assert [d["id"] for d in client.get(f"/api/ipos/{ipo_id}/documents").json()] == [body["id"]]
    assert upload(client, ipo_id, make_pdf(2, javascript=True)).status_code == 409  # same file again


def test_upload_rejections(env):
    client, _, audit, tmp_path = env
    ipo_id = new_ipo(client)
    r = upload(client, ipo_id, b"MZ\x90 not a pdf", name="invoice.pdf")
    assert r.status_code == 422 and "not a PDF" in r.json()["detail"]
    assert not (tmp_path / "originals").exists()
    assert audit.store.all()[-1].action == "upload_rejected"
    assert upload(client, str(uuid4()), make_pdf()).status_code == 404  # unknown IPO
    assert upload(client, ipo_id, make_pdf(), doc_type="shell_script").status_code == 422


def test_extraction_only_for_offer_documents(env):
    client, *_ = env
    ipo_id = new_ipo(client)
    doc = upload(client, ipo_id, make_pdf(), doc_type="exposure_summary").json()
    assert client.post(f"/api/documents/{doc['id']}/extract").status_code == 422


def test_failed_extraction_is_recorded(env):
    client, _, audit, _ = env
    ipo_id = new_ipo(client)
    doc = upload(client, ipo_id, make_pdf(3)).json()  # blank pages: no table of contents
    job = client.post(f"/api/documents/{doc['id']}/extract").json()
    assert job["status"] == "failed" and "table of contents" in job["error"]
    assert client.get(f"/api/jobs/{job['id']}").json()["status"] == "failed"
    assert audit.store.all()[-1].action == "extraction_failed"


def test_working_and_policy_use_verified_fields(env):
    client, repo, audit, _ = env
    ipo_id = new_ipo(client)
    repo.add_fields([f.model_copy(update={"ipo_id": UUID(ipo_id)}) for f in tonbo_like()], reason="test seed")

    working = client.get(f"/api/ipos/{ipo_id}/working").json()
    mcap = next(m for m in working["metrics"] if m["metric"] == "market_cap")
    assert Decimal(mcap["result"]) == Decimal("4009.747") and len(mcap["input_record_ids"]) == 2
    assert working["policy_facts"]["annual_pat_crore"].keys() == {"FY24", "FY25", "FY26"}
    assert client.get(f"/api/ipos/{ipo_id}/working", params={"price_point": "mid"}).status_code == 422

    body = {"free_float_pct": "21.25", "rating": "CRISIL A+", "rating_outlook": "Stable"}
    data = client.post(f"/api/ipos/{ipo_id}/policy/evaluate", json=body).json()
    statuses = {t["rule_id"]: t["status"] for t in data["tests"]}
    assert statuses["min_market_cap"] == "pass" and statuses["profitability_3y"] == "conditional"  # Jun-2026 loss
    assert statuses["rating_floor"] == "pass" and statuses["bank_holding_lt_1pct"] == "manual_review"
    assert data["conclusion"].startswith("blocked")
    event = audit.store.all()[-1]
    assert event.action == "policy_evaluated" and event.after["analyst_inputs"]["rating"] == "CRISIL A+"
    assert client.get("/api/audit/verify").json()["ok"]

    # Document facts cannot be typed in: they come only from verified fields.
    typed = client.post(f"/api/ipos/{ipo_id}/policy/evaluate", json={"market_cap_crore": "99999"})
    assert typed.status_code == 422
    assert client.post(f"/api/ipos/{ipo_id}/policy/evaluate", json={"recommend": "subscribe"}).status_code == 422
    assert client.post(f"/api/ipos/{uuid4()}/policy/evaluate", json={}).status_code == 404


def test_application_drives_allotment_scenarios_and_limits(env):
    client, repo, _, _ = env
    ipo_id = new_ipo(client)
    extra = [fld("qib_portion_pct", "50", unit="percent"), fld("anchor_portion_pct_of_qib", "60", unit="percent"),
             fld("min_bid_lot", "21", unit="count")]
    repo.add_fields([f.model_copy(update={"ipo_id": UUID(ipo_id)}) for f in tonbo_like(*extra)], reason="test seed")
    body = {"application_crore": "500", "oversubscription_times": ["25", "50"], "bank_existing_shares": "0",
            "group_existing_exposure_crore": "0",
            "limits_book": {"net_worth_crore": "1000", "lines": [
                {"id": "single_scrip", "name": "Single scrip", "kind": "internal", "basis": "net_worth",
                 "pct": "10", "current_exposure_crore": "0"}]}}
    data = client.post(f"/api/ipos/{ipo_id}/policy/evaluate", json=body).json()
    plan = data["allotment"]
    assert Decimal(plan["full_book_crore"]).quantize(Decimal("0.01")) == Decimal("595.84")
    assert [Decimal(s["times"]) for s in plan["scenarios"]] == [25, 50] and plan["within_full_book"]
    # No allotment typed: the policy limits are tested on the lowest-multiple scenario.
    assert data["allotment_source"] == "lowest oversubscription scenario"
    assert Decimal(data["facts"]["proposed_allotment_crore"]) == Decimal(plan["scenarios"][0]["value_crore"])
    statuses = {t["rule_id"]: t["status"] for t in data["tests"]}
    assert statuses["bank_holding_lt_1pct"] == "pass" and statuses["group_industry_cap"] == "pass"
    assert data["limits"][0]["status"] == "fail"  # 500 cr is above 10% of a 1,000 cr net worth

    typed = client.post(f"/api/ipos/{ipo_id}/policy/evaluate", json={**body, "proposed_allotment_crore": "60"}).json()
    assert typed["allotment_source"] == "typed"
    assert {t["rule_id"]: t["status"] for t in typed["tests"]}["group_industry_cap"] == "fail"  # above 50 cr
    bad = {**body, "oversubscription_times": ["1"]}
    assert client.post(f"/api/ipos/{ipo_id}/policy/evaluate", json=bad).status_code == 422


def test_price_band_shows_both_ends_and_where_the_policy_depends_on_it(env):
    client, repo, _, _ = env
    ipo_id = new_ipo(client)
    # 2.9 crore post-offer shares: market cap ₹1,928.5 cr at the floor, ₹2,030 cr at the cap.
    fields = tonbo_like(fld("post_offer_shares", "29000000", unit="count"))
    repo.add_fields([f.model_copy(update={"ipo_id": UUID(ipo_id)}) for f in fields], reason="test seed")
    data = client.get(f"/api/ipos/{ipo_id}/price-band").json()
    assert data["used"] == "cap" and Decimal(data["floor_price"]) == 665 and Decimal(data["cap_price"]) == 700
    mcap = next(r for r in data["rows"] if r["metric"] == "market_cap")
    assert Decimal(mcap["floor"]) == Decimal("1928.5") and Decimal(mcap["cap"]) == Decimal("2030")
    assert data["policy_differs"] == ["min_market_cap"]
    line = next(x for x in data["policy"] if x["rule_id"] == "min_market_cap")
    assert (line["floor"], line["cap"]) == ("fail", "pass")
    assert client.get(f"/api/ipos/{uuid4()}/price-band").status_code == 404


def test_export_working_xlsx(env):
    client, repo, audit, tmp_path = env
    ipo_id = new_ipo(client)
    repo.add_fields([f.model_copy(update={"ipo_id": UUID(ipo_id)}) for f in tonbo_like()], reason="test seed")
    client.put(f"/api/ipos/{ipo_id}/inputs", json={"values": {"free_float_pct": "21.25"}})
    r = client.post(f"/api/ipos/{ipo_id}/exports/working.xlsx")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert 'filename="Tonbo_Imaging_India_Limited_IPO_Working_' in r.headers["content-disposition"]
    digest = hashlib.sha256(r.content).hexdigest()
    assert r.headers["x-content-sha256"] == digest
    event = audit.store.all()[-1]
    assert event.action == "working_exported" and event.actor == "maker.1" and event.after["sha256"] == digest
    assert (tmp_path / event.after["key"]).read_bytes() == r.content  # the copy kept matches what was sent
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert wb["Cover"]["A6"].value == "Generated by" and wb["Cover"]["B6"].value == "maker.1"
    assert "Reconciliation" in wb.sheetnames
    approval_row = next(r for r in range(1, 15) if wb["Cover"][f"A{r}"].value == "Approval")
    assert wb["Cover"][f"B{approval_row}"].value == "Draft: not submitted for approval"
    assert r.headers["x-capcheck-approval"] == "draft"
    assert client.post(f"/api/ipos/{uuid4()}/exports/working.xlsx").status_code == 404


@pytest.mark.skipif(not os.path.exists(RHP_PATH), reason="Tonbo RHP not downloaded")
def test_end_to_end_tonbo(env):
    client, _, _, tmp_path = env
    ipo_id = new_ipo(client)
    with open(RHP_PATH, "rb") as fh:
        doc = upload(client, ipo_id, fh.read(), name="Tonbo_RHP.pdf").json()
    job = client.post(f"/api/documents/{doc['id']}/extract").json()
    assert job["status"] == "done", job["error"]
    assert job["summary"]["sections_found"] == 43 and job["summary"]["standalone_periods"] == ["FY24"]

    fields = client.get(f"/api/ipos/{ipo_id}/fields").json()
    # RED: the [●] cap price, the [●] underwriters, and the four peers whose RoNW the Basis table prints as NA
    assert fields["counts"]["GREEN"] >= 130 and fields["counts"]["RED"] == 6
    pat = next(f for f in fields["fields"] if f["field"] == "pat" and f["period"] == "FY26")
    assert pat["value"] == "508.80" and pat["source"]["file_name"] == "Tonbo_RHP.pdf"
    red = client.get(f"/api/ipos/{ipo_id}/fields", params={"confidence": "RED"}).json()["fields"]
    assert sorted(f["field"] for f in red) == ["cap_price_times_face_value", "peer_01_ronw", "peer_03_ronw",
                                                "peer_04_ronw", "peer_05_ronw", "underwriters"]
    assert all(f["value"] is None for f in red)
    assert all("printed as NA" in f["note"] for f in red if f["field"].startswith("peer_"))

    # Running again creates version 2 of each field, linked to version 1.
    client.post(f"/api/documents/{doc['id']}/extract")
    history = client.get(f"/api/ipos/{ipo_id}/fields/pat/history", params={"period": "FY26"}).json()
    assert [h["version"] for h in history] == [1, 2] and history[1]["supersedes_id"] == history[0]["id"]

    # The price band advertisement fills what the RHP leaves as [●].
    if not os.path.exists(AD_PATH):
        return
    with open(AD_PATH, "rb") as fh:
        ad = upload(client, ipo_id, fh.read(), name="Tonbo_Price_Band_Ad.pdf", doc_type="price_band_ad").json()
    assert client.post(f"/api/documents/{ad['id']}/extract").json()["status"] == "done"
    cap = client.get(f"/api/ipos/{ipo_id}/fields/cap_price_times_face_value/history").json()
    assert [h["value"] for h in cap] == [None, None, "350.00"]  # RHP read twice, then the advertisement
    assert cap[-1]["source"]["file_name"] == "Tonbo_Price_Band_Ad.pdf"

    # Re-reading the RHP does not put the [●] back over the advertisement's value.
    client.post(f"/api/documents/{doc['id']}/extract")
    assert len(client.get(f"/api/ipos/{ipo_id}/fields/cap_price_times_face_value/history").json()) == 3

    working = client.get(f"/api/ipos/{ipo_id}/working").json()
    metrics = {(m["metric"], m["period"]): m for m in working["metrics"]}
    assert Decimal(metrics[("market_cap", None)]["result"]) == Decimal("4009.747")
    assert Decimal(metrics[("pe", "FY26")]["result"]).quantize(Decimal("0.01")) == Decimal("78.83")
    assert metrics[("pat_growth", "FY24-FY25")]["exception"].startswith("non-comparable basis")
    checks = {c["name"]: c["ok"] for c in working["checks"]}
    assert checks["market cap at cap price"] and checks["market cap at floor price"]
    assert checks["P/E at cap price"] and checks["cap price as multiple of face value"]
    assert False not in checks.values()

    xlsx = client.post(f"/api/ipos/{ipo_id}/exports/working.xlsx").content
    wb, xl = compile_book(xlsx, tmp_path)
    assert xl.evaluate("Reconciliation!B3") == 0 and xl.evaluate("Reconciliation!B4") >= 18


def test_viewer_gets_only_the_sanitised_copy(env):
    client, _, audit, tmp_path = env
    ipo_id = new_ipo(client)
    doc = upload(client, ipo_id, make_pdf(2, javascript=True)).json()
    r = client.get(f"/api/documents/{doc['id']}/file")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.content == (tmp_path / "sanitised" / f"{doc['sha256']}.pdf").read_bytes()
    assert b"/JavaScript" not in r.content and b"/OpenAction" not in r.content
    assert r.headers["content-security-policy"] == "sandbox" and r.headers["cache-control"] == "private, no-store"
    assert r.headers["content-disposition"].startswith("inline;")
    event = audit.store.all()[-1]
    assert (event.action, event.actor, event.entity_id) == ("document_opened", "maker.1", doc["id"])
    client.cookies.clear()
    assert client.get(f"/api/documents/{doc['id']}/file").status_code == 401


def test_audit_trail_per_ipo_and_whole_log_for_admins(env):
    client, *_ = env
    ipo_id, other = new_ipo(client), new_ipo(client)
    doc = upload(client, ipo_id, make_pdf()).json()
    trail = client.get(f"/api/ipos/{ipo_id}/audit").json()
    assert [e["action"] for e in trail] == ["document_uploaded", "ipo_created"]  # newest first, this IPO only
    assert trail[0]["entity_id"] == doc["id"] and len(trail[0]["hash"]) == 64
    assert other not in {e["entity_id"] for e in trail}
    assert client.get("/api/audit").status_code == 403  # whole log: admins only
    sign_in(client, "admin.1")
    logins = client.get("/api/audit", params={"action": "login"}).json()
    assert [e["actor"] for e in logins] == ["admin.1", "maker.1"]


def test_ipo_can_be_renamed_by_a_maker_and_is_audited(env):
    """Quick check names an IPO from a linked RHP's cover once it is downloaded."""
    client, _, audit, _ = env
    ipo_id = new_ipo(client)
    r = client.patch(f"/api/ipos/{ipo_id}", json={"issuer_name": "  Steamhouse India Limited "})
    assert r.status_code == 200, r.text
    assert client.get(f"/api/ipos/{ipo_id}").json()["issuer_name"] == "Steamhouse India Limited"
    event = audit.store.all()[-1]
    assert event.action == "ipo_renamed" and event.before == {"issuer_name": "Tonbo Imaging India Limited"}
    assert client.patch(f"/api/ipos/{ipo_id}", json={"issuer_name": "X"}).status_code == 422
    sign_in(client, "checker.1")
    assert client.patch(f"/api/ipos/{ipo_id}", json={"issuer_name": "Other Ltd"}).status_code == 403


AP_PATH = os.environ.get("CAPCHECK_TONBO_AP", "../../data_pack/public/Tonbo_Abridged_Prospectus.pdf")


@pytest.mark.skipif(not os.path.exists(AP_PATH), reason="Tonbo abridged prospectus not available")
def test_abridged_prospectus_is_read_and_agrees_with_the_rhp_key():
    """The abridged prospectus has no contents page: its tables are read on every page, and every
    value read must match the hand-built RHP key (none may be verified wrongly)."""
    from capcheck.evaluation.score import load_key
    from capcheck.pipeline.extraction import analyse_pdf

    with open(AP_PATH, "rb") as fh:
        analysis = analyse_pdf(fh.read(), "abridged_prospectus")
    key = {(v.field, v.period): v.value for v in load_key("eval/answer_keys/tonbo_rhp.yaml").values}
    compared = 0
    for r in analysis.results:
        expected = key.get((r.field, r.period))
        if r.value is None or expected is None:
            continue
        compared += 1
        assert str(r.value) == str(expected) or Decimal(r.value) == Decimal(expected), (r.field, r.period)
    assert compared >= 30


@pytest.mark.skipif(not (os.path.exists(RHP_PATH) and os.path.exists(AP_PATH)), reason="Tonbo files not available")
def test_abridged_prospectus_confirms_but_never_lowers_the_rhp(env):
    """Read after the RHP, the abridged prospectus is a second source: it may confirm values, but it
    must not send a verified value back to review, and what it leaves out is not 'missing'."""
    client, *_ = env
    ipo_id = new_ipo(client)
    with open(RHP_PATH, "rb") as fh:
        assert upload(client, ipo_id, fh.read()).status_code == 201
    assert client.post(f"/api/ipos/{ipo_id}/run", json={"again": False}).status_code == 202
    before = {(f["field"], f["period"]): f for f in client.get(f"/api/ipos/{ipo_id}/fields").json()["fields"]}
    with open(AP_PATH, "rb") as fh:
        r = upload(client, ipo_id, fh.read(), name="Tonbo_Abridged_Prospectus.pdf", doc_type="abridged_prospectus")
    assert r.status_code == 201, r.text
    assert client.post(f"/api/ipos/{ipo_id}/run", json={"again": False}).status_code == 202
    after = {(f["field"], f["period"]): f for f in client.get(f"/api/ipos/{ipo_id}/fields").json()["fields"]}
    assert set(after) == set(before)  # no new "not found" items from the summary
    for key, f in before.items():
        if f["confidence"] == "GREEN":
            assert after[key]["confidence"] == "GREEN", key
    promoted = [k for k, f in before.items() if f["confidence"] == "AMBER" and after[k]["confidence"] == "GREEN"]
    assert all(after[k]["value"] == before[k]["value"] for k in promoted)
