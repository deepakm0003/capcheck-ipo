"""The committee note: six to seven pages a committee member reads before deciding.

It opens with what is asked and the key figures, then gives the issue, the owners, the accounts, the
price beside its peers, the anchors, the risks, the limits and what the bank stands to gain or lose.
Working detail stays out of it on purpose: no source tags, approval names, times, versions or
counts of facts. Every number is still a reference to a fact, a calculation or an analyst input
(the same references the evidence file uses), so anything here can be opened and traced on
screen, and the evidence file and the Excel working carry the full trail for audit.

Only verified values appear. A sentence whose numbers are not all verified is left out, and
what is missing is named once at the end.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from capcheck.domain.records import ComplianceStatus, Criticality, ExtractedField
from capcheck.engine.allotment import AllotmentPlan, LimitResult
from capcheck.engine.anchor import AnchorAnalysis
from capcheck.engine.track_record import Outcome, opening_day, track_record
from capcheck.engine.valuation import Valuation
from capcheck.engine.working import Working, usable
from capcheck.llm.background import current
from capcheck.note.assessment import assess, crore, overall, risks
from capcheck.note.builder import _Builder, _metric, _used_refs, period_order
from capcheck.note.figures import BOARD, Figures, exchanges, pairs
from capcheck.note.model import ICNote, NoteDocument, NoteStats, Para, Part, Row, Section, Table
from capcheck.note.names import INPUT_NAMES, RULE_NAMES, field_name
from capcheck.policy.engine import Capacity, Policy, PolicyResult

_POLICY_WORDS = {"pass": "Met", "fail": "Not met", "conditional": "For the committee to decide",
                 "manual_review": "Not settled yet", "monitoring": "After listing"}
_KEEP = set("SBI ICICI HDFC UTI LIC DSP IIFL HSBC BNP PGIM ITI LLP AIF ETF ODI II III IV VI A/C MF USA UK BOB NPS "
            "ESG PSU MNC HUF M/S JM LLC SA AG NV PLC".split())  # words of a name that stay in capitals
_SMALL = {"of", "and", "the", "for", "in"}
_MAX_RISKS = 7
_MAX_DIRECTORS = 10
_MAX_INVESTORS = 10
_MAX_HOUSES = 6
_TEXT = 420  # characters of a passage


def _sentences(text: str, limit: int) -> str:
    """Whole sentences within the limit; a longer first sentence is cut at a word."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    ends = [m.end() for m in re.finditer(r"(?<![A-Z])[.;](?=\s+[A-Z(])", text[: limit + 1])]
    if ends and ends[-1] >= limit * 0.35:
        return text[: ends[-1]].rstrip(";").rstrip()
    clauses = [m.start() for m in re.finditer(r",(?= [a-z])|;", text[:limit])]
    if clauses and clauses[-1] >= limit * 0.5:
        return text[: clauses[-1]] + "."
    return text[:limit].rsplit(" ", 1)[0].rstrip(",;") + " …"


def _drop(text: str) -> str:
    """Without the sentences a committee does not need: a home address, an amount still printed as
    [●], a pointer to another chapter."""
    parts = re.split(r"(?<=[a-z0-9)\"”]\.)\s+(?=[A-Z])", " ".join(text.split()))
    return " ".join(x for x in parts if "[●]" not in x and not re.search(
        r"\b(?:permanent|residential|residence|residing|resides)\b"
        r"|^for (?:further |more |the |a )?(?:complete |detailed )?(?:information|details|profile)\b", x, re.I))


_ABBREVIATION = re.compile(r"\b(?:sq|no|nos|approx|viz|vs|ltd|pvt|mr|ms|mrs|dr|m/s|rs)\.$", re.I)


def _plain(text: str) -> str:
    """Without a footnote number stuck to a word ("fastest-growing11"), and without the start of a
    sentence that was cut off, when whole ones come before it."""
    text = re.sub(r"(?<=[a-z]{6})\d{1,2}(?=[\s.,;]|$)|(?<=[a-z]{4})(?<!phase)(?<!grade)(?<!level)(?<!class)"
                  r"(?<!stage)(?<!unit)(?<!type)(?<!tier)(?<!zone)\d(?=[\s.,;]|$)", "", text)
    whole = text.rstrip().endswith((".", "”", '"', ")")) and not _ABBREVIATION.search(text.rstrip())
    if not whole:
        ends = [m.end() for m in re.finditer(r"\.(?=\s+[A-Z(])", text) if not _ABBREVIATION.search(text[: m.end()])]
        if ends and ends[-1] > min(60, len(text) * 0.4):
            text = text[: ends[-1]]
    return text


def proper(name: str) -> str:
    """A name printed in capitals, in ordinary letters: SBI INFRASTRUCTURE FUND -> SBI Infrastructure Fund."""
    if sum(c.isupper() for c in name) < 0.7 * sum(c.isalpha() for c in name):
        return name
    words = []
    for i, w in enumerate(name.split()):
        bare = w.strip(".,()-")
        words.append(w if bare in _KEEP else w.lower() if i and w.lower() in _SMALL else
                     re.sub(r"[A-Z]+(?:'S\b)?", lambda m: m.group(0).capitalize(), w))
    return " ".join(words)


def _prune(t: Table) -> Table:
    """Without the columns no row fills."""
    keep = [i for i in range(1, len(t.columns)) if any(i - 1 < len(r.cells) and r.cells[i - 1] for r in t.rows)]
    if len(keep) == len(t.columns) - 1:
        return t
    return t.model_copy(update={"columns": [t.columns[0], *(t.columns[i] for i in keep)], "rows": [
        r.model_copy(update={"cells": [r.cells[i - 1] if i - 1 < len(r.cells) else None for i in keep]})
        for r in t.rows]})


def _mid_sentence(name: str) -> str:
    """"Total equity" inside a sentence is "total equity"; an abbreviation such as "NAV" stays as it is."""
    return name if name[1:2].isupper() else name[:1].lower() + name[1:]


def _first(anchor: AnchorAnalysis | None, name: str) -> Any:
    """A whole-book anchor metric, or None."""
    if anchor is None or not anchor.available:
        return None
    return next((m for m in anchor.metrics if m.metric == name and m.period is None and m.result is not None), None)


class _Note:
    def __init__(self, b: _Builder):
        self.b = b

    def row(self, label: str, *cells: str | None) -> Row:
        return Row(label=label, labels=self.b.labels(cells), cells=[Part(ref=c) if c else None for c in cells])

    def crore(self, name: str, period: str | None) -> str | None:
        """A money figure in ₹ crore, whatever unit the document prints."""
        return crore(self.b, name, period)[0]

    def rounded(self, rid: str | None, places: int = 1) -> str | None:
        """A printed figure at the note's own rounding, traced to the printing."""
        if rid is None:
            return None
        ref = self.b.refs[rid]
        try:
            value = Decimal(ref.display.replace(",", "").replace("−", "-"))
        except InvalidOperation:
            return rid
        return self.b.derived(f"C-round-{places}-{rid}", ref.label, value, ref.unit, places,
                              "printed figure, rounded", [rid])

    def calc(self, m: Any, places: int = 1, key: str | None = None) -> str | None:
        """A calculation at the note's own rounding, whatever another line shows it at."""
        if m is None or m.result is None:
            return None
        return self.b.calc(m, places, key=key, suffix=f"-d{places}")

    def plain(self, rid: str | None) -> str | None:
        """The number alone, for a sentence that names its own unit."""
        if rid is None:
            return None
        ref = self.b.refs[rid]
        self.b.refs[f"{rid}-n"] = ref.model_copy(update={"id": f"{rid}-n", "text": ref.display})
        return f"{rid}-n"

    def passage(self, f: ExtractedField | None, limit: int = _TEXT) -> str | None:
        """A passage as printed, cut to whole sentences; the reference opens the page."""
        if f is None or not usable(f):
            return None
        rid = self.b._fact_ref(f)
        short = _sentences(_plain(_drop(self.b.refs[rid].text)), limit)
        if not short:
            return None
        key = f"{rid}-short"
        self.b.refs[key] = self.b.refs[rid].model_copy(update={"id": key, "text": short, "display": short})
        return key

    def item(self, rid: str, limit: int = 230) -> str:
        """One item of a printed list, starting with a capital and cut at a word if it is very long."""
        text = re.sub(r";\s*\([\"“”][^)]*\)\W*$", "", _plain(self.b.refs[rid].text))
        text = _sentences(text[:1].upper() + text[1:], limit).rstrip(".;,")
        key = f"{rid}-item"
        self.b.refs[key] = self.b.refs[rid].model_copy(update={"id": key, "text": text, "display": text})
        return key

    def words(self, topic: str, field: str, limit: int = _TEXT) -> str | None:
        """AI prose once a person has accepted it; until then, the RHP's own words."""
        text, material, fresh = current(self.b.all_fields, topic)
        if text is not None and fresh and text.value and usable(text) and not text.created_by.startswith("ai:"):
            return self.b.ai_text(text, material)
        return self.passage(self.b.fields.get((field, None)), limit)


def build_committee_note(*, ipo_id: UUID, issuer: str, fields: Iterable[ExtractedField], working: Working,
                         policy_result: PolicyResult, policy: Policy, capacity: Capacity,
                         inputs: dict[str, Any], inputs_by: str | None, inputs_version: int,
                         documents: Iterable[Any], approval: Any, generated_by: str, generated_at: datetime,
                         allotment: AllotmentPlan | None = None, limits: Sequence[LimitResult] = (),
                         anchor: AnchorAnalysis | None = None, valuation: Valuation | None = None,
                         **_unused: Any) -> ICNote:
    b = _Builder(fields)
    w, v, plan = working, valuation, allotment
    b.metrics = {m.metric: m for m in w.metrics if m.period is None}
    n = _Note(b)
    R = lambda rid: (rid,)  # noqa: E731 - marks a reference inside para()
    inp = {k: b.analyst_input(k, inputs.get(k), inputs_by, inputs_version) for k in INPUT_NAMES}
    annual = w.annual_periods
    latest = annual[-1] if annual else None
    stubs = sorted({f.period for f in b.all_fields if f.period and not f.period.startswith("FY")
                    and f.field in ("pat", "revenue_from_operations")}, key=period_order)
    periods = [*annual[-3:], *stubs[-1:]]
    sections: list[Section] = []
    calc_ = n.calc
    fig = Figures(n, w, v, periods)

    def section(id_: str, title: str, blocks: Iterable[Any]) -> None:
        kept = [_prune(x) if isinstance(x, Table) and x.columns[0] else x
                for x in blocks if x is not None and (isinstance(x, Para) or x.rows)]
        if kept:
            sections.append(Section(id=id_, title=title, blocks=kept))

    mcap = calc_(_metric(w, "market_cap"), 0)
    offer = calc_(_metric(w, "offer_size"), 0)
    floor, cap = b.fact("price_band_lower"), b.fact("price_band_upper")
    app = inp.get("application_crore")
    most = b.derived("C-max-allotment", "Most the bank can be allotted within policy", capacity.max_allotment_crore,
                     "INR crore", 2, "smallest headroom across the limit rules, counting no new allotment",
                     [b.fact("post_offer_shares"), cap, inp["bank_existing_shares"],
                      inp["group_existing_exposure_crore"]])

    first = min(plan.scenarios, key=lambda s: s.times) if plan is not None and plan.scenarios else None
    first_times = first_allot = None
    if first is not None and first.expected_allotment_crore is not None:
        first_times = b.book_input("I-times-lowest", "Subscription assumed by the analyst", first.times, "times",
                                   inputs_by, inputs_version, "a scenario chosen by the analyst, not a forecast")
        first_allot = b.derived("C-allot-first", "Expected allotment at that subscription",
                                first.expected_allotment_crore, "INR crore", 2, "application ÷ times subscribed", [app])

    def at(point: str, name: str, places: int = 1) -> str | None:
        m = v.metric(name, point) if v is not None and v.available else None
        return calc_(m, places, key=f"{name}@{point}") if m is not None and m.result is not None else None

    def calc(name: str, p: str | None, places: int = 1) -> str | None:
        m = _metric(w, name, p) if p else None
        return calc_(m, places) if m is not None and m.result is not None else None

    stub = stubs[-1] if stubs else None
    median = v.metric("peer_median_pe") if v is not None and v.available else None

    # --- 1. Summary ------------------------------------------------------------------------
    signals = assess(b, w, v, anchor, policy_result)
    lean, why = overall(signals)
    section("summary", "Proposal and key figures", [
        b.para("Approval is sought to apply for ", R(app), f" in the initial public offer of {issuer}."),
        b.para("The issue is of ", R(offer), " at a price band of ", R(floor), " to ", R(cap),
               " a share, which values the company at ", R(mcap), " at the cap price."),
        b.para("If the issue is subscribed ", R(first_times), ", about ", R(first_allot), " would be allotted. The "
               "bank's limits allow up to ", R(most), ".") if first_allot else
        b.para("The bank's limits allow an allotment of up to ", R(most), "."),
        pairs(n, [
            ("Issue size", offer), ("Cap price a share", cap), ("Market capitalisation at the cap", mcap),
            (f"P/E at the cap, {latest}", at("cap", "pe")), ("Median P/E of listed peers", calc_(median, 1)),
            ("EV / EBITDA at the cap", at("cap", "ev_ebitda")), ("Price to book at the cap", at("cap", "pb")),
            ("Promoters' holding before the issue", b.fact("promoters_pct_pre") or b.fact("promoter_group_pct_pre")),
            ("Anchor investors have taken", calc_(_first(anchor, "anchor_book_crore"))),
            (f"Revenue, {latest}", n.crore("revenue_from_operations", latest)),
            (f"EBITDA margin, {latest}", calc("ebitda_margin", latest)),
            (f"Profit after tax, {latest}", n.crore("pat", latest)),
            (f"Profit after tax, {(stub or '').replace('-', ' ')}", n.crore("pat", stub) if stub else None),
            (f"Cash from operations, {latest}", n.crore("cash_from_operations", latest)),
            (f"Net worth, {latest}", n.crore("total_equity", latest)),
            (f"Return on net worth, {latest}", calc("ronw", latest)),
            (f"Debt to equity, {latest}", calc("debt_to_equity", latest, 2)),
            ("Order book, latest", next((x for p in reversed(periods) if (x := n.crore("order_book", p))), None)),
        ]),
        Para(heading=f"Overall view: {lean}", labels=[], parts=[Part(text=why)],
             tone={"Favourable": "ok", "Needs caution": "flag"}.get(lean, "plain")),  # type: ignore[arg-type]
    ])
    for rating, id_, title in (("strength", "strengths", "Strengths"), ("red_flag", "flags", "Red flags"),
                               ("neutral", "neutral", "Other points")):
        mine = [s for s in signals if s.rating == rating and s.in_note]
        section(id_, title, [s.para.model_copy(update={"heading": s.area, "tone": "plain", "bullet": True})
                             for s in mine])

    # --- 2. The issue ----------------------------------------------------------------------
    fresh = b.fact("fresh_issue_shares") or (calc_(_metric(w, "fresh_issue_shares"), 0)
                                              if (_metric(w, "fresh_issue_shares") or None) is not None else None)
    managers = [r for r in (b.fact(f"brlm_{i}") for i in range(1, 6)) if r]
    listed, sold, divided = b.fact("listing_exchanges"), b.fact("offer_for_sale_shares"), fig.division(cap)
    if listed:
        short = exchanges(b.refs[listed].text)
        b.refs[f"{listed}-s"] = b.refs[listed].model_copy(update={"id": f"{listed}-s", "text": short, "display": short})
        listed = f"{listed}-s"
    issue = [
        ("Issue opens", b.fact("offer_open_date")), ("Issue closes", b.fact("offer_close_date")),
        ("Price band: floor", floor), ("Price band: cap", cap), ("Face value", b.fact("face_value")),
        ("Minimum bid lot", b.fact("min_bid_lot")), ("Issue size at the cap price", offer),
        ("Fresh issue", fresh if fresh and b.refs[fresh].display != "0" else None),
        ("Offer for sale", sold if sold and b.refs[sold].display != "0" else None),
        ("Issue as a share of the company", calc_(_metric(w, "offer_pct_of_post_offer_shares"), 2)),
        ("Shares after the issue", b.fact("post_offer_shares")),
        ("Open to bids outside the anchors", calc_(_metric(w, "full_book"), 0)),
        ("For qualified institutional buyers", b.fact("qib_portion_pct") if divided is None else None),
        ("Listing on", listed),
        *[("Lead manager" if i == 0 else "Second lead manager", x) for i, x in enumerate(managers[:2])],
        ("Registrar", b.fact("registrar")),
    ]
    purposes = [n.item(x) for x in b.purposes()]
    only_ofs = any(s.area == "Issue structure" and s.rating == "red_flag" for s in signals)
    section("issue", "The issue", [
        pairs(n, issue), divided, fig.holders(),
        Para(heading="Use of the money", labels=[], parts=[Part(text=(
            "The company receives nothing from this issue. The money goes to the shareholders who are selling, and "
            "the company gains a stock exchange listing."))]) if only_ofs else
        Para(heading="Use of the money", labels=[], parts=[]) if purposes else None,
        *([Para(labels=["FACT"], bullet=True, parts=[Part(ref=x)]) for x in purposes] if not only_ofs else [])])

    # --- 3. The company ----------------------------------------------------------------------
    overview = n.words("overview", "passage_overview", 700)
    promoters = [f for f in b.all_fields if re.fullmatch(r"promoter_\d\d_profile", f.field) and usable(f)]
    people: list[Any] = []
    text, _, is_new = current(b.all_fields, "promoters")
    if text is not None and is_new and text.value and not text.created_by.startswith("ai:"):
        people = [b.para(R(n.words("promoters", "")), heading="Promoters")]
    elif b.fact("promoters"):
        key = b.fact("promoters")
        name = proper(b.refs[key].text)
        b.refs[f"{key}-p"] = b.refs[key].model_copy(update={"id": f"{key}-p", "text": name, "display": name})
        people = [b.para(R(f"{key}-p"), heading="Promoters")]
    else:
        for i, f in enumerate(sorted(promoters, key=lambda f: f.field)[:3]):
            people.append(b.para(R(n.passage(f, 330)), heading="Promoters" if i == 0 else None))
    seats = []
    for i in range(1, 16):
        who, role = b.fact(f"director_{i:02d}_name"), b.fact(f"director_{i:02d}_designation")
        if who and role and re.search(r"\bdirector|\bchair", b.refs[role].text, re.I):
            seats.append((proper(b.refs[who].text), role))
    if len(seats) >= 3:  # no listed company has fewer: a shorter list was not read in full
        free = sum(1 for _, role in seats if re.search(r"(?<!non-)(?<!non )\bindependent", b.refs[role].text, re.I))
        people.append(b.para("Of the ", R(b.count("C-board", "Directors named", len(seats), "directors listed")),
                             " directors named, ", R(b.count("C-board-free", "Independent directors", free,
                                                             "designation says independent")), " are independent.",
                             heading="Board"))
        people.append(pairs(n, seats[:_MAX_DIRECTORS], BOARD))
    strong = [f for f in sorted(b.all_fields, key=lambda f: f.field)
              if re.fullmatch(r"strength_\d\d", f.field) and usable(f)
              and not str(f.value)[:1].islower()][:5]  # a wrapped heading's second line is not a strength
    plans = [f for f in sorted(b.all_fields, key=lambda f: f.field)
             if re.fullmatch(r"strategy_\d\d", f.field) and usable(f) and not str(f.value)[:1].islower()][:4]
    section("company", "The company", [
        b.para(R(overview), heading="Business") if overview else None, *people,
        Para(heading="What the company sees as its strengths", labels=[], parts=[]) if strong else None,
        *[Para(labels=["FACT"], bullet=True,
               parts=[Part(ref=n.item(b._fact_ref(f)))]) for f in strong],
        Para(heading="What the company plans", labels=[], parts=[]) if plans else None,
        *[Para(labels=["FACT"], bullet=True, parts=[Part(ref=n.item(b._fact_ref(f)))]) for f in plans]])

    # --- 4. Financial performance -------------------------------------------------------------
    accounts, shown = fig.tables(), fig.reading()
    standalone = sorted({f.period for f in b.all_fields if f.basis.value == "standalone" and f.period in periods},
                        key=period_order)
    mixed = bool(standalone) and len(standalone) < len(periods)
    section("financials", "Financial performance", [
        *shown, *accounts,
        Para(labels=[], parts=[Part(text=f"{', '.join(standalone)} is on a standalone basis and later periods are "
                                         "consolidated, so growth across that change is not shown.")])
        if mixed else None])

    # --- 5. Valuation ----------------------------------------------------------------------
    if v is not None and v.available:
        rows = [n.row(label, at("floor", name, places), at("cap", name, places)) for label, name, places in (
            ("Market capitalisation (₹ crore)", "market_cap", 0),
            ("Enterprise value (₹ crore)", "ev", 0), (f"P/E on {v.latest_fy} earnings (x)", "pe", 1),
            ("Price to book (x)", "pb", 1), ("EV / EBITDA (x)", "ev_ebitda", 1),
            ("P/E against the peer median, % (minus = cheaper)", "pe_vs_peer_median", 1))]
        peers = []
        if latest:
            peers.append(n.row(f"{issuer} (this issue)", n.crore("revenue_from_operations", latest), at("cap", "pe"),
                               at("cap", "pb"),
                               calc("ronw", latest)))
        for pr in v.peers:
            pre = f"peer_{pr.index:02d}_"
            name = b.fact(pre + "name")
            if name:
                peers.append(n.row(b.refs[name].display, n.crore(pre + "revenue", None), n.rounded(b.fact(pre + "pe")),
                                   calc_(pr.pb, 1) if pr.pb is not None and pr.pb.result is not None else None,
                                   n.rounded(b.fact(pre + "ronw"))))
        if median is not None and median.result is not None:
            peers.append(n.row("Peer median", None, calc_(median, 1), calc_(v.metric("peer_median_pb"), 1)
                               if (v.metric("peer_median_pb") or None) is not None
                               and v.metric("peer_median_pb").result is not None else None, None))
        ann = v.metric("eps_annualised")
        loss_now = ann is not None and ann.result is not None and ann.result <= 0
        section("valuation", "Valuation", [
            Table(columns=["", "At the floor price", "At the cap price"], rows=[r for r in rows if any(r.cells)]),
            Table(columns=["Listed peers", "Revenue (₹ crore)", "P/E (x)", "Price to book (x)", "RoNW (%)"],
                  rows=[r for r in peers if any(r.cells)]) if len(peers) > 1 else None,
            Para(labels=[], parts=[Part(text=f"The P/E rests on {v.latest_fy} earnings. The latest period is a loss, "
                                             "so on current earnings there is no P/E.")]) if loss_now else None,
            *fig.price_check()])

    # --- 6. Anchor book -----------------------------------------------------------------------
    if anchor is not None and anchor.available:
        mt = {m.metric: m for m in anchor.metrics if m.period is None and m.result is not None}
        split = [n.row(c.name.replace("Not categorised in the letter", "Other investors"),
                       b.count(f"C-anchor-n-{c.category}", f"{c.name}, number", c.investors, "rows of the letter"),
                       calc_(c.pct, 1) if c.pct is not None and c.pct.result is not None else None)
                 for c in anchor.category_split]
        biggest = sorted((i for i in anchor.investors if i.usable and i.shares and i.share_pct
                          and i.share_pct.result is not None),
                         key=lambda i: (-Decimal(str(i.shares.value)), i.serial))[:_MAX_INVESTORS]  # type: ignore[union-attr]
        top = []
        for inv in biggest:
            s = f"anchor_investor_{inv.serial:03d}"
            name = b.fact_any(f"{s}_name")
            top.append(n.row(proper(b.refs[name].display) if name else "Name not confirmed", b.fact(f"{s}_shares"),
                             calc_(inv.share_pct, 1, key=f"anchor-share-{inv.serial}")))
        record = track_record(anchor, as_of=opening_day(b.all_fields))

        def past(key: str, label: str, o: Outcome) -> Row:
            """A past-record row: how many IPOs, the median opening change, and the median 90 days on."""
            h = o.after(90)
            return n.row(label,
                         b.count(f"C-past-{key}-n", f"{label}: past IPOs", o.ipos, "IPOs in the history file"),
                         b.derived(f"C-past-{key}-gain", f"{label}: median change at the opening", o.median_gain_pct,
                                   "percent", 1, "median of (opening price - issue price) / issue price x 100", []),
                         b.derived(f"C-past-{key}-90", f"{label}: median change 90 days after listing",
                                   h.median_change_pct if h else None, "percent", 1,
                                   "median of the change printed in filed prospectuses", []),
                         b.derived(f"C-past-{key}-index", f"{label}: median gap to the index after 90 days",
                                   h.median_vs_index if h else None, "percent", 1,
                                   "median of (change - index change), both as printed", []))

        history = [past(str(i), h.house, h.outcome) for i, h in enumerate(record.houses) if h.outcome][:_MAX_HOUSES]
        if history:
            history.append(past("all", "All past IPOs with known anchors", record.sample))
            history.append(past("every", "Every past IPO on file", record.every_ipo))
        section("anchor", "Anchor investors", [
            b.para("Anchor investors were allotted ", R(calc_(mt.get("anchor_book_crore"))), " at ",
                   R(b.fact("anchor_allocation_price")), " a share, across ",
                   R(calc_(mt.get("anchor_investor_count"), 0)), ". The ten largest hold ",
                   R(calc_(mt.get("anchor_top10_pct"), 1)), " of it."),
            Table(columns=["Type of investor", "Number", "Share of the anchor book (%)"], rows=split),
            Table(columns=["Largest anchor investors", "Shares", "Share of the anchor book (%)"], rows=top),
            Table(columns=["Past record of these anchors", "Past IPOs", "Median opening change (%)",
                           "Median after 90 days (%)", "Against the index (% points)"], rows=history)
            if history else None,
            Para(labels=[], parts=[Part(text="The past record covers IPOs listed before this one opened, with prices "
                                             "from filed prospectuses and anchors from public articles. Compare each "
                                             "investor with the last two rows: the large houses are in most IPOs, so a "
                                             "good record is not proof of their judgement.")])
            if history else None])

    # --- 7. Key risks ---------------------------------------------------------------------------
    found = risks(b)
    chosen, seen = [], set()
    for theme, f in [*((t, f) for t, f in found if t is not None and t.hard), *found]:
        key = theme.id if theme is not None else f.field
        if key not in seen and theme is not None:
            seen.add(key)
            chosen.append((theme, f))
    chosen = sorted(chosen[:_MAX_RISKS], key=lambda x: int(x[1].field[5:]))
    section("risks", "Key risks", [b.para(R(n.passage(f, 450)), heading=t.name) for t, f in chosen])

    # --- 8. Policy and limits -----------------------------------------------------------------
    actual = {"rating_floor": inp["rating"], "min_market_cap": mcap, "min_free_float": inp["free_float_pct"],
              "group_industry_cap": inp["proposed_allotment_crore"]}

    def outcome(t: Any) -> Part | None:
        if actual.get(t.rule_id):
            return Part(ref=actual[t.rule_id])
        if t.rule_id == "profitability_3y":
            return Part(text={"pass": "Profitable in all three", "fail": "Not profitable in all three",
                              "conditional": "Profitable in all three; latest period a loss"}.get(t.status.value, ""))
        return None

    checks = [Row(label=RULE_NAMES.get(t.rule_id, t.rule_id), labels=[], cells=[
        Part(text=t.description.replace("INR ", "₹").replace(" (PAT > 0)", "")), outcome(t),
        Part(text=_POLICY_WORDS.get(t.status.value, t.status.value))]) for t in policy_result.tests]
    room = []
    for x in limits:
        if x.status == "not_applicable":
            continue
        limit = b.derived(f"C-limit-{x.id}", f"{x.name}: limit", x.limit_crore, "INR crore", 0, "limits book", [])
        used = b.book_input(f"I-cur-{x.id}", f"{x.name}: current exposure", x.current_exposure_crore, "INR crore",
                            inputs_by, inputs_version, "limits book")
        after = b.derived(f"C-after-{x.id}", f"{x.name}: room after this application", x.after_application_crore,
                          "INR crore", 0, "available − application", [app])
        r = n.row(x.name, limit, used, after)
        room.append(r.model_copy(update={"cells": [*r.cells, Part(text=_POLICY_WORDS.get(x.status, x.status))]}))
    section("policy", "Investment policy and limits", [
        Table(columns=["Policy check", "Requirement", "This issue", "Result"], rows=checks),
        Table(columns=["Exposure limit", "Limit (₹ crore)", "In use (₹ crore)", "Left after this (₹ crore)",
                       "Result"], rows=room) if room else None])

    # --- 9. Proposal ----------------------------------------------------------------------------
    proposal: list[Any] = []
    if plan is not None and plan.application_crore is not None:
        cost = b.derived("C-cost-of-funds", "Cost of funds while the bid money is blocked", plan.cost_of_funds_crore,
                         "INR crore", 2, "application × cost of funds ÷ 100 × days blocked ÷ 365",
                         [app, inp.get("cost_of_funds_pct"), inp.get("days_blocked")])
        proposal.append(b.para("The bank would bid ", R(app), " of the ", R(calc_(_metric(w, "full_book"), 0)),
                               " open to bids outside the anchor round."))
        proposal.append(fig.outcomes(plan, app, cost, None))
        proposal.append(b.para("The application money stays blocked for about ", R(n.plain(inp.get("days_blocked"))),
                               " days, which costs ", R(cost), ". The last column is the rise on listing that earns "
                               "this back."))
        if plan.stop_loss_per_share is not None:
            trig = b.derived("C-sl-trigger", "Stop-loss price at the cap price", plan.stop_loss_trigger_price, "INR", 2,
                             "cap price less the policy's stop-loss", [cap])
            proposal.append(b.para("After listing, a fall below ", R(trig), " a share calls for an exit review."))
    if inp.get("analyst_rationale"):
        proposal.append(b.para(R(inp["analyst_rationale"]), heading="Analyst's view"))
    awaited = [RULE_NAMES.get(t.rule_id, t.rule_id).lower() for t in policy_result.tests
               if t.status is ComplianceStatus.MANUAL_REVIEW]
    awaited += sorted({_mid_sentence(field_name(f.field)) for f in b.all_fields
                       if not usable(f) and f.criticality is Criticality.CRITICAL and f.period in (None, latest)
                       and not f.field.startswith(("peer_", "anchor_investor_", "market_cap", "offer_size",
                                                        "pe_"))})[:6]
    if awaited:
        proposal.append(Para(heading="Still awaited", labels=[], tone="flag", parts=[Part(
            text="Not settled yet, so not relied on above: " + ", ".join(awaited) + ".")]))
    section("proposal", "What it means for the bank", proposal)
    section("decision", "Decision of the committee", [Table(columns=["", ""], rows=[
        Row(label=x, labels=[], cells=[Part(text="")]) for x in ("Decision", "Amount (₹ crore)", "Conditions",
                                                                    "Members present and date")])])

    used_refs = _used_refs(sections, b.refs)
    refs = {k: r for k, r in b.refs.items() if k in used_refs}
    kinds = [r.kind for r in refs.values()]
    return ICNote(
        ipo_id=ipo_id, issuer=issuer, generated_at=generated_at, generated_by=generated_by,
        approval_state=approval.state, approval_label=approval.label, snapshot_sha256=approval.current_sha256,
        policy_version=policy.version, policy_conclusion=policy_result.conclusion,
        max_allotment_crore=str(capacity.max_allotment_crore) if capacity.max_allotment_crore is not None else None,
        binding_rule=capacity.binding_rule, sections=sections, refs=refs, open_items=[],
        stats=NoteStats(facts=kinds.count("FACT"), calcs=kinds.count("CALC"), inputs=kinds.count("INPUT"),
                        ai_texts=kinds.count("AI TEXT"),
                        pages_cited=len({(r.source.document_id, r.source.page) for r in refs.values() if r.source})),
        documents=[NoteDocument(id=d.id, file_name=d.file_name, doc_type=d.doc_type, sha256=d.sha256,
                                page_count=d.page_count) for d in documents])
