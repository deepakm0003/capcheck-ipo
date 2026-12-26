"""The qualitative view: what is strong, what is a red flag, and why.

Each signal is one plain sentence on one topic (TOPICS), rated by a written rule over verified
figures or over the RHP's own risk headings. Every topic says why it matters and what the finding
does not show. No model rates anything and nothing here is a recommendation: the signals say what
the evidence shows, and the committee decides.

There is no score. overall() only counts strengths against red flags, every signal weighing the
same, and a breach of policy comes first. Exposures that most companies report (customers, suppliers,
competition, related parties) and the company's own claims are listed as neutral, never counted.

The thresholds are CapCheck's starting points, listed in one place so the bank can set its own.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any, Literal

from capcheck.domain.records import ComplianceStatus
from capcheck.engine.anchor import AnchorAnalysis
from capcheck.engine.track_record import load_history, opening_day, outcome
from capcheck.engine.valuation import Valuation
from capcheck.engine.working import Working, usable
from capcheck.extract.risks import THEMES, theme_of
from capcheck.note.model import Para, Part, Section
from capcheck.note.names import RULE_NAMES, field_name
from capcheck.policy.engine import PolicyResult

Rating = Literal["strength", "neutral", "red_flag"]

THRESHOLDS: dict[str, Decimal] = {
    "growth_strong_pct": Decimal(15),  # revenue or profit growth, latest like-for-like year
    "margin_move_points": Decimal(2),  # change in EBITDA margin, latest year, percentage points
    "ronw_strong_pct": Decimal(15),
    "ronw_weak_pct": Decimal(8),
    "debt_to_equity_low": Decimal("0.5"),
    "debt_to_equity_high": Decimal(2),
    "pe_gap_pct": Decimal(10),  # within this distance of the peer median the price is "in line"
    "anchor_long_only_strong_pct": Decimal(50),  # mutual funds and life insurers, share of the anchor book
    "anchor_top5_high_pct": Decimal(60),
}
RATING_WORDS: dict[str, str] = {"strength": "Strength", "neutral": "Neutral", "red_flag": "Red flag"}


@dataclass(frozen=True)
class Topic:
    name: str
    why: str  # why a committee asks about it
    limit: str  # what the finding does not show


TOPICS: dict[str, Topic] = {t.name: t for t in (
    Topic("Growth", "Growth shows whether demand supports the price asked.",
          "Only years on the same accounting basis are compared, and the years before a listing may not be typical."),
    Topic("Profitability", "Growth adds value only when it also earns a profit.",
          "The figures are as the company restated them; one-off items are not removed."),
    Topic("Cash flow", "Profit that does not turn into cash has to be funded by lenders or shareholders.",
          "A single year can be moved by when customers pay."),
    Topic("Debt", "Interest and repayments fall due in good years and bad.",
          "Leases, guarantees and other commitments are not counted."),
    Topic("Valuation", "A high price leaves less room for error after listing.",
          "The company chose its own peers, and their figures are as printed in the offer document."),
    Topic("Promoters", "A large holding ties the promoters to how the company does after listing.",
          "The offer document is the only source; no outside check of the promoters has been made."),
    Topic("Governance", "Weak records, late dues or auditors' remarks can mean the reported figures need more care.",
          "These come from the headings of the company's own risk factors. The amounts are in the document."),
    Topic("Litigation and regulators", "A case or an order can cost money, licences or management time.",
          "The headings say that matters exist, not how likely or how large a loss is."),
    Topic("Related parties", "Dealings with related parties can move value away from new shareholders.",
          "Most companies report some. Whether the terms were fair is not tested here."),
    Topic("Customers and suppliers", "Losing one large customer or supplier can cut revenue quickly.",
          "This is the company's own statement of the risk, not a measured share."),
    Topic("Business and industry", "Dependence on one product, region or type of order makes results less steady.",
          "This is the company's own statement of the risk. No outside industry data is used."),
    Topic("Competitive position", "A lasting advantage helps protect margins.",
          "These are the company's own claims and have not been tested."),
    Topic("Use of the money", "Money spent on growth or on repaying debt helps the company; other uses may not.",
          "These are plans; the amounts can change after listing."),
    Topic("Issue structure",
          "Money that reaches the company can fund growth; a sale only changes who holds the shares.",
          "A sale does not say why a shareholder is selling."),
    Topic("Anchor book", "Funds that invest for the long term usually study an issue before taking a large part.",
          "Anchors may sell part of their shares after the lock-in ends."),
    Topic("Past IPOs", "Recent listings show what the market has been paying for new issues.",
          "Past listings differ in size and business, and do not predict this one."),
    Topic("Policy", "The bank may apply only within its own investment policy.",
          "The rules are those in the policy file; a waiver is for the committee."),
)}
AREAS = tuple(TOPICS)


@dataclass(frozen=True)
class Signal:
    area: str  # a topic of TOPICS
    rating: Rating
    para: Para
    evidence: tuple[str, ...] = field(default=())  # references behind a finding worded without figures
    in_note: bool = True  # False: listed in the evidence file only, not in the short note


_TO_CRORE = {"INR": Decimal(10_000_000), "INR thousand": Decimal(10_000), "INR lakh": Decimal(100),
             "INR million": Decimal(10), "INR crore": Decimal(1), "INR billion": Decimal("0.01")}


def crore(b: Any, name: str, period: str | None) -> tuple[str | None, Decimal | None]:
    """(reference, value) of a verified money figure in ₹ crore, whatever unit the document prints."""
    f = b.fields.get((name, period))
    if f is None or not usable(f) or f.unit not in _TO_CRORE:
        return None, None
    value = Decimal(str(f.value)) / _TO_CRORE[f.unit]
    return b.derived(f"C-crore-{name}-{period or 'all'}", field_name(name) + (f", {period}" if period else ""), value,
                     "INR crore", 2, f"printed figure in {f.unit}, shown in ₹ crore", [b.fact(name, period)]), value


def same_basis_years(b: Any, years: list[str]) -> list[str]:
    """The full years ending at the latest whose accounts are on one basis."""
    basis = {f.period: f.basis for f in b.all_fields if f.field in ("pat", "total_equity", "revenue_from_operations")}
    out: list[str] = []
    for y in reversed(years):
        if out and basis.get(y) != basis.get(out[-1]):
            break
        out.append(y)
    return out[::-1]


def _last(w: Working, name: str):
    found = [m for m in w.metrics if m.metric == name and m.result is not None]
    return found[-1] if found else None


def _comparable(b: Any, metrics: list[Any]) -> list[Any]:
    """The run of years ending at the latest whose accounts are on one basis: a standalone year is never
    compared with a consolidated one."""
    basis = {f.period: f.basis for f in b.all_fields if f.field in ("pat", "total_equity", "revenue_from_operations")}
    out: list[Any] = []
    for m in reversed(metrics):
        if out and basis.get(m.period) != basis.get(out[-1].period):
            break
        out.append(m)
    return out[::-1]


def _latest_year(b: Any) -> str:
    """The latest financial year the documents report, whether or not its figures are settled yet."""
    return max((f.period for f in b.all_fields if (f.period or "").startswith("FY")
                and f.field in ("pat", "total_equity", "revenue_from_operations", "total_assets")), default="")


def _growth(b: Any, w: Working) -> list[Signal]:
    out: list[Signal] = []
    for metric, what in (("revenue_growth", "Revenue"), ("pat_growth", "Profit after tax")):
        g = _last(w, metric)
        if g is None:
            continue
        prev, cur = (g.period or "-").split("-", 1)
        if cur != _latest_year(b):
            continue  # an older year's change would read as today's; the note lists what is still awaited
        ref = b.derived(f"C-abs-{metric}", f"{what} change, {prev} to {cur}", abs(g.result), "percent", 1,
                        "change over the previous year, sign shown in words", [b.calc(g)])
        rating: Rating = ("red_flag" if g.result < 0 else
                          "strength" if g.result >= THRESHOLDS["growth_strong_pct"] else "neutral")
        field = "revenue_from_operations" if metric == "revenue_growth" else "pat"
        said = f"{what} {'fell' if g.result < 0 else 'grew'} "
        out.append(Signal("Growth", rating, b.para(said, (ref,), f" in {cur}, from ", (crore(b, field, prev)[0],),
                                                   " to ", (crore(b, field, cur)[0],), ".")
                          or b.para(said, (ref,), f" in {cur}.")))
    return out


def _profitability(b: Any, w: Working) -> list[Signal]:
    out: list[Signal] = []
    t = THRESHOLDS

    def add(rating: Rating, *items: Any, evidence: tuple[str, ...] = ()) -> None:
        p = b.para(*items)
        if p is not None:
            out.append(Signal("Profitability", rating, p, evidence))

    for f in b.all_fields:
        if f.field == "pat" and f.period and not f.period.startswith("FY") and usable(f) and Decimal(str(f.value)) < 0:
            ref, loss = crore(b, "pat", f.period)
            size = b.derived(f"C-loss-{f.period}", f"Loss after tax, {f.period}", abs(loss), "INR crore", 2,
                             "profit after tax, sign shown in words", [ref]) if loss is not None else None
            add("red_flag", f"The company made a loss in the period ended {f.period.replace('-', ' ')}, the latest it "
                            "reports", *((": ", (size,), ".") if size else (".",)), evidence=(b._fact_ref(f),))
    years = [p for p in w.annual_periods if (f := b.fields.get(("pat", p))) is not None and usable(f)]
    if len(years) >= 3 and all(Decimal(str(b.fields[("pat", p)].value)) > 0 for p in years[-3:]):
        add("strength", "Profitable in each of the last three financial years.",
            evidence=tuple(b.fact("pat", p) for p in years[-3:]))
    margins = _comparable(b, [m for m in w.metrics if m.metric == "ebitda_margin" and m.result is not None
                              and (m.period or "").startswith("FY")])
    if len(margins) >= 2 and margins[-1].period == _latest_year(b):
        old, new = margins[-2], margins[-1]
        gap = new.result - old.result
        rating: Rating = ("strength" if gap >= t["margin_move_points"] else
                          "red_flag" if gap <= -t["margin_move_points"] else "neutral")
        word = "rose" if gap > 0 else "fell" if gap < 0 else "stayed"
        add(rating, f"EBITDA margin {word} from ", (b.calc(old, 1, suffix="-d1"),), " to ",
            (b.calc(new, 1, suffix="-d1"),), f" between {old.period} and {new.period}.")
    r = _last(w, "ronw")
    if r is not None and r.period == _latest_year(b):
        rating = ("strength" if r.result >= t["ronw_strong_pct"] else
                  "red_flag" if r.result < t["ronw_weak_pct"] else "neutral")
        first = _comparable(b, [m for m in w.metrics if m.metric == "ronw" and m.result is not None])[0]
        if rating == "strength" and r.result < first.result:
            rating = "neutral"  # a good return that is falling is not listed as a strength
        if r.result < 0:
            add(rating, "Return on net worth is negative: ", (b.calc(r, 1, suffix="-d1"),), f" in {r.period}.")
        elif first is not r and first.result != r.result:
            add(rating, f"Return on net worth {'fell' if r.result < first.result else 'rose'} from ",
                (b.calc(first, 1, suffix="-d1"),), " to ", (b.calc(r, 1, suffix="-d1"),),
                f" between {first.period} and {r.period}.")
        else:
            add(rating, "Return on net worth is ", (b.calc(r, 1, suffix="-d1"),), f" in {r.period}.")
    return out


def _cash(b: Any, w: Working) -> list[Signal]:
    """Cash from operations beside profit, for the latest year that has both."""
    def value(name: str, p: str) -> Decimal | None:
        f = b.fields.get((name, p))
        return Decimal(str(f.value)) if f is not None and usable(f) else None

    year = next((p for p in reversed(w.annual_periods) if value("cash_from_operations", p) is not None), None)
    if year is None or year != _latest_year(b):
        return []
    cash, profit = value("cash_from_operations", year), value("pat", year)
    evidence = tuple(x for x in (b.fact("cash_from_operations", year), b.fact("pat", year)) if x)
    if cash < 0:
        text, rating = f"Operations used cash in {year}", "red_flag"
    elif profit is None or profit <= 0:
        text, rating = f"Operations brought in cash in {year}", "neutral"
    elif cash >= profit:
        text, rating = f"Cash from operations was more than the profit in {year}", "strength"
    elif cash < profit / 2:
        text, rating = f"Less than half of the profit in {year} came in as cash", "red_flag"
    else:
        text, rating = f"Cash from operations was below the profit in {year}", "neutral"
    ref, amount = crore(b, "cash_from_operations", year)
    if ref and cash < 0:
        ref = b.derived(f"C-used-{year}", f"Cash used by operations, {year}", abs(amount), "INR crore", 2,
                        "cash from operations, sign shown in words", [ref])
    earned = crore(b, "pat", year)[0] if profit is not None and profit > 0 else None
    para = (b.para(f"{text}: ", (ref,), " against a profit of ", (earned,), ".") or b.para(f"{text}: ", (ref,), ".")
            or b.para(f"{text}."))
    return [Signal("Cash flow", rating, para, evidence)]  # type: ignore[arg-type]


def _debt(b: Any, w: Working) -> list[Signal]:
    d = _last(w, "debt_to_equity")
    if d is None or d.period != _latest_year(b):
        return []
    rating: Rating = ("strength" if d.result <= THRESHOLDS["debt_to_equity_low"] else
                      "red_flag" if d.result > THRESHOLDS["debt_to_equity_high"] else "neutral")
    word = {"strength": "Low debt", "red_flag": "High debt", "neutral": "Moderate debt"}[rating]
    return [Signal("Debt", rating, b.para(f"{word}: borrowings are ", (b.calc(d),), f" net worth in {d.period}."))]


def _promoters(b: Any) -> list[Signal]:
    held = next((r for n in ("promoters_pct_pre", "promoter_group_pct_pre") if (r := b.fact(n))), None)
    p = b.para("The promoters hold ", (held,), " of the company before the issue.")
    return [Signal("Promoters", "neutral", p)] if p is not None else []


def _valuation(b: Any, v: Valuation | None) -> list[Signal]:
    if v is None or not v.available:
        return []
    gap, pe, med = v.metric("pe_vs_peer_median", "cap"), v.metric("pe", "cap"), v.metric("peer_median_pe")
    if pe is None or pe.result is None:
        if pe is not None and pe.exception:
            return [Signal("Valuation", "red_flag", b.para("The company has no profit to value: a price to earnings "
                                                           "ratio cannot be worked out."))]
        return []
    if gap is None or gap.result is None or med is None or med.result is None:
        return []
    limit = THRESHOLDS["pe_gap_pct"]
    rating: Rating = "red_flag" if gap.result > limit else "strength" if gap.result < -limit else "neutral"
    word = {"red_flag": "Expensive against its peers", "strength": "Priced below its peers",
            "neutral": "Priced in line with its peers"}[rating]
    out = [Signal("Valuation", rating, b.para(f"{word}: P/E of ", (b.calc(pe, 1, key="pe@cap", suffix="-d1"),),
                                              " at the cap price against a peer median of ",
                                              (b.calc(med, 1, suffix="-d1"),), "."))]
    return out


def _anchor(b: Any, an: AnchorAnalysis | None) -> list[Signal]:
    if an is None or not an.available:
        return []
    mt = {m.metric: m for m in an.metrics if m.period is None and m.result is not None}
    out: list[Signal] = []
    mf, ins, top5 = (mt.get(k) for k in ("anchor_domestic_mutual_fund_pct", "anchor_life_insurer_pct",
                                         "anchor_top5_pct"))
    if mf is not None:
        total = mf.result + (ins.result if ins is not None else 0)
        ref = b.derived("C-anchor-long-only", "Mutual funds and life insurers, share of the anchor book", total,
                        "percent", 1, "mutual fund schemes + life insurers", [b.calc(mf), b.calc(ins)])
        strong = total >= THRESHOLDS["anchor_long_only_strong_pct"]
        p = b.para("Mutual funds and life insurers took ", (ref,), " of the anchor book.")
        if p is not None:
            out.append(Signal("Anchor book", "strength" if strong else "neutral", p))
    if top5 is not None and top5.result > THRESHOLDS["anchor_top5_high_pct"]:
        out.append(Signal("Anchor book", "red_flag", b.para("The anchor book is concentrated: five investors hold ",
                                                            (b.calc(top5, 1, suffix="-d1"),), ".")))
    return out


def _structure(b: Any, w: Working) -> list[Signal]:
    fresh = b.fields.get(("fresh_issue_shares", None))
    fresh_n = Decimal(str(fresh.value)) if fresh is not None and usable(fresh) else None
    names = ["fresh_issue_shares", "offer_for_sale_shares"]
    if fresh_n is None:
        issued, post = (b.fields.get((n, None)) for n in ("issued_capital_shares", "post_offer_shares"))
        if issued is not None and post is not None and usable(issued) and usable(post):
            fresh_n = Decimal(str(post.value)) - Decimal(str(issued.value))
            names = ["issued_capital_shares", "post_offer_shares", "offer_for_sale_shares"]
    ofs = b.fields.get(("offer_for_sale_shares", None))
    ofs_n = Decimal(str(ofs.value)) if ofs is not None and usable(ofs) else None
    if fresh_n == 0 and ofs_n:
        rating, text = "red_flag", ("Entirely an offer for sale: the money goes to the selling shareholders and none "
                                    "to the company.")
    elif fresh_n and ofs_n == 0:
        rating, text = "strength", "Entirely a fresh issue: all the money goes to the company."
    elif fresh_n and ofs_n:
        more = "fresh issue" if fresh_n >= ofs_n else "offer for sale"
        rating = "neutral" if fresh_n < ofs_n else "strength"
        text = f"Part fresh issue and part offer for sale; the {more} is the larger part."
    else:
        return []
    return [Signal("Issue structure", rating, b.para(text),  # type: ignore[arg-type]
                   tuple(x for n in names if (x := b.fact(n))))]


def _objects(b: Any) -> list[Signal]:
    refs = tuple(b.purposes())
    if not refs:
        return []
    out = [Signal("Use of the money", "neutral", b.para("The company lists what the money is for."), refs,
                  in_note=False)]
    open_ended = tuple(r for r in refs if re.search(r"\bunidentified\b", b.refs[r].text, re.I))
    if open_ended:
        out.append(Signal("Use of the money", "neutral", b.para(
            "Part of the money is for acquisitions the company has not yet identified."), open_ended))
    return out


def _position(b: Any) -> list[Signal]:
    refs = tuple(b._fact_ref(f) for f in sorted(b.all_fields, key=lambda f: f.field)
                 if f.field.startswith("strength_") and usable(f))[:4]
    return [Signal("Competitive position", "neutral", b.para("The company claims these strengths for itself."), refs,
                   in_note=False)] if refs else []


def _market(b: Any) -> list[Signal]:
    """How the IPOs listed in the year before this one opened have done: context, never a rating."""
    day = opening_day(b.all_fields)
    recent = [i for i in load_history() if day is not None and day - timedelta(days=365) <= i.listed < day]
    if len(recent) < 20:
        return []
    o = outcome(recent, day)
    formula = "past-issue tables in filed prospectuses, IPOs listed in the year before this issue opened"
    n = b.count("C-year-ipos", "IPOs listed in the year before", o.ipos, formula)
    up = b.count("C-year-up", "Opened above the issue price", o.rose, formula)
    items = ["Of ", (n,), " IPOs on file that listed in the year before this one, ", (up,),
             " opened above their issue price"]
    if (h := o.after(90)) is not None and h.compared >= 20:
        beat = b.count("C-year-beat", "Beat the index after 90 days", h.beat_index, formula)
        items += [". Ninety days on, ", (beat,), " of ",
                  (b.count("C-year-beat-n", "With a 90-day result", h.compared, formula),),
                  " were ahead of the market index"]
    return [Signal("Past IPOs", "neutral", b.para(*items, "."))]


def risks(b: Any) -> list[tuple[Any, Any]]:
    """(theme or None, field) of every risk heading read, in the RHP's order."""
    fields = [f for f in b.all_fields if f.field.startswith("risk_") and isinstance(f.value, str) and usable(f)]
    return [(theme_of(str(f.value)), f) for f in sorted(fields, key=lambda f: int(f.field[5:]))]


# theme id -> (topic, sentence). The sentence repeats what the heading reports, without its detail.
_HARD_WORDS = {
    "regulator": ("Litigation and regulators",
                  "The company reports action by a regulator against it or its promoter group."),
    "losses": ("Profitability", "The company reports past losses, its own or its subsidiaries'."),
    "cash_flow": ("Cash flow", "The company reports negative cash flows in the past."),
    "default": ("Debt", "The company reports past defaults or breaches of loan terms."),
    "statutory_dues": ("Governance",
                       "The company reports past delays or errors in statutory dues, filings or records."),
    "auditor": ("Governance", "The auditors' reports carry qualifications, emphasis of matter or other remarks."),
    "litigation": ("Litigation and regulators",
                   "There is outstanding litigation involving the company, its promoters or directors."),
    "pledge": ("Promoters", "Promoters' shares are pledged."),
}
_COMMON = {"litigation"}  # nearly every issuer reports some: shown as neutral, with the detail under key risks
_EXPOSURES = {
    "related_party": ("Related parties", "The company has dealings with related parties."),
    "customers": ("Customers and suppliers", "A few customers bring in much of the revenue."),
    "suppliers": ("Customers and suppliers", "The company depends on certain suppliers or raw materials."),
    "government": ("Business and industry", "The company depends on government orders."),
    "product": ("Business and industry", "Much of the revenue comes from one product or segment."),
    "geography": ("Business and industry", "The business is concentrated in one region or plant."),
    "competition": ("Business and industry", "The company faces strong competition."),
    "contingent": ("Debt", "The company has contingent liabilities."),
}


def _reported(b: Any, known: set[str]) -> list[Signal]:
    """What the company's own risk headings report. `known`: topics a verified figure already settled."""
    out: list[Signal] = []
    seen = {t.id: f for t, f in reversed(risks(b)) if t is not None}
    for t in THEMES:
        if t.id not in seen:
            continue
        ref = (b._fact_ref(seen[t.id]),)
        if t.id in _HARD_WORDS:
            topic, text = _HARD_WORDS[t.id]
            if t.id == "cash_flow" and topic in known:
                continue
            out.append(Signal(topic, "neutral" if t.id in _COMMON else "red_flag", b.para(text), ref))
        elif t.id in _EXPOSURES:
            topic, text = _EXPOSURES[t.id]
            out.append(Signal(topic, "neutral", b.para(text), ref, in_note=False))
    return out


def _policy(b: Any, result: PolicyResult) -> list[Signal]:
    out: list[Signal] = []
    failed = [t for t in result.tests if t.status is ComplianceStatus.FAIL]
    for t in failed:
        out.append(Signal("Policy", "red_flag", b.para(
            f"Deviates from the investment policy on {RULE_NAMES.get(t.rule_id, t.rule_id).lower()}.")))
    waiting = [t for t in result.tests if t.status in (ComplianceStatus.MANUAL_REVIEW, ComplianceStatus.CONDITIONAL)]
    if not failed and not waiting:
        out.append(Signal("Policy", "strength", b.para("No deviation from the investment policy.")))
    elif not failed:
        names = ", ".join(RULE_NAMES.get(t.rule_id, t.rule_id).lower() for t in waiting)
        out.append(Signal("Policy", "neutral", b.para(
            f"No deviation from the investment policy so far; still to be settled: {names}.")))
    return out


def assess(b: Any, w: Working, v: Valuation | None, an: AnchorAnalysis | None,
           result: PolicyResult) -> list[Signal]:
    cash = _cash(b, w)
    found = [*_growth(b, w), *_profitability(b, w), *cash, *_debt(b, w), *_valuation(b, v), *_promoters(b),
             *_reported(b, {"Cash flow"} if any(s.rating == "red_flag" for s in cash) else set()),
             *_position(b), *_objects(b), *_structure(b, w), *_anchor(b, an), *_market(b), *_policy(b, result)]
    order = list(TOPICS)
    return sorted((s for s in found if s.para is not None), key=lambda s: order.index(s.area))


def assessment_section(b: Any, signals: list[Signal]) -> Section:
    """Every topic for the evidence file: the finding, its evidence, why it matters and its limits. A
    topic with nothing verified says so."""
    blocks: list[Any] = []
    for t in TOPICS.values():
        mine = [s for s in signals if s.area == t.name]
        if not mine:
            blocks.append(Para(heading=t.name, labels=[], parts=[Part(
                text="Not assessed: the documents read give no verified finding on this.")]))
            continue
        for i, s in enumerate(mine):
            parts = [Part(text=f"{RATING_WORDS[s.rating]}. "), *s.para.parts]
            if s.evidence:
                parts.append(Part(text=" Evidence: "))
                for k, rid in enumerate(s.evidence):
                    parts += [Part(text="; "), Part(ref=rid)] if k else [Part(ref=rid)]
                parts.append(Part(text="."))
            blocks.append(Para(heading=t.name if i == 0 else None, bullet=i > 0, parts=parts,
                               labels=b.labels([p.ref for p in parts if p.ref]),
                               tone={"strength": "ok", "red_flag": "flag"}.get(s.rating, "plain")))
        blocks.append(Para(labels=[], parts=[Part(text=f"Why it matters: {t.why} Limits: {t.limit}")]))
    return Section(id="assessment", title="Qualitative assessment", blocks=blocks)


def overall(signals: list[Signal]) -> tuple[str, str]:
    """(word, sentence): which way the signals lean. A summary of the list, not advice."""
    good = sum(1 for s in signals if s.rating == "strength")
    bad = sum(1 for s in signals if s.rating == "red_flag")
    if any(s.area == "Policy" and s.rating == "red_flag" for s in signals):
        return "Needs caution", ("The issue deviates from the investment policy, which needs the committee's "
                                 "specific approval.")
    if not good and not bad:
        return "Not assessed", "There is not enough verified information to form a view."
    if bad > good + 1:
        return "Needs caution", "The red flags outweigh the strengths."
    if not any(s.area == "Valuation" for s in signals):
        lean = "the strengths outweigh the red flags" if good > bad + 1 else "strengths and red flags are close"
        return "Price not assessed yet", (f"So far {lean}, but the price has not been compared with listed peers.")
    if good > bad + 1:
        return "Favourable", "The strengths outweigh the red flags."
    return "Mixed", "The strengths and the red flags are close to balanced."
