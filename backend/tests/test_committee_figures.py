"""The committee note's number tables: each figure is recomputed here by hand, and a figure with a
missing or unsettled input is left out."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from capcheck.domain.records import Basis, Confidence, ValidationStatus
from capcheck.engine.working import build_working
from capcheck.note.builder import _Builder
from capcheck.note.committee import _Note
from capcheck.note.figures import Figures, exchanges, pairs
from capcheck.note.model import Table
from tests.test_committee import committee, fields, words
from tests.test_note import IPO, fld


def money(name, value, period, **kw):
    return fld(name, value, period=period, unit="INR million", **kw)


ACCOUNTS = [
    money("revenue_from_operations", "4000", "FY25"), money("revenue_from_operations", "3000", "FY26"),
    money("pat", "700", "FY25"), money("pat", "500", "FY26"), money("pat", "-170", "Jun-2026"),
    money("revenue_from_operations", "360", "Jun-2026"),
    money("profit_before_tax", "700", "FY26"), money("finance_costs", "100", "FY26"),
    money("ebitda_reported", "1000", "FY26"), money("cash_from_operations", "-1300", "FY25"),
    money("cash_from_operations", "-600", "FY26"), money("order_book", "1500", "Jun-2026"),
    money("long_term_borrowings", "100", "FY25"), money("short_term_borrowings", "200", "FY25"),
    money("cash_and_bank_balances", "1000", "FY25"), money("long_term_borrowings", "0", "FY26"),
    money("short_term_borrowings", "1100", "FY26"), money("cash_and_bank_balances", "160", "FY26"),
]


def figures(fs, periods=("FY25", "FY26", "Jun-2026")):
    b = _Builder(fs)
    w = build_working(IPO, fs)
    return b, Figures(_Note(b), w, None, periods)


def shown(b, rid):
    return None if rid is None else b.refs[rid].text


def said(b, paras):
    return ["".join(b.refs[p.ref].text if p.ref else p.text for p in x.parts) for x in paras]


def test_ratios_match_a_hand_calculation_and_keep_their_inputs():
    b, f = figures(ACCOUNTS)
    assert shown(b, f.debt("FY26")) == "₹110.00 crore"
    assert shown(b, f.net_debt("FY25")) == "−₹70.00 crore"  # 30 owed, 100 in hand
    assert shown(b, f.interest_cover("FY26")) == "8.0x"  # (70 + 10) / 10
    assert shown(b, f.cash_conversion("FY26")) == "−60.0%"
    assert shown(b, f.order_cover("Jun-2026", "FY26")) == "0.50x"
    assert all(i.ref in b.refs for i in b.refs[f.interest_cover("FY26")].inputs)


def test_a_ratio_with_a_missing_or_unsettled_input_is_left_out():
    amber = money("finance_costs", "100", "FY26", confidence=Confidence.AMBER, status=ValidationStatus.NEEDS_REVIEW)
    b, f = figures([x for x in ACCOUNTS if x.field != "finance_costs"] + [amber])
    assert f.interest_cover("FY26") is None and f.interest_cover("FY25") is None
    assert f.debt("Jun-2026") is None and f.net_debt("Jun-2026") is None


def test_the_accounts_are_read_in_words_with_the_right_direction():
    b, f = figures(ACCOUNTS)
    text = said(b, f.reading())
    assert "In the part year to Jun 2026 revenue was ₹36.00 crore, with a loss of ₹17.00 crore." in text
    assert "Across FY25 to FY26, operations used ₹190.00 crore of cash against total profit of ₹120.00 crore." in text
    assert any("borrowings rose from ₹30.00 crore to ₹110.00 crore and cash fell from ₹100.00 crore" in t for t in text)
    assert any("order book was ₹150.00 crore at Jun 2026, or 0.50x the revenue of FY26" in t for t in text)


def test_years_on_a_different_basis_are_never_added_together():
    fs = [x.model_copy(update={"basis": Basis.STANDALONE if x.period == "FY25" else Basis.CONSOLIDATED})
          for x in ACCOUNTS]
    b, f = figures(fs)
    text = " ".join(said(b, f.reading()))
    assert "Across" not in text and "FY25" not in text


def shares(name, value):
    return fld(name, value, unit="shares")


def test_the_issue_is_divided_only_when_the_parts_add_up():
    parts = [("anchor_shares_allocated", "300"), ("qib_shares_net_of_anchor", "200"), ("nii_shares", "150"),
             ("retail_shares", "350")]
    base = [shares("offer_for_sale_shares", "1000"), shares("fresh_issue_shares", "0"),
            shares("employee_reservation_shares", "0"), fld("price_band_upper", "700", unit="INR"),
            fld("qib_portion_pct", "50", unit="percent")]
    b, f = figures([*base, *[shares(*p) for p in parts]])
    t = f.division(b.fact("price_band_upper"))
    assert [r.label for r in t.rows][-1] == "Total" and b.refs[t.rows[0].cells[2].ref].display == "30.0"
    b, f = figures([*base, *[shares(*p) for p in parts[:2]], shares("nii_shares", "149"),
                    shares("retail_shares", "350")])
    t = f.division(b.fact("price_band_upper"))
    assert t is None  # one share short, and not every class has a printed percentage


def test_the_price_check_is_peer_multiple_times_earnings():
    multiples = ((1, "40"), (2, "80"), (3, "100"))
    b, _ = figures([fld("eps_diluted", "10", period="FY26", unit="INR"), fld("price_band_upper", "700", unit="INR"),
                    *[fld(f"peer_0{i}_pe", p, unit="x") for i, p in multiples]])
    peer = [SimpleNamespace(index=i, pe=SimpleNamespace(value=p, usable=True)) for i, p in multiples]
    from capcheck.engine.metrics import calculate
    median = calculate(ipo_id=IPO, metric="peer_median_pe", unit="x", formula="median", inputs={},
                       fn=lambda v: Decimal(80))
    v = SimpleNamespace(latest_fy="FY26", peers=peer, metric=lambda *a: median)
    f = Figures(_Note(b), build_working(IPO, b.all_fields), v, ["FY26"])
    table, caution = f.price_check()
    rows = [[b.refs[c.ref].display for c in r.cells] for r in table.rows]
    assert rows == [["40.0", "400", "75.0"], ["80.0", "800", "−12.5"], ["100.0", "1,000", "−30.0"]]
    assert "not a forecast" in caution.parts[0].text


def test_pairs_read_down_the_left_side_first_and_skip_what_is_missing():
    b, _ = figures(ACCOUNTS)
    refs = [b.fact("pat", "FY25"), None, b.fact("pat", "FY26"), b.fact("order_book", "Jun-2026")]
    t = pairs(_Note(b), list(zip("abcd", refs, strict=True)))
    assert [r.label for r in t.rows] == ["a", "c"] and t.rows[0].cells[1].text == "d" and len(t.rows[1].cells) == 1


def test_owners_are_shown_only_with_the_promoters_holding():
    public = [shares("public_shares_pre", "70658"), fld("public_pct_pre", "0.67", unit="percent")]
    _, f = figures(public)
    assert f.holders() is None
    _, f = figures([*public, shares("promoters_shares_pre", "900"), fld("promoters_pct_pre", "51", unit="percent")])
    assert [r.label for r in f.holders().rows] == ["Promoters", "Public shareholders"]


def test_a_board_that_was_not_read_in_full_is_not_shown():
    def board(roles):
        return words(committee([*fields(), *[
            fld(f"director_{i:02d}_{k}", "1", unit="text").model_copy(update={"value": v})
            for i, role in enumerate(roles, 1) for k, v in (("name", f"Person {i}"), ("designation", role))]]))
    assert "directors named" not in board(["Chief Financial Officer"])
    full = board(["Managing Director", "Independent Director", "Non-Independent Director", "Chairperson",
                  "Company Secretary"])
    assert "Of the 4 directors named, 1 are independent" in full


def test_exchange_names_are_short_and_an_sme_platform_is_named_as_one():
    assert exchanges('BSE Limited ("BSE") and National Stock Exchange of India Limited') == "BSE and NSE"
    assert exchanges("SME Platform of BSE Limited") == "BSE SME"
    assert exchanges("EMERGE Platform of National Stock Exchange of India Limited") == "NSE Emerge (SME)"


def test_the_note_opens_with_the_key_figures_and_never_repeats_a_row():
    note = committee()
    first = next(x for x in note.sections[0].blocks if isinstance(x, Table))
    assert first.columns[0] == "Key figure" and len(first.rows) >= 5
    for s in note.sections:
        for t in (x for x in s.blocks if isinstance(x, Table)):
            assert len({r.label for r in t.rows}) == len(t.rows), t.columns
    assert "None" not in words(note)
