"""Builds the IC note from verified fields, the working, the policy result and analyst inputs.

Sentences are fixed wording with numbers slotted in as references. A sentence whose numbers
are not all verified is left out (and the gap is listed under open items) rather than
written with a guess.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from capcheck.domain.dates import long_date
from capcheck.domain.records import CalculatedMetric, ComplianceStatus, ComplianceTest, ExtractedField
from capcheck.engine.allotment import (
    HOLDING_GROUPS,
    SUBSCRIPTION_FIELDS,
    AllotmentPlan,
    LimitResult,
    SubscriptionStatus,
)
from capcheck.engine.anchor import AnchorAnalysis
from capcheck.engine.band import PriceBand
from capcheck.engine.valuation import Valuation
from capcheck.engine.working import StatedCheck, Working, usable
from capcheck.llm.background import TOPICS, current
from capcheck.note.assessment import assess, assessment_section
from capcheck.note.model import (
    ICNote,
    Kind,
    NoteDocument,
    NoteRef,
    NoteStats,
    Para,
    Part,
    RefInput,
    Row,
    Section,
    Table,
)
from capcheck.note.names import INPUT_NAMES, METRICS, RULE_NAMES, STATUS_WORDS, field_name
from capcheck.policy.engine import Capacity, Policy, PolicyResult

_UNIT_TEXT = {
    "INR": ("₹", ""), "INR thousand": ("₹", " thousand"), "INR lakh": ("₹", " lakh"),
    "INR million": ("₹", " million"), "INR crore": ("₹", " crore"), "INR billion": ("₹", " billion"),
    "percent": ("", "%"), "x": ("", "x"), "count": ("", " shares"), "shares": ("", " shares"),
    "text": ("", ""), "date": ("", ""), "investors": ("", " investors"), "schemes": ("", " schemes"),
}
_SHORT_TEXT = 160  # a long passage shows its first sentence in a table cell; the sentence form has it all
_MONTH_PERIOD = re.compile(r"^[A-Z][a-z]{2}-\d{4}$")


def indian(value: Decimal, places: int) -> str:
    """1234567.891 -> 12,34,567.89 (Indian grouping); negatives with a minus sign."""
    q = value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP) if places else value.quantize(
        Decimal(1), rounding=ROUND_HALF_UP)
    neg = q < 0
    whole, _, frac = f"{abs(q):f}".partition(".")
    if len(whole) > 3:
        head = re.sub(r"(\d)(?=(\d{2})+$)", r"\1,", whole[:-3])
        whole = f"{head},{whole[-3:]}"
    out = whole + (f".{frac}" if frac else "")
    return f"−{out}" if neg and q != 0 else out


def _short(text: str) -> str:
    """The first sentence of a long passage, for a table cell; the full text stays in the reference."""
    if len(text) <= _SHORT_TEXT:
        return text
    end = text.find(". ", 40)
    return (text[: end + 1] if 0 < end < _SHORT_TEXT * 2 else text[:_SHORT_TEXT].rsplit(" ", 1)[0]) + " …"


def with_unit(display: str, unit: str) -> str:
    pre, post = _UNIT_TEXT.get(unit, ("", f" {unit}" if unit and unit != "text" else ""))
    sign, body = ("−", display[1:]) if display.startswith("−") else ("", display)
    return f"{sign}{pre}{body}{post}"


def _places(value: Decimal) -> int:
    exp = value.as_tuple().exponent
    return max(0, -exp) if isinstance(exp, int) else 0


def period_order(period: str) -> tuple[int, str]:
    """FY24 < FY25 < FY26 < Jun-2026 (stub periods follow the last full year)."""
    if period.startswith("FY"):
        return (0, period)
    if _MONTH_PERIOD.match(period):
        return (1, period[-4:] + period[:3])
    return (2, period)


class _Builder:
    def __init__(self, fields: Iterable[ExtractedField]):
        self.all_fields = list(fields)
        self.fields = {(f.field, f.period): f for f in self.all_fields}
        self.by_id = {f.id: f for f in self.all_fields}
        self.refs: dict[str, NoteRef] = {}
        self.metrics: dict[str, CalculatedMetric] = {}  # period-free metrics, so chained calculations link up

    # --- references -----------------------------------------------------------------

    def fact(self, name: str, period: str | None = None) -> str | None:
        f = self.fields.get((name, period))
        if f is None or not usable(f):
            return None
        return self._fact_ref(f)

    def fact_any(self, name: str) -> str | None:
        """A name or label read from a document, cited whatever its confidence (the reference
        carries it, so an unconfirmed name is marked). Never used as a calculation input."""
        f = self.fields.get((name, None))
        if f is None or f.value is None:
            return None
        return self._fact_ref(f)

    def purposes(self) -> list[str]:
        """The RHP's own list of what the issue money is for, in its order."""
        return [self._fact_ref(f) for f in sorted(self.all_fields, key=lambda f: f.field)
                if f.field.startswith("object_") and f.value is not None]

    def _fact_ref(self, f: ExtractedField) -> str:
        rid = f"F-{f.id}"
        if rid not in self.refs:
            unit = f.unit or ""
            if isinstance(f.value, str):  # a date (ISO), a name or a passage as printed
                text = long_date(f.value) if unit == "date" else f.value.replace("_", " ")
                display = _short(text)
            else:
                value = Decimal(str(f.value))
                text = display = indian(value, _places(value))
            self.refs[rid] = NoteRef(
                id=rid, kind="FACT", label=field_name(f.field) + (f", {f.period}" if f.period else ""),
                display=display, text=with_unit(text, unit), unit=unit, period=f.period, source=f.source,
                field=f.field, version=f.version, confidence=f.confidence.value,
                confirmed_by=None if f.created_by == "system" else f.created_by)
        return rid

    def ai_text(self, f: ExtractedField, material: Sequence[ExtractedField]) -> str:
        """Prose a model wrote over cited passages: the reference carries the text, the first
        passage's page, and the passages it summarises as its inputs."""
        rid = f"A-{f.id}"
        if rid not in self.refs:
            inputs = []
            for m in material:
                ref = self._fact_ref(m)
                inputs.append(RefInput(name=self.refs[ref].label, text=self.refs[ref].display, ref=ref))
            self.refs[rid] = NoteRef(
                id=rid, kind="AI TEXT", label=field_name(f.field), display=str(f.value), text=str(f.value),
                unit="text", source=f.source, field=f.field, version=f.version, confidence=f.confidence.value,
                confirmed_by=None if f.created_by.startswith(("system", "ai:")) else f.created_by,
                formula=f.note, inputs=inputs, entered_by=f.created_by)
        return rid

    def calc(self, m: CalculatedMetric | None, places: int = 2, label: str | None = None,
             key: str | None = None, suffix: str = "") -> str | None:
        """Reference a calculation; `key` separates two results of one metric (e.g. at the floor and the cap)."""
        if m is None:
            return None
        rid = f"C-{key or m.metric}-{m.period or 'all'}{suffix}"
        if rid in self.refs:
            return rid
        name, formula = METRICS.get(m.metric, (m.metric.replace("_", " ").capitalize(), m.formula))
        inputs = []
        for name in m.inputs:  # an input that is itself a calculation links to it
            upstream = self.metrics.get(name)
            if upstream is not None and upstream.metric != m.metric and upstream.result is not None:
                ref = self.calc(upstream, places=0 if upstream.unit == "shares" else 2)
                if ref:
                    inputs.append(RefInput(name=self.refs[ref].label, text=self.refs[ref].text, ref=ref))
        for fid in m.input_record_ids:
            f = self.by_id.get(fid)
            if f is not None and usable(f):
                ref = self._fact_ref(f)
                inputs.append(RefInput(name=self.refs[ref].label, text=self.refs[ref].text, ref=ref))
        display = indian(m.result, places) if m.result is not None else "n/c"
        self.refs[rid] = NoteRef(
            id=rid, kind="CALC", label=label or name + (f", {m.period}" if m.period else ""), display=display,
            text=with_unit(display, m.unit) if m.result is not None else "not calculated", unit=m.unit,
            period=m.period, formula=formula, inputs=inputs, exception=m.exception)
        return rid

    def derived(self, rid: str, label: str, value: Decimal | None, unit: str, places: int, formula: str,
                inputs: Sequence[str | None]) -> str | None:
        """A calculation made here from other references (a recomputed printed figure, a count)."""
        if value is None:
            return None
        display = indian(value, places)
        self.refs[rid] = NoteRef(
            id=rid, kind="CALC", label=label, display=display, text=with_unit(display, unit), unit=unit,
            formula=formula,
            inputs=[RefInput(name=self.refs[i].label, text=self.refs[i].text, ref=i) for i in inputs if i])
        return rid

    def book_input(self, rid: str, label: str, value: Decimal | None, unit: str, entered_by: str | None,
                   version: int, note: str) -> str | None:
        """A figure from the bank's own records (limits book), entered by the analyst."""
        if value is None:
            return None
        display = indian(value, _places(value))
        self.refs[rid] = NoteRef(id=rid, kind="INPUT", label=label, display=display, text=with_unit(display, unit),
                                 unit=unit, entered_by=entered_by, version=version, formula=note)
        return rid

    def count(self, rid: str, label: str, n: int, formula: str) -> str:
        self.refs[rid] = NoteRef(id=rid, kind="CALC", label=label, display=str(n), text=str(n), unit="count",
                                 formula=formula)
        return rid

    def analyst_input(self, key: str, value: Any, entered_by: str | None, version: int) -> str | None:
        if value is None:
            return None
        name, unit = INPUT_NAMES[key]
        if unit == "text":
            display = str(value)
        elif unit == "date":
            display = long_date(str(value))
        else:
            d = Decimal(str(value))
            display = indian(d, _places(d))
        rid = f"I-{key}"
        self.refs[rid] = NoteRef(id=rid, kind="INPUT", label=name, display=display, text=with_unit(display, unit),
                                 unit=unit, entered_by=entered_by, version=version,
                                 formula="entered by the analyst; not stated in the offer documents")
        return rid

    # --- blocks ---------------------------------------------------------------------

    def labels(self, refs: Iterable[str | None]) -> list[Kind]:
        kinds = {self.refs[r].kind for r in refs if r}
        return [k for k in ("FACT", "CALC", "INPUT", "AI TEXT") if k in kinds]  # type: ignore[misc]

    def para(self, *items: str | tuple[str | None], tone: str = "plain", heading: str | None = None) -> Para | None:
        """Strings are wording; a 1-tuple holds a reference id. Any missing reference drops the sentence."""
        parts, refs = [], []
        for item in items:
            if isinstance(item, tuple):
                if item[0] is None:
                    return None
                parts.append(Part(ref=item[0]))
                refs.append(item[0])
            else:
                parts.append(Part(text=item))
        return Para(heading=heading, labels=self.labels(refs), tone=tone, parts=parts)  # type: ignore[arg-type]


def _metric(w: Working, name: str, period: str | None = None) -> CalculatedMetric | None:
    for m in w.metrics:
        if m.metric == name and (period is None or m.period == period):
            return m
    return None


_CHECK_INPUTS = {  # printed figure -> the fields code recomputes it from
    "market cap at cap price": [("post_offer_shares", None), ("price_band_upper", None)],
    "market cap at floor price": [("post_offer_shares", None), ("price_band_lower", None)],
    "offer size at cap price": [("offer_for_sale_shares", None), ("price_band_upper", None),
                                ("employee_reservation_shares", None), ("employee_discount", None)],
    "P/E at cap price": [("price_band_upper", None), ("eps_diluted", "LATEST_FY")],
    "cap price as multiple of face value": [("price_band_upper", None), ("face_value", None)],
}


def build_note(*, ipo_id: UUID, issuer: str, fields: Iterable[ExtractedField], working: Working,
               policy_result: PolicyResult, policy: Policy, capacity: Capacity,
               inputs: dict[str, Any], inputs_by: str | None, inputs_version: int,
               documents: Iterable[Any], approval: Any, generated_by: str, generated_at: datetime,
               allotment: AllotmentPlan | None = None, limits: Sequence[LimitResult] = (),
               anchor: AnchorAnalysis | None = None, band: PriceBand | None = None,
               valuation: Valuation | None = None) -> ICNote:
    b = _Builder(fields)
    w = working
    b.metrics = {m.metric: m for m in w.metrics if m.period is None}
    policy_version = policy.version
    annual = w.annual_periods
    latest = annual[-1] if annual else None
    stubs = sorted({f.period for f in b.all_fields if f.period and not f.period.startswith("FY")}, key=period_order)
    periods = annual + stubs
    R = lambda rid: (rid,)  # noqa: E731 - marks a reference inside para()

    # --- analyst inputs and policy references -------------------------------------
    inp = {k: b.analyst_input(k, inputs.get(k), inputs_by, inputs_version) for k in INPUT_NAMES}
    headroom: dict[str, str | None] = {}
    for t in policy_result.tests:
        if t.headroom_crore is None:
            continue
        used = ([b.fact("post_offer_shares"), b.fact("price_band_upper"), inp["bank_existing_shares"],
                 inp["proposed_allotment_crore"]] if t.rule_id == "bank_holding_lt_1pct" else
                [inp["group_existing_exposure_crore"], inp["proposed_allotment_crore"]])
        headroom[t.rule_id] = b.derived(f"C-headroom-{t.rule_id}", f"Headroom under {RULE_NAMES.get(t.rule_id)}",
                                        t.headroom_crore, "INR crore", 2, t.reason, used)
    cap_ref = b.derived("C-max-allotment", "Most the bank can be allotted within policy",
                        capacity.max_allotment_crore, "INR crore", 2,
                        "smallest headroom across the limit rules, counting no new allotment",
                        [b.fact("post_offer_shares"), b.fact("price_band_upper"), inp["bank_existing_shares"],
                         inp["group_existing_exposure_crore"]])

    # --- offer references ----------------------------------------------------------
    mcap = b.calc(_metric(w, "market_cap"), label="Market capitalisation at the cap price")
    offer = b.calc(_metric(w, "offer_size"), label="Offer size at the cap price")
    pe = b.calc(_metric(w, "pe"), label=f"P/E at the cap price on {latest} diluted EPS" if latest else None)
    fresh_m = _metric(w, "fresh_issue_shares")
    fresh = b.fact("fresh_issue_shares") or (
        b.calc(fresh_m, 0, label="Fresh issue (post-offer less pre-offer shares)")
        if fresh_m is not None and fresh_m.result else None)
    offer_pct = b.calc(_metric(w, "offer_pct_of_post_offer_shares"))

    checks: dict[str, tuple[StatedCheck, str | None, str | None]] = {}
    for c in w.checks:
        printed = b._fact_ref(b.by_id[c.stated_field_id]) if c.stated_field_id in b.by_id and usable(
            b.by_id[c.stated_field_id]) else None
        places = _places(Decimal(str(b.by_id[c.stated_field_id].value))) if printed else 2
        used = [b.fact(n, latest if p == "LATEST_FY" else p) for n, p in _CHECK_INPUTS.get(c.name, [])]
        label = f"{c.name[:1].upper()}{c.name[1:]}, recalculated"
        recomputed = b.derived(f"C-check-{c.name}", label, c.computed, c.unit, places, c.note.split(";")[0], used)
        checks[c.name] = (c, recomputed, printed)

    sections: list[Section] = []

    def row(label: str, *cells: str | None) -> Row:
        return Row(label=label, labels=b.labels(cells), cells=[Part(ref=c) if c else None for c in cells])

    def text_row(label: str, text: str) -> Row:
        return Row(label=label, labels=[], cells=[Part(text=text)])

    def check_row(name: str, label: str) -> Row:
        c, recomputed, printed = checks.get(name, (None, None, None))
        mark = None if c is None or c.ok is None else Part(text="✓ match" if c.ok else "✕ differs")
        r = row(label, recomputed, printed)
        return r.model_copy(update={"cells": [*r.cells, mark]})

    # --- 1. Header -------------------------------------------------------------------
    sub, dec = approval.submission, approval.decision
    preparers = ", ".join(sub.preparers) if sub else generated_by
    sections.append(Section(id="header", title="Note", blocks=[Table(columns=["", ""], rows=[
        text_row("Date", f"{generated_at:%d %B %Y}"), text_row("To", "Investment committee"),
        text_row("From", preparers),
        text_row("Subject", f"Initial public offer of {issuer}: proposal for the committee's decision")])]))

    # --- 2. Executive summary -------------------------------------------------------------
    rule_counts = {s: sum(1 for t in policy_result.tests if t.status is s) for s in ComplianceStatus}
    n_rules = b.count("C-n-rules", "Policy rules checked", len(policy_result.tests), "rules in the policy version")
    n_pass = b.count("C-n-pass", "Rules passed", rule_counts[ComplianceStatus.PASS], "rules with status pass")
    n_open = b.count("C-n-open", "Rules needing a person",
                     rule_counts[ComplianceStatus.CONDITIONAL] + rule_counts[ComplianceStatus.MANUAL_REVIEW],
                     "rules with status conditional or input needed")
    n_fail = b.count("C-n-fail", "Rules failed", rule_counts[ComplianceStatus.FAIL], "rules with status fail")
    exec_rows = [
        text_row("Issuer", issuer),
        row("Sector / industry", inp["sector_industry"]),
        row("Date of incorporation", b.fact("incorporation_date")),
        row("Business", b.fact_any("passage_overview")),
        row("Promoters", b.fact_any("promoters")),
        row("Registered office", b.fact_any("registered_office")),
        row("Corporate office", b.fact_any("corporate_office")),
        *([row("Present issue: fresh issue (shares)", fresh)] if fresh else []),
        row("Present issue: shares offered for sale", b.fact("offer_for_sale_shares")),
        row("Present issue: floor price (₹)", b.fact("price_band_lower")),
        row("Present issue: cap price (₹)", b.fact("price_band_upper")),
        row("Present issue: offer size at the cap price", offer),
        row(f"EPS, diluted, {latest} (₹)" if latest else "EPS, diluted (₹)", b.fact("eps_diluted", latest)),
        row("P/E ratio at the cap price (x)", pe),
        row("Date of issue opening", b.fact("offer_open_date")),
        row("Date of issue closing", b.fact("offer_close_date")),
        row("Anchor investor bidding date", b.fact("anchor_bidding_date")),
        row("Lead managers / book runners", b.fact_any("brlm_1")),
        row("Lead managers / book runners (second)", b.fact_any("brlm_2")),
        row("Registrar to the offer", b.fact_any("registrar")),
        row("Underwritten by", b.fact_any("underwriters")),
        row("Listing proposed", b.fact_any("listing_exchanges")),
        row("Designated stock exchange", b.fact_any("designated_stock_exchange")),
        *([row(f"Use of the money {i}", ref) for i, ref in enumerate(b.purposes(), start=1)]
          or [row("Objects of the issue", b.fact_any("passage_objects"))]),
    ]
    summary = [
        b.para(f"{issuer} is offering ",
               *((R(fresh), " in a fresh issue and ", R(b.fact("offer_for_sale_shares")),
                  " through an offer for sale") if fresh else
                 (R(b.fact("offer_for_sale_shares")), " through an offer for sale")),
               ", at a price band of ", R(b.fact("price_band_lower")), " to ", R(b.fact("price_band_upper")),
               " per share."),
        b.para("At the cap price the offer is worth ", R(offer), " and the company's market capitalisation is ",
               R(mcap), ". The P/E at the cap price is ", R(pe), ", against a peer average of ",
               R(b.fact("peer_average_pe")), " stated in the RHP."),
        b.para("Against the bank's investment policy, ", R(n_pass), " of ", R(n_rules), " rules pass, ",
               R(n_open), " need a person to decide and ", R(n_fail), " fail."),
        b.para("The most the bank can be allotted within its limits is ", R(cap_ref), ", set by the ",
               RULE_NAMES.get(capacity.binding_rule or "", "limit"), " rule.") if cap_ref else
        Para(labels=[], tone="flag", parts=[Part(text="The maximum allotment within policy cannot be worked out "
                                                     "until the bank's exposure-book figures are entered.")]),
    ]
    sections.append(Section(id="summary", title="Executive summary", blocks=[
        Table(columns=["Particulars", "Details"], rows=exec_rows,
              caption="Every detail is read from the offer documents or entered by the analyst. A blank cell is a "
                      "detail the documents do not state, print as [●] or that is not yet confirmed; see open items."),
        *[p for p in summary if p is not None]]))

    # --- 3. Background: AI text over cited passages, or the passages as printed ------------
    sections.append(Section(id="background", title="Background", blocks=_background(b)))

    # --- 4. Points for the committee ----------------------------------------------
    points: list[Para | None] = []
    for metric, what in (("revenue_growth", "Revenue from operations"), ("pat_growth", "Profit after tax")):
        series = [m for m in w.metrics if m.metric == metric]
        for m in series:
            prev, cur = (m.period or "-").split("-", 1)
            if m.result is None:
                continue  # different bases: covered by the basis point below
            tone = "flag" if m.result < 0 else "plain"
            verb = "changed by"
            points.append(b.para(f"{what} {verb} ", R(b.calc(m)), f" from {prev} to {cur} (",
                                 R(b.fact(_field_for(metric), prev)), " to ", R(b.fact(_field_for(metric), cur)),
                                 ").", tone=tone))
    for stub in stubs:
        f = b.fields.get(("pat", stub))
        if f is not None and usable(f) and Decimal(str(f.value)) < 0:
            points.append(b.para(f"The company made a loss in the period ended {stub}: profit after tax of ",
                                 R(b.fact("pat", stub)), ".", tone="flag"))
    ronw = [m for m in w.metrics if m.metric == "ronw" and m.result is not None]
    if len(ronw) >= 2 and ronw[-1].result is not None and ronw[0].result is not None:
        points.append(b.para("Return on net worth moved from ", R(b.calc(ronw[0])), f" in {ronw[0].period} to ",
                             R(b.calc(ronw[-1])), f" in {ronw[-1].period}.",
                             tone="flag" if ronw[-1].result < ronw[0].result else "plain"))
    pe_m, peer = _metric(w, "pe"), b.fields.get(("peer_average_pe", None))
    if pe_m and pe_m.result is not None and peer is not None and usable(peer):
        above = pe_m.result > Decimal(str(peer.value))
        points.append(b.para("The P/E at the cap price, ", R(pe), ", is ", "above" if above else "below",
                             " the peer average of ", R(b.fact("peer_average_pe")), " that the RHP states.",
                             tone="flag" if above else "plain"))
    issued, post = b.fields.get(("issued_capital_shares", None)), b.fields.get(("post_offer_shares", None))
    if issued is not None and post is not None and usable(issued) and usable(post):
        new_shares = Decimal(str(post.value)) - Decimal(str(issued.value))
        if new_shares == 0:  # ICAI red-flag checklist: an offer made wholly by selling shareholders
            new_ref = b.derived("C-new-shares", "New shares issued in the offer", new_shares, "count", 0,
                                "shares after the offer − shares before the offer",
                                [b.fact("post_offer_shares"), b.fact("issued_capital_shares")])
            points.append(b.para("No new shares are issued (", R(new_ref), " added by the offer): the offer is "
                                 "entirely an offer for sale, so the money raised goes to the selling shareholders, "
                                 "not to the company. The shares on offer are ",
                                 R(b.calc(_metric(w, "offer_pct_of_post_offer_shares"))),
                                 " of the shares after the offer.", tone="flag"))
    book = [(p, b.fact("order_book", p)) for p in periods]
    book = [(p, r) for p, r in book if r]
    if len(book) >= 2:
        items: list[Any] = ["Order book: "]
        for i, (p, r) in enumerate(book):
            items += [R(r), f" ({p})", "; " if i < len(book) - 1 else "."]
        points.append(b.para(*items))
    standalone = sorted({f.period for f in b.all_fields if f.basis.value == "standalone" and f.period},
                        key=period_order)
    if standalone:
        points.append(b.para(f"Figures for {', '.join(standalone)} are standalone; later periods are consolidated, "
                             "so growth across that change is not calculated.", tone="flag"))
    matched = [c for c, _, _ in checks.values() if c.ok]
    mismatched = [c for c, _, _ in checks.values() if c.ok is False]
    if checks:
        n_checked = b.count("C-n-checked", "Printed figures recalculated", len(matched) + len(mismatched),
                            "figures the documents print that code can recompute")
        if mismatched:
            points.append(b.para("Of ", R(n_checked), " figures the documents print, these do not match the "
                                 "recalculation: " + ", ".join(c.name for c in mismatched) + ".", tone="flag"))
        else:
            points.append(b.para("All ", R(n_checked), " figures the documents print that code can recompute "
                                 "(market capitalisation, offer size, P/E, price to face value) match.", tone="ok"))
    stop = next((r for r in policy.rules if r["kind"] == "stop_loss"), None)
    if stop and inputs.get("acquisition_price") is not None:
        loss = Decimal(str(stop["params"]["loss_pct"]))
        loss_ref = b.derived("C-stop-loss-pct", "Stop-loss threshold in the policy", loss, "percent", 0,
                             f"policy {policy.version}, rule {stop['id']}", [])
        trigger = b.derived("C-stop-loss-trigger", "Stop-loss trigger price",
                            Decimal(str(inputs["acquisition_price"])) * (100 - loss) / 100, "INR", 2,
                            "acquisition price × (100 − stop-loss threshold) ÷ 100",
                            [inp["acquisition_price"], loss_ref])
        points.append(b.para("After listing, a fall to ", R(trigger), " (", R(loss_ref),
                             " below the acquisition price of ", R(inp["acquisition_price"]),
                             ") triggers an exit review under the policy."))
    for t in policy_result.tests:
        if t.rule_id == (stop or {}).get("id"):
            continue
        if t.status in (ComplianceStatus.CONDITIONAL, ComplianceStatus.FAIL):
            points.append(b.para(f"Policy, {RULE_NAMES.get(t.rule_id, t.rule_id).lower()}: "
                                 f"{_no_digits(t.reason)}.", tone="flag"))
    sections.append(Section(id="points", title="Points for the committee",
                            blocks=[p for p in points if p is not None]))

    # --- 5. Limits and current exposure (Deepak's table, kept as is) ---------------------
    limit_blocks = [*_limits(b, limits, inp, inputs, inputs_by, inputs_version),
                    *_holdings(b, inputs, inputs_by, inputs_version)]
    sections.append(Section(id="limits", title="Limits and current exposure summary", blocks=limit_blocks or [
        Para(labels=[], tone="flag", parts=[Part(text="The bank's limits book has not been entered, so the limits "
                                                     "and the current exposure are not shown.")])]))

    # --- 6. Proposal: the bank's rows, then the application and allotment working ----------
    proposal = _proposal(b, w, allotment, inp, policy, inputs, inputs_by, inputs_version)
    sections.append(Section(id="proposal", title="Proposal",
                            blocks=[_proposal_summary(b, w, allotment, inp, inputs_by, inputs_version), *proposal]))

    # --- 7. Investment policy guidelines -------------------------------------------------
    this_issue = {"rating_floor": inp["rating"], "min_market_cap": mcap,
                  "group_industry_cap": inp["proposed_allotment_crore"], "min_free_float": inp["free_float_pct"]}
    tests = {t.rule_id: t for t in policy_result.tests}
    ordered = [*[r for r in GUIDELINE_ROWS if r[0] in tests],
               *[(t.rule_id, RULE_NAMES.get(t.rule_id, t.rule_id)) for t in policy_result.tests
                 if t.rule_id not in dict(GUIDELINE_ROWS)]]
    pol_rows = []
    for rule_id, name in ordered:
        t = tests[rule_id]
        ref = this_issue.get(rule_id)
        pol_rows.append(Row(
            label=name, labels=b.labels([ref, headroom.get(rule_id)]) or ["CALC"],
            cells=[Part(text=f"{t.threshold} ({_clause_short(t)})"),
                   Part(ref=ref) if ref else Part(text=t.actual or "not available"),
                   Part(text=STATUS_WORDS.get(t.status.value, t.status.value)),
                   Part(ref=headroom[rule_id]) if headroom.get(rule_id) else None]))
    rbi = inp["rbi_defaulter_check"]
    rbi_status = {"not on the list": "pass", "on the list": "fail"}.get(str(inputs.get("rbi_defaulter_check")),
                                                                      "manual_review")
    pol_rows.append(Row(label="RBI defaulter list (manual check)", labels=["INPUT"] if rbi else [], cells=[
        Part(text="Issuer and promoters not on the RBI list of defaulters; a person checks and records it"),
        Part(ref=rbi) if rbi else Part(text="not yet checked"), Part(text=STATUS_WORDS[rbi_status]), None]))
    used_inputs = [r for k, r in inp.items() if r and k != "analyst_rationale"]  # the rationale has its own place
    policy_blocks: list[Any] = [Table(
        columns=["Particulars", "Policy guideline", "This issue", "Result", "Headroom (₹ cr)"], rows=pol_rows,
        caption=f"Policy {policy_version}. Conclusion: {policy_result.conclusion}. The checks are designed to "
                "align with the bank's investment policy; they are evidence for the committee, not advice. "
                + _clause_note(policy_result.tests))]
    if used_inputs:
        policy_blocks.append(Table(columns=["Analyst input (not in the documents)", "Value"],
                                   rows=[row(b.refs[r].label, r) for r in used_inputs],
                                   caption=f"Entered by {inputs_by}, version {inputs_version}."))
    sections.append(Section(id="policy", title="Investment policy guidelines", blocks=policy_blocks))

    # --- 8. Deviation and regulatory limits ---------------------------------------------
    sections.append(Section(id="deviation", title="Deviation and regulatory limits",
                            blocks=_deviation(b, policy_result, limits, allotment, n_pass, n_rules, n_open)))

    # --- 9. Committee decision: neutral wording, reasons from the checks, sign-off ----------
    decision_blocks: list[Any] = [b.para("For the committee's decision. The automated checks against the investment "
                                         "policy: ", R(n_pass), " of ", R(n_rules), " rules pass, ", R(n_open),
                                         " need a person to decide and ", R(n_fail), " fail. CapCheck gives the "
                                         "evidence and makes no recommendation.")]
    for t in policy_result.tests:
        tone = {"pass": "ok", "fail": "flag", "conditional": "flag"}.get(t.status.value, "plain")
        decision_blocks.append(Para(labels=[], tone=tone, parts=[Part(  # type: ignore[arg-type]
            text=f"{RULE_NAMES.get(t.rule_id, t.rule_id)}: {STATUS_WORDS.get(t.status.value, t.status.value)}. "
                 f"{_no_digits(t.reason)}.")]))
    if cap_ref:
        decision_blocks.append(b.para("Within the bank's limits the most it can be allotted is ", R(cap_ref), "."))
    if inp.get("analyst_rationale"):
        decision_blocks.append(Para(heading="Analyst's recommendation and rationale", labels=["INPUT"],
                                    parts=[Part(ref=inp["analyst_rationale"])]))
        decision_blocks.append(Para(labels=[], parts=[Part(
            text="Written by the analyst (Appendix C names who entered it and when). CapCheck and the AI do not "
                 "draft, change or check this text; any figure in it is the analyst's own.")]))
    else:
        decision_blocks.append(Para(heading="Analyst's recommendation and rationale", labels=[], tone="flag",
                                    parts=[Part(text="Not written yet. The analyst writes it in their own words "
                                                     "under Analyst inputs; CapCheck never drafts it.")]))
    checked = (f"{dec.checker_id}, {dec.created_at:%d %b %Y}" if dec and approval.state == "approved"
               else "awaiting a checker")
    submitted = f"{sub.submitted_by}, {sub.created_at:%d %b %Y}" if sub else "not yet submitted"
    approved = f"{dec.checker_id}, {dec.created_at:%d %b %Y}" if dec and approval.state == "approved" else ""
    sign = [("Proposed by", preparers if sub else "not yet submitted"), ("Checked by", checked),
            ("Submitted for approval", submitted), ("Approved by", approved), ("Amount approved (₹ crore)", ""),
            ("Conditions", "")]
    decision_blocks.append(Table(
        columns=["", "To be completed by the investment committee"],
        rows=[Row(label=label, labels=[], cells=[Part(text=value)]) for label, value in sign],
        caption="CapCheck makes no recommendation and fills in none of the decision lines. "
                "The committee decides; this note gives the evidence."))
    sections.append(Section(id="decision", title="Committee decision", blocks=decision_blocks))

    # --- 10. Annexure 1 ------------------------------------------------------------------
    sections += _annexure(b, w, valuation, latest, pe, checks)

    # --- 11. The offer, as the documents print it -------------------------------------------
    offer_rows = [
        row("Floor price (₹)", b.fact("price_band_lower"), None, None),
        row("Cap price (₹)", b.fact("price_band_upper"), None, None),
        row("Face value (₹)", b.fact("face_value"), None, None),
        row("Minimum bid lot (shares)", b.fact("min_bid_lot"), None, None),
        row("Employee discount (₹ per share)", b.fact("employee_discount"), None, None),
        row("Shares offered for sale", b.fact("offer_for_sale_shares"), None, None),
        row("Shares after the offer", b.fact("post_offer_shares"), None, None),
        row("Shares offered, % of post-offer capital", offer_pct, None, None),
        check_row("market cap at cap price", "Market cap at cap price (₹ mn)"),
        check_row("market cap at floor price", "Market cap at floor price (₹ mn)"),
        check_row("offer size at cap price", "Offer size at cap price (₹ mn)"),
        check_row("P/E at cap price", "P/E at cap price (x)"),
        check_row("cap price as multiple of face value", "Cap price ÷ face value (x)"),
        row("Peer average P/E (x)", b.fact("peer_average_pe"), None, None),
        row("Weighted average RoNW, last three years (%)", b.fact("weighted_average_ronw"), None, None),
    ]
    sections.append(Section(id="offer", title="The offer", blocks=[Table(
        columns=["", "CapCheck", "Printed in the documents", "Check"],
        rows=[r for r in offer_rows if any(r.cells)],
        caption="Where the documents print a figure that code can recompute, both are shown.")]))

    # every qualitative topic with its evidence, why it matters and its limits
    sections.append(assessment_section(b, assess(b, w, valuation, anchor, policy_result)))
    sections += _band(b, band)

    anchor_section = _anchor(b, anchor)
    if anchor_section is not None:
        sections.append(anchor_section)

    # --- 12. Financial performance (Annexure 1, continued) ----------------------------------
    fin_rows = [
        ("revenue_from_operations", "Revenue from operations (₹ mn)"), ("total_income", "Total income (₹ mn)"),
        ("ebitda_reported", "EBITDA, as reported (₹ mn)"), ("ebitda_margin_reported", "EBITDA margin, as reported (%)"),
        ("pat", "Profit after tax (₹ mn)"), ("cash_from_operations", "Net cash from operating activities (₹ mn)"),
        ("pat_margin_reported", "PAT margin, as reported (%)"),
        ("eps_diluted", "EPS, diluted (₹)"), ("nav_per_share", "NAV per share (₹)"),
        ("equity_share_capital", "Equity share capital (₹ mn)"), ("other_equity", "Other equity (₹ mn)"),
        ("total_equity", "Net worth (₹ mn)"),
        ("roe_reported", "ROE, as reported (%)"), ("roce_reported", "ROCE, as reported (%)"),
        ("long_term_borrowings", "Long-term borrowings (₹ mn)"),
        ("short_term_borrowings", "Short-term borrowings (₹ mn)"),
        ("cash_and_bank_balances", "Cash and bank balances (₹ mn)"),
    ]
    rows = [row(label, *[b.fact(name, p) for p in periods]) for name, label in fin_rows]
    calc_rows = [("ebitda_margin", "EBITDA margin (%)"), ("pat_margin", "PAT margin (%)"),
                 ("ronw", "Return on net worth (%)"), ("debt_to_equity", "Debt to equity (x)")]
    for metric, label in calc_rows:
        rows.append(row(label, *[b.calc(_metric(w, metric, p)) for p in periods]))
    for metric, label in (("revenue_growth", "Revenue growth (%)"), ("pat_growth", "PAT growth (%)")):
        by_end = {(m.period or "").split("-", 1)[-1]: m for m in w.metrics if m.metric == metric}
        rows.append(row(label, *[b.calc(by_end.get(p)) for p in periods]))
    basis = sorted({f"{f.period}: {f.basis.value}" for f in b.all_fields
                    if f.period and f.basis.value != "n/a" and f.field == "revenue_from_operations"},
                   key=lambda s: period_order(s.split(":")[0]))
    sections.append(Section(id="financials", title="Annexure 1: Financial performance", blocks=[Table(
        columns=["", *periods], rows=[r for r in rows if any(r.cells)],
        caption="As printed in the RHP restated financial information. Basis: " + "; ".join(basis) + ".")]))

    valuation_section = _valuation(b, valuation, w)
    if valuation_section is not None:
        sections.append(valuation_section.model_copy(update={"title": "Annexure 1: Valuation against peers"}))

    # --- open items, sources, stats -----------------------------------------------------
    open_items = []
    if approval.state != "approved":
        open_items.append(f"Approval: {approval.label}")
    for f in b.all_fields:
        if f.field.startswith("ai_text_"):
            if f.created_by.startswith("ai:"):
                open_items.append(f"{field_name(f.field)}: written by a model, awaiting a person's review")
            continue
        if not usable(f):
            state = "printed as [●]" if f.status.value == "missing" else (
                "conflicting values in the document" if f.value is None else "awaiting review")
            open_items.append(f"{field_name(f.field)}{', ' + f.period if f.period else ''}: {state}")
    open_items += [f"Policy, {RULE_NAMES.get(t.rule_id, t.rule_id).lower()}: {t.reason}"
                   for t in policy_result.tests if t.status is ComplianceStatus.MANUAL_REVIEW]
    if policy_result.conclusion.startswith("blocked"):
        open_items.append(f"Policy conclusion {policy_result.conclusion}")

    used = _used_refs(sections, b.refs)
    refs = {k: v for k, v in b.refs.items() if k in used}
    stats = NoteStats(
        facts=sum(1 for r in refs.values() if r.kind == "FACT"),
        calcs=sum(1 for r in refs.values() if r.kind == "CALC"),
        inputs=sum(1 for r in refs.values() if r.kind == "INPUT"),
        ai_texts=sum(1 for r in refs.values() if r.kind == "AI TEXT"),
        pages_cited=len({(r.source.document_id, r.source.page) for r in refs.values() if r.source}))
    return ICNote(
        ipo_id=ipo_id, issuer=issuer, generated_at=generated_at, generated_by=generated_by,
        approval_state=approval.state, approval_label=approval.label, snapshot_sha256=approval.current_sha256,
        policy_version=policy_version, policy_conclusion=policy_result.conclusion,
        max_allotment_crore=str(capacity.max_allotment_crore) if capacity.max_allotment_crore is not None else None,
        binding_rule=capacity.binding_rule, sections=sections, refs=refs, stats=stats, open_items=open_items,
        documents=[NoteDocument(id=d.id, file_name=d.file_name, doc_type=d.doc_type, sha256=d.sha256,
                                page_count=d.page_count) for d in documents])


def _clause_short(t: ComplianceTest) -> str:
    """"clause 4.2, p. 7" of the policy extract; a rule not yet linked says so."""
    if t.clause_section and t.clause_page:
        return f"clause {t.clause_section}, p. {t.clause_page}"
    if t.clause_section:
        return f"clause {t.clause_section}"
    if t.clause_page:
        return f"p. {t.clause_page}"
    return "clause not yet linked"


def _clause_note(tests: Sequence[ComplianceTest]) -> str:
    linked = sum(1 for t in tests if t.clause_section or t.clause_page)
    if linked == len(tests):
        return "Each guideline names its clause and page in the bank's policy extract."
    if linked == 0:
        return "Clause references to the bank's policy extract are not yet linked."
    return f"{linked} of {len(tests)} guidelines name their clause in the bank's policy extract."


GUIDELINE_ROWS: list[tuple[str, str]] = [  # the bank's row names for the policy rules
    ("rating_floor", "Issuer long-term rating"), ("min_market_cap", "Post-issue market cap"),
    ("profitability_3y", "Profitability"), ("group_industry_cap", "Maximum allotment (amount)"),
    ("bank_holding_lt_1pct", "Maximum holding"), ("min_free_float", "Free float"),
]


def _background(b: _Builder) -> list[Any]:
    """One paragraph per topic: the AI text when it is current, else the passages as printed.
    Strengths and strategies also list the sub-headings the RHP names."""
    blocks: list[Any] = []
    for topic, (title, _) in TOPICS.items():
        text, material, fresh = current(b.all_fields, topic)
        if not material:
            continue
        heading: str | None = title
        if text is not None and fresh and text.value:
            blocks.append(Para(heading=title, labels=["AI TEXT"], parts=[Part(ref=b.ai_text(text, material))]))
            continue
        if text is not None and not fresh:
            blocks.append(Para(heading=title, labels=[], tone="flag", parts=[Part(
                text="The AI-written text is out of date: the passages changed after it was written. "
                     "The passages are shown as printed until it is rewritten.")]))
            heading = None
        for f in material:
            if f.field.startswith("passage_") or f.field.endswith("_profile"):
                blocks.append(Para(heading=heading, labels=["FACT"], parts=[Part(ref=b._fact_ref(f))]))
                heading = None
        titles = [f for f in material if f.field.startswith(("strength_", "strategy_"))]
        if titles:
            items: list[Any] = ["As the RHP names them: "]
            for i, f in enumerate(titles):
                items += [(b._fact_ref(f),), "; " if i < len(titles) - 1 else "."]
            p = b.para(*items, heading=heading)
            blocks += [p] if p else []
    if not blocks:
        blocks.append(Para(labels=[], tone="flag", parts=[Part(
            text="The RHP's business, history, management and promoter chapters were not read, so the "
                 "background is left blank.")]))
    return blocks


def _proposal_summary(b: _Builder, w: Working, plan: AllotmentPlan | None, inp: dict[str, str | None],
                      by: str | None, version: int) -> Table:
    """The bank's proposal rows. The listing premium is the analyst's figure, never computed."""

    def row(label: str, *cells: str | None) -> Row:
        return Row(label=label, labels=b.labels(cells), cells=[Part(ref=c) if c else None for c in cells])

    qib_m, cap = _metric(w, "qib_portion_shares"), b.fields.get(("price_band_upper", None))
    qib_amount = None
    if qib_m is not None and qib_m.result is not None and cap is not None and usable(cap):
        qib_amount = b.derived("C-qib-amount", "QIB portion at the cap price",
                               qib_m.result * Decimal(str(cap.value)) / Decimal(10_000_000), "INR crore", 2,
                               "QIB portion (shares) × cap price ÷ 1 crore",
                               [b.calc(qib_m, places=0, label="QIB portion (shares)"), b.fact("price_band_upper")])
    lowest = min(plan.scenarios, key=lambda s: s.times) if plan is not None and plan.scenarios else None
    times = allot = None
    if lowest is not None:
        times = b.book_input("I-times-lowest", "Expected oversubscription under QIB (lowest scenario)", lowest.times,
                             "x", by, version, "a scenario chosen by the analyst, not a forecast")
        allot = b.refs.get(f"C-allot-{lowest.times.normalize():f}") and f"C-allot-{lowest.times.normalize():f}"
    rows = [
        row("Amount reserved under QIB (₹ crore, at the cap price)", qib_amount),
        row("Present investment proposal (₹ crore)", inp.get("application_crore")),
        row("Amount to be blocked (₹ crore)", inp.get("application_crore")),
        row("Number of days blocked (issue close to refund)", inp.get("days_blocked")),
        row("Tentative listing date (RHP indicative timetable)", b.fact_any("tentative_listing_date")),
        row("Tentative listing date (analyst)", inp.get("tentative_listing_date")),
        row("Expected oversubscription under QIB (lowest scenario)", times),
        row("Expected allotment at that multiple (₹ crore)", allot),
        row("Expected listing premium per share (₹, analyst's figure)", inp.get("expected_listing_premium")),
        row("Stop-loss limit per share (₹, at the cap price)", "C-sl-share" if "C-sl-share" in b.refs else None),
    ]
    return Table(columns=["Particulars", "Value"], rows=rows,
                 caption="The listing premium and the subscription multiple are the analyst's figures, never "
                         "computed or guessed by CapCheck. A blank is a figure not yet entered or not worked out.")


def _deviation(b: _Builder, policy_result: PolicyResult, limits: Sequence[LimitResult], plan: AllotmentPlan | None,
               n_pass: str, n_rules: str, n_open: str) -> list[Any]:
    R = lambda rid: (rid,)  # noqa: E731
    blocks: list[Any] = []
    failing = [t for t in policy_result.tests if t.status is ComplianceStatus.FAIL]
    pending = [t for t in policy_result.tests
               if t.status in (ComplianceStatus.CONDITIONAL, ComplianceStatus.MANUAL_REVIEW)]
    if failing:
        names = ", ".join(RULE_NAMES.get(t.rule_id, t.rule_id).lower() for t in failing)
        why = " ".join(f"{RULE_NAMES.get(t.rule_id, t.rule_id)}: {_no_digits(t.reason)}." for t in failing)
        blocks.append(Para(labels=[], tone="flag", parts=[Part(
            text=f"Deviation from the investment policy guidelines: {names}. {why} Any deviation needs the "
                 "committee's specific approval.")]))
    else:
        p = b.para("No deviation from the investment policy guidelines is identified by the automated checks: ",
                   R(n_pass), " of ", R(n_rules), " rules pass",
                   *((" and ", R(n_open), " need a person to decide before the conclusion is final.") if pending
                     else (".",)), tone="plain" if pending else "ok")
        blocks += [p] if p else []
    regulatory = [x for x in limits if x.kind == "regulatory"]
    parts: list[Any] = []
    if "C-stat-limit" in b.refs:
        parts += ["Regulatory limits: under the Banking Regulation Act the bank may hold shares up to ",
                  R("C-stat-limit"), " at paid-up value"]
        first = min(plan.scenarios, key=lambda s: s.times) if plan is not None and plan.scenarios else None
        if first is not None and first.statutory_ok is not None:
            parts += ["; the largest expected allotment is ", "within" if first.statutory_ok else "above",
                      " that limit"]
        parts += ["."]
    if regulatory:
        words = "; ".join(f"{x.name}: {STATUS_WORDS.get(x.status, x.status.replace('_', ' '))}" for x in regulatory)
        parts += [" The capital market exposure limits, taken from the limits book the analyst loaded (Compliance "
                  f"to confirm the figures), are tested in the limits table: {words}."]
    if parts:
        p = b.para(*parts, tone="flag" if any(x.status == "fail" for x in regulatory) else "plain")
        blocks += [p] if p else []
    else:
        blocks.append(Para(labels=[], tone="flag", parts=[Part(
            text="Regulatory limits are not tested until the bank's limits book and an application amount are "
                 "entered.")]))
    return blocks


def _annexure(b: _Builder, w: Working, v: Valuation | None, latest: str | None, pe: str | None,
              checks: dict[str, tuple[StatedCheck, str | None, str | None]]) -> list[Section]:
    """Directors, share capital, shareholding and the post-issue P/E; the financial and peer
    tables follow as sections of their own."""
    R = lambda rid: (rid,)  # noqa: E731

    def row(label: str, *cells: str | None) -> Row:
        return Row(label=label, labels=b.labels(cells), cells=[Part(ref=c) if c else None for c in cells])

    out: list[Section] = []
    directors: list[Any] = []
    for n in range(1, 16):
        prefix = f"director_{n:02d}_"
        name = b.fact_any(prefix + "name")
        if not name:
            break
        parts: list[Any] = [R(name)]
        designation, din, profile = (b.fact_any(prefix + c) for c in ("designation", "din", "profile"))
        if designation:
            parts += [", ", R(designation)]
        parts += [" (DIN ", R(din), ")"] if din else []
        parts += [". ", R(profile)] if profile else ["."]
        p = b.para(*parts)
        directors += [p] if p else []
    out.append(Section(id="annex_directors", title="Annexure 1: Board of directors", blocks=directors or [
        Para(labels=[], tone="flag", parts=[Part(text="The directors' profiles were not read from the RHP.")])]))

    issued, post, fv = b.fact("issued_capital_shares"), b.fact("post_offer_shares"), b.fact("face_value")
    paid: dict[str, str | None] = {}
    for key, shares in (("pre", issued), ("post", post)):
        if shares and fv:
            value = Decimal(str(b.fields[(("issued_capital_shares" if key == "pre" else "post_offer_shares"),
                                          None)].value)) * Decimal(str(b.fields[("face_value", None)].value))
            paid[key] = b.derived(f"C-paidup-{key}", f"Paid-up share capital {'before' if key == 'pre' else 'after'} "
                                  "the offer", value / Decimal(10_000_000), "INR crore", 4,
                                  "shares × face value ÷ 1 crore", [shares, fv])
        else:
            paid[key] = None
    capital_rows = [
        row("Equity shares", issued, post),
        row("Face value (₹)", fv, fv),
        row("Paid-up share capital (₹ crore)", paid["pre"], paid["post"]),
        row("Paid-up share capital as printed (₹)", b.fact("paid_up_capital_pre_offer"),
            b.fact("paid_up_capital_post_offer")),
    ]
    out.append(Section(id="annex_capital", title="Annexure 1: Issued share capital", blocks=[Table(
        columns=["", "Before the offer", "After the offer"], rows=capital_rows,
        caption="Shares and face value as the RHP prints them; the paid-up capital in crore is recalculated and "
                "compared with the printed figure.")]))

    holding_rows = [
        row("Promoters", b.fact("promoters_shares_pre"), b.fact("promoters_pct_pre"), None, None),
        row("Promoters and promoter group", b.fact("promoter_group_shares_pre"), b.fact("promoter_group_pct_pre"),
            None, None),
        row("Public", b.fact("public_shares_pre"), b.fact("public_pct_pre"), None, None),
        row("Employee trust", b.fact("employee_trust_shares_pre"), None, None, None),
        row("Total", issued, None, post, None),
    ]
    out.append(Section(id="annex_holding", title="Annexure 1: Shareholding", blocks=[Table(
        columns=["", "Shares before the offer", "% before", "Shares after the offer", "% after"], rows=holding_rows,
        caption="From the shareholding pattern in Capital Structure. The RHP prints no post-offer holdings "
                "(placeholders until allotment), so those cells are left blank rather than estimated.")]))

    pe_rows = [
        row("Share capital after the offer (shares)", post),
        row(f"EPS, diluted, {latest} (₹)" if latest else "EPS, diluted (₹)", b.fact("eps_diluted", latest)),
        row("Cap price (₹)", b.fact("price_band_upper")),
        row("Post-issue P/E at the cap price (x)", pe),
        row("P/E at the cap price as printed (x)", checks.get("P/E at cap price", (None, None, None))[2]),
    ]
    if v is not None and v.available:
        mt = v.metric("pe", "floor")
        if mt is not None and mt.result is not None:
            pe_rows.append(row("Post-issue P/E at the floor price (x)", b.calc(mt, key="pe@floor")))
    out.append(Section(id="annex_pe", title="Annexure 1: Post-issue P/E", blocks=[Table(
        columns=["", "Value"], rows=[r for r in pe_rows if any(r.cells)],
        caption="P/E = cap price ÷ diluted EPS of the latest full year; the RHP's own figure is shown beside it.")]))
    return out


def _proposal(b: _Builder, w: Working, plan: AllotmentPlan | None, inp: dict[str, str | None],
              policy: Policy, inputs: dict[str, Any] | None = None, by: str | None = None,
              version: int = 0) -> list[Any]:
    R = lambda rid: (rid,)  # noqa: E731
    blocks: list[Any] = []

    def row(label: str, *cells: str | None) -> Row:
        return Row(label=label, labels=b.labels(cells), cells=[Part(ref=c) if c else None for c in cells])

    names = {"net_offer_shares": "Net offer (shares)", "qib_portion_shares": "QIB portion (shares)",
             "anchor_portion_shares": "Anchor portion, most allowed (shares)",
             "full_book_shares": "Full book (shares)", "full_book": "Full book (₹ crore)"}
    calc = {k: b.calc(_metric(w, k), places=0 if k != "full_book" else 2, label=v) for k, v in names.items()}
    rows = [
        row("Shares offered", b.fact("offer_for_sale_shares")),
        row("Employee reservation (shares)", b.fact("employee_reservation_shares")),
        row(names["net_offer_shares"], calc["net_offer_shares"]),
        row("QIB portion (% of the net offer)", b.fact("qib_portion_pct")),
        row(names["qib_portion_shares"], calc["qib_portion_shares"]),
        row("Anchor portion (% of the QIB portion, most allowed)", b.fact("anchor_portion_pct_of_qib")),
        row(names["anchor_portion_shares"], calc["anchor_portion_shares"]),
        row(names["full_book_shares"], calc["full_book_shares"]),
        row(names["full_book"], calc["full_book"]),
    ]
    rows = [r for r in rows if any(r.cells)]
    if rows:
        blocks.append(Table(columns=["Offer structure", "Value"], rows=rows,
                            caption="Full book = offer less the employee reservation and the anchor portion: the "
                                    "largest application the book takes outside the anchor round."))
    if plan is None or plan.application_crore is None:
        if rows:
            blocks.append(Para(labels=[], tone="flag", parts=[Part(text=(
                "No application amount entered yet, so expected allotments are not worked out."))]))
        return blocks
    app = inp.get("application_crore")
    if plan.within_full_book is not None and calc["full_book"]:
        blocks.append(b.para("The application of ", R(app), " is ", "within" if plan.within_full_book else "above",
                             " the full book of ", R(calc["full_book"]), ".",
                             tone="ok" if plan.within_full_book else "flag"))
    price, lot, fv, post = (b.fact("price_band_upper"), b.fact("min_bid_lot"), b.fact("face_value"),
                            b.fact("post_offer_shares"))
    s_rows = []
    for s in plan.scenarios:
        t = f"{s.times.normalize():f}"
        allot = b.derived(f"C-allot-{t}", f"Expected allotment at {t}x", s.expected_allotment_crore, "INR crore",
                          2, f"application ÷ {t}", [app])
        shares = b.derived(f"C-allot-shares-{t}", f"Shares allotted at {t}x (whole lots)", s.shares, "count", 0,
                           "expected allotment × 1 crore ÷ price, rounded down to whole lots × lot",
                           [allot, price, lot])
        fvl = b.derived(f"C-allot-fv-{t}", f"Face value of shares allotted at {t}x", s.face_value_lakh,
                        "INR lakh", 2, "shares × face value ÷ 1 lakh", [shares, fv])
        pct = b.derived(f"C-allot-pct-{t}", f"Shares allotted at {t}x, % of post-issue shares", s.pct_of_post_issue,
                        "percent", 4, "shares ÷ post-issue shares × 100", [shares, post])
        ok = None if s.holding_ok is None else Part(text="✓ below" if s.holding_ok else "✕ above")
        r = row(f"{t} times", allot, shares, fvl, pct)
        s_rows.append(r.model_copy(update={"cells": [*r.cells, ok]}))
    sub, actual = plan.subscription, plan.actual
    if actual is not None and sub is not None:
        times = b.fact("subscription_times_qib")
        allot = b.derived("C-allot-actual", "Expected allotment at the actual QIB subscription",
                          actual.expected_allotment_crore, "INR crore", 2,
                          "application ÷ max(actual QIB times subscribed, 1)", [app, times])
        shares = b.derived("C-allot-shares-actual", "Shares allotted at the actual QIB subscription (whole lots)",
                           actual.shares, "count", 0,
                           "expected allotment × 1 crore ÷ price, rounded down to whole lots × lot",
                           [allot, price, lot])
        fvl = b.derived("C-allot-fv-actual", "Face value of shares allotted at the actual subscription",
                        actual.face_value_lakh, "INR lakh", 2, "shares × face value ÷ 1 lakh", [shares, fv])
        pct = b.derived("C-allot-pct-actual", "Shares allotted at the actual subscription, % of post-issue shares",
                        actual.pct_of_post_issue, "percent", 4, "shares ÷ post-issue shares × 100", [shares, post])
        ok = None if actual.holding_ok is None else Part(text="✓ below" if actual.holding_ok else "✕ above")
        r = row(f"{actual.times.normalize():f} times: actual, NSE as of {sub.as_of or 'time not stated'}",
                times, allot, shares, fvl, pct)
        s_rows.append(r.model_copy(update={"cells": [*r.cells[1:], ok]}))
    if s_rows:
        limit_pct = f"{plan.holding_limit_pct.normalize():f}%" if plan.holding_limit_pct is not None else "limit"
        actual_note = (f" The actual row is the QIB times subscribed on the NSE bid details page as of "
                       f"{sub.as_of or 'a time not stated'}; it changes until the issue closes."
                       if actual is not None and sub is not None else "")
        blocks.append(Table(
            columns=["QIB book subscribed", "Expected allotment (₹ cr)", "Shares (whole lots)",
                     "Face value (₹ lakh)", "% of post-issue shares", f"Holding vs {limit_pct}"],
            rows=s_rows,
            caption="Subscription multiples are scenarios chosen by the analyst, not forecasts. The policy checks "
                    "use the largest expected allotment (the lowest multiple, the actual subscription included) "
                    "unless an allotment is entered." + actual_note))
    if sub is not None:
        blocks += _subscription(b, sub)
    if plan.stop_loss_per_share is not None and plan.stop_loss_pct is not None:
        loss = b.derived("C-sl-pct", "Stop-loss threshold in the policy", plan.stop_loss_pct, "percent", 0,
                         f"policy {policy.version}", [])
        per = b.derived("C-sl-share", "Stop-loss per share at the cap price", plan.stop_loss_per_share, "INR", 2,
                        "cap price × stop-loss threshold ÷ 100", [price, loss])
        trig = b.derived("C-sl-trigger", "Stop-loss trigger at the cap price", plan.stop_loss_trigger_price, "INR",
                         2, "cap price − stop-loss per share", [price, per])
        blocks.append(b.para("Stop-loss: ", R(per), " per share (", R(loss), " of the cap price), so an exit "
                             "review is triggered below ", R(trig), " if the shares are bought at the cap price."))
    blocks += _statutory(b, plan, fv, post, inputs or {}, by, version)
    if plan.cost_of_funds_crore is not None:
        cof = b.derived("C-cost-of-funds", "Cost of funds while the bid money is blocked", plan.cost_of_funds_crore,
                        "INR crore", 4, "application × cost of funds ÷ 100 × days blocked ÷ 365",
                        [app, inp.get("cost_of_funds_pct"), inp.get("days_blocked")])
        p = b.para("Blocking ", R(app), " for ", R(inp.get("days_blocked")), " days at a cost of funds of ",
                   R(inp.get("cost_of_funds_pct")), " a year costs ", R(cof), ".")
        blocks += [p] if p else []
    elif plan.application_crore is not None:
        blocks.append(Para(labels=[], tone="flag", parts=[Part(text=(
            "Cost of funds not worked out: enter the cost of funds and the days the bid money is blocked "
            "(issue close to refund)."))]))
    return blocks


def _subscription(b: _Builder, sub: SubscriptionStatus) -> list[Any]:
    """The book by category as the NSE bid details page showed it. Each times figure is cited;
    one no check confirmed is cited all the same, and its reference says so."""
    names = {"QIB (net of anchor)": ("qib_shares_net_of_anchor", "qib_shares_bid", "subscription_times_qib")}
    names.update({c: (o, bd, t) for c, o, bd, t in SUBSCRIPTION_FIELDS})
    rows = []
    for cat in sub.categories:
        offered, bid, times = names[cat.category]
        cells = [b.fact(offered) or b.fact_any(offered), b.fact(bid) or b.fact_any(bid),
                 b.fact(times) or b.fact_any(times)]
        rows.append(Row(label=cat.category, labels=b.labels(cells),
                        cells=[*(Part(ref=c) if c else None for c in cells),
                               Part(text="✓ checked" if cat.confirmed else "awaiting review")]))
    if not rows:
        return []
    return [Table(columns=["Category", "Shares offered", "Shares bid for", "Times subscribed", "Check"], rows=rows,
                  caption=f"Subscription so far, from the NSE bid details page as of {sub.as_of or 'a time not stated'}"
                          f" ({sub.as_of_basis or 'no time stamp'}). Each times figure is checked against shares bid "
                          "÷ shares offered.")]


def _band(b: _Builder, band: PriceBand | None) -> list[Section]:
    """Price-dependent figures at both ends of the band; the decision uses the upper band."""
    if band is None or not band.rows:
        return []
    rows = []
    for x in band.rows:
        name = METRICS.get(x.metric, (x.metric.replace("_", " ").capitalize(), ""))[0]
        label = f"{name}{', ' + x.period if x.period else ''}"
        places = 1 if x.unit == "x" else 2
        lo = b.calc(x.floor_metric, places, label=f"{label} at the lower band", suffix="-floor")
        hi = b.calc(x.cap_metric, places, label=f"{label} at the upper band")
        ch = b.derived(f"C-band-change-{x.metric}-{x.period or 'all'}", f"{label}: change across the band",
                       x.change_pct, "percent", 2, "(upper band − lower band) ÷ lower band × 100", [lo, hi])
        cells = [Part(ref=c) if c else None for c in (lo, hi, ch)]
        if any(cells):
            rows.append(Row(label=label, labels=b.labels([lo, hi, ch]), cells=cells))
    if not rows:
        return []
    return [Section(id="band", title="Price band: both ends", blocks=[Table(
        columns=["", "Lower band", "Upper band (used)", "Change"], rows=rows,
        caption="The decision uses the upper band. Each figure is calculated at both ends from the same verified "
                "inputs, so a figure published at the lower band does not need converting by hand.")])]


def _statutory(b: _Builder, plan: AllotmentPlan, fv: str | None, post: str | None, inputs: dict[str, Any],
               by: str | None, version: int) -> list[Any]:
    """The statutory 30% holding limit, tested on the largest expected allotment."""
    if plan.statutory_limit_crore is None or plan.company_paid_up_crore is None:
        return []
    paid = b.derived("C-paid-up", "Company paid-up capital after the offer", plan.company_paid_up_crore, "INR crore",
                     4, "post-issue shares × face value ÷ 1 crore", [post, fv])
    book = inputs.get("limits_book") or {}
    bank = b.book_input("I-bank-cr", "Bank's paid-up capital and reserves", Decimal(str(
        book["capital_and_reserves_crore"])) if book.get("capital_and_reserves_crore") else None, "INR crore", by,
        version, f"limits book as of {book.get('as_of') or 'date not stated'}")
    pct = b.derived("C-stat-pct", "Statutory holding limit", plan.statutory_limit_pct, "percent", 0,
                    plan.statutory_clause, [])
    limit = b.derived("C-stat-limit", "Statutory holding limit (paid-up value)", plan.statutory_limit_crore,
                      "INR crore", 4, f"the lesser of company paid-up capital and bank capital and reserves × "
                      f"statutory % ({plan.statutory_clause})", [paid, bank, pct])
    first = min(plan.scenarios, key=lambda s: s.times) if plan.scenarios else None
    parts: list[Any] = ["Statutory limit under the Banking Regulation Act: the bank may hold shares up to ",
                        (limit,), " at paid-up value, the lesser of ", (pct,), " of the company's paid-up capital (",
                        (paid,), ")"]
    parts += [" and ", (pct,), " of the bank's paid-up capital and reserves (", (bank,), ")."] if bank else ["."]
    tone = "ok"
    if first is not None and first.paid_up_value_crore is not None:
        t = f"{first.times.normalize():f}"
        held = b.derived(f"C-paid-up-held-{t}", f"Paid-up value held after the allotment at {t}x",
                         first.paid_up_value_crore, "INR crore", 4,
                         "(existing shares + shares allotted) × face value ÷ 1 crore", [fv])
        parts += [" At the largest expected allotment (the lowest multiple) the bank would hold ", (held,),
                  ", which is ", "within" if first.statutory_ok else "above", " the limit."]
        tone = "ok" if first.statutory_ok else "flag"
    p = b.para(*parts, tone=tone)
    return [p] if p else []


def _limits(b: _Builder, limits: Sequence[LimitResult], inp: dict[str, str | None], inputs: dict[str, Any],
            by: str | None, version: int) -> list[Any]:
    if not limits:
        return []
    book = inputs.get("limits_book") or {}
    as_of = book.get("as_of") or "date not stated"
    short = {"paid-up capital and reserves": "capital & reserves", "capital funds (Tier I + Tier II)": "capital funds"}
    rows = []
    for x in limits:
        basis = short.get(x.basis, x.basis)
        base = b.book_input(f"I-base-{x.id}", f"{x.basis[:1].upper()}{x.basis[1:]}", x.base_crore, "INR crore", by,
                            version, f"limits book as of {as_of}")
        limit = b.derived(f"C-limit-{x.id}", f"{x.name}: limit", x.limit_crore, "INR crore", 2,
                          f"{x.basis} × {x.pct.normalize():f}%", [base])
        cur = b.book_input(f"I-cur-{x.id}", f"{x.name}: current exposure", x.current_exposure_crore, "INR crore",
                           by, version, f"limits book as of {as_of}")
        avail = b.derived(f"C-avail-{x.id}", f"{x.name}: available", x.available_crore, "INR crore", 2,
                          "limit − current exposure", [limit, cur])
        after = None if x.status == "not_applicable" else b.derived(
            f"C-after-{x.id}", f"{x.name}: room after this application", x.after_application_crore, "INR crore", 2,
            "available − application", [avail, inp.get("application_crore")])
        cells = [Part(text=f"{x.pct.normalize():f}% of {basis}"), *(Part(ref=c) if c else None
                                                                      for c in (limit, cur, avail, after)),
                 Part(text=STATUS_WORDS.get(x.status, x.status.replace("_", " ")))]
        rows.append(Row(label=f"{x.name} ({x.kind})", labels=b.labels([limit, cur, avail, after]) or ["INPUT"],
                        cells=cells))
    return [Table(columns=["Limit", "Basis", "Limit (₹ cr)", "Current (₹ cr)", "Available (₹ cr)",
                           "Room after (₹ cr)", "Result"], rows=rows,
                  caption=f"From the bank's limits book as of {as_of}, entered by {by}, version {version}. "
                          "Room after = limit − current exposure − this application; not a bid suggestion.")]


def _holdings(b: _Builder, inputs: dict[str, Any], by: str | None, version: int) -> list[Any]:
    """The positions behind the current exposure, from the limits book: each one an analyst
    input, each group and the total a sum, and the total set against the current exposure the
    book states for its regulatory limits."""
    book = inputs.get("limits_book") or {}
    holdings = book.get("holdings") or []
    if not holdings:
        return []
    as_of = book.get("as_of") or "date not stated"
    rows: list[Row] = []
    group_refs: list[str] = []
    for group, title in HOLDING_GROUPS.items():
        members = [(i, h) for i, h in enumerate(holdings) if h.get("group") == group]
        refs = [b.book_input(f"I-hold-{i}", f"{title}: {h['name']}", Decimal(str(h["amount_crore"])), "INR crore",
                             by, version, f"limits book as of {as_of}") for i, h in members]
        total = sum((Decimal(str(h["amount_crore"])) for _, h in members), Decimal(0))
        sub_ref = b.derived(f"C-hold-{group}", f"{title}: total", total, "INR crore", 2,
                            f"sum of the {len(members)} {title.lower()} positions" if members else "none listed",
                            refs)
        group_refs.append(sub_ref)  # type: ignore[arg-type]
        rows.append(Row(label=title, labels=b.labels([sub_ref]), cells=[Part(ref=sub_ref)]))
        for (_, h), ref in zip(members, refs, strict=True):
            rows.append(Row(label=f"    {h['name']}", labels=b.labels([ref]), cells=[Part(ref=ref)]))
    grand = sum((Decimal(str(h["amount_crore"])) for h in holdings), Decimal(0))
    total_ref = b.derived("C-hold-total", "Portfolio exposure: total", grand, "INR crore", 2,
                          "existing equity + main board IPOs + SME IPOs", group_refs)
    rows.append(Row(label="Total", labels=b.labels([total_ref]), cells=[Part(ref=total_ref)]))
    blocks: list[Any] = [Table(columns=["Portfolio exposure", "₹ crore"], rows=rows,
                               caption=f"Portfolio tentative exposure, from the bank's limits book as of {as_of}, "
                                       f"entered by {by}, version {version}.")]
    sums = {"total": (grand, total_ref), **{g: (sum((Decimal(str(h["amount_crore"])) for h in holdings
                                                    if h.get("group") == g), Decimal(0)), ref)
                                            for g, ref in zip(HOLDING_GROUPS, group_refs, strict=True)}}
    lines = {line.get("id"): line for line in book.get("lines") or []}
    reconcile = book.get("holdings_reconcile") or {}
    if not reconcile:
        blocks.append(Para(labels=[], parts=[Part(text="The limits book does not say which limit these positions "
                                                       "make up, so they are not reconciled to a stated exposure.")]))
    for line_id, which in reconcile.items():
        line = lines.get(line_id)
        if line is None or which not in sums:
            blocks.append(Para(labels=[], tone="flag", parts=[Part(
                text=f"The limits book reconciles the positions to '{line_id}', which is not one of its limits.")]))
            continue
        value, ref = sums[which]
        what = {"total": "The positions add up to ", "existing_equity": "The existing equity positions add up to ",
                "mainboard_ipo": "The main board IPO positions add up to ",
                "sme_ipo": "The SME IPO positions add up to "}[which]
        stated = line.get("current_exposure_crore")
        if stated is None:
            blocks.append(b.para(what, (ref,), f"; the limits book states no current exposure for {line['name']}.",
                                 tone="flag"))
        elif Decimal(str(stated)) == value:
            blocks.append(b.para(what, (ref,), f", the current exposure the limits book states for {line['name']}.",
                                 tone="ok"))
        else:
            stated_ref = b.book_input(f"I-hold-stated-{line_id}", f"{line['name']}: current exposure",
                                      Decimal(str(stated)), "INR crore", by, version, f"limits book as of {as_of}")
            blocks.append(b.para(what, (ref,), ", but the limits book states a current exposure of ", (stated_ref,),
                                 f" for {line['name']}. A person should reconcile the two.", tone="flag"))
    return blocks


def _valuation(b: _Builder, v: Valuation | None, w: Working) -> Section | None:
    """Multiples at both ends of the band, the peer table as the RHP prints it, and growth."""
    if v is None or not v.available:
        return None
    R = lambda rid: (rid,)  # noqa: E731
    latest = v.latest_fy

    def at(point: str, name: str, **kw: Any) -> str | None:
        mt = v.metric(name, point)
        if mt is None or (mt.result is None and name not in ("pe_annualised", "ev_ebitda")):
            return None
        return b.calc(mt, label=f"{METRICS.get(name, (name, ''))[0]} at the {point} price"
                      + (f", {mt.period}" if mt.period else ""), key=f"{name}@{point}", **kw)

    def row(label: str, *cells: str | None) -> Row:
        return Row(label=label, labels=b.labels(cells), cells=[Part(ref=c) if c else None for c in cells])

    pe_f, pe_c = at("floor", "pe"), at("cap", "pe")
    median = b.calc(v.metric("peer_median_pe"))
    prem_c = v.metric("pe_vs_peer_median", "cap")
    blocks: list[Any] = []
    if prem_c is not None and prem_c.result is not None:
        word = "premium" if prem_c.result > 0 else "discount"
        avg = b.fact("peer_average_pe")  # the RHP's own average, when verified; left out otherwise
        stated = (" (the RHP states an average of ", R(avg), ")") if avg else ()
        blocks.append(b.para(f"The P/E on {latest} diluted EPS is ", R(pe_c), " at the cap price and ", R(pe_f),
                             " at the floor. The median P/E of the peers in the RHP is ", R(median), *stated,
                             f", so the cap price is at a {word} of ", R(at("cap", "pe_vs_peer_median")),
                             " to the peer median.", tone="flag" if prem_c.result > 0 else "plain"))
    else:
        blocks.append(b.para(f"The P/E on {latest} diluted EPS is ", R(pe_c), " at the cap price and ", R(pe_f),
                             " at the floor."))
    ann = v.metric("eps_annualised")
    if ann is not None and ann.result is not None:
        a_ref = b.calc(ann)
        if ann.result <= 0:
            blocks.append(b.para(f"The diluted EPS for {v.stub} annualised is ", R(a_ref),
                                 ": a loss in the stub period, so no P/E on the stub is meaningful.", tone="flag"))
        else:
            blocks.append(b.para(f"The diluted EPS for {v.stub} annualised is ", R(a_ref), ", a P/E of ",
                                 R(at("cap", "pe_annualised")), " at the cap price and ",
                                 R(at("floor", "pe_annualised")), " at the floor."))
    pb_c = v.metric("pb", "cap")
    if pb_c is not None and pb_c.result is not None:
        blocks.append(b.para(f"Price to book on the NAV per share at {pb_c.period} is ", R(at("cap", "pb")),
                             " at the cap price and ", R(at("floor", "pb")), " at the floor."))
    fwd_c = v.metric("pb_forward", "cap")
    if fwd_c is not None and fwd_c.result is not None:
        blocks.append(b.para("On the forward book, as the bank's working builds it (total equity at "
                             f"{fwd_c.period}, plus fresh issue proceeds, plus the analyst's expected PAT for the "
                             "next year), price to book is ", R(at("cap", "pb_forward")), " at the cap price and ",
                             R(at("floor", "pb_forward")), " at the floor. An offer for sale adds nothing to the "
                             "company's book, so its fresh issue proceeds are zero."))
    ev_c, eve_c = v.metric("ev", "cap"), v.metric("ev_ebitda", "cap")
    if ev_c is not None and ev_c.result is not None:
        if eve_c is not None and eve_c.result is not None:
            blocks.append(b.para("Enterprise value at the cap price is ", R(at("cap", "ev")),
                                 f" (market capitalisation plus borrowings less cash at {latest}), ",
                                 R(at("cap", "ev_ebitda")), f" times {latest} EBITDA; at the floor it is ",
                                 R(at("floor", "ev")), " and ", R(at("floor", "ev_ebitda")), " times."))
        else:
            blocks.append(b.para("Enterprise value at the cap price is ", R(at("cap", "ev")),
                                 f" (market capitalisation plus borrowings less cash at {latest}); EV/EBITDA is "
                                 "not meaningful because EBITDA is zero or negative.", tone="flag"))
    cagr = {k: v.metric(k) for k in ("revenue_cagr", "ebitda_cagr", "pat_cagr")}
    if v.cagr_span and all(mt is not None and mt.result is not None for mt in cagr.values()):
        years = int(v.cagr_span[-2:]) - int(v.cagr_span[2:4])
        neg = any(mt.result < 0 for mt in cagr.values() if mt and mt.result is not None)
        blocks.append(b.para(f"Over {v.cagr_span} ({'one year' if years == 1 else 'the same basis'}), revenue "
                             "changed at a compound annual rate of ", R(b.calc(cagr["revenue_cagr"])), ", EBITDA ",
                             R(b.calc(cagr["ebitda_cagr"])), " and profit after tax ", R(b.calc(cagr["pat_cagr"])),
                             ".", tone="flag" if neg else "plain"))
    for gap in v.gaps:
        if gap.startswith("CAGR"):  # fixed engine wording: period labels only, no figures
            blocks.append(Para(labels=[], tone="flag", parts=[Part(text=gap + ".")]))
    mism = [c for c in v.checks if c.ok is False]
    if any(c.ok for c in v.checks) and not mism:
        blocks.append(b.para("The peer average, highest and lowest P/E the RHP states, and the P/E at both ends "
                             "of the band in the price band advertisement, match the recalculation.", tone="ok"))
    elif mism:
        blocks.append(b.para("These printed figures do not match the recalculation: "
                             + ", ".join(c.name for c in mism) + ".", tone="flag"))

    val_rows = [
        row("Price (₹)", b.fact("price_band_lower"), b.fact("price_band_upper")),
        row("Market capitalisation (₹ cr)", at("floor", "market_cap"), at("cap", "market_cap")),
        row(f"P/E on {latest} diluted EPS (x)", pe_f, pe_c),
        row(f"P/E on annualised {v.stub} EPS (x)", at("floor", "pe_annualised"), at("cap", "pe_annualised")),
        row("Price to book (x)", at("floor", "pb"), at("cap", "pb")),
        row("Price to forward book (x)", at("floor", "pb_forward"), at("cap", "pb_forward")),
        row("Enterprise value (₹ cr)", at("floor", "ev"), at("cap", "ev")),
        row("EV / EBITDA (x)", at("floor", "ev_ebitda"), at("cap", "ev_ebitda")),
        row("P/E premium (discount) to the peer median (%)", at("floor", "pe_vs_peer_median"),
            at("cap", "pe_vs_peer_median")),
        row("P/E premium (discount) to the RHP's peer average (%)", at("floor", "pe_vs_peer_average"),
            at("cap", "pe_vs_peer_average")),
    ]
    blocks.append(Table(columns=["", "At the floor price", "At the cap price"],
                        rows=[r for r in val_rows if any(r.cells)],
                        caption="Annualised EPS = stub EPS × 12 ÷ months in the stub; the P/E on it is left out "
                                "when the stub is a loss. EV = market capitalisation + borrowings − cash."))
    peer_rows = []
    if latest:
        peer_rows.append(row(
            "Issuer (at the cap price)", None, b.fact("revenue_from_operations", latest), b.fact("face_value"),
            b.fact("price_band_upper"), pe_c, b.fact("eps_basic", latest), b.fact("eps_diluted", latest),
            b.fact("roe_reported", latest), b.fact("nav_per_share", latest)))
    for pr in v.peers:
        prefix = f"peer_{pr.index:02d}_"
        cells = [b.fact_any(prefix + c) for c in ("basis", "revenue", "face_value", "price", "pe", "eps_basic",
                                                    "eps_diluted", "ronw", "nav")]
        name = b.fact_any(prefix + "name")
        label = b.refs[name].display if name else f"Peer {pr.index}"
        peer_rows.append(row(label, *cells))
    if v.peers:
        blocks.append(Table(
            columns=["", "Basis", "Revenue (₹ mn)", "Face value (₹)", "Price (₹)", "P/E (x)", "EPS basic (₹)",
                     "EPS diluted (₹)", "RoNW (%)", "NAV (₹)"],
            rows=[r for r in peer_rows if any(r.cells)],
            caption="Peers as the RHP's Basis for Offer Price lists them, with its figures; a cell the RHP prints "
                    "as NA is blank. Every cell cites its page; values printed once are marked for review."))
    return Section(id="valuation", title="Valuation against peers", blocks=[x for x in blocks if x is not None])


def _anchor(b: _Builder, an: AnchorAnalysis | None) -> Section | None:
    """The anchor book as the allocation letter states it, recomputed from its rows."""
    if an is None or not an.available:
        return None
    R = lambda rid: (rid,)  # noqa: E731
    mt = {m.metric: m for m in an.metrics if m.period is None}
    date, price = b.fact("anchor_allocation_date"), b.fact("anchor_allocation_price")
    n = b.calc(mt.get("anchor_investor_count"), places=0)
    book_shares = b.calc(mt.get("anchor_book_shares"), places=0)
    book_cr = b.calc(mt.get("anchor_book_crore"))
    top5, top10 = b.calc(mt.get("anchor_top5_pct")), b.calc(mt.get("anchor_top10_pct"))
    mf_pct = b.calc(mt.get("anchor_domestic_mutual_fund_pct"))
    ins_pct = b.calc(mt.get("anchor_life_insurer_pct"))
    unc_pct = b.calc(mt.get("anchor_unclassified_pct"))
    mf = next((c for c in an.category_split if c.category == "domestic_mutual_fund"), None)
    mf_n = b.count("C-anchor-mf-schemes", "Mutual fund schemes listed in the letter", mf.investors,
                   "rows in the letter's table of mutual fund schemes") if mf else None
    allowed = b.calc(mt.get("anchor_allowed_shares"), places=1)
    within = next((c for c in an.checks if c.name.startswith("anchor allocation within")), None)
    blocks: list[Para | Table | None] = [
        b.para("The anchor allocation letter dated ", R(date), " records allocations to ", R(n), ": ",
               R(book_shares), " at ", R(price), " per share, an anchor book of ", R(book_cr), "."),
        (b.para("The five largest allocations take ", R(top5), " of the anchor book and the ten largest ", R(top10),
                ".") if top10 else b.para("The five largest allocations take ", R(top5), " of the anchor book.")),
        b.para("Investors the letter lists as domestic mutual fund schemes took ", R(mf_pct), " of the book through ",
               R(mf_n), " schemes, life insurers ", R(ins_pct), ", and ", R(unc_pct),
               " went to investors the letter lists under no category."),
    ]
    if within is not None and within.ok is not None:
        blocks.append(b.para("The anchor allocation is within the anchor portion the RHP allows, ", R(allowed),
                             "." if within.ok else ", which it exceeds.", tone="ok" if within.ok else "flag"))
    for c in an.checks:
        if c.ok is False and c is not within:
            stated = b._fact_ref(b.by_id[c.stated_field_id]) if c.stated_field_id in b.by_id else None
            computed = b.derived(f"C-anchor-check-{c.name}", f"{c.name[:1].upper()}{c.name[1:]}, recomputed",
                                 c.computed, c.unit, 2 if c.unit == "percent" else 0, c.note, [])
            label = _no_digits(c.name).rstrip(":")
            blocks.append(b.para(f"{label[:1].upper()}{label[1:]}: the letter prints ", R(stated),
                                 " where the rows give ", R(computed), ". Listed in the conflict register.",
                                 tone="flag"))
    rows = []
    for inv in an.investors:
        serial = f"anchor_investor_{inv.serial:03d}"
        cells = [b.fact_any(f"{serial}_name"), b.fact_any(f"{serial}_category"), b.fact(f"{serial}_shares"),
                 b.calc(inv.share_pct, label=f"Share of the anchor book, row {inv.serial}"),
                 b.fact(f"{serial}_amount")]
        rows.append(Row(label=str(inv.serial), labels=b.labels(cells),
                        cells=[Part(ref=c) if c else None for c in cells]))
    blocks.append(Table(columns=["#", "Anchor investor", "Category (per the letter)", "Shares", "Share of the book",
                                 "Amount"], rows=rows,
                        caption="Rows as the allocation letter prints them; the category is the sub-table of the "
                                "letter that lists the same name, never inferred from the name. A name shown amber "
                                "is printed once in the letter and awaits a person's confirmation."))
    return Section(id="anchor", title="Anchor book", blocks=[x for x in blocks if x is not None])


def _field_for(metric: str) -> str:
    return {"revenue_growth": "revenue_from_operations", "pat_growth": "pat"}[metric]


def _no_digits(text: str) -> str:
    """Policy reasons are fixed wording; keep any figure out of sentence text."""
    return re.sub(r"\s*\(?[-−]?\d[\d,.]*%?\)?", "", text).strip()


def _used_refs(sections: list[Section], refs: dict[str, NoteRef]) -> set[str]:
    used: set[str] = set()
    for s in sections:
        for block in s.blocks:
            parts = block.parts if isinstance(block, Para) else [c for r in block.rows for c in r.cells if c]
            used |= {p.ref for p in parts if p.ref}
    # inputs of calculations are opened from the calculation, so they count as used
    frontier = list(used)
    while frontier:
        for i in refs[frontier.pop()].inputs:
            if i.ref and i.ref not in used:
                used.add(i.ref)
                frontier.append(i.ref)
    return used
