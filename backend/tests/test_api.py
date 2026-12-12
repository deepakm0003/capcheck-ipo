import hashlib
import io
import os
from decimal import Decimal
from uuid import UUID, uuid4

import openpyxl
import pytest
from fastapi.testclient import TestClient

from capcheck.api import main
from capcheck.audit.chain import AuditLog, InMemoryAuditStore
from capcheck.config import get_settings
from capcheck.ingest.scan import NoScanner
from capcheck.ingest.storage import LocalStore
from capcheck.store.repo import InMemoryRepository
from tests.test_excel import compile_book
from tests.test_upload_checks import make_pdf
from tests.test_working import tonbo_like

RHP_PATH = os.environ.get("CAPCHECK_TONBO_RHP", "../../data_pack/public/Tonbo_RHP.pdf")
AD_PATH = os.environ.get("CAPCHECK_TONBO_AD", "../../data_pack/public/Tonbo_Price_Band_Ad.pdf")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPCHECK_JOB_BACKEND", "inline")
    monkeypatch.setenv("CAPCHECK_AI_MODE", "deterministic_only")  # tests never call a model
    get_settings.cache_clear()
    repo, audit, store = InMemoryRepository(), AuditLog(InMemoryAuditStore()), LocalStore(tmp_path)
    main.app.dependency_overrides.update({
        main.get_repo: lambda: repo, main.get_audit_log: lambda: audit,
        main.get_store: lambda: store, main.get_scanner: lambda: NoScanner(),
    })
    yield TestClient(main.app), repo, audit, tmp_path
    main.app.dependency_overrides.clear()
    get_settings.cache_clear()


def new_ipo(client) -> str:
    r = client.post("/api/ipos", json={"issuer_name": "Tonbo Imaging India Limited"})
    assert r.status_code == 201
    return r.json()["id"]


def upload(client, ipo_id, data, name="Tonbo RHP.pdf", doc_type="rhp"):
    return client.post(f"/api/ipos/{ipo_id}/documents", files={"file": (name, data, "application/pdf")},
                       data={"doc_type": doc_type, "confidentiality": "public"})


def test_health(env):
    client, *_ = env
    assert client.get("/health").json()["status"] == "ok"
    mode = client.get("/api/ai-mode").json()
    assert mode["ai_mode"] == "deterministic_only" and "key" not in str(mode).lower()


def test_ipo_lifecycle_and_user_header(env):
    client, _, audit, _ = env
    r = client.post("/api/ipos", json={"issuer_name": "Tonbo Imaging India Limited"},
                    headers={"X-CapCheck-User": "maker.1"})
    assert r.json()["created_by"] == "maker.1"
    assert client.get(f"/api/ipos/{r.json()['id']}").json()["issuer_name"] == "Tonbo Imaging India Limited"
    assert audit.store.all()[-1].actor == "maker.1"
    assert client.post("/api/ipos", json={"issuer_name": "X Ltd"},
                       headers={"X-CapCheck-User": "bad user;drop"}).status_code == 400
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


def test_export_working_xlsx(env):
    client, repo, audit, tmp_path = env
    ipo_id = new_ipo(client)
    repo.add_fields([f.model_copy(update={"ipo_id": UUID(ipo_id)}) for f in tonbo_like()], reason="test seed")
    r = client.post(f"/api/ipos/{ipo_id}/exports/working.xlsx", json={"free_float_pct": "21.25"},
                    headers={"X-CapCheck-User": "maker.1"})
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
    assert client.post(f"/api/ipos/{ipo_id}/exports/working.xlsx", json={"market_cap_crore": "1"}).status_code == 422
    assert client.post(f"/api/ipos/{uuid4()}/exports/working.xlsx", json={}).status_code == 404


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
    assert fields["counts"]["GREEN"] >= 80 and fields["counts"]["RED"] == 1
    pat = next(f for f in fields["fields"] if f["field"] == "pat" and f["period"] == "FY26")
    assert pat["value"] == "508.80" and pat["source"]["file_name"] == "Tonbo_RHP.pdf"
    red = client.get(f"/api/ipos/{ipo_id}/fields", params={"confidence": "RED"}).json()["fields"]
    assert [f["field"] for f in red] == ["cap_price_times_face_value"] and red[0]["value"] is None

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

    xlsx = client.post(f"/api/ipos/{ipo_id}/exports/working.xlsx", json={}).content
    wb, xl = compile_book(xlsx, tmp_path)
    assert xl.evaluate("Reconciliation!B3") == 0 and xl.evaluate("Reconciliation!B4") >= 18
