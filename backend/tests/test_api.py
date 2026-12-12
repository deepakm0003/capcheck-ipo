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
