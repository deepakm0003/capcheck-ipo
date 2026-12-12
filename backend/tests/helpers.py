"""Helpers shared by the API tests: throwaway accounts, sign-in, IPO and upload shortcuts."""

import functools
import json
import secrets

from capcheck.auth import hash_password

TEST_ROLES = {"maker.1": "maker", "maker.2": "maker", "checker.1": "checker", "admin.1": "admin"}


@functools.cache
def accounts() -> tuple[dict[str, str], str]:
    """Throwaway passwords for this test run, and the users file holding their hashes."""
    passwords = {name: secrets.token_urlsafe(16) for name in TEST_ROLES}
    users = [{"name": n, "role": r, "password_hash": hash_password(passwords[n])} for n, r in TEST_ROLES.items()]
    return passwords, json.dumps({"users": users})


def sign_in(client, name):
    r = client.post("/api/auth/login", json={"username": name, "password": accounts()[0][name]})
    assert r.status_code == 200, r.text
    return client


def new_ipo(client) -> str:
    r = client.post("/api/ipos", json={"issuer_name": "Tonbo Imaging India Limited"})
    assert r.status_code == 201
    return r.json()["id"]


def upload(client, ipo_id, data, name="Tonbo RHP.pdf", doc_type="rhp"):
    return client.post(f"/api/ipos/{ipo_id}/documents", files={"file": (name, data, "application/pdf")},
                       data={"doc_type": doc_type, "confidentiality": "public"})
