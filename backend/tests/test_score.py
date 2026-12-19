import os
from decimal import Decimal
from pathlib import Path

import pytest

from capcheck.domain.records import Basis, Confidence, ValidationStatus
from capcheck.evaluation.score import AnswerKey, KeyValue, Outcome, judge, load_key, main, score, to_markdown
from tests.test_working import fld

KEYS = Path(__file__).parent.parent / "eval" / "answer_keys"
RHP_PATH = os.environ.get("CAPCHECK_TONBO_RHP", "../../data_pack/public/Tonbo_RHP.pdf")
AD_PATH = os.environ.get("CAPCHECK_TONBO_AD", "../../data_pack/public/Tonbo_Price_Band_Ad.pdf")


def kv(value, unit="INR million", period="FY26"):
    return KeyValue("pat", period, unit, None if value is None else Decimal(value), 334)


def test_outcomes():
    assert judge(kv("508.80"), fld("pat", "508.80", "FY26", "INR million")) is Outcome.CORRECT_GREEN
    assert judge(kv("508.80"), fld("pat", "508.8", "FY26", "INR million")) is Outcome.CORRECT_GREEN  # same number
    assert judge(kv("508.80"), fld("pat", "50.88", "FY26", "INR crore")) is Outcome.CORRECT_GREEN  # same rupees
    assert judge(kv("508.80"), fld("pat", "580.80", "FY26", "INR million")) is Outcome.WRONG_GREEN
    amber = fld("pat", "580.80", "FY26", "INR million", confidence=Confidence.AMBER)
    assert judge(kv("508.80"), amber) is Outcome.WRONG_REVIEW
    # a person confirming a wrong value makes it a silent error too
    assert judge(kv("508.80"), amber.model_copy(update={"created_by": "checker.1"})) is Outcome.WRONG_GREEN
    red = fld("pat", None, "FY26", "INR million", confidence=Confidence.RED, status=ValidationStatus.CONFLICT)
    assert judge(kv("508.80"), red) is Outcome.WITHHELD
    assert judge(kv("508.80"), None) is Outcome.NOT_EXTRACTED
    missing = fld("x", None, confidence=Confidence.RED, status=ValidationStatus.MISSING)
    assert judge(kv(None, "x", None), missing) is Outcome.PLACEHOLDER_OK
    # a figure used without review where the document prints [●] is a silent error
    assert judge(kv(None, "x", None), fld("x", "350", unit="x")) is Outcome.WRONG_GREEN
    amber_350 = fld("x", "350", unit="x", confidence=Confidence.AMBER)
    assert judge(kv(None, "x", None), amber_350) is Outcome.PLACEHOLDER_MISSED  # sent to a person: caught


def test_score_summary_and_report():
    key = AnswerKey("RHP.pdf", "rhp", "0" * 64, {"FY24": "standalone"},
                    [kv("508.80"), kv("685.43", period="FY24"), kv("727.57", period="FY25")], None)
    fields = [fld("pat", "508.80", "FY26", "INR million"),
              fld("pat", "685.43", "FY24", "INR million", basis=Basis.CONSOLIDATED),
              fld("pat", "999.99", "FY25", "INR million", confidence=Confidence.AMBER),
              fld("revenue_from_operations", "1", "FY26", "INR million")]
    s = score(key, fields)
    assert s.silent_errors == 0 and s.green_precision == 1.0
    assert s.auto_coverage == pytest.approx(2 / 3) and s.caught_or_correct == 1.0
    assert s.basis_mismatches == 1  # FY24 is standalone in the key
    assert s.extra_fields == ["revenue_from_operations FY26"]
    report = to_markdown([s])
    assert "| RHP.pdf | development | 3 | 0 |" in report and "not yet spot-checked" in report
    assert "999.99" in report  # every problem row is listed


def test_answer_keys_load_and_are_internally_consistent():
    """The key was read by hand, so check it against the RHP's own accounting identities:
    a misread figure shows up here."""
    rhp = load_key(KEYS / "tonbo_rhp.yaml")
    ad = load_key(KEYS / "tonbo_price_band_ad.yaml")
    assert len(rhp.values) == 236 and len(ad.values) == 14
    v = {(x.field, x.period): x.value for x in rhp.values}
    for p in ("Jun-2026", "FY26", "FY25", "FY24"):
        assert v[("total_income", p)] == v[("revenue_from_operations", p)] + v[("other_income", p)]
        assert v[("profit_before_exceptional_items_and_tax", p)] == v[("total_income", p)] - v[("total_expenses", p)]
        ebitda = (v[("profit_before_exceptional_items_and_tax", p)] + v[("finance_costs", p)]
                  + v[("depreciation_amortisation", p)] - v[("other_income", p)])
        assert abs(ebitda - v[("ebitda_reported", p)]) <= Decimal("0.04")  # RHP rounds each line
        margin = v[("pat", p)] / v[("total_income", p)] * 100
        assert abs(margin - v[("pat_margin_reported", p)]) <= Decimal("0.005")
        assert v[("total_equity", p)] == (v[("equity_share_capital", p)] + v[("other_equity", p)]
                                          + v[("instruments_entirely_equity", p)])
        ebitda_margin = v[("ebitda_reported", p)] / v[("revenue_from_operations", p)] * 100
        assert abs(ebitda_margin - v[("ebitda_margin_reported", p)]) <= Decimal("0.005")
        assert v[("ronw_reported", p)] == v[("roe_reported", p)]  # RoNW in Basis for Offer Price = ROE in the KPIs
    a = {x.field: x.value for x in ad.values}
    assert a["market_cap_at_cap_million"] == v[("post_offer_shares", None)] * a["price_band_upper"] / 10**6
    assert a["cap_price_times_face_value"] == a["price_band_upper"] / v[("face_value", None)]
    # Basis for Offer Price: the RHP's own weighted averages (weights 3, 2, 1 for FY26, FY25, FY24)
    for name, target in (("eps_basic", "weighted_average_eps_basic"), ("eps_diluted", "weighted_average_eps_diluted"),
                        ("ronw_reported", "weighted_average_ronw")):
        wavg = (v[(name, "FY26")] * 3 + v[(name, "FY25")] * 2 + v[(name, "FY24")]) / 6
        assert abs(wavg - v[(target, None)]) <= Decimal("0.005"), name
    # NAV per share = total equity / shares outstanding, as the RHP defines it
    for p in ("Jun-2026", "FY26"):
        nav = v[("total_equity", p)] * 10**6 / v[("issued_capital_shares", None)]
        assert abs(nav - v[("nav_per_share", p)]) <= Decimal("0.005"), p
    # Peer table: each P/E is closing price / diluted EPS; the stated average, highest and lowest follow
    pes = []
    for i in range(1, 6):
        pe = v[(f"peer_{i:02d}_pe", None)]
        assert abs(v[(f"peer_{i:02d}_price", None)] / v[(f"peer_{i:02d}_eps_diluted", None)] - pe) <= Decimal("0.005")
        pes.append(pe)
    assert abs(sum(pes) / len(pes) - v[("peer_average_pe", None)]) <= Decimal("0.005")
    assert max(pes) == v[("peer_pe_highest", None)] and min(pes) == v[("peer_pe_lowest", None)]


def test_duplicate_key_entries_are_rejected(tmp_path):
    path = tmp_path / "k.yaml"
    path.write_text("document: a\ndoc_type: rhp\nsha256: x\nfields:\n"
                    "  - {field: pat, unit: x, page: 1, value: '1'}\n  - {field: pat, unit: x, page: 2, value: '2'}\n")
    with pytest.raises(ValueError, match="duplicate"):
        load_key(path)


@pytest.mark.skipif(not (os.path.exists(RHP_PATH) and os.path.exists(AD_PATH)), reason="Tonbo documents not downloaded")
def test_tonbo_scores(tmp_path):
    out = tmp_path / "report.md"
    code = main(["--doc", f"{RHP_PATH}:rhp:{KEYS / 'tonbo_rhp.yaml'}",
                 "--doc", f"{AD_PATH}:price_band_ad:{KEYS / 'tonbo_price_band_ad.yaml'}", "--out", str(out)])
    assert code == 0  # no silent errors
    text = out.read_text("utf-8")
    assert "| Tonbo_RHP.pdf | development | 236 | 0 | 100.0% |" in text
    assert "| Tonbo_Price_Band_Ad.pdf | development | 14 | 0 | 100.0% |" in text


def test_gvf_answer_key_agrees_with_the_rhps_own_arithmetic():
    """Read by hand from the GVF RHP before CapCheck was run on it; a misread figure breaks one of
    these identities. GVF rounds each line, so sums may differ by a paisa or two."""
    key = load_key(KEYS / "gvf_rhp.yaml")
    v = {(x.field, x.period): x.value for x in key.values}
    near = lambda a, b, tol="0.02": abs(a - b) <= Decimal(tol)  # noqa: E731
    for p in ("Jun-2026", "FY26", "FY25", "FY24"):
        assert near(v[("total_income", p)], v[("revenue_from_operations", p)] + v[("other_income", p)]), p
        # profit before tax = total income - total expenses + share of an associate's result (FY26: -0.04)
        assert near(v[("profit_before_tax", p)], v[("total_income", p)] - v[("total_expenses", p)], "0.05"), p
        ebitda = (v[("profit_before_tax", p)] + v[("depreciation_amortisation", p)] + v[("finance_costs", p)]
                  - v[("other_income", p)])
        assert near(ebitda, v[("ebitda_reported", p)]), p
        assert near(v[("ebitda_reported", p)] / v[("revenue_from_operations", p)] * 100,
                    v[("ebitda_margin_reported", p)], "0.01"), p
        assert near(v[("pat", p)] / v[("revenue_from_operations", p)] * 100, v[("pat_margin_reported", p)], "0.01"), p
        assert v[("eps_basic", p)] == v[("eps_diluted", p)]  # printed as one "Basic and Diluted" row
    for p in ("Jun-2026", "FY26"):  # no non-controlling interest in these periods
        assert v[("total_equity", p)] == v[("equity_share_capital", p)] + v[("other_equity", p)], p
    for name, target in (("eps_basic", "weighted_average_eps_basic"), ("ronw_reported", "weighted_average_ronw")):
        wavg = (v[(name, "FY26")] * 3 + v[(name, "FY25")] * 2 + v[(name, "FY24")]) / 6
        assert near(wavg, v[(target, None)], "0.005"), name
    assert near(v[("peer_01_price", None)] / v[("peer_01_eps_diluted", None)], v[("peer_01_pe", None)], "0.005")
    assert v[("peer_pe_highest", None)] == v[("peer_pe_lowest", None)] == v[("peer_average_pe", None)] \
        == v[("peer_01_pe", None)]  # a single peer
    assert near(v[("issued_capital_shares", None)] * v[("face_value", None)] / 10**6,
                v[("equity_share_capital", "Jun-2026")], "0.01")
    assert v[("fresh_issue_shares", None)] + v[("offer_for_sale_shares", None)] == 18_500_000  # "up to 18,500,000"
    assert v[("qib_portion_pct", None)] + v[("nii_portion_pct", None)] + v[("retail_portion_pct", None)] == 100


def test_encube_answer_key_agrees_with_the_rhps_own_arithmetic():
    """Read by hand from the Encube RHP before CapCheck was run on it. Encube prints whole INR
    million, so each sum may be out by a unit or two from rounding."""
    key = load_key(KEYS / "encube_rhp.yaml")
    v = {(x.field, x.period): x.value for x in key.values}
    near = lambda a, b, tol="2": abs(a - b) <= Decimal(tol)  # noqa: E731
    pct = lambda a, b: a / b * 100  # noqa: E731
    periods = ("Sep-2026", "Sep-2025", "FY26", "FY25", "FY24")
    for p in periods:
        assert near(v[("total_income", p)], v[("revenue_from_operations", p)] + v[("other_income", p)]), p
        assert near(pct(v[("ebitda_reported", p)], v[("revenue_from_operations", p)]),
                    v[("ebitda_margin_reported", p)], "0.01"), p
        assert near(pct(v[("pat", p)], v[("revenue_from_operations", p)]), v[("pat_margin_reported", p)], "0.01"), p
        ebitda = (v[("profit_before_tax", p)] + v[("depreciation_amortisation", p)] + v[("finance_costs", p)]
                  - v[("other_income", p)])
        # Encube adds back impairment (FY25: 209) and exceptional items, which the key does not hold
        assert near(ebitda, v[("ebitda_reported", p)], "215"), p
        # total equity = share capital + other equity + a small negative non-controlling interest
        nci = v[("total_equity", p)] - v[("equity_share_capital", p)] - v[("other_equity", p)]
        assert Decimal(-40) <= nci <= 0, p
    for name, target in (("eps_basic", "weighted_average_eps_basic"), ("eps_diluted", "weighted_average_eps_diluted"),
                         ("ronw_reported", "weighted_average_ronw")):
        wavg = (v[(name, "FY26")] * 3 + v[(name, "FY25")] * 2 + v[(name, "FY24")]) / 6
        assert near(wavg, v[(target, None)], "0.005"), name
    pes = []
    for n in range(1, 10):
        price, eps, pe = (v[(f"peer_{n:02d}_{k}", None)] for k in ("price", "eps_diluted", "pe"))
        if pe is None:  # printed NA: a loss-making peer
            assert eps < 0
            continue
        assert near(price / eps, pe, "0.01"), n
        pes.append(pe)
    assert v[("peer_pe_highest", None)] == max(pes) and v[("peer_pe_lowest", None)] == min(pes)
    assert near(sum(pes) / len(pes), v[("peer_average_pe", None)], "0.005")
    assert near(v[("issued_capital_shares", None)] * v[("face_value", None)] / 10**6,
                v[("equity_share_capital", "Sep-2026")], "1")
    assert v[("issued_capital_shares", None)] == v[("post_offer_shares", None)]  # offer for sale only
    assert v[("fresh_issue_shares", None)] == 0
    assert v[("qib_portion_pct", None)] + v[("nii_portion_pct", None)] + v[("retail_portion_pct", None)] == 100


def test_svatantra_key_agrees_with_the_rhps_own_arithmetic():
    """Read by hand before CapCheck was ever run on Svatantra; held out for one run, then used
    for development."""
    key = load_key(KEYS / "svatantra_rhp.yaml")
    assert key.role == "development"
    v = {(x.field, x.period): x.value for x in key.values}
    near = lambda a, b, tol="0.02": abs(a - b) <= Decimal(tol)  # noqa: E731
    for p in ("Sep-2026", "Sep-2025", "FY26", "FY25", "FY24"):
        assert near(v[("total_income", p)], v[("revenue_from_operations", p)] + v[("other_income", p)]), p
        assert near(v[("profit_before_tax", p)], v[("total_income", p)] - v[("total_expenses", p)]), p
        # plus "equity share pending for issuance", printed on page 81 and not keyed
        pending = {"Sep-2025": "2155.60", "FY25": "2155.60", "FY24": "2101.33"}.get(p, "0")
        assert v[("total_equity", p)] == (v[("equity_share_capital", p)] + v[("other_equity", p)]
                                          + v[("instruments_entirely_equity", p)] + Decimal(pending)), p
        assert v[("ronw_reported", p)] == v[("roe_reported", p)], p  # printed twice, one definition
    for name, target in (("eps_basic", "weighted_average_eps_basic"), ("eps_diluted", "weighted_average_eps_diluted"),
                         ("ronw_reported", "weighted_average_ronw")):
        wavg = (v[(name, "FY26")] * 3 + v[(name, "FY25")] * 2 + v[(name, "FY24")]) / 6
        assert near(wavg, v[(target, None)], "0.005"), name
    pes = [v[(f"peer_{n:02d}_pe", None)] for n in (1, 2, 3)]
    for n in (1, 2, 3):
        price, eps = v[(f"peer_{n:02d}_price", None)], v[(f"peer_{n:02d}_eps_diluted", None)]
        assert near(price / eps, pes[n - 1], "0.005"), n
    assert v[("peer_pe_highest", None)] == max(pes) and v[("peer_pe_lowest", None)] == min(pes)
    assert near(sum(pes) / 3, v[("peer_average_pe", None)], "0.005")
    assert near(v[("issued_capital_shares", None)] * v[("face_value", None)] / 10**6,
                v[("equity_share_capital", "Sep-2026")], "0.01")


def test_jindal_supreme_key_agrees_with_the_rhps_own_arithmetic():
    """Read by hand from the SEBI copy before CapCheck was ever run on it; held out once, development since."""
    key = load_key(KEYS / "jindal_supreme_rhp.yaml")
    assert key.role == "development"
    v = {(x.field, x.period): x.value for x in key.values}
    near = lambda a, b, tol="0.02": abs(a - b) <= Decimal(tol)  # noqa: E731
    for p in ("Jun-2026", "FY26", "FY25", "FY24"):
        assert near(v[("total_income", p)], v[("revenue_from_operations", p)] + v[("other_income", p)]), p
        assert near(v[("profit_before_tax", p)], v[("total_income", p)] - v[("total_expenses", p)]), p
        assert v[("total_equity", p)] == v[("equity_share_capital", p)] + v[("other_equity", p)], p
        assert v[("ronw_reported", p)] == v[("roe_reported", p)], p  # printed twice, one definition
        assert near(v[("ebitda_margin_reported", p)],
                    v[("ebitda_reported", p)] / v[("revenue_from_operations", p)] * 100, "0.01"), p
    for name, target in (("eps_basic", "weighted_average_eps_basic"), ("ronw_reported", "weighted_average_ronw")):
        wavg = (v[(name, "FY26")] * 3 + v[(name, "FY25")] * 2 + v[(name, "FY24")]) / 6
        assert near(wavg, v[(target, None)], "0.005"), name
    pes = [v[(f"peer_{n:02d}_pe", None)] for n in (1, 2, 3)]
    assert v[("peer_pe_highest", None)] == max(pes) and v[("peer_pe_lowest", None)] == min(pes)
    assert near(sum(pes) / 3, v[("peer_average_pe", None)], "0.005")
    assert v[("post_offer_shares", None)] == v[("issued_capital_shares", None)] + v[("fresh_issue_shares", None)]
    assert near(v[("issued_capital_shares", None)] * v[("face_value", None)] / 10**5,
                v[("equity_share_capital", "FY26")], "0.01")
    assert v[("qib_portion_pct", None)] + v[("nii_portion_pct", None)] + v[("retail_portion_pct", None)] == 100


def test_molbio_key_agrees_with_the_rhps_own_arithmetic():
    """Read by hand from the SEBI copy before CapCheck was ever run on it; held out for one run,
    then used for development."""
    key = load_key(KEYS / "molbio_rhp.yaml")
    assert key.role == "development"
    v = {(x.field, x.period): x.value for x in key.values}
    near = lambda a, b, tol="0.02": abs(a - b) <= Decimal(tol)  # noqa: E731
    for p in ("FY26", "FY25", "FY24"):
        assert near(v[("total_income", p)], v[("revenue_from_operations", p)] + v[("other_income", p)]), p
        assert near(v[("ebitda_margin_reported", p)], v[("ebitda_reported", p)] / v[("total_income", p)] * 100,
                    "0.01"), p
        assert near(v[("pat_margin_reported", p)], v[("pat", p)] / v[("total_income", p)] * 100, "0.01"), p
    for name, target in (("eps_basic", "weighted_average_eps_basic"), ("eps_diluted", "weighted_average_eps_diluted"),
                         ("ronw_reported", "weighted_average_ronw")):
        wavg = (v[(name, "FY26")] * 3 + v[(name, "FY25")] * 2 + v[(name, "FY24")]) / 6
        assert near(wavg, v[(target, None)], "0.005"), name
    pes = [v[(f"peer_{n:02d}_pe", None)] for n in (1, 2, 3, 4)]
    assert v[("peer_pe_highest", None)] == max(pes) and v[("peer_pe_lowest", None)] == min(pes)
    assert near(sum(pes) / 4, v[("peer_average_pe", None)], "0.005")
    assert v[("qib_portion_pct", None)] + v[("nii_portion_pct", None)] + v[("retail_portion_pct", None)] == 100


def test_carlsberg_key_agrees_with_the_rhps_own_arithmetic():
    """Read by hand from the SEBI copy on 19 December 2026, after that day's reader fixes and before
    CapCheck was ever run on it; held out for one run, development since."""
    key = load_key(KEYS / "carlsberg_rhp.yaml")
    assert key.role == "development"
    v = {(x.field, x.period): x.value for x in key.values}
    near = lambda a, b, tol="0.02": abs(a - b) <= Decimal(tol)  # noqa: E731
    for p in ("Sep-2026", "Sep-2025", "FY26", "FY25", "FY24"):
        assert near(v[("total_income", p)], v[("revenue_from_operations", p)] + v[("other_income", p)]), p
        assert near(v[("total_equity", p)], v[("equity_share_capital", p)] + v[("other_equity", p)]), p
    for p in ("Sep-2026", "Sep-2025", "FY25", "FY24"):  # no exceptional item in these periods
        assert v[("profit_before_tax", p)] == v[("profit_before_exceptional_items_and_tax", p)], p
    for name, target in (("eps_basic", "weighted_average_eps_basic"), ("eps_diluted", "weighted_average_eps_diluted"),
                         ("ronw_reported", "weighted_average_ronw")):
        wavg = (v[(name, "FY26")] * 3 + v[(name, "FY25")] * 2 + v[(name, "FY24")]) / 6
        assert near(wavg, v[(target, None)], "0.01"), name  # the RHP prints 21.82 for 21.827
    pes = [v[(f"peer_{n:02d}_pe", None)] for n in (1, 2, 3, 4)]
    assert v[("peer_pe_highest", None)] == max(pes) and v[("peer_pe_lowest", None)] == min(pes)
    assert near(sum(pes) / 4, v[("peer_average_pe", None)], "0.005")
    assert v[("qib_portion_pct", None)] + v[("nii_portion_pct", None)] + v[("retail_portion_pct", None)] == 100


def test_krishna_key_agrees_with_the_rhps_own_arithmetic():
    """Read by hand from the SEBI copy on 19 December 2026, after that day's reader fixes and before
    CapCheck was ever run on it; scored once as held out, then used for fixes."""
    key = load_key(KEYS / "krishna_buildspace_rhp.yaml")
    assert key.role == "development"
    v = {(x.field, x.period): x.value for x in key.values}
    near = lambda a, b, tol="0.02": abs(a - b) <= Decimal(tol)  # noqa: E731
    nci = {"Sep-2026": "40.96", "FY26": "38.31", "FY25": "34.80", "FY24": "20.95"}
    for p in ("Sep-2026", "FY26", "FY25", "FY24"):
        assert near(v[("total_income", p)], v[("revenue_from_operations", p)] + v[("other_income", p)]), p
        assert near(v[("profit_before_tax", p)], v[("total_income", p)] - v[("total_expenses", p)]), p
        assert near(v[("total_equity", p)],
                    v[("equity_share_capital", p)] + v[("other_equity", p)] + Decimal(nci[p])), p
        # EBITDA = PAT + finance costs + depreciation + tax, with other income left in (page 166)
        assert near(v[("ebitda_reported", p)], v[("profit_before_tax", p)] + v[("finance_costs", p)]
                    + v[("depreciation_amortisation", p)]), p
        assert near(v[("ebitda_margin_reported", p)], v[("ebitda_reported", p)] / v[("total_income", p)] * 100), p
        assert near(v[("pat_margin_reported", p)], v[("pat", p)] / v[("total_income", p)] * 100), p
        assert near(v[("ronw_reported", p)], v[("pat", p)] / v[("total_equity", p)] * 100), p
    for name, target in (("eps_basic", "weighted_average_eps_basic"), ("ronw_reported", "weighted_average_ronw")):
        wavg = (v[(name, "FY26")] * 3 + v[(name, "FY25")] * 2 + v[(name, "FY24")]) / 6
        assert near(wavg, v[(target, None)], "0.01"), name
    pes = [v[(f"peer_{n:02d}_pe", None)] for n in (1, 2, 3, 4)]
    assert v[("peer_pe_highest", None)] == max(pes) and v[("peer_pe_lowest", None)] == min(pes)
    assert near(sum(pes) / 4, v[("peer_average_pe", None)], "0.005")
    for n in (1, 2, 3, 4):
        price, eps = v[(f"peer_{n:02d}_price", None)], v[(f"peer_{n:02d}_eps_diluted", None)]
        assert near(price / eps, v[(f"peer_{n:02d}_pe", None)]), n
    assert v[("qib_portion_pct", None)] + v[("nii_portion_pct", None)] + v[("retail_portion_pct", None)] == 100
    assert v[("issued_capital_shares", None)] * v[("face_value", None)] == Decimal("304506210")
