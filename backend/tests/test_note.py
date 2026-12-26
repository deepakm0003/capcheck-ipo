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
PERIOD_NAMES = re.compile(r"\b(?:FY\d{2}|[A-Z][a-z]{2}[ -]\d{4})\b")


def note_for(fields, inputs=INPUTS, build=build_note):
    w = build_working(IPO, fields)
    policy = load_policy()
    facts = replace(w.facts, **{k: (v if k in ("rating", "rating_outlook") else Decimal(v))
                                for k, v in inputs.items() if hasattr(w.facts, k)})
    return build(ipo_id=IPO, issuer="Example Imaging Limited", fields=fields, working=w,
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
    rows = {r.label: r.cells[0].text for r in section.blocks[-1].rows}
    assert list(rows) == ["Proposed by", "Checked by", "Submitted for approval", "Approved by",
                          "Amount approved (₹ crore)", "Conditions"]
    assert rows["Proposed by"] == "not yet submitted" and rows["Checked by"] == "awaiting a checker"
    assert rows["Approved by"] == "" and rows["Amount approved (₹ crore)"] == ""
    words = " ".join(text_of(note, p) for p in section.blocks if isinstance(p, Para))
    assert "makes no recommendation" in words
    assert not re.search(r"\b(?:recommended?|invest|buy|sell|attractive|RBI-compliant)\b", words, re.I)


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
    assert ids.index("limits") < ids.index("proposal") < ids.index("policy")
    proposal = next(s for s in note.sections if s.id == "proposal")
    tables = [b for b in proposal.blocks if not isinstance(b, Para)]
    assert [r.label for r in tables[2].rows] == ["25 times", "50 times", "75 times", "100 times"]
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



def test_portfolio_holdings_and_the_analysts_rationale():
    book = {"as_of": "2026-09-30", "capital_and_reserves_crore": "5000", "lines": [
        {"id": "dcme", "name": "Direct capital market exposure", "kind": "regulatory",
         "basis": "capital_and_reserves", "pct": "20", "current_exposure_crore": "130.50"}],
        "holdings": [{"group": "existing_equity", "name": "Company A", "amount_crore": "10.25"},
                     {"group": "existing_equity", "name": "Company B", "amount_crore": "0.25"},
                     {"group": "mainboard_ipo", "name": "Company C", "amount_crore": "120"}],
        "holdings_reconcile": {"dcme": "total"}}
    rationale = "Proposed by the analyst: apply up to the amount above, for the reasons in sections 3 and 4."
    note = note_for(tonbo_like(), inputs={**INPUTS, "limits_book": book, "analyst_rationale": rationale})
    limits = next(s for s in note.sections if s.id == "limits")
    table = next(b for b in limits.blocks if isinstance(b, Table) and b.columns[0] == "Portfolio exposure")
    labels = [r.label.strip() for r in table.rows]
    assert labels == ["Existing equity", "Company A", "Company B", "Main board IPOs", "Company C", "SME IPOs", "Total"]
    assert note.refs["C-hold-existing_equity"].text == "₹10.50 crore"
    assert note.refs["C-hold-sme_ipo"].text == "₹0.00 crore"
    assert note.refs["C-hold-total"].text == "₹130.50 crore"
    assert note.refs["I-hold-0"].kind == "INPUT" and note.refs["I-hold-0"].entered_by == "maker.1"
    words = [text_of(note, p) for p in limits.blocks if isinstance(p, Para)]
    assert words == ["The positions add up to ₹130.50 crore, the current exposure the limits book states for "
                     "Direct capital market exposure."]
    decision = next(s for s in note.sections if s.id == "decision")
    para = next(p for p in decision.blocks if isinstance(p, Para) and p.heading and "rationale" in p.heading)
    assert para.labels == ["INPUT"] and text_of(note, para) == rationale
    # a total that differs from the book's stated exposure is flagged with both figures cited
    book["lines"][0]["current_exposure_crore"] = "140"
    book["lines"].append({"id": "board", "name": "Main board total", "kind": "internal", "basis":
                          "capital_and_reserves", "pct": "15", "current_exposure_crore": "120"})
    book["holdings_reconcile"]["board"] = "mainboard_ipo"
    note = note_for(tonbo_like(), inputs={**INPUTS, "limits_book": book})
    limits = next(s for s in note.sections if s.id == "limits")
    flag, ok = [p for p in limits.blocks if isinstance(p, Para)]
    assert flag.tone == "flag" and "reconcile" in text_of(note, flag) and "₹140 crore" in text_of(note, flag)
    assert ok.tone == "ok" and text_of(note, ok).startswith("The main board IPO positions add up to ₹120.00 crore")
    decision = next(s for s in note.sections if s.id == "decision")
    missing = next(p for p in decision.blocks if isinstance(p, Para) and p.heading and "rationale" in p.heading)
    assert missing.tone == "flag" and "never drafts it" in text_of(note, missing)
    for para in paragraphs(note):
        for part in para.parts:
            if part.text:
                assert not re.search(r"\d", PERIOD_NAMES.sub("", part.text)), part.text
    data = build_note_docx(note)
    text = "\n".join(c.text for t in Document(io.BytesIO(data)).tables for r in t.rows for c in r.cells)
    assert "Portfolio exposure" in text and "Company C" in text


# --- the bank's format ---------------------------------------------------------------------

from uuid import uuid4  # noqa: E402

from capcheck.domain.records import ExtractedField, SourceRef  # noqa: E402
from capcheck.llm.background import material_digest, material_for  # noqa: E402
from capcheck.note.model import Table  # noqa: E402

DOC = uuid4()


def txt(name, value, page, *, unit="text", confidence=Confidence.GREEN, created_by="system", checks=()):
    status = ValidationStatus.VERIFIED if confidence is Confidence.GREEN else ValidationStatus.NEEDS_REVIEW
    return ExtractedField(ipo_id=IPO, field=name, value=value, unit=unit, confidence=confidence, status=status,
                          created_by=created_by, checks_passed=tuple(checks),
                          source=SourceRef(document_id=DOC, file_name="rhp.pdf", page=page, quote=value[:200]))


def bank_fields(*extra):
    """Issuer facts, passages, people and share capital, as the extractor reads them."""
    overview = ("We design and build thermal imaging systems for defence and industrial customers. Our products "
                "are sold in India and abroad, and we operate from two facilities in Bengaluru. We believe our "
                "engineering depth sets us apart from other suppliers.")
    rows = [
        txt("incorporation_date", "2003-12-18", 295, unit="date"), txt("promoters", "ANIL KUMAR AND BINA SHAH", 1),
        txt("registered_office", "No. 12, Industrial Area, Bengaluru 560 100, Karnataka, India", 101),
        txt("corporate_office", "Unit 4, Tech Park, Bengaluru 560 100, Karnataka, India", 101),
        txt("offer_open_date", "2026-10-15", 1, unit="date"), txt("offer_close_date", "2026-10-17", 1, unit="date"),
        txt("brlm_1", "Alpha Capital Limited", 102), txt("brlm_2", "Beta Securities Limited", 102,
                                                         confidence=Confidence.AMBER),
        txt("registrar", "KFin Technologies Limited", 105),
        txt("listing_exchanges", "BSE Limited and National Stock Exchange of India Limited", 1),
        txt("designated_stock_exchange", "NSE", 1), txt("tentative_listing_date", "2026-10-23", 478, unit="date"),
        txt("passage_overview", overview, 251), txt("passage_objects", "The objects of the Offer are to achieve "
                                                    "the benefits of listing. The company receives no proceeds.", 139),
        txt("passage_history", "Our Company was originally incorporated as a private limited company.", 295),
        txt("passage_strengths", "We believe the following strengths set us apart.", 258),
        txt("strength_01", "Leading position in a growing market", 258),
        txt("strength_02", "Experienced management team", 259),
        txt("promoter_01_name", "Anil Kumar", 323),
        txt("promoter_01_profile", "Anil Kumar, aged 50 years, is the Managing Director of our Company.", 323),
        txt("director_01_name", "Anil Kumar", 307), txt("director_01_designation", "Managing Director", 307),
        txt("director_01_din", "01234567", 305),
        txt("director_01_profile", "Anil Kumar is the Managing Director of our Company. He holds a degree.", 307),
        fld("issued_capital_shares", "57282100", unit="count"),
        fld("paid_up_capital_pre_offer", "114564200.00", unit="INR"),
        fld("paid_up_capital_post_offer", "114564200.00", unit="INR"),
        fld("promoters_shares_pre", "9982600", unit="count"), fld("promoters_pct_pre", "17.43", unit="percent"),
        fld("promoter_group_shares_pre", "10642300", unit="count"),
        fld("promoter_group_pct_pre", "18.57", unit="percent"),
        fld("public_shares_pre", "44735100", unit="count"), fld("public_pct_pre", "78.10", unit="percent"),
        fld("employee_trust_shares_pre", "1904700", unit="count"),
        fld("qib_portion_pct", "50", unit="percent"), fld("anchor_portion_pct_of_qib", "60", unit="percent"),
        fld("min_bid_lot", "21", unit="count"),
    ]
    return tonbo_like(*rows, *extra)


def ai_text(fields, topic, text, *, stale=False):
    material = material_for(fields, topic)
    digest = "stale" if stale else material_digest(material)
    return txt(f"ai_text_{topic}", text, material[0].source.page, confidence=Confidence.AMBER, created_by="ai:m",
               checks=("number guard: no figure", f"material: {digest}"))


BANK_INPUTS = {**INPUTS, "sector_industry": "Defence electronics", "expected_listing_premium": "40",
               "tentative_listing_date": "2026-10-23", "rbi_defaulter_check": "not on the list",
               "rbi_defaulter_checked_on": "2026-12-10", "application_crore": "500", "days_blocked": "3",
               "cost_of_funds_pct": "6.75"}


def bank_note(fields=None, inputs=BANK_INPUTS):
    from capcheck.engine.allotment import plan_allotment

    fields = bank_fields() if fields is None else fields
    w = build_working(IPO, fields)
    policy = load_policy()
    plan = plan_allotment(IPO, w, policy.rules, application_crore=Decimal(500), times=None, existing_shares=Decimal(0),
                          days_blocked=Decimal(3), cost_of_funds_pct=Decimal("6.75"))
    facts = replace(w.facts, **{k: (v if k in ("rating", "rating_outlook") else Decimal(v))
                                for k, v in INPUTS.items() if k != "proposed_allotment_crore"},
                    proposed_allotment_crore=plan.largest_expected_allotment_crore)
    return build_note(ipo_id=IPO, issuer="Example Imaging Limited", fields=fields, working=w,
                      policy_result=evaluate(IPO, facts, policy), policy=policy,
                      capacity=capacity(IPO, facts, policy), inputs=inputs, inputs_by="maker.1", inputs_version=1,
                      documents=[], approval=DRAFT, generated_by="maker.1", generated_at=datetime(2026, 12, 14, 9, 0,
                                                                                                tzinfo=UTC),
                      allotment=plan)


def cells_of(note, section_id, block=0):
    sec = next(s for s in note.sections if s.id == section_id)
    table = [b for b in sec.blocks if isinstance(b, Table)][block]
    out = {}
    for r in table.rows:
        out[r.label] = [None if c is None else (note.refs[c.ref].display if c.ref else c.text) for c in r.cells]
    return out


def test_sections_follow_the_banks_order():
    note = bank_note()
    assert [s.id for s in note.sections] == [
        "header", "summary", "background", "points", "limits", "proposal", "policy", "deviation", "decision",
        "annex_directors", "annex_capital", "annex_holding", "annex_pe", "offer", "assessment", "financials"]
    header = cells_of(note, "header")
    assert header["Date"] == ["14 December 2026"] and header["To"] == ["Investment committee"]
    assert header["From"] == ["maker.1"] and "Example Imaging Limited" in header["Subject"][0]


def test_executive_summary_rows_are_facts_inputs_or_blank():
    note = bank_note()
    rows = cells_of(note, "summary")
    assert rows["Issuer"] == ["Example Imaging Limited"]
    assert rows["Sector / industry"] == ["Defence electronics"]
    assert rows["Date of incorporation"] == ["18 December 2003"]
    assert rows["Business"] == ["We design and build thermal imaging systems for defence and industrial customers. …"]
    assert rows["Promoters"] == ["ANIL KUMAR AND BINA SHAH"] and rows["Registered office"][0].startswith("No. 12")
    assert rows["Present issue: shares offered for sale"] == ["1,21,74,046"]
    assert rows["Present issue: cap price (₹)"] == ["700.00"] and rows["EPS, diluted, FY26 (₹)"] == ["8.88"]
    assert rows["P/E ratio at the cap price (x)"] == ["78.83"]
    assert rows["Date of issue opening"] == ["15 October 2026"] and rows["Date of issue closing"] == ["17 October 2026"]
    assert rows["Lead managers / book runners"] == ["Alpha Capital Limited"]
    assert rows["Lead managers / book runners (second)"] == ["Beta Securities Limited"]  # cited, marked AMBER
    assert rows["Underwritten by"] == [None]  # [●] in the RHP: blank, never guessed
    assert rows["Listing proposed"] == ["BSE Limited and National Stock Exchange of India Limited"]
    assert rows["Objects of the issue"][0].startswith("The objects of the Offer")
    second = next(r for r in note.refs.values() if r.field == "brlm_2")
    assert second.confidence == "AMBER" and second.source.page == 102
    assert "Underwriters" not in [r.label for r in note.refs.values()]


def test_background_uses_the_passages_as_printed_when_there_is_no_ai_text():
    note = bank_note()
    bg = next(s for s in note.sections if s.id == "background")
    headings = [b.heading for b in bg.blocks if b.heading]
    assert headings == ["Promoter background", "Business background", "Business overview", "Competitive strengths"]
    assert all(b.labels == ["FACT"] for b in bg.blocks)
    strengths = [b for b in bg.blocks if b.parts[0].text == "As the RHP names them: "][0]
    assert [note.refs[p.ref].text for p in strengths.parts if p.ref] == ["Leading position in a growing market",
                                                                        "Experienced management team"]
    assert note.stats.ai_texts == 0


def test_background_shows_ai_text_labelled_and_citing_its_passages():
    fields = bank_fields()
    prose = "The company designs thermal imaging systems and says its engineering depth sets it apart."
    fields = [*fields, ai_text(fields, "overview", prose),
              ai_text(fields, "strengths", "The RHP names a leading position and an experienced team.", stale=True)]
    note = bank_note(fields)
    bg = next(s for s in note.sections if s.id == "background")
    overview = next(b for b in bg.blocks if b.heading == "Business overview")
    assert overview.labels == ["AI TEXT"] and note.refs[overview.parts[0].ref].text == prose
    ref = note.refs[overview.parts[0].ref]
    assert ref.kind == "AI TEXT" and ref.source.page == 251 and ref.entered_by == "ai:m"
    assert [i.name for i in ref.inputs] == ["Business overview, as printed"]
    assert note.refs[ref.inputs[0].ref].kind == "FACT"
    # stale AI text is flagged and the passages shown instead
    strengths = [b for b in bg.blocks if b.heading == "Competitive strengths"][0]
    assert strengths.tone == "flag" and "out of date" in strengths.parts[0].text
    assert any(b.labels == ["FACT"] and note.refs[b.parts[0].ref].field == "passage_strengths" for b in bg.blocks)
    assert note.stats.ai_texts == 1
    assert "AI text: business overview: written by a model, awaiting a person's review" in note.open_items
    for para in paragraphs(note):  # AI text is a reference, never typed wording
        for part in para.parts:
            if part.text:
                assert not re.search(r"\d", PERIOD_NAMES.sub("", part.text)), part.text


def test_proposal_rows_in_the_banks_order_with_the_analysts_premium():
    note = bank_note()
    rows = cells_of(note, "proposal")
    assert list(rows) == [
        "Amount reserved under QIB (₹ crore, at the cap price)", "Present investment proposal (₹ crore)",
        "Amount to be blocked (₹ crore)", "Number of days blocked (issue close to refund)",
        "Tentative listing date (RHP indicative timetable)", "Tentative listing date (analyst)",
        "Expected oversubscription under QIB (lowest scenario)", "Expected allotment at that multiple (₹ crore)",
        "Expected listing premium per share (₹, analyst's figure)", "Stop-loss limit per share (₹, at the cap price)"]
    assert rows["Amount reserved under QIB (₹ crore, at the cap price)"] == ["425.60"]  # 6,080,023 × 700 / 1e7
    assert note.refs["C-qib-amount"].formula == "QIB portion (shares) × cap price ÷ 1 crore"
    assert rows["Present investment proposal (₹ crore)"] == ["500"]
    assert rows["Number of days blocked (issue close to refund)"] == ["3"]
    assert rows["Tentative listing date (RHP indicative timetable)"] == ["23 October 2026"]
    assert rows["Expected oversubscription under QIB (lowest scenario)"] == ["25"]
    assert rows["Expected allotment at that multiple (₹ crore)"] == ["20.00"]
    assert rows["Expected listing premium per share (₹, analyst's figure)"] == ["40"]
    assert rows["Stop-loss limit per share (₹, at the cap price)"] == ["35.00"]
    premium = note.refs["I-expected_listing_premium"]
    assert premium.kind == "INPUT" and premium.entered_by == "maker.1"


def test_policy_guidelines_table_maps_the_rules_and_the_manual_rbi_check():
    note = bank_note()
    rows = cells_of(note, "policy")
    assert list(rows) == ["Issuer long-term rating", "Post-issue market cap", "Profitability",
                          "Maximum allotment (amount)", "Maximum holding", "Free float", "Stop-loss",
                          "RBI defaulter list (manual check)"]
    assert rows["Issuer long-term rating"][:3] == ["BBB- / Stable (clause 3, p. 5)", "CRISIL A", "✓ Pass"]
    assert rows["Post-issue market cap"][1:3] == ["4,009.75", "✓ Pass"]
    assert rows["Free float"][1:3] == ["35", "✓ Pass"]
    assert rows["RBI defaulter list (manual check)"][1:3] == ["not on the list", "✓ Pass"]
    unchecked = bank_note(inputs={k: v for k, v in BANK_INPUTS.items() if not k.startswith("rbi_")})
    assert cells_of(unchecked, "policy")["RBI defaulter list (manual check)"][1:3] == ["not yet checked",
                                                                                      "? Input needed"]


def test_deviation_and_decision_paragraphs_are_written_from_the_checks():
    note = bank_note()
    dev = next(s for s in note.sections if s.id == "deviation")
    words = [text_of(note, p) for p in dev.blocks]
    assert words[0].startswith("No deviation from the investment policy guidelines")
    assert any("Banking Regulation Act" in t for t in words)
    dec = next(s for s in note.sections if s.id == "decision")
    first = text_of(note, dec.blocks[0])
    assert first.startswith("For the committee's decision.") and "makes no recommendation" in first
    assert any(text_of(note, p).startswith("Credit rating: ✓ Pass") for p in dec.blocks if isinstance(p, Para))


def test_annexure_directors_capital_holding_and_pe():
    note = bank_note()
    directors = next(s for s in note.sections if s.id == "annex_directors")
    assert text_of(note, directors.blocks[0]).startswith("Anil Kumar, Managing Director (DIN 01234567). Anil Kumar is")
    capital = cells_of(note, "annex_capital")
    assert capital["Equity shares"] == ["5,72,82,100", "5,72,82,100"]
    assert capital["Paid-up share capital (₹ crore)"] == ["11.4564", "11.4564"]
    assert capital["Paid-up share capital as printed (₹)"] == ["11,45,64,200.00", "11,45,64,200.00"]
    holding = cells_of(note, "annex_holding")
    assert holding["Promoters"] == ["99,82,600", "17.43", None, None]
    assert holding["Public"] == ["4,47,35,100", "78.10", None, None]
    assert holding["Employee trust"][0] == "19,04,700"
    pe = cells_of(note, "annex_pe")
    assert pe["Post-issue P/E at the cap price (x)"] == ["78.83"] and pe["Cap price (₹)"] == ["700.00"]
    assert pe["P/E at the cap price as printed (x)"] == ["78.83"]


def test_word_copy_follows_the_order_and_lists_ai_text_sources():
    fields = bank_fields()
    fields = [*fields, ai_text(fields, "overview", "The company designs thermal imaging systems, the RHP says.")]
    note = bank_note(fields)
    doc = Document(io.BytesIO(build_note_docx(note)))
    headings = [p.text for p in doc.paragraphs if p.style.name.startswith("Heading")]
    order = [s.title for s in note.sections]
    assert [h for h in headings if h in order] == order
    assert "Appendix D: AI-written text and the passages it summarises" in headings
    body = "\n".join(p.text for p in doc.paragraphs)
    assert "A1" in body and "Business overview" in body
    appendix_d = next(t for t in doc.tables if t.rows[0].cells[0].text == "Tag" and "Pages" in t.rows[0].cells[4].text)
    assert [c.text for c in appendix_d.rows[1].cells][:3] == ["A1", "AI text: business overview", "ai:m"]
    assert appendix_d.rows[1].cells[4].text == "251"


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
