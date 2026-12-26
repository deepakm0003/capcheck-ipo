"""The committee note's number tables: key figures, how the issue is divided, who owns the company,
the accounts, what they show, and what the price means.

Everything here is arithmetic on verified values, each a reference that opens its inputs. A figure
with a missing input is left out; nothing is estimated.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from capcheck.engine.allotment import AllotmentPlan
from capcheck.engine.valuation import Valuation
from capcheck.engine.working import Working, usable
from capcheck.note.assessment import crore, same_basis_years
from capcheck.note.builder import _metric
from capcheck.note.model import Para, Part, Row, Table

# a table of two label-and-value pairs side by side, printed without its heading row
KEY, BOARD = "Key figure", "Director"
_PER_CRORE = Decimal(10_000_000)


def pairs(n: Any, items: Sequence[tuple[str, str | None]], kind: str = KEY) -> Table | None:
    """Label and value, two pairs to a row, reading down the left side first."""
    kept = [(label, ref) for label, ref in items if ref]
    half = (len(kept) + 1) // 2
    rows = []
    for i in range(half):
        label, ref = kept[i]
        cells: list[Part | None] = [Part(ref=ref)]
        if i + half < len(kept):
            other, second = kept[i + half]
            cells += [Part(text=other), Part(ref=second)]
        rows.append(Row(label=label, labels=n.b.labels([c.ref for c in cells if c]), cells=cells))
    return Table(columns=[kind, "Value", kind, "Value"], rows=rows) if rows else None


class Figures:
    """Numbers the note works out from verified values, by period where that applies."""

    def __init__(self, n: Any, w: Working, v: Valuation | None, periods: Sequence[str]):
        self.n, self.b, self.w, self.v, self.periods = n, n.b, w, v, list(periods)

    def amount(self, name: str, p: str | None) -> Decimal | None:
        """₹ crore, for arithmetic; None unless the value is verified."""
        return crore(self.b, name, p)[1]

    def ref(self, name: str, p: str | None) -> str | None:
        return crore(self.b, name, p)[0]

    def made(self, key: str, label: str, p: str | None, value: Decimal | None, unit: str, places: int, formula: str,
             *inputs: str | None) -> str | None:
        return self.b.derived(f"C-{key}-{p or 'all'}", label + (f", {p}" if p else ""), value, unit, places, formula,
                              inputs)

    # --- by period ---------------------------------------------------------------------------
    def debt_value(self, p: str) -> Decimal | None:
        lt, st = self.amount("long_term_borrowings", p), self.amount("short_term_borrowings", p)
        return lt + st if lt is not None and st is not None else None

    def debt(self, p: str) -> str | None:
        return self.made("borrowings", "Total borrowings", p, self.debt_value(p), "INR crore", 2,
                         "long-term + short-term borrowings", self.ref("long_term_borrowings", p),
                         self.ref("short_term_borrowings", p))

    def net_debt(self, p: str) -> str | None:
        d, c = self.debt_value(p), self.amount("cash_and_bank_balances", p)
        return self.made("net-debt", "Net debt", p, d - c if d is not None and c is not None else None, "INR crore", 2,
                         "total borrowings − cash and bank balances", self.debt(p),
                         self.ref("cash_and_bank_balances", p))

    def interest_cover(self, p: str) -> str | None:
        pbt, cost = self.amount("profit_before_tax", p), self.amount("finance_costs", p)
        return self.made("interest-cover", "Interest cover", p,
                         (pbt + cost) / cost if pbt is not None and cost else None, "x", 1,
                         "(profit before tax + finance costs) ÷ finance costs", self.ref("profit_before_tax", p),
                         self.ref("finance_costs", p))

    def cash_conversion(self, p: str) -> str | None:
        cfo, e = self.amount("cash_from_operations", p), self.amount("ebitda_reported", p)
        return self.made("cash-conversion", "Cash from operations as a share of EBITDA", p,
                         cfo / e * 100 if cfo is not None and e is not None and e > 0 else None, "percent", 1,
                         "cash from operations ÷ EBITDA × 100", self.ref("cash_from_operations", p),
                         self.ref("ebitda_reported", p))

    def order_cover(self, p: str, year: str | None) -> str | None:
        """The order book in years of the latest full year's revenue."""
        book, revenue = self.amount("order_book", p), self.amount("revenue_from_operations", year) if year else None
        return self.made("order-cover", "Order book in years of revenue", p,
                         book / revenue if book is not None and revenue else None, "x", 2,
                         f"order book ÷ revenue {year}", self.ref("order_book", p),
                         self.ref("revenue_from_operations", year) if year else None)

    def _each(self, fn: Any) -> list[str | None]:
        return [fn(p) for p in self.periods]

    def tables(self) -> list[Table]:
        n, b, w = self.n, self.b, self.w
        change = {(m.metric, (m.period or "").split("-", 1)[-1]): m for m in w.metrics
                  if m.metric in ("revenue_growth", "pat_growth")}

        def calc(name: str, p: str, places: int = 1) -> str | None:
            return n.calc(_metric(w, name, p), places)

        def money(label: str, name: str) -> Row:
            return n.row(label, *self._each(lambda p: self.ref(name, p)))

        head = [p.replace("-", " ") for p in self.periods]
        groups = (
            ("Profit and loss (₹ crore)", [
                money("Revenue from operations", "revenue_from_operations"),
                n.row("Growth (%)", *self._each(lambda p: n.calc(change.get(("revenue_growth", p)), 1))),
                money("EBITDA", "ebitda_reported"),
                n.row("EBITDA margin (%)", *self._each(
                    lambda p: calc("ebitda_margin", p) or n.rounded(b.fact("ebitda_margin_reported", p)))),
                money("Depreciation and amortisation", "depreciation_amortisation"),
                money("Finance costs", "finance_costs"), money("Profit before tax", "profit_before_tax"),
                money("Profit after tax", "pat"),
                n.row("Growth in profit (%)", *self._each(lambda p: n.calc(change.get(("pat_growth", p)), 1))),
                n.row("PAT margin (%)", *self._each(lambda p: calc("pat_margin", p))),
                n.row("Earnings per share, diluted (₹)", *self._each(lambda p: b.fact("eps_diluted", p)))]),
            ("Balance sheet and cash (₹ crore)", [
                money("Net worth", "total_equity"), n.row("Total borrowings", *self._each(self.debt)),
                money("Cash and bank balances", "cash_and_bank_balances"),
                n.row("Net debt (minus = net cash)", *self._each(self.net_debt)),
                money("Total assets", "total_assets"), money("Cash from operations", "cash_from_operations"),
                money("Order book", "order_book")]),
            ("Ratios", [
                n.row("Return on net worth (%)", *self._each(lambda p: calc("ronw", p))),
                n.row("Return on capital employed, as reported (%)",
                      *self._each(lambda p: n.rounded(b.fact("roce_reported", p)))),
                n.row("Debt to equity (x)", *self._each(lambda p: calc("debt_to_equity", p, 2))),
                n.row("Interest cover (x)", *self._each(self.interest_cover)),
                n.row("Cash from operations / EBITDA (%)", *self._each(self.cash_conversion)),
                n.row("Net asset value per share (₹)", *self._each(lambda p: b.fact("nav_per_share", p)))]))
        out = []
        for title, rows in groups:
            rows = [r for r in rows if any(r.cells)]
            if rows:
                out.append(Table(columns=[title, *head], rows=rows))
        return out

    # --- what the accounts show ----------------------------------------------------------------
    def reading(self) -> list[Para]:
        """The accounts in a few sentences, each only when all its figures are verified. Years on a
        different accounting basis are never compared."""
        b, out = self.b, []
        years = same_basis_years(b, self.w.annual_periods)
        last = years[-1] if years else None
        stub = next((p for p in reversed(self.periods) if not p.startswith("FY")), None)

        def say(*items: Any) -> None:
            p = b.para(*items)
            if p is not None:
                out.append(p.model_copy(update={"bullet": True}))

        def way(new: Decimal, old: Decimal) -> str:
            return "rose" if new > old else "fell" if new < old else "stayed"

        if stub:
            pat = self.amount("pat", stub)
            if pat is not None:
                size = self.made("abs-pat", "Profit or loss after tax, size", stub, abs(pat), "INR crore", 2,
                                 "sign shown in words", self.ref("pat", stub))
                say(f"In the part year to {stub.replace('-', ' ')} revenue was ",
                    (self.ref("revenue_from_operations", stub),), f", with a {'loss' if pat < 0 else 'profit'} of ",
                    (size,), ".")
        run = [p for p in years[-3:] if self.amount("cash_from_operations", p) is not None
               and self.amount("pat", p) is not None]
        if len(run) >= 2 and run == years[-len(run):]:
            cash = sum((self.amount("cash_from_operations", p) for p in run), Decimal(0))
            profit = sum((self.amount("pat", p) for p in run), Decimal(0))
            span = f"{run[0]} to {run[-1]}"
            a = self.made("sum-cash", "Cash from operations, total size", span, abs(cash), "INR crore", 2,
                          "sum of the years, sign shown in words", *[self.ref("cash_from_operations", p) for p in run])
            c = self.made("sum-pat", "Profit after tax, total size", span, abs(profit), "INR crore", 2,
                          "sum of the years, sign shown in words", *[self.ref("pat", p) for p in run])
            say(f"Across {span}, operations {'used' if cash < 0 else 'brought in'} ", (a,), " of cash against total "
                f"{'losses' if profit < 0 else 'profit'} of ", (c,), ".")
        both = [p for p in [*years, *([stub] if stub else [])] if self.debt_value(p) is not None
                and self.amount("cash_and_bank_balances", p) is not None]
        if len(both) >= 2:
            p, q = both[-3 if len(both) > 2 else 0], both[-1]
            say(f"Between {p} and {q.replace('-', ' ')}, borrowings {way(self.debt_value(q), self.debt_value(p))} "
                "from ", (self.debt(p),), " to ", (self.debt(q),), " and cash "
                f"{way(self.amount('cash_and_bank_balances', q), self.amount('cash_and_bank_balances', p))} from ",
                (self.ref("cash_and_bank_balances", p),), " to ", (self.ref("cash_and_bank_balances", q),), ".")
        book = next((p for p in reversed(self.periods) if self.amount("order_book", p) is not None), None)
        if book and last:
            say("The order book was ", (self.ref("order_book", book),), f" at {book.replace('-', ' ')}, or ",
                (self.order_cover(book, last),), f" the revenue of {last}.")
        return out

    # --- the issue ---------------------------------------------------------------------------
    def division(self, cap: str | None) -> Table | None:
        """Shares for each class of investor, their value at the cap price and share of the issue."""
        b = self.b
        f = b.fields.get(("price_band_upper", None))
        price = Decimal(str(f.value)) if cap and f is not None else None
        m = _metric(self.w, "offered_shares")
        total = m.result if m is not None else None
        total_ref = self.n.calc(m, 0)
        rows, counted = [], Decimal(0)
        for label, name in (("Anchor investors", "anchor_shares_allocated"),
                            ("Other qualified institutional buyers", "qib_shares_net_of_anchor"),
                            ("Non-institutional investors", "nii_shares"), ("Retail investors", "retail_shares"),
                            ("Employees", "employee_reservation_shares")):
            f = b.fields.get((name, None))
            if f is None or not usable(f) or not Decimal(str(f.value)):
                continue
            shares = Decimal(str(f.value))
            counted += shares
            rows.append(self._part(label, name, shares, b.fact(name), price, cap, total, total_ref))
        if len(rows) >= 3 and total and counted == total:  # shown only when the classes add up to the issue
            rows.append(self._part("Total", "total", total, total_ref, price, cap, total, total_ref))
            return Table(columns=["How the issue is divided", "Shares", "At the cap price (₹ crore)",
                                  "Share of the issue (%)"], rows=rows)
        printed = [self.n.row(label, b.fact(name)) for label, name in (
            ("Qualified institutional buyers", "qib_portion_pct"), ("Non-institutional investors", "nii_portion_pct"),
            ("Retail investors", "retail_portion_pct"))]
        return Table(columns=["How the issue is divided", "Share of the net issue"],
                     rows=printed) if all(any(r.cells) for r in printed) else None

    def _part(self, label: str, key: str, shares: Decimal, ref: str | None, price: Decimal | None, cap: str | None,
              total: Decimal | None, total_ref: str | None) -> Row:
        value = self.made(f"part-{key}", f"{label}, value at the cap price", None,
                          shares * price / _PER_CRORE if price is not None else None, "INR crore", 1,
                          "shares × cap price ÷ 1 crore", ref, cap)
        pct = self.made(f"part-pct-{key}", f"{label}, share of the issue", None,
                        shares / total * 100 if total else None, "percent", 1, "shares ÷ shares offered × 100", ref,
                        total_ref)
        return self.n.row(label, ref, value, pct)

    def holders(self) -> Table | None:
        """Who owns the company before the issue, as the capital structure chapter prints it."""
        b = self.b
        group = b.fact("promoter_group_shares_pre") or b.fact("promoter_group_pct_pre")
        if not group and not b.fact("promoters_shares_pre") and not b.fact("promoters_pct_pre"):
            return None  # the other owners alone would not say who controls the company
        issued = b.fields.get(("issued_capital_shares", None))
        all_shares = Decimal(str(issued.value)) if issued is not None and usable(issued) else None
        rows = []
        for label, name, printed in (
                ("Promoters and promoter group", "promoter_group_shares_pre", "promoter_group_pct_pre"),
                ("of which promoters" if group else "Promoters", "promoters_shares_pre", "promoters_pct_pre"),
                ("Public shareholders", "public_shares_pre", "public_pct_pre"),
                ("Employee trust", "employee_trust_shares_pre", None)):
            shares, pct = b.fact(name), b.fact(printed) if printed else None
            if pct is None and shares and all_shares:
                pct = self.made(f"held-{name}", f"{label}, share of the company", None,
                                Decimal(str(b.fields[(name, None)].value)) / all_shares * 100, "percent", 2,
                                "shares ÷ shares before the issue × 100", shares, b.fact("issued_capital_shares"))
            if shares or pct:
                rows.append(self.n.row(label, shares, pct))
        return Table(columns=["Owners before the issue", "Shares", "Holding (%)"], rows=rows)

    # --- price ---------------------------------------------------------------------------------
    def price_check(self) -> list[Any]:
        """The share price each peer P/E would give on the latest year's earnings, beside the cap price."""
        b, v = self.b, self.v
        year = v.latest_fy if v is not None else None
        eps, cap = (b.fields.get(k) for k in (("eps_diluted", year), ("price_band_upper", None)))
        if v is None or eps is None or cap is None or not usable(eps) or not usable(cap):
            return []
        earned, price = Decimal(str(eps.value)), Decimal(str(cap.value))
        seen = {pr.index: Decimal(pr.pe.value) for pr in v.peers if pr.pe is not None and pr.pe.usable
                and Decimal(pr.pe.value) > 0}
        median = v.metric("peer_median_pe")
        if earned <= 0 or len(seen) < 3 or median is None or median.result is None:
            return []
        low, high = min(seen, key=lambda i: seen[i]), max(seen, key=lambda i: seen[i])
        rows = []
        for label, key, pe, ref in (
                ("Lowest peer P/E", "low", seen[low], self.n.rounded(b.fact(f"peer_{low:02d}_pe"))),
                ("Median peer P/E", "median", median.result, self.n.calc(median, 1)),
                ("Highest peer P/E", "high", seen[high], self.n.rounded(b.fact(f"peer_{high:02d}_pe")))):
            at = self.made(f"price-{key}", f"Share price at the {label.lower()}", None, pe * earned, "INR", 0,
                           "peer P/E × diluted earnings per share", ref, b.fact("eps_diluted", year))
            gap = self.made(f"price-gap-{key}", f"Cap price against the price at the {label.lower()}", None,
                            (price / (pe * earned) - 1) * 100, "percent", 1, "cap price ÷ that price − 1, × 100",
                            b.fact("price_band_upper"), at)
            rows.append(self.n.row(label, ref, at, gap))
        return [Table(columns=[f"If this company traded at (on {year} earnings)", "P/E (x)", "Share price (₹)",
                               "Cap price against it (%)"], rows=rows),
                Para(labels=[], parts=[Part(text="This is arithmetic on reported earnings, not a forecast or a target "
                                                 "price.")])]

    # --- the bank ------------------------------------------------------------------------------
    def outcomes(self, plan: AllotmentPlan, app: str | None, cost: str | None, existing: str | None) -> Table | None:
        """For each subscription level: what the bank gets, what it can lose at the stop-loss, and the
        listing gain that pays for the money blocked."""
        b, rows = self.b, []
        post, cap = b.fact("post_offer_shares"), b.fact("price_band_upper")
        for s in plan.scenarios:
            t = f"{s.times.normalize():f}"
            got = s.expected_allotment_crore
            allot = b.derived(f"C-allot-{t}", f"Expected allotment at {t}x", got, "INR crore", 2,
                              f"application ÷ {t}", [app])
            shares = b.derived(f"C-allot-shares-{t}", f"Shares allotted at {t}x (whole lots)", s.shares, "count", 0,
                               "expected allotment ÷ price, rounded down to whole lots", [allot, cap])
            pct = b.derived(f"C-allot-pct-{t}", f"Holding at {t}x", s.pct_of_post_issue, "percent", 3,
                            "shares ÷ post-issue shares × 100", [shares, post])
            loss = b.derived(f"C-allot-loss-{t}", f"Loss at the stop-loss price, {t}x",
                             got * plan.stop_loss_pct / 100 if got is not None and plan.stop_loss_pct else None,
                             "INR crore", 2, "allotment × the policy's stop-loss", [allot])
            even = b.derived(f"C-even-{t}", f"Listing gain that covers the cost of funds, {t}x",
                             plan.cost_of_funds_crore / got * 100 if got and plan.cost_of_funds_crore is not None
                             else None, "percent", 1, "cost of funds ÷ allotment × 100", [cost, allot])
            rows.append(self.n.row(f"{t} times", allot, shares, pct, loss, even))
        rows = [r for r in rows if any(r.cells)]
        return Table(columns=["If subscribed", "Allotment (₹ crore)", "Shares", "Share of the company (%)",
                              "Loss at the stop-loss (₹ crore)", "Gain that covers funding cost (%)"],
                     rows=rows) if rows else None


def exchanges(text: str) -> str:
    """"BSE Limited ("BSE") and National Stock Exchange of India Limited" -> "BSE and NSE"; an SME
    platform is always named as one."""
    if re.search(r"\bsme\b|emerge", text, re.I):
        nse, bse = re.search(r"National Stock Exchange|\bNSE\b", text), re.search(r"\bBSE\b", text)
        return "NSE Emerge (SME)" if nse and not bse else "BSE SME" if bse and not nse else text
    found = [short for short, words in (("BSE", r"\bBSE\b"), ("NSE", r"National Stock Exchange|\bNSE\b"))
             if re.search(words, text)]
    return " and ".join(found) or text
