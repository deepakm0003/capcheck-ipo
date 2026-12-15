import io
import re
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

from docx import Document

from capcheck.domain.records import Confidence, ValidationStatus
from capcheck.engine.working import build_working
from capcheck.note.builder import build_note, indian
from capcheck.note.docx_export import build_note_docx
from capcheck.note.model import Para
from capcheck.policy.engine import capacity, evaluate, load_policy
from tests.helpers import new_ipo
from tests.test_working import IPO, fld, tonbo_like

INPUTS = {"rating": "CRISIL A", "rating_outlook": "Stable", "free_float_pct": "35", "bank_existing_shares": "0",
          "proposed_allotment_crore": "10", "group_existing_exposure_crore": "12", "acquisition_price": "700"}
DRAFT = SimpleNamespace(state="draft", label="Draft: not submitted for approval", current_sha256="ab" * 32,
                        submission=None, decision=None)
PERIOD_NAMES = re.compile(r"\b(?:FY\d{2}|[A-Z][a-z]{2}-\d{4})\b")


def note_for(fields, inputs=INPUTS):
    w = build_working(IPO, fields)
    policy = load_policy()
    facts = replace(w.facts, **{k: (v if k in ("rating", "rating_outlook") else Decimal(v))
                                for k, v in inputs.items()})
    return build_note(ipo_id=IPO, issuer="Example Imaging Limited", fields=fields, working=w,
                      policy_result=evaluate(IPO, facts, policy), policy=policy,
                      capacity=capacity(IPO, facts, policy), inputs=inputs, inputs_by="maker.1", inputs_version=1,
                      documents=[], approval=DRAFT, generated_by="maker.1", generated_at=datetime.now(UTC))


def paragraphs(note):
    return [b for s in note.sections for b in s.blocks if isinstance(b, Para)]


def text_of(note, para):
    return "".join(p.text if p.text else note.refs[p.ref].text for p in para.parts)


def test_no_number_is_typed_into_the_wording():
    note = note_for(tonbo_like())
    for para in paragraphs(note):
        for part in para.parts:
            if part.text:
                assert not re.search(r"\d", PERIOD_NAMES.sub("", part.text)), part.text


def test_every_reference_resolves_down_to_facts_or_inputs():
    note = note_for(tonbo_like())
    used = {p.ref for para in paragraphs(note) for p in para.parts if p.ref}
    assert used and used <= set(note.refs)
    for ref in note.refs.values():
        if ref.kind == "FACT":
            assert ref.field and ref.version
        for i in ref.inputs:
            assert i.ref in note.refs
    assert note.stats.facts > 10 and note.stats.calcs > 5 and note.stats.inputs == len(INPUTS)


def test_summary_states_policy_capacity_and_flags_falls():
    note = note_for(tonbo_like())
    text = " ".join(text_of(note, p) for p in paragraphs(note))
    assert "The most the bank can be allotted within its limits is ₹38.00 crore" in text  # 50 - 12
    assert note.binding_rule == "group_industry_cap"
    assert "Profit after tax changed by −30.07% from FY25 to FY26" in text
    assert "made a loss in the period ended Jun-2026" in text
    assert "a fall to ₹665.00" in text  # 5% below 700


def test_unconfirmed_value_is_left_out_and_listed():
    amber = fld("price_band_lower", "665.00", unit="INR", confidence=Confidence.AMBER,
                status=ValidationStatus.NEEDS_REVIEW)
    note = note_for(tonbo_like(amber))
    text = " ".join(text_of(note, p) for p in paragraphs(note))
    assert "price band of" not in text
    assert any(i.startswith("Floor price: awaiting review") for i in note.open_items)
    assert all(r.field != "price_band_lower" for r in note.refs.values())


def test_capacity_unknown_without_exposure_book():
    inputs = {k: v for k, v in INPUTS.items() if k != "group_existing_exposure_crore"}
    note = note_for(tonbo_like(), inputs)
    assert note.max_allotment_crore is None
    assert any("cannot be worked out" in text_of(note, p) for p in paragraphs(note))


def test_capacity_is_zero_when_over_a_limit():
    w = build_working(IPO, tonbo_like())
    facts = replace(w.facts, bank_existing_shares=Decimal("600000"), group_existing_exposure_crore=Decimal("0"))
    cap = capacity(IPO, facts)
    assert cap.max_allotment_crore == 0 and cap.binding_rule == "bank_holding_lt_1pct"


def test_indian_grouping():
    assert indian(Decimal("57282100"), 0) == "5,72,82,100"
    assert indian(Decimal("-177.37"), 2) == "−177.37"
    assert indian(Decimal("4009.747"), 2) == "4,009.75"


def test_word_copy_tags_every_number_and_lists_sources():
    note = note_for(tonbo_like())
    doc = Document(io.BytesIO(build_note_docx(note)))
    headings = [p.text for p in doc.paragraphs if p.style.name.startswith("Heading")]
    assert "Appendix A: facts and where they were read" in headings
    assert "Appendix B: calculations" in headings
    body = "\n".join(p.text for p in doc.paragraphs)
    assert "F1" in body and "C1" in body
    appendix_a = doc.tables[-4] if len(doc.tables) >= 4 else doc.tables[0]
    assert any(c.text == "F1" for row in appendix_a.rows for c in row.cells)


def test_note_endpoint_and_word_export_are_audited(env):
    client = env[0]
    ipo = new_ipo(client)
    r = client.get(f"/api/ipos/{ipo}/note")
    assert r.status_code == 200
    assert "Approval: Draft: not submitted for approval" in r.json()["open_items"]
    r = client.post(f"/api/ipos/{ipo}/exports/note.docx")
    assert r.status_code == 200 and r.headers["X-CapCheck-Approval"] == "draft"
    events = client.get(f"/api/ipos/{ipo}/audit").json()
    assert events[0]["action"] == "note_exported" and events[0]["after"]["sha256"] == r.headers["X-Content-SHA256"]


def test_decision_lines_are_left_for_the_committee():
    note = note_for(tonbo_like())
    section = next(s for s in note.sections if s.id == "decision")
    rows = {r.label: r.cells[0].text for r in section.blocks[0].rows}
    assert rows["Prepared by (maker)"] == "not yet submitted"
    assert rows["Committee decision"] == "" and rows["Amount approved (₹ crore)"] == ""


def _point_texts(note):
    pts = next(s for s in note.sections if s.id == "points")
    return ["".join(p.text if p.text is not None else "{" + note.refs[p.ref].text + "}" for p in blk.parts)
            for blk in pts.blocks]


def test_offer_wholly_for_sale_is_flagged_with_its_calculation():
    pure = note_for(tonbo_like(fld("issued_capital_shares", "57282100", unit="count")))
    [point] = [t for t in _point_texts(pure) if "entirely an offer for sale" in t]
    assert point.startswith("No new shares are issued ({0 shares} added by the offer)") and "{21.25%}" in point
    assert pure.refs["C-new-shares"].formula == "shares after the offer − shares before the offer"
    fresh = note_for(tonbo_like(fld("issued_capital_shares", "50000000", unit="count")))
    assert not [t for t in _point_texts(fresh) if "offer for sale, so" in t]


def test_proposal_and_limits_sections():
    from capcheck.engine.allotment import LimitsBook, evaluate_limits, plan_allotment

    fields = tonbo_like(fld("qib_portion_pct", "50", unit="percent"),
                        fld("anchor_portion_pct_of_qib", "60", unit="percent"), fld("min_bid_lot", "21", unit="count"))
    w = build_working(IPO, fields)
    policy = load_policy()
    inputs = {**INPUTS, "application_crore": "500", "cost_of_funds_pct": "6.75", "days_blocked": "3",
              "limits_book": {"as_of": "2026-09-30", "net_worth_crore": "1000", "lines": [
                  {"id": "scrip", "name": "Single scrip", "kind": "internal", "basis": "net_worth", "pct": "10",
                   "current_exposure_crore": "0"}]}}
    plan = plan_allotment(IPO, w, policy.rules, application_crore=Decimal(500), times=None,
                          existing_shares=Decimal(0), days_blocked=Decimal(3), cost_of_funds_pct=Decimal("6.75"))
    limits = evaluate_limits(LimitsBook(**inputs["limits_book"]), Decimal(500), "mainboard")
    facts = replace(w.facts, proposed_allotment_crore=plan.largest_expected_allotment_crore)
    note = build_note(ipo_id=IPO, issuer="Example Imaging Limited", fields=fields, working=w,
                      policy_result=evaluate(IPO, facts, policy), policy=policy,
                      capacity=capacity(IPO, facts, policy), inputs=inputs, inputs_by="maker.1", inputs_version=1,
                      documents=[], approval=DRAFT, generated_by="maker.1", generated_at=datetime.now(UTC),
                      allotment=plan, limits=limits)
    ids = [s.id for s in note.sections]
    assert ids.index("proposal") < ids.index("limits") < ids.index("policy")
    proposal = next(s for s in note.sections if s.id == "proposal")
    tables = [b for b in proposal.blocks if not isinstance(b, Para)]
    assert [r.label for r in tables[1].rows] == ["25 times", "50 times", "75 times", "100 times"]
    assert note.refs["C-full_book-all"].text == "₹595.84 crore"
    assert note.refs["C-allot-25"].text == "₹20.00 crore"
    assert note.refs["C-sl-share"].text == "₹35.00"
    words = [text_of(note, p) for p in proposal.blocks if isinstance(p, Para)]
    assert any("within the full book" in t for t in words)
    assert note.refs["C-stat-limit"].text == "₹3.4369 crore"  # 30% of 11.45642 cr paid-up capital
    assert any("Statutory limit" in t and "within the limit" in t for t in words)
    assert note.refs["C-cost-of-funds"].text == "₹0.2774 crore"  # 500 x 6.75% x 3 / 365
    limit_rows = next(s for s in note.sections if s.id == "limits").blocks[0].rows
    assert limit_rows[0].cells[-1].text == "✕ Fail"  # 500 cr is more than 10% of 1,000 cr
    for para in paragraphs(note):  # still no number typed into the wording
        for part in para.parts:
            if part.text:
                assert not re.search(r"\d", PERIOD_NAMES.sub("", part.text)), part.text
    data = build_note_docx(note)
    text = "\n".join(c.text for t in Document(io.BytesIO(data)).tables for r in t.rows for c in r.cells)
    assert "Room after (₹ cr)" in text


def test_price_band_section_shows_both_ends():
    from capcheck.engine.band import build_band

    fields = tonbo_like()
    w = build_working(IPO, fields)
    policy = load_policy()
    note = build_note(ipo_id=IPO, issuer="Example Imaging Limited", fields=fields, working=w,
                      policy_result=evaluate(IPO, w.facts, policy), policy=policy,
                      capacity=capacity(IPO, w.facts, policy), inputs={}, inputs_by=None, inputs_version=0,
                      documents=[], approval=DRAFT, generated_by="maker.1", generated_at=datetime.now(UTC),
                      band=build_band(IPO, fields))
    ids = [s.id for s in note.sections]
    assert ids.index("offer") < ids.index("band") < ids.index("financials")
    assert note.refs["C-market_cap-all-floor"].text == "₹3,809.26 crore"
    assert note.refs["C-market_cap-all"].text == "₹4,009.75 crore"
    assert note.refs["C-band-change-market_cap-all"].text == "5.26%"
    assert note.refs["C-market_cap-all-floor"].label.endswith("at the lower band")
