"""Regulatory capital-market-exposure limits: the `limits` block of the policy file, tested
the same way as the limits-book lines so they share the table on the decision page, in the
Excel working and in the IC note. Kept apart from the engine because the allotment module
imports the engine's facts."""

from __future__ import annotations

from decimal import Decimal

from capcheck.engine.allotment import LimitResult
from capcheck.policy.engine import HUNDRED, Policy

TIER1_INPUT = "tier1_capital_crore"


def cme_limits(policy: Policy, tier1_capital_crore: Decimal | None, exposures: dict[str, Decimal | None],
               application_crore: Decimal | None) -> list[LimitResult]:
    """Each limit in the policy file, tested the way the limits book lines are: limit = pct of
    Tier 1 capital; room after = limit - current exposure - this application. The capital and
    the exposures are analyst inputs (the bank's own figures, never in the repo); a missing one
    makes the limit `manual_review`, never a pass. The limits are marked draft until Compliance
    verifies them, and the result says so."""
    out = []
    for limit in policy.limits:
        pct = Decimal(str(limit["max_pct_of_tier1"]))
        current = exposures.get(limit.get("exposure_input", ""))
        base = tier1_capital_crore
        cap = base * pct / HUNDRED if base is not None else None
        available = cap - current if cap is not None and current is not None else None
        after = available - application_crore if available is not None and application_crore is not None else None
        draft = limit.get("status") == "draft_verify_with_compliance"
        common = dict(id=limit["id"], name=limit["description"], kind="regulatory", basis="Tier 1 capital", pct=pct,
                      base_crore=base, limit_crore=cap, current_exposure_crore=current, available_crore=available,
                      application_crore=application_crore, after_application_crore=after,
                      clause=f"{limit['source']}" + (" (draft: to be verified by Compliance)" if draft else ""))
        if base is None:
            out.append(LimitResult(**common, status="manual_review",
                                   reason=f"Tier 1 capital not entered (analyst input {TIER1_INPUT})"))
        elif current is None:
            out.append(LimitResult(**common, status="manual_review",
                                   reason=f"current exposure not entered (analyst input {limit.get('exposure_input')})"
                                   ))
        elif application_crore is None:
            out.append(LimitResult(**common, status="manual_review", reason="no application amount entered"))
        elif after >= 0:
            out.append(LimitResult(**common, status="pass",
                                   reason="room left = limit - current exposure - application"))
        else:
            out.append(LimitResult(**common, status="fail",
                                   reason="the application is larger than the room left under this limit"))
    return out
