"""Policy-as-code engine.

Loads versioned YAML rules and evaluates them against verified facts. Each rule returns a
ComplianceTest record with pass / fail / conditional / manual_review / monitoring. Missing inputs
never pass: they produce manual_review. A rule with nothing to test before listing (the stop-loss)
is a monitoring item: shown with its trigger, never a pass, never a block. Headroom is a formula,
never a bid suggestion. The conclusion stays blocked until a checker confirms the policy version
(a repository record; the YAML is never edited at run time).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from importlib import resources
from pathlib import Path
from typing import Any
from uuid import UUID

import yaml

from capcheck.domain.records import ComplianceStatus, ComplianceTest

HUNDRED = Decimal(100)
CRORE = Decimal(10) ** 7
_FY = re.compile(r"^FY\s?(\d{2}|\d{4})$", re.IGNORECASE)

# Long-term rating scale, best to worst (CRISIL / ICRA / CARE / India Ratings use the same
# letter grades; agency prefixes such as "CRISIL" are stripped before lookup).
RATING_SCALE = [
    "AAA", "AA+", "AA", "AA-", "A+", "A", "A-", "BBB+", "BBB", "BBB-",
    "BB+", "BB", "BB-", "B+", "B", "B-", "C", "D",
]


@dataclass(frozen=True)
class PolicyFacts:
    """Verified inputs for the policy checks. None means not available / not verified."""

    rating: str | None = None
    rating_outlook: str | None = None
    market_cap_crore: Decimal | None = None
    free_float_pct: Decimal | None = None
    annual_pat_crore: dict[str, Decimal] = field(default_factory=dict)  # e.g. {"FY24": ..}, oldest first
    stub_pat_crore: dict[str, Decimal] = field(default_factory=dict)  # e.g. {"Q1FY27": ..}
    post_issue_shares: Decimal | None = None
    price: Decimal | None = None
    bank_existing_shares: Decimal | None = None
    proposed_allotment_crore: Decimal | None = None
    group_existing_exposure_crore: Decimal | None = None
    acquisition_price: Decimal | None = None
    current_price: Decimal | None = None


@dataclass(frozen=True)
class Policy:
    version: str
    source: str
    confirmed_by: str | None
    rules: list[dict[str, Any]]
    limits: list[dict[str, Any]]
    confirmed_at: datetime | None = None

    @property
    def confirmed(self) -> bool:
        return bool(self.confirmed_by)

    @property
    def unlinked_rules(self) -> list[str]:
        """Rules whose clause in the policy extract has not been linked yet."""
        return [r["id"] for r in self.rules if clause_ref(r)[2] is None and clause_ref(r)[1] is None]


def clause_ref(rule: dict[str, Any]) -> tuple[str, str | None, int | None]:
    """Where the policy extract says so, as (wording for the note, section, page). The clause
    block holds a section number and a page, never the policy's text; a rule not yet linked
    says so. The older string form of `clause` ("TBC ...") is read as not linked."""
    c = rule.get("clause")
    if not isinstance(c, dict):
        return "not yet linked to the policy extract", None, None
    section = str(c["section"]).strip() if c.get("section") not in (None, "") else None
    page = int(c["page"]) if c.get("page") not in (None, "") else None
    if section is None and page is None:
        return "not yet linked to the policy extract", None, None
    parts = [f"clause {section}" if section else None, f"page {page}" if page else None]
    return ", ".join(p for p in parts if p) + " of the policy extract", section, page


def load_policy(path: str | Path | None = None) -> Policy:
    if path is None:
        text = resources.files("capcheck.policy").joinpath("rules/policy_v1.yaml").read_text("utf-8")
    else:
        text = Path(path).read_text("utf-8")
    raw = yaml.safe_load(text)
    meta = raw["policy"]
    return Policy(
        version=meta["version"],
        source=meta["source"],
        confirmed_by=meta.get("confirmed_by"),
        rules=raw["rules"],
        limits=raw.get("limits", []),
    )


def confirm(policy: Policy, by: str, at: datetime) -> Policy:
    """The policy as a checker confirmed it. The confirmation is a record in the repository
    (who, which version, when); the YAML is never edited at run time."""
    return replace(policy, confirmed_by=by, confirmed_at=at)


def fy_number(label: str) -> int | None:
    """FY24 or FY2024 -> 2024; anything else (a stub such as Jun-2026) -> None."""
    m = _FY.match(label.strip())
    if not m:
        return None
    n = int(m.group(1))
    return n + 2000 if n < 100 else n


def _fmt(value: Decimal | None, places: int = 2) -> str | None:
    if value is None:
        return None
    return f"{value.quantize(Decimal(1).scaleb(-places)):,}"


def _normalise_rating(rating: str) -> str:
    token = rating.upper().replace("CRISIL", "").replace("ICRA", "").replace("CARE", "")
    token = token.replace("IND", "").replace("(", "").replace(")", "").strip()
    return token.replace("–", "-").replace("−", "-").split()[0] if token else token


class _Evaluator:
    def __init__(self, ipo_id: UUID, policy: Policy, facts: PolicyFacts):
        self.ipo_id, self.policy, self.f = ipo_id, policy, facts

    def record(self, rule: dict, status: ComplianceStatus, actual: str | None, threshold: str,
               reason: str, headroom: Decimal | None = None) -> ComplianceTest:
        clause, section, page = clause_ref(rule)
        return ComplianceTest(
            ipo_id=self.ipo_id, rule_id=rule["id"], description=rule["description"],
            clause=clause, clause_section=section, clause_page=page, threshold=threshold, actual=actual,
            status=status, headroom_crore=headroom, policy_version=self.policy.version, reason=reason,
        )

    def missing(self, rule: dict, threshold: str, what: str) -> ComplianceTest:
        return self.record(rule, ComplianceStatus.MANUAL_REVIEW, None, threshold,
                           f"input not verified: {what}")

    # --- rule kinds -------------------------------------------------------------------

    def rating_floor(self, rule: dict) -> ComplianceTest:
        p = rule["params"]
        threshold = f"{p['min_rating']} / {p['required_outlook']}"
        if not self.f.rating:
            return self.missing(rule, threshold, "credit rating")
        grade = _normalise_rating(self.f.rating)
        if grade not in RATING_SCALE:
            return self.record(rule, ComplianceStatus.MANUAL_REVIEW, self.f.rating, threshold,
                               f"unrecognised rating grade {grade!r}")
        actual = f"{self.f.rating} / {self.f.rating_outlook or 'outlook not stated'}"
        if RATING_SCALE.index(grade) > RATING_SCALE.index(p["min_rating"]):
            return self.record(rule, ComplianceStatus.FAIL, actual, threshold, "rating below floor")
        if not self.f.rating_outlook:
            return self.record(rule, ComplianceStatus.MANUAL_REVIEW, actual, threshold, "outlook not stated")
        if self.f.rating_outlook.strip().lower() != p["required_outlook"].lower():
            return self.record(rule, ComplianceStatus.CONDITIONAL, actual, threshold,
                               f"grade meets floor but outlook is {self.f.rating_outlook}")
        return self.record(rule, ComplianceStatus.PASS, actual, threshold, "rating and outlook meet floor")

    def min_value(self, rule: dict) -> ComplianceTest:
        p = rule["params"]
        minimum = Decimal(p["min"])
        threshold = f">= {_fmt(minimum)} {p['unit']}"
        value = getattr(self.f, p["fact"])
        if value is None:
            return self.missing(rule, threshold, p["fact"])
        status = ComplianceStatus.PASS if value >= minimum else ComplianceStatus.FAIL
        return self.record(rule, status, f"{_fmt(value)} {p['unit']}", threshold,
                           "meets minimum" if status is ComplianceStatus.PASS else "below minimum")

    def profitability(self, rule: dict) -> ComplianceTest:
        years = int(rule["params"]["years"])
        threshold = f"PAT > 0 in each of the last {years} financial years"
        annual = sorted(((fy_number(p), p, v) for p, v in self.f.annual_pat_crore.items()
                         if fy_number(p) is not None), key=lambda x: x[0])
        if len(annual) < years:
            have = ", ".join(p for _, p, _ in annual) or "none"
            return self.missing(rule, threshold, f"PAT for {years} financial years (have {have})")
        last = annual[-years:]
        # The last `years` financial years must run without a gap: FY23, FY25, FY26 is not three years.
        if any(b[0] - a[0] != 1 for a, b in zip(last, last[1:], strict=False)):
            have = ", ".join(p for _, p, _ in last)
            return self.missing(rule, threshold, f"PAT for {years} consecutive financial years (have {have})")
        last = [(p, v) for _, p, v in last]
        actual = "; ".join(f"{period}: {_fmt(v)}" for period, v in last)
        if any(v <= 0 for _, v in last):
            return self.record(rule, ComplianceStatus.FAIL, actual, threshold, "loss in a required year")
        stub_losses = {k: v for k, v in self.f.stub_pat_crore.items() if v < 0}
        if stub_losses:
            stub = "; ".join(f"{k}: {_fmt(v)}" for k, v in stub_losses.items())
            return self.record(rule, ComplianceStatus.CONDITIONAL, f"{actual}; stub {stub}", threshold,
                               "full years profitable but latest stub period is a loss; "
                               "reviewer to decide whether the policy counts stub periods")
        return self.record(rule, ComplianceStatus.PASS, actual, threshold, "profitable in every required year")

    def holding_limit(self, rule: dict) -> ComplianceTest:
        max_pct = Decimal(rule["params"]["max_pct"])
        threshold = f"< {max_pct}% of post-issue shares"
        f = self.f
        if f.post_issue_shares is None or f.price is None:
            return self.missing(rule, threshold, "post-issue shares and price")
        if f.bank_existing_shares is None or f.proposed_allotment_crore is None:
            return self.missing(rule, threshold, "existing holding (exposure book) and proposed allotment")
        limit_crore = f.post_issue_shares * max_pct / HUNDRED * f.price / CRORE
        existing_crore = f.bank_existing_shares * f.price / CRORE
        total_crore = existing_crore + f.proposed_allotment_crore
        holding_pct = total_crore * CRORE / f.price / f.post_issue_shares * HUNDRED
        headroom = limit_crore - total_crore
        status = ComplianceStatus.PASS if holding_pct < max_pct else ComplianceStatus.FAIL
        return self.record(rule, status, f"{_fmt(holding_pct, 4)}% (limit value {_fmt(limit_crore)} cr)",
                           threshold, "headroom = limit - (existing + proposed allotment)", headroom)

    def exposure_cap(self, rule: dict) -> ComplianceTest:
        cap = Decimal(rule["params"]["cap_crore"])
        threshold = f"<= {_fmt(cap)} INR crore (industry / group)"
        f = self.f
        if f.group_existing_exposure_crore is None or f.proposed_allotment_crore is None:
            return self.missing(rule, threshold, "group exposure (exposure book) and proposed allotment")
        total = f.group_existing_exposure_crore + f.proposed_allotment_crore
        headroom = cap - total
        status = ComplianceStatus.PASS if total <= cap else ComplianceStatus.FAIL
        return self.record(rule, status, f"{_fmt(total)} INR crore", threshold,
                           "headroom = cap - (existing group exposure + proposed allotment)", headroom)

    def stop_loss(self, rule: dict) -> ComplianceTest:
        loss = Decimal(rule["params"]["loss_pct"])
        threshold = f"exit review if price falls {loss}% below acquisition price"
        if self.f.acquisition_price is None:
            return self.missing(rule, threshold, "acquisition price")
        trigger = self.f.acquisition_price * (HUNDRED - loss) / HUNDRED
        if self.f.current_price is None:
            # Before listing there is no price to test: a monitoring item, shown with its trigger,
            # that neither passes nor holds back the conclusion.
            return self.record(rule, ComplianceStatus.MONITORING, f"trigger price {_fmt(trigger)}", threshold,
                               "monitoring item: tested against the market price after listing")
        status = ComplianceStatus.FAIL if self.f.current_price <= trigger else ComplianceStatus.PASS
        return self.record(rule, status, f"price {_fmt(self.f.current_price)} vs trigger {_fmt(trigger)}",
                           threshold, "stop-loss triggered" if status is ComplianceStatus.FAIL else "above trigger")


@dataclass(frozen=True)
class PolicyResult:
    tests: list[ComplianceTest]
    conclusion: str  # "all checks passed" | "breach" | "conditional: ..." | "blocked: ..."
    binding_rule: str | None
    monitoring: tuple[str, ...] = ()  # rules with nothing to test before listing (stop-loss)


def evaluate(ipo_id: UUID, facts: PolicyFacts, policy: Policy | None = None) -> PolicyResult:
    policy = policy or load_policy()
    ev = _Evaluator(ipo_id, policy, facts)
    tests = [getattr(ev, rule["kind"])(rule) for rule in policy.rules]

    # Mark the limit with the least headroom as binding.
    with_headroom = [t for t in tests if t.headroom_crore is not None]
    binding = min(with_headroom, key=lambda t: t.headroom_crore) if with_headroom else None
    if binding:
        tests = [t.model_copy(update={"binding": t.id == binding.id}) for t in tests]

    statuses = {t.status for t in tests}
    monitoring = tuple(t.rule_id for t in tests if t.status is ComplianceStatus.MONITORING)
    if not policy.confirmed:
        conclusion = "blocked: policy rules not yet confirmed by a checker"
    elif ComplianceStatus.MANUAL_REVIEW in statuses:
        conclusion = "blocked: inputs need manual review"
    elif ComplianceStatus.FAIL in statuses:
        conclusion = "breach"
    elif ComplianceStatus.CONDITIONAL in statuses:
        conclusion = "conditional: reviewer decision required"
    else:
        conclusion = "all checks passed"  # monitoring items are listed, not counted against it
    return PolicyResult(tests, conclusion, binding.rule_id if binding else None, monitoring)


LIMIT_KINDS = {"holding_limit", "exposure_cap"}


@dataclass(frozen=True)
class Capacity:
    """The largest allotment every limit rule allows, and the rule that sets it."""

    max_allotment_crore: Decimal | None
    binding_rule: str | None
    reason: str


def capacity(ipo_id: UUID, facts: PolicyFacts, policy: Policy | None = None) -> Capacity:
    """Headroom of each limit rule with no new allotment; the smallest is the maximum.

    Unknown if any limit rule lacks its inputs: a maximum from some limits only would
    overstate what the policy allows. Zero if the bank is already at or over a limit.
    """
    policy = policy or load_policy()
    tests = evaluate(ipo_id, replace(facts, proposed_allotment_crore=Decimal(0)), policy).tests
    limits = {r["id"] for r in policy.rules if r["kind"] in LIMIT_KINDS}
    room = {t.rule_id: t.headroom_crore for t in tests if t.rule_id in limits}
    missing = sorted(k for k, v in room.items() if v is None)
    if not room or missing:
        return Capacity(None, None, "input not verified for: " + ", ".join(missing or sorted(limits)))
    rule_id, least = min(room.items(), key=lambda kv: kv[1])
    return Capacity(max(least, Decimal(0)), rule_id,
                    "smallest headroom across the limit rules, with no new allotment")
