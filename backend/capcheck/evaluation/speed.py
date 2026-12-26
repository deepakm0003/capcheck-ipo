"""How long reading takes, for one document and for several users at once.

    python -m capcheck.evaluation.speed --doc A.pdf --doc B.pdf --workers 1 2 4

Each worker is a process of its own, as in production, and takes the next document when it is free.
Close other programs first: the figures are wall-clock seconds on this machine.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path


def _peak_mb() -> float | None:
    """The most memory this process has held."""
    try:
        import psutil

        info = psutil.Process(os.getpid()).memory_info()
        return getattr(info, "peak_wset", info.rss) / 2**20
    except ImportError:
        return None


def read_one(path: str) -> dict:
    from capcheck.pipeline.extraction import analyse_pages, read_pages

    data = Path(path).read_bytes()
    start = time.perf_counter()
    pages = read_pages(data, None)
    middle = time.perf_counter()
    analysis = analyse_pages(pages, "rhp", None, data)
    end = time.perf_counter()
    return {"file": Path(path).name, "pages": len(pages), "values": len(analysis.results),
            "read_s": middle - start, "check_s": end - middle, "total_s": end - start, "peak_mb": _peak_mb()}


def run(paths: Sequence[str], workers: int) -> dict:
    with ProcessPoolExecutor(max_workers=workers) as pool:
        list(pool.map(time.sleep, [0.2] * workers))  # start the workers before the clock
        start = time.perf_counter()
        docs = list(pool.map(read_one, paths))
        took = time.perf_counter() - start
    return {"workers": workers, "documents": len(docs), "all_done_s": took, "docs": docs}


def report(runs: Sequence[dict]) -> str:
    out = ["| Workers | Documents | All finished in | Average for one | Pages a second | Most memory for one worker |",
           "|---|---|---|---|---|---|"]
    for r in runs:
        docs = r["docs"]
        peak = max((d["peak_mb"] or 0 for d in docs), default=0)
        out.append(f"| {r['workers']} | {len(docs)} | {r['all_done_s']:.0f} s | "
                   f"{sum(d['total_s'] for d in docs) / len(docs):.0f} s | "
                   f"{sum(d['pages'] for d in docs) / r['all_done_s']:.0f} | "
                   f"{f'{peak:.0f} MB' if peak else 'not measured'} |")
    out += ["", "| Document (first run) | Pages | Reading the pages | Finding and checking values | Total |",
            "|---|---|---|---|---|"]
    out += [f"| {d['file']} | {d['pages']} | {d['read_s']:.1f} s | {d['check_s']:.1f} s | {d['total_s']:.1f} s |"
            for d in runs[0]["docs"]]
    return "\n".join(out) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--doc", action="append", required=True, help="a prospectus PDF; repeat for more")
    parser.add_argument("--workers", type=int, nargs="+", default=[1, 2, 4])
    parser.add_argument("--out", type=Path, help="write NAME.md and NAME.json")
    args = parser.parse_args(argv)
    runs = [run(args.doc, n) for n in args.workers]
    text = report(runs)
    print(text)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.with_suffix(".md").write_text(text, "utf-8")
        args.out.with_suffix(".json").write_text(json.dumps(runs, indent=1), "utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
