"""Link each policy rule to the section and page of the bank's Investment Policy extract.

The extract is confidential and stays on the machine that runs this. The tool reads it there
(with local OCR when it is a scan), finds the first page that carries each rule's `locate`
words, takes the numbered heading above them, and writes only that section number and page
into policy_v1.yaml. It prints no sentence of the policy and stores none.

    python -m capcheck.policy.clauses find path/to/policy_extract.pdf           # propose links
    python -m capcheck.policy.clauses find path/to/policy_extract.pdf --write   # write them
    python -m capcheck.policy.clauses show                                      # what is linked

A proposal is a starting point: open the extract at the page, check the section, and correct
the YAML by hand where the words sit under another heading.
"""

from __future__ import annotations

import argparse
import getpass
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from capcheck.pdf.model import Page
from capcheck.policy.engine import clause_ref, load_policy

# "4.2.1 Rating floor", "4. Eligible issuers", "(4.2) ..." at the start of a line.
_HEADING = re.compile(r"^\s*\(?(\d{1,2}(?:\.\d{1,2}){0,3})[.):]?\s+(?=[A-Za-z(\"'])")


@dataclass(frozen=True)
class ClauseHit:
    rule_id: str
    page: int | None  # physical page of the extract that carries every `locate` word
    section: str | None  # the numbered heading above the first of them, when there is one
    words: tuple[str, ...]  # the words looked for
    found: tuple[str, ...]  # the words found on the best page


def packaged_policy_path() -> Path:
    return Path(str(resources.files("capcheck.policy").joinpath("rules/policy_v1.yaml")))


def _section_before(lines: Sequence[str], index: int) -> str | None:
    for line in reversed(lines[: index + 1]):
        if m := _HEADING.match(line):
            return m.group(1)
    return None


def _has(word: str, text: str) -> bool:
    """A `locate` word may list spellings separated by "|" ("capitalisation|capitalization",
    "2,000|2000"); it is found when any of them is."""
    return any(alt.strip() and alt.strip() in text for alt in word.split("|"))


def find_clauses(pages: Sequence[Page], rules: Sequence[dict[str, Any]]) -> list[ClauseHit]:
    """For each rule, the first page whose text holds all of its `locate` words, and the numbered
    heading above the first of them (looking back to earlier pages when the page has none)."""
    texts = [(p.number, p.lines) for p in pages]
    hits = []
    for rule in rules:
        words = tuple(str(w).lower() for w in rule.get("locate", []))
        if not words:
            hits.append(ClauseHit(rule["id"], None, None, (), ()))
            continue
        best: ClauseHit | None = None
        partial: ClauseHit | None = None
        for i, (number, lines) in enumerate(texts):
            low = [ln.lower() for ln in lines]
            text = "\n".join(low)
            found = tuple(w for w in words if _has(w, text))
            if len(found) == len(words):
                first = next(k for k, ln in enumerate(low) if any(_has(w, ln) for w in words))
                section = _section_before(lines, first)
                for _, earlier in reversed(texts[:i]):
                    if section is not None:
                        break
                    section = _section_before(earlier, len(earlier) - 1)
                best = ClauseHit(rule["id"], number, section, words, found)
                break
            if found and (partial is None or len(found) > len(partial.found)):
                partial = ClauseHit(rule["id"], None, None, words, found)
        hits.append(best or partial or ClauseHit(rule["id"], None, None, words, ()))
    return hits


def write_links(yaml_text: str, hits: Sequence[ClauseHit], linked_by: str) -> str:
    """The YAML with each linked rule's clause block filled in; comments and the rest untouched."""
    out = yaml_text
    for hit in hits:
        if hit.page is None:
            continue
        pattern = re.compile(
            rf"(- id: {re.escape(hit.rule_id)}\n(?:(?!\n  - id: ).)*?\n\s+clause:\n)"
            r"(\s+)section: [^\n]*\n\s+page: [^\n]*\n\s+linked_by: [^\n]*\n", re.S)
        section = f'"{hit.section}"' if hit.section else "null"
        out, n = pattern.subn(rf'\1\2section: {section}\n\2page: {hit.page}\n\2linked_by: "{linked_by}"\n', out, 1)
        if n != 1:
            raise ValueError(f"rule {hit.rule_id}: no clause block with section/page/linked_by lines to fill")
    return out


def read_pages(pdf: Path) -> list[Page]:
    from capcheck.pdf.pymupdf_backend import PyMuPDFBackend
    from capcheck.pipeline.extraction import default_ocr

    with PyMuPDFBackend(pdf.read_bytes(), ocr=default_ocr()) as backend:
        return [backend.read_page(i) for i in range(backend.page_count())]


def _table(rows: list[tuple[str, ...]]) -> str:
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(c.ljust(widths[i]) for i, c in enumerate(r)) for r in rows)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    find = sub.add_parser("find", help="read the extract and propose a section and page for each rule")
    find.add_argument("pdf", type=Path)
    find.add_argument("--write", action="store_true", help="write the proposals into the policy file")
    find.add_argument("--policy", type=Path, default=None, help="policy YAML to read and write (default: packaged)")
    find.add_argument("--by", default=None, help="who links (default: the current user name)")
    show = sub.add_parser("show", help="print the clause each rule is linked to")
    show.add_argument("--policy", type=Path, default=None)
    args = parser.parse_args(argv)
    path = args.policy or packaged_policy_path()
    policy = load_policy(path)

    if args.command == "show":
        rows = [("rule", "clause")] + [(r["id"], clause_ref(r)[0]) for r in policy.rules]
        print(_table(rows))
        return 0

    pages = read_pages(args.pdf)
    scanned = sum(1 for p in pages if p.ocr)
    unread = [p.number for p in pages if p.needs_ocr]
    print(f"{args.pdf.name}: {len(pages)} pages, {scanned} read by OCR, {len(unread)} unread"
          + (f" (pages {unread}: install Tesseract, see CONTEXT.md section 5)" if unread else ""))
    hits = find_clauses(pages, policy.rules)
    rows = [("rule", "page", "section", "words found")]
    for h in hits:
        rows.append((h.rule_id, str(h.page) if h.page else "not found", h.section or "none above the words",
                     ", ".join(h.found) if h.found else "none of " + ", ".join(h.words)))
    print(_table(rows))
    missing = [h.rule_id for h in hits if h.page is None]
    if missing:
        print(f"Not found, link by hand in {path.name}: {', '.join(missing)}")
    if args.write:
        text = path.read_text("utf-8")
        path.write_text(write_links(text, hits, args.by or getpass.getuser()), "utf-8")
        print(f"Written to {path} (section and page only). Open the extract at each page and check the section.")
    return 0 if not missing else 1


if __name__ == "__main__":
    sys.exit(main())
