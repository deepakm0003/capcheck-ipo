from uuid import uuid4

from fastapi.testclient import TestClient

from capcheck.api.main import app

client = TestClient(app)


def test_health():
    assert client.get("/health").json()["status"] == "ok"


def test_ai_mode_default_is_reported():
    assert client.get("/api/ai-mode").json()["ai_mode"] in {"remote", "local_only", "deterministic_only"}


def test_policy_endpoint_and_audit():
    body = {
        "market_cap_crore": "4009.75",
        "free_float_pct": "85.44",
        "annual_pat_crore": {"FY24": "68.54", "FY25": "72.76", "FY26": "50.88"},
        "stub_pat_crore": {"Q1FY27": "-17.74"},
    }
    r = client.post(f"/api/ipos/{uuid4()}/policy/evaluate", json=body)
    assert r.status_code == 200
    data = r.json()
    statuses = {t["rule_id"]: t["status"] for t in data["tests"]}
    assert statuses["min_market_cap"] == "pass"
    assert statuses["profitability_3y"] == "conditional"
    assert data["conclusion"].startswith("blocked")

    audit = client.get("/api/audit/verify").json()
    assert audit["ok"] and audit["checked"] >= 1


def test_unknown_fields_rejected():
    r = client.post(f"/api/ipos/{uuid4()}/policy/evaluate", json={"recommend": "subscribe"})
    assert r.status_code == 422


def test_upload_registers_and_sanitises(tmp_path, monkeypatch):
    from capcheck.api import main
    from capcheck.ingest.storage import LocalStore
    from tests.test_upload_checks import make_pdf

    monkeypatch.setattr(main, "get_store", lambda: LocalStore(tmp_path))
    r = client.post(f"/api/ipos/{uuid4()}/documents",
                    files={"file": ("../../Tonbo RHP.pdf", make_pdf(2, javascript=True), "application/pdf")},
                    data={"doc_type": "rhp", "confidentiality": "public"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["page_count"] == 2
    assert body["file_name"] == "Tonbo RHP.pdf"  # path parts stripped
    assert "/OpenAction" in body["active_content_removed"]
    assert (tmp_path / "originals" / f"{body['sha256']}.pdf").exists()
    assert (tmp_path / "sanitised" / f"{body['sha256']}.pdf").exists()


def test_upload_rejects_non_pdf_and_logs_it(tmp_path, monkeypatch):
    from capcheck.api import main
    from capcheck.ingest.storage import LocalStore

    monkeypatch.setattr(main, "get_store", lambda: LocalStore(tmp_path))
    r = client.post(f"/api/ipos/{uuid4()}/documents",
                    files={"file": ("invoice.pdf", b"MZ\x90 not a pdf", "application/pdf")},
                    data={"doc_type": "rhp", "confidentiality": "public"})
    assert r.status_code == 422 and "not a PDF" in r.json()["detail"]
    assert not any(tmp_path.iterdir())
    events = main.audit_log.store.all()
    assert events[-1].action == "upload_rejected"


def test_upload_rejects_unknown_doc_type():
    r = client.post(f"/api/ipos/{uuid4()}/documents", files={"file": ("a.pdf", b"%PDF-", "application/pdf")},
                    data={"doc_type": "shell_script", "confidentiality": "public"})
    assert r.status_code == 422
