"""The model measurement: which labels are offered, and how the verdicts are counted."""
from collections import Counter

from capcheck.evaluation.ai_check import CONFUSED_WITH, AICheck, swapped_items, to_markdown
from capcheck.llm.label_check import DEFINITIONS, LabelItem


def test_every_swap_names_two_different_known_fields():
    assert all(a in DEFINITIONS and b in DEFINITIONS and a != b for a, b in CONFUSED_WITH.items())


def test_labels_without_a_wrong_answer_are_not_swapped():
    items = [LabelItem("L1", "total_income", "Total income"), LabelItem("L2", "eps_basic", "Basic and diluted EPS"),
             LabelItem("L3", "long_term_borrowings", "Borrowings"), LabelItem("L4", "eps_basic", "Basic (in Rs.)")]
    assert [(s.id, s.field, s.label) for s in swapped_items(items)] == [
        ("S1", "revenue_from_operations", "Total income"), ("S2", "eps_diluted", "Basic (in Rs.)")]


def test_report_adds_up_the_documents():
    one = AICheck("A.pdf", "development", Counter(matches=9, does_not_match=1), Counter(does_not_match=7, matches=1),
                  ("pat: PAT",), ("Total income (offered as revenue_from_operations)",), 3, 4, ("risk: number",),
                  2.0, 5.0)
    report = to_markdown("qwen3:8b", [one, one])
    assert "| **Total** | 20 | 18 | 0 | 0 | 2 | 14 of 16 | 2 | 6 of 8 | 4 | 10 |" in report
    assert "- A.pdf: pat: PAT" in report
