"""The short committee note: what it says, and above all what it never shows."""

import io
import re
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

from docx import Document

from capcheck.domain.records import Confidence, ValidationStatus
from capcheck.engine.working import build_working
from capcheck.extract.risks import theme_of
from capcheck.note.assessment import TOPICS, Signal, assess, assessment_section, overall
from capcheck.note.builder import _Builder
from capcheck.note.committee import _drop, _sentences, build_committee_note, proper
from capcheck.note.committee_docx import build_committee_docx
from capcheck.note.model import Para, Table
from tests.helpers import new_ipo
from tests.test_note import note_for
from tests.test_working import IPO, fld, tonbo_like

RISKS = {"risk_01": "We have a history of negative cash flows from operating activities.",
         "risk_04": "A few customers contribute a significant portion of our revenue from operations.",
         "risk_09": "There are outstanding legal proceedings involving our Company and our Directors."}
BACKGROUND = re.compile(r"approv(?:ed|er)|checker|maker\.|"
                        r"verified|snapshot|\bsha\b|sha-?256|\bversion|\bRHP p|\bp\. ?\d|page \d|"
                        r"\d\d:\d\d|"
                        r"FACT|CALC|INPUT|AI TEXT|facts?\b.*\bcited", re.I)


def fields():
    return [*tonbo_like(), *[fld(k, "1", unit="text").model_copy(update={"value": v}) for k, v in RISKS.items()]]


def committee(fs=None, **kw):
    return note_for(fs if fs is not None else fields(), build=build_committee_note, **kw)


def words(note):
    """Everything a reader sees, as plain text."""
    out = []
    for s in note.sections:
        out.append(s.title)
        for b in s.blocks:
            if isinstance(b, Para):
                out.append(f"{b.heading or ''} " + "".join(note.refs[p.ref].text if p.ref else p.text for p in b.parts))
            else:
                out += [" | ".join(b.columns)] + [
                    " | ".join([r.label, *("" if c is None else note.refs[c.ref].text if c.ref else c.text
                                           for c in r.cells)]) for r in b.rows]
    return "\n".join(out)


def docx_words(note):
    doc = Document(io.BytesIO(build_committee_docx(note)))
    parts = [p.text for p in doc.paragraphs]
    parts += [c.text for t in doc.tables for r in t.rows for c in r.cells]
    sec = doc.sections[0]
    return "\n".join([*parts, *(p.text for p in sec.header.paragraphs), *(p.text for p in sec.footer.paragraphs)])


def test_nothing_from_the_background_reaches_the_reader():
    note = committee()
    for text in (words(note), docx_words(note)):
        assert not (m := BACKGROUND.search(text)), m
        assert not re.search(r"\b(?:recommend|buy|should invest|do not invest)\b", text, re.I)
    assert note.open_items == []


def test_every_number_still_traces_to_its_source():
    note = committee()
    for s in note.sections:
        for b in s.blocks:
            cells = b.parts if isinstance(b, Para) else [c for r in b.rows for c in r.cells if c is not None]
            assert all(c.ref in note.refs for c in cells if c.ref)
            if s.id != "policy":  # there the requirement is worded by the policy file itself
                fixed = " ".join(c.text or "" for c in cells if not c.ref)
                assert not re.search(r"\d", re.sub(r"FY\d\d|[A-Z][a-z]{2}[ -]\d{4}", "", fixed)), fixed
    assert all(i.ref is None or i.ref in note.refs for r in note.refs.values() for i in r.inputs)


def test_strengths_and_red_flags_come_first_with_reasons():
    note = committee()
    ids = [s.id for s in note.sections]
    assert ids[0] == "summary" and ids.index("flags") < ids.index("issue") and ids[-1] == "decision"
    flags = words(SimpleNamespace(sections=[s for s in note.sections if s.id == "flags"], refs=note.refs))
    assert "Profit after tax fell 30.1% in FY26" in flags and "made a loss in the period ended Jun 2026" in flags
    view = next(b for b in note.sections[0].blocks if isinstance(b, Para) and (b.heading or "").startswith("Overall"))
    assert view.heading in ("Overall view: Favourable", "Overall view: Mixed", "Overall view: Needs caution",
                            "Overall view: Price not assessed yet")


def test_key_risks_are_the_company_s_own_words_under_a_plain_name():
    note = committee()
    risks = next(s for s in note.sections if s.id == "risks")
    assert [b.heading for b in risks.blocks] == ["Negative cash flow", "Dependence on a few customers",
                                                 "Outstanding litigation"]
    shown = [note.refs[p.ref].text for b in risks.blocks for p in b.parts if p.ref]
    assert shown == list(RISKS.values())


def test_an_unverified_value_is_left_out():
    amber = fld("price_band_lower", "665.00", unit="INR", confidence=Confidence.AMBER,
                status=ValidationStatus.NEEDS_REVIEW)
    note = committee(tonbo_like(amber))
    assert "665" not in "".join(r.text for r in note.refs.values() if r.field == "price_band_lower")
    assert "price band of" not in words(note)


def test_money_is_shown_in_crore():
    note = committee()
    table = next(b for s in note.sections if s.id == "financials" for b in s.blocks if isinstance(b, Table))
    pat = next(r for r in table.rows if r.label.startswith("Profit after tax"))
    shown = [note.refs[c.ref] for c in pat.cells if c and c.ref]
    assert shown and all(r.unit == "INR crore" for r in shown)
    source = note.refs[shown[0].inputs[0].ref]
    printed, crore = (Decimal(x.replace(",", "").replace("−", "-")) for x in (source.display, shown[0].display))
    assert crore == (printed / 10).quantize(crore)  # printed in million


def test_text_is_cut_at_a_sentence_and_loses_home_addresses():
    long = "We make cameras. " + "They are sold widely in many markets. " * 20
    assert _sentences(long, 100).endswith(".") and len(_sentences(long, 100)) <= 100
    who = "A. Kumar, aged 44 years, is the Managing Director. His permanent residence is at 12, Main Road, Pune."
    assert _drop(who) == "A. Kumar, aged 44 years, is the Managing Director."
    assert "[●]" not in _drop("The issue is of 100 shares. It aggregates to ₹[●] million.")


def test_names_printed_in_capitals_are_readable():
    assert proper("SBI INFRASTRUCTURE FUND") == "SBI Infrastructure Fund"
    assert proper("WHITEOAK CAPITAL EQUITY FUND II") == "Whiteoak Capital Equity Fund II"
    assert proper("Nippon Life India") == "Nippon Life India"


def test_risk_themes_do_not_guess():
    assert theme_of("Our corporate records for past years are not traceable.") is None or \
        theme_of("Our corporate records for past years are not traceable.").id != "litigation"
    assert theme_of("There is outstanding litigation against our Company.").id == "litigation"


def test_the_short_note_through_the_api(env):
    client, repo, audit, _ = env
    ipo_id = new_ipo(client)
    repo.add_fields([f.model_copy(update={"ipo_id": UUID(ipo_id)}) for f in fields()], reason="test seed")
    note = client.get(f"/api/ipos/{ipo_id}/note/committee")
    assert note.status_code == 200 and note.json()["sections"][0]["id"] == "summary"
    r = client.post(f"/api/ipos/{ipo_id}/exports/committee-note.docx")
    assert r.status_code == 200 and "_Committee_Note_" in r.headers["content-disposition"]
    old = client.post(f"/api/ipos/{ipo_id}/exports/note.docx")
    assert old.status_code == 200 and "_Evidence_File_" in old.headers["content-disposition"]
    log = client.get(f"/api/ipos/{ipo_id}/audit").json()
    assert {"committee_note_exported", "note_exported"} <= {e["action"] for e in log}


def test_no_favourable_view_before_the_price_is_known():
    from capcheck.note.model import Para, Part
    para = Para(labels=[], parts=[Part(text="x")])
    good = [Signal("Growth", "strength", para)] * 4
    assert overall(good)[0] == "Price not assessed yet"
    assert overall([*good, Signal("Valuation", "neutral", para)])[0] == "Favourable"


def test_a_peer_in_the_same_business_is_not_litigation():
    from capcheck.extract.risks import theme_of
    peer = theme_of("Our Company does not have any similar and comparable listed peer "
                    "which is involved in same line of business.")
    assert peer is None or peer.id != "litigation"
    assert theme_of("Our Company is involved in certain income tax proceedings.").id == "litigation"
    assert theme_of("Our Company is party to certain legal proceedings.").id == "litigation"


def test_an_abbreviation_keeps_its_capitals_inside_a_sentence():
    from capcheck.note.committee import _mid_sentence
    assert _mid_sentence("NAV per share") == "NAV per share"
    assert _mid_sentence("Total equity (net worth)") == "total equity (net worth)"


def _with_cash(cash, pat="50.88"):
    kept = [f for f in fields() if f.field != "risk_01"]
    return [*kept, fld("cash_from_operations", cash, period="FY26", unit="INR million")]


def _signals(fs):
    b = _Builder(fs)
    return b, assess(b, build_working(IPO, fs), None, None, SimpleNamespace(tests=[]))


def test_cash_from_operations_is_read_beside_the_profit():
    for cash, rating, words_ in (("-10", "red_flag", "used cash"), ("9000", "strength", "more than the profit"),
                                 ("1", "red_flag", "Less than half")):
        _, signals = _signals(_with_cash(cash))
        s = next(s for s in signals if s.area == "Cash flow")
        assert s.rating == rating and words_ in s.para.parts[0].text and s.evidence


def test_every_topic_says_why_it_matters_what_it_rests_on_and_its_limits():
    b, signals = _signals(fields())
    section = assessment_section(b, signals)
    text = "\n".join("".join(p.text or f"<{b.refs[p.ref].kind}>" for p in x.parts) for x in section.blocks)
    assert [x.heading for x in section.blocks if x.heading] == list(TOPICS)
    assert len(TOPICS) == 17 and "Not assessed" in text
    for s in signals:
        assert TOPICS[s.area].why in text and TOPICS[s.area].limit in text
        assert s.evidence or any(p.ref for p in s.para.parts) or s.area == "Policy", s  # nothing without evidence
    assert "A few customers bring in much of the revenue. Evidence: <FACT>" in text


def test_what_every_company_reports_is_never_counted_against_it():
    _, signals = _signals(fields())
    assert next(s for s in signals if s.area == "Customers and suppliers").rating == "neutral"
    note = committee()
    shown = words(SimpleNamespace(sections=[s for s in note.sections if s.id in ("flags", "strengths", "neutral")],
                                  refs=note.refs))
    assert "Customers and suppliers" not in shown  # it is under Key risks, in the company's own words


def test_an_older_year_is_never_rated_as_the_latest():
    """FY26 profit still waits for a person: the fall in FY25 must not be shown as today's news."""
    from capcheck.note import assessment as a
    from capcheck.note.committee import _plain
    b = SimpleNamespace(all_fields=[SimpleNamespace(field="revenue_from_operations", period="FY26"),
                                    SimpleNamespace(field="pat", period="FY25")])
    assert a._latest_year(b) == "FY26"
    old = SimpleNamespace(metric="pat_growth", period="FY24-FY25", result=Decimal(-50))
    assert a._growth(b, SimpleNamespace(metrics=[old])) == []
    assert _plain("one of the fastest-growing11 companies.") == "one of the fastest-growing companies."
    assert _plain("We depend on a few suppliers for most purchases. Any disruption in supplies,") == (
        "We depend on a few suppliers for most purchases.")


def test_text_from_the_rhp_is_tidied_without_changing_its_meaning():
    from capcheck.note.committee import _plain
    first = "We are the largest flexible workspace company in India by the number of centres."
    assert _plain(f"{first} We have 105,258 total seats1 and area1 of 5.33 million sq.") == first  # cut at "sq. ft."
    assert _plain("It has many seats1 and area1 in cities.") == "It has many seats and area in cities."
    assert _plain("Work on phase2 and unit1 has begun.") == "Work on phase2 and unit1 has begun."
    assert _drop("He is our Promoter. For the complete profile of our Promoter, see it.") == "He is our Promoter."
    name = proper("SANTOSH RAVESHIA AND F.I.L.A. - FABBRICA ITALIANA LAPIS ed AFFINI S.p.A.")
    assert name.startswith("Santosh Raveshia and F.I.L.A. - Fabbrica Italiana")
    assert proper("Mr. Ankit Kumar") == "Mr. Ankit Kumar"


def test_a_regional_risk_is_not_called_a_product_risk():
    regional = ("Our business operations are concentrated in certain geographical regions and we generate a major "
                "portion of turnover from these regions. This could have an adverse impact on our revenue.")
    assert theme_of(regional).id == "geography"
    exports = ("A portion of our revenue is derived from our growing export operations that are concentrated in select "
               "overseas markets.")
    assert theme_of(exports).id == "geography"


def test_success_and_export_words_alone_do_not_pick_a_label():
    taste = "Our success depends on our ability to promptly identify and respond to changing consumer preferences."
    people = "Our success depends in large part upon our qualified personnel and our ability to retain them."
    group = "We are dependent on the FILA Group for our business operations and in particular for our export sales."
    assert theme_of(taste) is None
    assert theme_of(people).id == "people"
    assert theme_of(group) is None or theme_of(group).id != "geography"
    assert theme_of("A majority of our revenues is derived from the sale of thermal cores.").id == "product"
