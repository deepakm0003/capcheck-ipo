import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from capcheck.api import main
from capcheck.audit.chain import AuditLog, InMemoryAuditStore
from capcheck.config import get_settings
from capcheck.ingest.scan import NoScanner
from capcheck.ingest.storage import LocalStore
from capcheck.store.repo import InMemoryRepository
from tests.test_upload_checks import make_pdf

RHP_PATH = os.environ.get("CAPCHECK_TONBO_RHP", "../../data_pack/public/Tonbo_RHP.pdf")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CAPCHECK_JOB_BACKEND", "inline")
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
    assert client.get("/api/ai-mode").json()["ai_mode"] in {"remote", "local_only", "deterministic_only"}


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


def test_policy_endpoint_and_audit(env):
    client, *_ = env
    body = {"market_cap_crore": "4009.75", "free_float_pct": "85.44",
            "annual_pat_crore": {"FY24": "68.54", "FY25": "72.76", "FY26": "50.88"},
            "stub_pat_crore": {"Q1FY27": "-17.74"}}
    data = client.post(f"/api/ipos/{uuid4()}/policy/evaluate", json=body).json()
    statuses = {t["rule_id"]: t["status"] for t in data["tests"]}
    assert statuses["min_market_cap"] == "pass" and statuses["profitability_3y"] == "conditional"
    assert data["conclusion"].startswith("blocked")
    assert client.get("/api/audit/verify").json()["ok"]
    assert client.post(f"/api/ipos/{uuid4()}/policy/evaluate", json={"recommend": "subscribe"}).status_code == 422


@pytest.mark.skipif(not os.path.exists(RHP_PATH), reason="Tonbo RHP not downloaded")
def test_end_to_end_tonbo(env):
    client, *_ = env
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
