"""Linking policy rules to the section and page of the policy extract. The extract here is
invented: a few numbered headings and sentences that carry the rules' words."""

import shutil
from uuid import uuid4

import pytest

from capcheck.pdf.ocr import tesseract_version
from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
from capcheck.policy.clauses import find_clauses, main, packaged_policy_path, write_links
from capcheck.policy.engine import PolicyFacts, clause_ref, evaluate, load_policy
from tests.scan_pdf import FakeOCR, scan_pdf, text_pdf, words_of

EXTRACT = [
    ["4. ELIGIBLE ISSUERS",
     "4.1 Scope",
     "This section applies to primary market investments in equity shares.",
     "4.2 Rating",
     "The issuer carries a long-term rating of BBB- or better with a Stable outlook.",
     "4.3 Size and liquidity",
     "Post-issue market capitalisation is at least INR 2,000 crore and the",
     "free float after the issue is at least 10 per cent."],
    ["The issuer has reported a profit in each of the three preceding years.",
     "5. EXPOSURE",
     "5.1 Holding: the bank holds less than 1% of the post-issue capital.",
     "5.2 Group and industry concentration is capped at INR 50 crore.",
     "6. MONITORING",
     "A stop loss of 5 per cent applies from the acquisition price."],
]


def pages_of(pdf: bytes, ocr=None):
    with PyMuPDFBackend(pdf, ocr=ocr) as backend:
        return [backend.read_page(i) for i in range(backend.page_count())]


def by_rule(hits):
    return {h.rule_id: h for h in hits}


def test_finds_the_page_and_the_heading_above_each_rules_words():
    hits = by_rule(find_clauses(pages_of(text_pdf(EXTRACT)), load_policy().rules))
    assert (hits["rating_floor"].page, hits["rating_floor"].section) == (1, "4.2")
    assert (hits["min_market_cap"].page, hits["min_market_cap"].section) == (1, "4.3")
    assert (hits["min_free_float"].page, hits["min_free_float"].section) == (1, "4.3")
    assert (hits["bank_holding_lt_1pct"].page, hits["bank_holding_lt_1pct"].section) == (2, "5.1")
    assert (hits["group_industry_cap"].page, hits["group_industry_cap"].section) == (2, "5.2")
    assert (hits["stop_loss_5pct"].page, hits["stop_loss_5pct"].section) == (2, "6")
    # The profitability sentence opens page 2 above any heading there: the last heading of page 1.
    assert (hits["profitability_3y"].page, hits["profitability_3y"].section) == (2, "4.3")


def test_a_rule_whose_words_are_not_in_the_extract_is_reported_not_found():
    rules = [{"id": "x", "locate": ["liquidity", "coverage ratio"]}, {"id": "y", "locate": []}]
    hits = by_rule(find_clauses(pages_of(text_pdf(EXTRACT)), rules))
    assert hits["x"].page is None and hits["x"].found == ("liquidity",)
    assert hits["y"].page is None and hits["y"].words == ()


def test_a_scanned_extract_is_read_by_the_local_engine():
    words = words_of(text_pdf(EXTRACT))
    engine = FakeOCR(words)
    pages = pages_of(scan_pdf(EXTRACT), ocr=engine)
    assert all(p.ocr for p in pages) and engine.calls == 2
    hits = by_rule(find_clauses(pages, load_policy().rules))
    assert (hits["rating_floor"].page, hits["rating_floor"].section) == (1, "4.2")
    assert (hits["stop_loss_5pct"].page, hits["stop_loss_5pct"].section) == (2, "6")


def test_write_links_fills_the_clause_blocks_and_keeps_the_comments(tmp_path):
    src = packaged_policy_path()
    text = src.read_text("utf-8")
    hits = find_clauses(pages_of(text_pdf(EXTRACT)), load_policy().rules)
    written = write_links(text, hits, "deepak")
    assert written.count("#") == text.count("#")  # every comment line survives
    assert 'section: "4.2"\n      page: 1\n      linked_by: "deepak"' in written
    assert 'section: "6"\n      page: 2\n      linked_by: "deepak"' in written
    out = tmp_path / "policy.yaml"
    out.write_text(written, "utf-8")
    policy = load_policy(out)
    assert policy.unlinked_rules == []
    rule = next(r for r in policy.rules if r["id"] == "rating_floor")
    assert clause_ref(rule) == ("clause 4.2, page 1 of the policy extract", "4.2", 1)
    assert rule["clause"] == {"section": "4.2", "page": 1, "linked_by": "deepak"}  # numbers, no wording


def test_the_packaged_policy_carries_section_and_page_only():
    """Linked on 18 Dec 2026 from the bank's scanned extract with the command below; the repository
    holds the numbers, never the policy's wording."""
    policy = load_policy()
    assert policy.unlinked_rules == []
    for rule in policy.rules:
        assert set(rule["clause"]) == {"section", "page", "linked_by"}
        assert isinstance(rule["clause"]["page"], int) and str(rule["clause"]["section"]).replace(".", "").isdigit()
    tests = {t.rule_id: t for t in evaluate(uuid4(), PolicyFacts(), policy).tests}
    assert tests["rating_floor"].clause == "clause 3, page 5 of the policy extract"
    assert tests["rating_floor"].clause_page == 5
    assert tests["stop_loss_5pct"].clause_page == 6


def test_an_unlinked_policy_says_so_on_every_test(tmp_path):
    text = packaged_policy_path().read_text("utf-8")
    import re
    unlinked = re.sub(r'section: "[^"]*"\n      page: \d+\n      linked_by: "[^"]*"',
                      "section: null\n      page: null\n      linked_by: null", text)
    path = tmp_path / "policy.yaml"
    path.write_text(unlinked, "utf-8")
    policy = load_policy(path)
    assert policy.unlinked_rules == [r["id"] for r in policy.rules]
    tests = evaluate(uuid4(), PolicyFacts(), policy).tests
    assert all(t.clause == "not yet linked to the policy extract" and t.clause_page is None for t in tests)


def test_an_old_string_clause_reads_as_not_linked():
    assert clause_ref({"id": "r", "clause": "TBC (to be linked from policy OCR)"})[1:] == (None, None)
    assert clause_ref({"id": "r", "clause": {"section": None, "page": 7}}) == ("page 7 of the policy extract", None, 7)


def test_command_line_writes_only_numbers_and_prints_no_policy_sentence(tmp_path, capsys):
    policy = tmp_path / "policy_v1.yaml"
    shutil.copy(packaged_policy_path(), policy)
    pdf = tmp_path / "extract.pdf"
    pdf.write_bytes(text_pdf(EXTRACT))
    code = main(["find", str(pdf), "--write", "--policy", str(policy), "--by", "deepak"])
    out = capsys.readouterr().out
    assert code == 0 and "rating_floor" in out and "4.2" in out
    for sentence in ("BBB- or better", "is at least INR 2,000 crore and", "stop loss of 5 per cent"):
        assert sentence not in out and sentence not in policy.read_text("utf-8")
    main(["show", "--policy", str(policy)])
    assert "clause 5.1, page 2 of the policy extract" in capsys.readouterr().out


@pytest.mark.skipif(tesseract_version() is None, reason="Tesseract is not installed")
def test_tesseract_reads_the_synthetic_scan():
    from capcheck.pipeline.extraction import default_ocr

    pages = pages_of(scan_pdf(EXTRACT), ocr=default_ocr())
    assert all(p.ocr and p.ocr_engine.startswith("tesseract") for p in pages)
    hits = by_rule(find_clauses(pages, load_policy().rules))
    assert (hits["rating_floor"].page, hits["rating_floor"].section) == (1, "4.2")
    assert (hits["bank_holding_lt_1pct"].page, hits["bank_holding_lt_1pct"].section) == (2, "5.1")
