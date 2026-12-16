"""A checker confirms the policy rules through the API; until then every conclusion is blocked."""

from decimal import Decimal
from uuid import UUID

from tests.helpers import new_ipo, sign_in
from tests.test_working import tonbo_like

CLEAN_INPUTS = {"rating": "CRISIL A", "rating_outlook": "Stable", "free_float_pct": "35", "bank_existing_shares": "0",
                "group_existing_exposure_crore": "10", "proposed_allotment_crore": "25", "acquisition_price": "700"}


def _load_clean_ipo(client, repo):
    ipo_id = new_ipo(client)
    fields = [f for f in tonbo_like() if not (f.field == "pat" and f.period == "Jun-2026")]  # no stub loss
    repo.add_fields([f.model_copy(update={"ipo_id": UUID(ipo_id)}) for f in fields], reason="test seed")
    return ipo_id


def test_checker_confirms_the_policy_and_the_conclusion_unblocks(env):
    client, repo, audit, _ = env
    ipo_id = _load_clean_ipo(client, repo)
    before = client.post(f"/api/ipos/{ipo_id}/policy/evaluate", json=CLEAN_INPUTS).json()
    assert before["conclusion"].startswith("blocked: policy rules not yet confirmed")
    assert before["policy_confirmed_by"] is None and before["monitoring"] == ["stop_loss_5pct"]
    version = before["policy_version"]
    assert client.get("/api/policy").json()["confirmed_by"] is None

    # A maker cannot confirm the policy.
    r = client.post("/api/policy/confirm", json={"policy_version": version})
    assert r.status_code == 403, r.text

    checker = sign_in(client, "checker.1")
    r = checker.post("/api/policy/confirm", json={"policy_version": "policy_v0"})
    assert r.status_code == 409 and "policy_v0" in r.json()["detail"]
    r = checker.post("/api/policy/confirm", json={"policy_version": version, "reason": "matches the extract"})
    assert r.status_code == 201, r.text
    assert r.json()["confirmed_by"] == "checker.1" and r.json()["confirmed_at"]
    event = audit.store.all()[-1]
    assert event.action == "policy_confirmed" and event.actor == "checker.1" and event.entity_id == version
    assert event.after["rules"] and event.reason == "matches the extract"

    # Once only: a second confirmation of the same version is refused.
    assert checker.post("/api/policy/confirm", json={"policy_version": version}).status_code == 409
    assert client.get("/api/policy").json()["confirmed_by"] == "checker.1"

    after = checker.post(f"/api/ipos/{ipo_id}/policy/evaluate", json=CLEAN_INPUTS).json()
    assert after["policy_confirmed_by"] == "checker.1"
    assert after["conclusion"] == "all checks passed", [(t["rule_id"], t["status"]) for t in after["tests"]]
    statuses = {t["rule_id"]: t["status"] for t in after["tests"]}
    assert statuses["stop_loss_5pct"] == "monitoring" and statuses["profitability_3y"] == "pass"
    # The rules file is untouched: a fresh repository starts blocked again.
    from capcheck.policy.engine import load_policy
    assert load_policy().confirmed_by is None


def test_cme_limits_appear_in_the_limits_table_from_analyst_inputs(env):
    client, repo, _, _ = env
    ipo_id = _load_clean_ipo(client, repo)
    body = {**CLEAN_INPUTS, "application_crore": "50", "tier1_capital_crore": "1000",
            "cme_aggregate_exposure_crore": "300", "cme_direct_exposure_crore": "160"}
    data = client.post(f"/api/ipos/{ipo_id}/policy/evaluate", json=body).json()
    limits = {x["id"]: x for x in data["limits"]}
    assert limits["cme_aggregate"]["status"] == "pass"
    assert Decimal(limits["cme_aggregate"]["after_application_crore"]) == 50
    assert limits["cme_direct"]["status"] == "fail" and Decimal(limits["cme_direct"]["after_application_crore"]) == -10
    assert limits["cme_direct"]["basis"] == "Tier 1 capital" and "Compliance" in limits["cme_direct"]["clause"]
    # Without the Tier 1 figure the limits are input-needed, never a pass.
    data = client.post(f"/api/ipos/{ipo_id}/policy/evaluate", json={**body, "tier1_capital_crore": None}).json()
    assert all(x["status"] == "manual_review" for x in data["limits"] if x["id"].startswith("cme_"))
