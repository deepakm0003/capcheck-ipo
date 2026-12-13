"""The signed-in home page and the one-click demo sign-in."""

from fastapi.testclient import TestClient

from capcheck.api import main
from capcheck.config import get_settings
from tests.helpers import new_ipo


def test_dashboard_counts_what_was_done(env):
    client, *_ = env
    empty = client.get("/api/dashboard").json()
    assert empty["totals"]["ipos"] == 0 and empty["audit_ok"] is True
    ipo_id = new_ipo(client)
    out = client.get("/api/dashboard").json()
    assert out["totals"]["ipos"] == 1 and out["totals"]["values"] == 0
    [ipo] = out["ipos"]
    assert ipo["id"] == ipo_id and ipo["approval_state"] == "draft" and ipo["last_activity"]
    assert out["activity"][0]["action"] == "ipo_created"
    assert out["activity"][0]["issuer_name"] == "Tonbo Imaging India Limited"
    assert all(a["action"] != "login" for a in out["activity"])  # sign-ins stay in the audit log only


def test_dashboard_needs_a_signed_in_user(env):
    client, *_ = env
    anonymous = TestClient(main.app, headers={"X-Requested-With": "capcheck"})
    assert anonymous.get("/api/dashboard").status_code == 401
    assert client.get("/api/dashboard").status_code == 200


def test_demo_sign_in_is_off_unless_accounts_are_listed(env, monkeypatch):
    anonymous = TestClient(main.app, headers={"X-Requested-With": "capcheck"})
    assert anonymous.get("/api/auth/demo").json() == []
    assert anonymous.post("/api/auth/demo", json={"username": "maker.1"}).status_code == 403

    monkeypatch.setenv("CAPCHECK_DEMO_USERS", "maker.1, checker.1, admin.1, nobody")
    get_settings.cache_clear()
    listed = anonymous.get("/api/auth/demo").json()
    assert listed == [{"name": "maker.1", "role": "maker"}, {"name": "checker.1", "role": "checker"}]
    assert anonymous.post("/api/auth/demo", json={"username": "admin.1"}).status_code == 403  # never admins
    assert anonymous.post("/api/auth/demo", json={"username": "maker.2"}).status_code == 403  # not listed
    r = anonymous.post("/api/auth/demo", json={"username": "Checker.1"})
    assert r.status_code == 200 and r.json()["role"] == "checker"
    assert anonymous.get("/api/auth/me").json()["name"] == "checker.1"


def test_demo_sign_in_is_recorded_as_such(env, monkeypatch):
    _, _, audit, _ = env
    monkeypatch.setenv("CAPCHECK_DEMO_USERS", "checker.1")
    get_settings.cache_clear()
    anonymous = TestClient(main.app, headers={"X-Requested-With": "capcheck"})
    anonymous.post("/api/auth/demo", json={"username": "checker.1"})
    last = audit.store.all()[-1]
    assert (last.action, last.actor, last.reason) == ("login", "checker.1", "demo sign-in (no password)")
