"""Anchor investor backtest over the past-IPO history file.

    python -m capcheck.evaluation.backtest --out ../../reports/backtest

It answers two questions, with the same code the product uses:

1. How did past IPOs do when a given house was an anchor, beside all the IPOs whose anchors are known?
2. Would that record have helped? For each IPO in turn it scores the anchors with only the results known
   before that IPO opened (listing day less OPENED_BEFORE days), then compares the score with what happened.
   A rank correlation near zero means the record did not separate good listings from bad ones.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from statistics import mean, median

from capcheck.engine.track_record import HORIZONS, LIMITS, MIN_IPOS, Outcome, PastIPO, load_history, outcome

OPENED_BEFORE = 10  # days: an IPO opens for bids about a week before it lists
WARM_UP = 30  # past IPOs with known anchors needed before the first score
SHUFFLES = 2000


def _ranks(values: Sequence[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    out = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return out


def rank_correlation(x: Sequence[float], y: Sequence[float]) -> float | None:
    """Spearman's rank correlation: 1 when both rise together, 0 when unrelated."""
    if len(x) < 3:
        return None
    a, b = _ranks(x), _ranks(y)
    ma, mb = mean(a), mean(b)
    top = sum((p - ma) * (q - mb) for p, q in zip(a, b, strict=True))
    under = (sum((p - ma) ** 2 for p in a) * sum((q - mb) ** 2 for q in b)) ** 0.5
    return top / under if under else None


def chance(x: Sequence[float], y: Sequence[float], seen: float) -> float:
    """How often shuffled data gives a correlation at least this far from zero (fixed seed)."""
    rng, shuffled, hits = random.Random(2026), list(y), 0  # noqa: S311 - a statistical test, not a secret
    for _ in range(SHUFFLES):
        rng.shuffle(shuffled)
        r = rank_correlation(x, shuffled)
        hits += r is not None and abs(r) >= abs(seen)
    return hits / SHUFFLES


def anchor_score(ipo: PastIPO, history: Sequence[PastIPO], day: date) -> Decimal | None:
    """The middle of its anchors' records on that day: median opening change of each house's earlier IPOs."""
    past = [i for i in history if i.anchors and i.listed < day]
    if len(past) < WARM_UP:
        return None
    records = []
    for house in ipo.anchors:
        gains = [i.opening_gain_pct for i in past if house in i.anchors]
        if len(gains) >= MIN_IPOS:
            records.append(median(gains))
    return median(records) if records else None


def forward_test(history: Sequence[PastIPO]) -> list[dict]:
    """The score each IPO would have had before it opened, against what then happened."""
    scored = []
    for ipo in sorted((i for i in history if i.anchors), key=lambda i: i.listed):
        score = anchor_score(ipo, history, ipo.listed - timedelta(days=OPENED_BEFORE))
        if score is not None:
            scored.append((ipo, score))
    out = []
    for name, value in (
            ("Opening price against the issue price", lambda i: i.opening_gain_pct),
            *((f"Against the index after {d} days", lambda i, k=k: None if i.change_pct[k] is None
               or i.index_pct[k] is None else i.change_pct[k] - i.index_pct[k]) for k, d in enumerate(HORIZONS))):
        pairs = [(float(s), float(v)) for i, s in scored if (v := value(i)) is not None]
        x, y = [p[0] for p in pairs], [p[1] for p in pairs]
        r = rank_correlation(x, y)
        middle = median(x) if x else 0
        high, low = [b for a, b in pairs if a > middle], [b for a, b in pairs if a <= middle]
        out.append({"result": name, "ipos": len(pairs), "correlation": r,
                    "by_chance": chance(x, y, r) if r is not None else None,
                    "median_high": median(high) if high else None, "median_low": median(low) if low else None})
    return out


def _n(v, places: int = 1) -> str:
    return "–" if v is None else f"{float(v):+.{places}f}"


def _line(name: str, o: Outcome) -> str:
    cells = [name, str(o.ipos), f"{o.rose} of {o.ipos}", _n(o.median_gain_pct), _n(o.mean_gain_pct)]
    cells += [_n(h.median_change_pct) if (h := o.after(d)) else "–" for d in HORIZONS]
    h = o.after(90)
    cells += [_n(h.median_vs_index), f"{h.beat_index} of {h.compared} ({float(h.beat_low_pct):.0f}–"
              f"{float(h.beat_high_pct):.0f}%)"] if h and h.compared else ["–", "–"]
    return "| " + " | ".join(cells) + " |"


HEAD = ("| {} | IPOs | Opened above issue price | Median at opening % | Mean at opening % | Median 30 days % "
        "| Median 90 days % | Median 180 days % | Median against index, 90 days (points) "
        "| Beat the index in 90 days (95% range) |\n|---|---|---|---|---|---|---|---|---|---|")


def report(history: Sequence[PastIPO]) -> tuple[str, dict]:
    known = [i for i in history if i.anchors]
    houses = {h: [i for i in known if h in i.anchors] for h in {a for i in known for a in i.anchors}}
    enough = sorted((h for h, g in houses.items() if len(g) >= MIN_IPOS), key=lambda h: (-len(houses[h]), h))
    forward = forward_test(history)
    first, last = min(i.listed for i in history), max(i.listed for i in history)
    out = ["# Anchor investor backtest", "",
           f"{len(history)} past IPOs listed from {first:%d %B %Y} to {last:%d %B %Y}. A cited public article names "
           f"anchors for {len(known)} of them. {len(enough)} houses appear in {MIN_IPOS} or more; "
           f"{len(houses) - len(enough)} appear in fewer and get no record.", "",
           "## All past IPOs", "", HEAD.format("Group"), _line("Every past IPO on file", outcome(list(history))),
           _line("Anchors known", outcome(known)),
           _line("Anchors not known", outcome([i for i in history if not i.anchors])), "",
           "## By anchor house", "", "Compare each row with \"Anchors known\" above, not with zero.", "",
           HEAD.format("House"), *[_line(h, outcome(houses[h])) for h in enough], "",
           "## By sector (anchors known)", "", HEAD.format("Sector")]
    for s in sorted({i.sector for i in known if i.sector}):
        group = [i for i in known if i.sector == s]
        out.append(_line(s + ("" if len(group) >= MIN_IPOS else " (too few to compare)"), outcome(group)))
    out += ["", "## By year of listing", "", HEAD.format("Year"),
            *[_line(str(y), outcome([i for i in history if i.listed.year == y]))
              for y in sorted({i.listed.year for i in history})], "",
            "## Would the record have helped?", "",
            f"Each IPO is scored with only the results known {OPENED_BEFORE} days before it listed: the middle of its "
            "anchors' median opening changes. The score is then compared with what happened. A correlation of 1 "
            "means the score ordered the IPOs perfectly, 0 means it told nothing.", "",
            "| What happened | IPOs scored | Rank correlation | Chance of this by luck | Median, higher-scored half % "
            "| Median, lower-scored half % |", "|---|---|---|---|---|---|"]
    for f in forward:
        r, p = f["correlation"], f["by_chance"]
        out.append(f"| {f['result']} | {f['ipos']} | {_n(r, 2)} | {'–' if p is None else f'{p * 100:.0f}%'} | "
                   f"{_n(f['median_high'])} | {_n(f['median_low'])} |")
    out += ["", "Four results are tested at once and the scores rest on few IPOs, so a chance of a few per cent is a "
            "hint, not proof. CapCheck therefore shows the record as context and never lets it change a policy check."]
    out += ["", "## Limits", "", *[f"- {x}" for x in LIMITS],
            "- No seven-day result: prospectuses print 30, 90 and 180 days only.",
            "- No allotment for each house: the articles do not give it.",
            "- A lead manager prints only its own past issues, so an IPO of a manager not on file is missing. "
            "The IPOs found are listed whatever they did.", ""]
    data = {"ipos": len(history), "anchors_known": len(known), "forward_test": forward,
            "houses": {h: json.loads(outcome(houses[h]).model_dump_json()) for h in enough}}
    return "\n".join(out), data


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, help="write NAME.md and NAME.json")
    args = parser.parse_args(argv)
    text, data = report(load_history())
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(text)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.with_suffix(".md").write_text(text, "utf-8")
        args.out.with_suffix(".json").write_text(json.dumps(data, indent=1), "utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
