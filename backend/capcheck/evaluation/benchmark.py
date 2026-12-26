"""Score every prospectus in a folder against its answer key, with a cause for each miss.

    python -m capcheck.evaluation.benchmark --docs ../../data_pack/eval_corpus --out eval/results/NAME

A PDF is matched to its key by its SHA-256, so file names do not matter. Page text is cached under
--cache (keyed by the file and by the page reader's own code), which makes a re-run after a change to
the rules take seconds a document. Only aggregate measures and per-value rows are written; no PDF is.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pickle
import re
import sys
import time
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from capcheck.domain.records import Criticality
from capcheck.evaluation.score import AnswerKey, Outcome, judge, load_key

KEYS = Path(__file__).resolve().parents[2] / "eval" / "answer_keys"
_READER = ("model.py", "pymupdf_backend.py", "ocr.py", "text.py")
_RIGHT = {Outcome.CORRECT_GREEN, Outcome.CORRECT_REVIEW}
# The figures the bank's working and policy checks cannot do without, on any prospectus.
MANDATORY = {
    "revenue_from_operations", "total_income", "profit_before_tax", "pat", "eps_basic", "eps_diluted", "total_assets",
    "total_equity", "long_term_borrowings", "short_term_borrowings", "nav_per_share", "offer_for_sale_shares",
    "fresh_issue_shares", "post_offer_shares", "issued_capital_shares", "qib_portion_pct", "face_value",
    "offer_open_date", "offer_close_date",
}


def pages_of(data: bytes, digest: str, cache: Path | None):
    from capcheck.pipeline.extraction import read_pages

    code = hashlib.sha256(b"".join((Path(__file__).parents[1] / "pdf" / f).read_bytes() for f in _READER)).hexdigest()
    path = cache / f"{digest[:16]}-{code[:8]}.pickle" if cache else None
    if path and path.exists():
        return pickle.loads(path.read_bytes()), 0.0  # noqa: S301 - written by this script, on this machine
    started = time.perf_counter()
    pages = read_pages(data)
    seconds = time.perf_counter() - started
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(pickle.dumps(pages, protocol=pickle.HIGHEST_PROTOCOL))
    return pages, seconds


def _printed_on(page, value) -> bool:
    """The expected value is a word (or a run of words) on the page: the text layer holds it."""
    if page is None or value is None:
        return False
    if isinstance(value, str):
        squash = lambda t: re.sub(r"[^a-z0-9]", "", t.lower())  # noqa: E731
        return squash(value) in squash(" ".join(page.lines))
    want = abs(value)
    for w in page.words:
        t = re.sub(r"[^0-9.]", "", w.text)
        try:
            if t and Decimal(t) == want:
                return True
        except ArithmeticError:
            continue
    return False


def cause_of(outcome: Outcome, got, candidates, page, expected) -> str:
    """Why a value was not verified automatically, from what the reader and the checks recorded."""
    failed = "; ".join(got.checks_failed) if got is not None else ""
    if outcome is Outcome.WRONG_REVIEW:
        return "wrong reading, caught by the checks"
    if outcome in (Outcome.CORRECT_REVIEW, Outcome.WITHHELD):
        for needle, cause in (("basis", "standalone or consolidated not stated"), ("ocr", "read by OCR"),
                              ("unit", "unit not stated"), ("identity", "a sum does not agree"),
                              ("agreement: single", "printed once, no second proof"),
                              ("conflict", "two printings disagree"), ("agreement", "two printings disagree"),
                              ("rounding", "two printings disagree"),
                              ("name", "company name needs a look"), ("anchor", "not found again at its place")):
            if needle in failed.lower():
                return cause
        if outcome is Outcome.WITHHELD and not candidates:
            return "row or sentence not recognised"
        return "other: " + (failed[:80] or "no check recorded")
    if page is not None and page.ocr:
        return "scanned page"
    if candidates:
        return "row found, but not for this year or column"
    if page is not None and _printed_on(page, expected):
        return "row or sentence not recognised"
    return "value not in the page's text as a word"


def run(job: tuple[str, str, str | None]) -> dict:
    from capcheck.extract.candidates import load_specs
    from capcheck.extract.verify import to_records
    from capcheck.pipeline.extraction import analyse_pages

    pdf, key_path, cache = job
    key: AnswerKey = load_key(key_path)
    data = Path(pdf).read_bytes()
    pages, read_s = pages_of(data, hashlib.sha256(data).hexdigest(), Path(cache) if cache else None)
    started = time.perf_counter()
    analysis = analyse_pages(pages, key.doc_type, None, data)
    rules_s = time.perf_counter() - started
    specs = analysis.specs or load_specs(key.doc_type)[1]
    records = to_records(analysis.results, specs, uuid4(), uuid4(), key.document)
    by_key = {(f.field, f.period): f for f in records}
    by_page = {p.number: p for p in pages}
    rows = []
    for kv in key.values:
        got = by_key.get((kv.field, kv.period))
        outcome = judge(kv, got)
        cands = [c for c in analysis.candidates.get(kv.field, ()) if c.value is not None]
        right = outcome in _RIGHT or outcome is Outcome.PLACEHOLDER_OK
        rows.append({
            "field": kv.field, "period": kv.period, "expected": "[●]" if kv.placeholder else str(kv.value),
            "got": None if got is None or got.value is None else str(got.value),
            "tier": got.confidence.value if got else None, "outcome": outcome.value, "key_page": kv.page,
            "cited_page": got.source.page if got and got.source else None,
            "critical": bool(got and got.criticality is Criticality.CRITICAL) or kv.field in MANDATORY,
            "mandatory": kv.field in MANDATORY, "placeholder": kv.placeholder, "right": right,
            "basis_wrong": bool(got and key.basis.get(kv.period or "") and got.value is not None
                                and got.basis.value not in ("n/a", key.basis[kv.period or ""])),
            "failed": "; ".join(got.checks_failed)[:200] if got else "",
            "cause": "" if outcome in (Outcome.CORRECT_GREEN, Outcome.PLACEHOLDER_OK)
            else cause_of(outcome, got, cands, by_page.get(kv.page), kv.value),
        })
    from capcheck.review import batchable, not_found, open_items

    todo = open_items(records)
    batches = {f.source.page for f in todo if batchable(f)}
    absent = any(not_found(f) for f in todo)  # confirmed as one list
    single = [f for f in todo if not batchable(f) and not not_found(f)]
    with_value = [f for f in records if f.value is not None]
    traced = [f for f in with_value if f.source and f.source.quote and f.source.page in by_page]
    return {"key": Path(key_path).stem, "document": key.document, "role": key.role, "pages": len(pages),
            "group": "SME" if Path(key_path).stem.startswith("sme_") else "Main board", "rows": rows,
            "read_seconds": round(read_s, 1), "rules_seconds": round(rules_s, 1),
            "values_read": len(with_value), "traced": len(traced), "to_review": len(todo),
            "review_actions": len(batches) + len(single) + absent, "warnings": list(analysis.sections.warnings)}


def _share(rows: Sequence[dict], test) -> tuple[int, int]:
    return sum(1 for r in rows if test(r)), len(rows)


def measures(docs: Sequence[dict]) -> dict:
    rows = [r for d in docs for r in d["rows"]]
    shown = [r for r in rows if not r["placeholder"]]
    green = [r for r in rows if r["outcome"] in (Outcome.CORRECT_GREEN, Outcome.WRONG_GREEN)]
    gone = (Outcome.NOT_EXTRACTED, Outcome.WITHHELD)
    m = {
        "exact match": _share(shown, lambda r: r["right"]),
        "mandatory fields": _share([r for r in shown if r["mandatory"]], lambda r: r["right"]),
        "critical fields": _share([r for r in shown if r["critical"]], lambda r: r["right"]),
        "verified automatically": _share(shown, lambda r: r["outcome"] == Outcome.CORRECT_GREEN),
        "precision of verified": _share(green, lambda r: r["outcome"] == Outcome.CORRECT_GREEN),
        "silent errors": _share(rows, lambda r: r["outcome"] == Outcome.WRONG_GREEN),
        "missing": _share(shown, lambda r: r["outcome"] in gone),
        "sent to a person": _share(shown, lambda r: r["outcome"] in (Outcome.CORRECT_REVIEW, Outcome.WRONG_REVIEW)),
        "wrong, caught": _share(shown, lambda r: r["outcome"] == Outcome.WRONG_REVIEW),
    }
    m["wrong basis label"] = _share(rows, lambda r: r.get("basis_wrong", False))
    m["traceable to a page and quote"] = (sum(d["traced"] for d in docs), sum(d["values_read"] for d in docs))
    return m


def report(docs: Sequence[dict], title: str) -> str:
    pct = lambda t: "n/a" if not t[1] else f"{100 * t[0] / t[1]:.1f}% ({t[0]}/{t[1]})"  # noqa: E731
    groups = [("All", docs)] + [(g, [d for d in docs if d["group"] == g]) for g in ("Main board", "SME")]
    groups = [(g, ds) for g, ds in groups if ds]
    table = {g: measures(ds) for g, ds in groups}
    out = [f"# {title}", "", "| Measure | " + " | ".join(f"{g} ({len(ds)} IPOs)" for g, ds in groups) + " |",
           "|---|" + "---|" * len(groups)]
    out += [f"| {name} | " + " | ".join(pct(table[g][name]) for g, _ in groups) + " |" for name in table["All"]]
    out += ["", "| Prospectus | Role | Values | Exact match | Mandatory | Verified automatically | Silent errors "
            "| Missing | To review (all fields) | Review actions | Seconds: read + rules |", "|---|" + "---|" * 10]
    for d in sorted(docs, key=lambda d: (d["group"], d["key"])):
        m = measures([d])
        out.append(f"| {d['key']} | {d['role']} | {len(d['rows'])} | {pct(m['exact match'])} | "
                   f"{pct(m['mandatory fields'])} | {pct(m['verified automatically'])} | {m['silent errors'][0]} | "
                   f"{m['missing'][0]} | {d['to_review']} | {d['review_actions']} | "
                   f"{d['read_seconds'] or 'cached'} + {d['rules_seconds']} |")
    causes = Counter((r["cause"], d["group"]) for d in docs for r in d["rows"] if r["cause"])
    names = sorted({c for c, _ in causes}, key=lambda c: -sum(causes[c, g] for g in ("Main board", "SME")))
    out += ["", "## Why values were not verified automatically", "", "| Cause | Main board | SME |", "|---|---|---|"]
    out += [f"| {c} | {causes[c, 'Main board']} | {causes[c, 'SME']} |" for c in names]
    fields = Counter((r["field"], r["cause"]) for d in docs for r in d["rows"] if r["cause"])
    out += ["", "| Field | Cause | Values |", "|---|---|---|"]
    out += [f"| {f} | {c} | {n} |" for (f, c), n in fields.most_common(40)]
    return "\n".join(out) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--docs", type=Path, action="append", required=True, help="folder of PDFs; repeat for more")
    parser.add_argument("--keys", type=Path, default=KEYS)
    parser.add_argument("--only", help="regular expression on the answer key's name")
    parser.add_argument("--out", type=Path, help="write NAME.md and NAME.json")
    parser.add_argument("--cache", type=Path, help="folder for the cached page text")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--title", default="Benchmark")
    args = parser.parse_args(argv)
    files = {hashlib.sha256(p.read_bytes()).hexdigest(): p for d in args.docs for p in sorted(d.glob("*.pdf"))}
    jobs, absent = [], []
    for path in sorted(args.keys.glob("*.yaml")):
        if args.only and not re.search(args.only, path.stem):
            continue
        key = load_key(path)
        if key.doc_type != "rhp":
            continue
        pdf = files.get(key.sha256)
        if pdf is None:
            absent.append(path.stem)
        else:
            jobs.append((str(pdf), str(path), str(args.cache) if args.cache else None))
    if not jobs:
        parser.error("no PDF in the folder matches an answer key")
    jobs.sort(key=lambda j: -Path(j[0]).stat().st_size)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        docs = list(pool.map(run, jobs))
    text = report(docs, args.title)
    if absent:
        text += f"\nNo PDF found for: {', '.join(absent)}\n"
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(text)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.with_suffix(".md").write_text(text, "utf-8")
        args.out.with_suffix(".json").write_text(json.dumps(docs, indent=1, default=str, ensure_ascii=False), "utf-8")
    silent = measures(docs)["silent errors"][0]
    return 1 if silent else 0


if __name__ == "__main__":
    sys.exit(main())
