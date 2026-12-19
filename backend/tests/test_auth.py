import json

import pytest

from capcheck.api import main
from capcheck.auth import (
    LoginThrottle,
    Role,
    User,
    UserDirectory,
    hash_password,
    issue_token,
    read_token,
    verify_password,
)
from capcheck.config import Settings, check_settings
from tests.helpers import accounts, new_ipo, sign_in, upload
from tests.test_upload_checks import make_pdf

SECRET = b"k" * 32


def test_password_hashing():
    stored = hash_password("correct horse battery")
    assert stored.startswith("scrypt$") and "correct horse" not in stored
    assert verify_password("correct horse battery", stored)
    assert not verify_password("correct horse batterY", stored)
    assert hash_password("same") != hash_password("same")  # salted
    assert not verify_password("x", "garbage") and not verify_password("x", "md5$a$b$c$d$e")


def test_tokens_are_signed_and_expire():
    token = issue_token(User("maker.1", Role.MAKER), SECRET, ttl_s=60, now=1000)
    assert read_token(token, SECRET, now=1059) == ("maker.1", "maker")
    assert read_token(token, SECRET, now=1060) is None  # expired
    assert read_token(token, b"other-secret" * 3, now=1000) is None
    payload, sig = token.split(".")
    forged = payload[:-2] + ("A" if payload[-2] != "A" else "B") + payload[-1]
    assert read_token(f"{forged}.{sig}", SECRET, now=1000) is None
    assert read_token("not-a-token", SECRET) is None


def test_throttle_locks_after_repeated_failures():
    t = LoginThrottle(max_failures=3, window_s=100)
    for i in range(3):
        assert not t.locked("maker.1", now=i)
        t.failed("maker.1", now=i)
    assert t.locked("maker.1", now=50) and not t.locked("checker.1", now=50)
    assert not t.locked("maker.1", now=200)  # window passed


def test_user_directory(tmp_path):
    d = UserDirectory(tmp_path / "users.json")
    d.add("checker.1", Role.CHECKER, "a long enough secret")
    assert d.get("checker.1") == User("checker.1", Role.CHECKER)
    assert d.authenticate("checker.1", "a long enough secret") == User("checker.1", Role.CHECKER)
    assert d.authenticate("checker.1", "wrong") is None and d.authenticate("nobody", "x") is None
    assert "a long enough secret" not in (tmp_path / "users.json").read_text()
    with pytest.raises(ValueError, match="12 characters"):
        d.add("maker.9", Role.MAKER, "short")
    with pytest.raises(ValueError, match="names"):
        d.add("Bad Name;", Role.MAKER, "a long enough secret")


def test_production_refuses_default_secret():
    check_settings(Settings(env="dev"))
    with pytest.raises(RuntimeError, match="SESSION_SECRET"):
        check_settings(Settings(env="prod"))
    with pytest.raises(RuntimeError, match="Secure"):
        check_settings(Settings(env="prod", session_secret="x" * 40, cookie_secure=False))
    check_settings(Settings(env="prod", session_secret="x" * 40))
    # one-click demo sign-in: development and a declared demo only, never production
    check_settings(Settings(env="dev", demo_users="maker.1"))
    check_settings(Settings(env="demo", session_secret="x" * 40, demo_users="maker.1"))
    with pytest.raises(RuntimeError, match="DEMO_USERS"):
        check_settings(Settings(env="production", session_secret="x" * 40, demo_users="maker.1"))


# --- through the API -------------------------------------------------------------------


def test_sign_in_sets_a_strict_http_only_cookie(env):
    client, _, audit, _ = env
    client.cookies.clear()
    assert client.get("/api/ipos").status_code == 401
    r = client.post("/api/auth/login", json={"username": "Checker.1", "password": accounts()[0]["checker.1"]})
    assert r.json() == {"name": "checker.1", "role": "checker"}
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
    assert client.get("/api/auth/me").json()["role"] == "checker"
    assert audit.store.all()[-1].action == "login"
    assert client.post("/api/auth/logout").status_code == 204
    assert client.get("/api/auth/me").status_code == 401


def test_wrong_password_is_audited_without_the_password_and_locks(env):
    client, _, audit, _ = env
    for _ in range(5):
        r = client.post("/api/auth/login", json={"username": "maker.2", "password": "guess-123456"})
        assert r.status_code == 401 and r.json()["detail"] == "wrong user name or password"
    assert client.post("/api/auth/login", json={"username": "maker.2",
                                                "password": accounts()[0]["maker.2"]}).status_code == 429
    events = [e for e in audit.store.all() if e.actor == "maker.2"]
    assert [e.action for e in events] == ["login_failed"] * 5 + ["login_locked"]
    assert "guess-123456" not in json.dumps([e.model_dump(mode="json") for e in events])
    unknown = client.post("/api/auth/login", json={"username": "<script>", "password": "x"})
    assert unknown.status_code == 401 and audit.store.all()[-1].actor == "unknown"


def test_a_lock_from_one_address_does_not_lock_the_user_out_elsewhere(env):
    client, *_ = env
    for _ in range(5):
        client.post("/api/auth/login", json={"username": "maker.2", "password": "guess-123456"})
    main.login_throttle._failures = {k.replace("testclient", "10.0.0.9"): v
                                     for k, v in main.login_throttle._failures.items()}
    ok = client.post("/api/auth/login", json={"username": "maker.2", "password": accounts()[0]["maker.2"]})
    assert ok.status_code == 200  # the five failures came from another address


def test_one_address_guessing_across_names_is_stopped(env):
    client, *_ = env
    for i in range(20):
        client.post("/api/auth/login", json={"username": f"nobody.{i}", "password": "guess-123456"})
    r = client.post("/api/auth/login", json={"username": "checker.1", "password": accounts()[0]["checker.1"]})
    assert r.status_code == 429


def test_writes_need_the_csrf_header(env):
    client, *_ = env
    r = client.post("/api/ipos", json={"issuer_name": "X Ltd"}, headers={"X-Requested-With": ""})
    assert r.status_code == 403 and "X-Requested-With" in r.json()["detail"]


def test_roles_limit_what_each_user_can_do(env):
    client, *_ = env
    ipo_id = new_ipo(client)
    sign_in(client, "checker.1")
    assert client.get(f"/api/ipos/{ipo_id}").status_code == 200  # everyone can read
    assert client.post("/api/ipos", json={"issuer_name": "X Ltd"}).status_code == 403
    r = upload(client, ipo_id, make_pdf())
    assert r.status_code == 403 and "needs: maker" in r.json()["detail"]
    sign_in(client, "admin.1")
    assert client.get("/api/audit/verify").json()["ok"]
    assert client.post(f"/api/ipos/{ipo_id}/policy/evaluate", json={}).status_code == 403


def test_removed_user_loses_access_at_once(env):
    client, _, _, tmp_path = env
    users = json.loads((tmp_path / "users.json").read_text())
    users["users"] = [u for u in users["users"] if u["name"] != "maker.1"]
    (tmp_path / "users.json").write_text(json.dumps(users))
    assert client.get("/api/ipos").status_code == 401


def test_the_example_env_file_loads():
    """A copy of .env.example must start the app: its optional settings are blank."""
    from pathlib import Path

    from capcheck.config import Settings

    s = Settings(_env_file=Path(__file__).parents[2] / ".env.example")
    assert s.openai_price_input_usd_per_mtok is None
    assert s.openai_price_output_usd_per_mtok is None
