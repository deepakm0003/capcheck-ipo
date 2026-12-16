"""Set up the Tonbo demonstration in a running CapCheck, through its API only.

Uploads every PDF in a folder of public documents (CapCheck works out each file's type), reads
them in order, and can add the synthetic market data snapshot so the conflict register has
something to show. It never accepts or corrects a value: in the demonstration a person does that.

The bank's own figures (the application amount, the limits book, Tier 1 capital) are not in the
repository; pass them as arguments from files kept outside it.

    # local dev server (one-click demo accounts on)
    python scripts/demo_setup.py --docs ../../data_pack/public --demo-login --conflict

    # the docker compose stack (password from CAPCHECK_DEMO_PASSWORD, or asked for)
    python scripts/demo_setup.py --url https://localhost --insecure --docs ../../data_pack/public \\
        --rating "CRISIL BBB+" --outlook Stable --application-crore 595 --limits-book ../local/limits.json
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
from pathlib import Path

import httpx

ISSUER = "Tonbo Imaging India Limited"


def sign_in(c: httpx.Client, user: str, demo: bool) -> None:
    if demo:
        r = c.post("/api/auth/demo", json={"username": user})
    else:
        password = os.environ.get("CAPCHECK_DEMO_PASSWORD") or getpass.getpass(f"Password for {user}: ")
        r = c.post("/api/auth/login", json={"username": user, "password": password})
    if r.status_code != 200:
        sys.exit(f"sign-in failed ({r.status_code}): {r.text}")


def find_or_create(c: httpx.Client, issuer: str, new: bool) -> tuple[str, bool]:
    if not new:
        for ipo in c.get("/api/ipos").json():
            if ipo["issuer_name"] == issuer:
                return ipo["id"], False
    r = c.post("/api/ipos", json={"issuer_name": issuer})
    r.raise_for_status()
    return r.json()["id"], True


def upload(c: httpx.Client, ipo: str, name: str, data: bytes) -> None:
    r = c.post(f"/api/ipos/{ipo}/documents", files={"file": (name, data, "application/pdf")},
               data={"confidentiality": "public"})
    if r.status_code == 409:
        print(f"  {name}: already uploaded")
        return
    if r.status_code != 201:
        sys.exit(f"upload of {name} refused ({r.status_code}): {r.text}")
    d = r.json()
    sure = d.get("classified") or {}
    note = "" if sure.get("sure", True) else "  (type unsure: check it on the Documents page)"
    print(f"  {name}: {d['doc_type']}{note}")


def run_and_wait(c: httpx.Client, ipo: str, timeout_s: int = 900) -> None:
    r = c.post(f"/api/ipos/{ipo}/run", json={})
    r.raise_for_status()
    if not r.json()["jobs"]:
        print("nothing new to read")
        return
    started = time.time()
    while True:
        jobs = c.get(f"/api/ipos/{ipo}/jobs").json()
        if all(j["status"] not in ("queued", "running") for j in jobs):
            break
        if time.time() - started > timeout_s:
            sys.exit("still reading after the time limit; check the Documents page")
        time.sleep(2)
    failed = [j for j in jobs if j["status"] != "done"]
    print(f"read in {time.time() - started:.0f} s" + (f"; {len(failed)} failed" if failed else ""))


def inputs_from(a: argparse.Namespace) -> dict:
    values: dict = {}
    for key, value in (("rating", a.rating), ("rating_outlook", a.outlook), ("free_float_pct", a.free_float),
                       ("acquisition_price", a.acquisition_price), ("application_crore", a.application_crore),
                       ("cost_of_funds_pct", a.cost_of_funds), ("days_blocked", a.days_blocked),
                       ("tier1_capital_crore", a.tier1_crore)):
        if value is not None:
            values[key] = value
    if a.limits_book:
        values["limits_book"] = json.loads(Path(a.limits_book).read_text(encoding="utf-8"))
    return values


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default="http://127.0.0.1:8000")
    p.add_argument("--insecure", action="store_true", help="accept a self-signed certificate (local Caddy)")
    p.add_argument("--user", default="maker.1", help="a maker account")
    p.add_argument("--demo-login", action="store_true", help="one-click demo sign-in (CAPCHECK_DEMO_USERS)")
    p.add_argument("--docs", type=Path, required=True, help="folder of public PDFs for the IPO")
    p.add_argument("--issuer", default=ISSUER)
    p.add_argument("--new", action="store_true", help="create a new IPO even if one has this name")
    p.add_argument("--conflict", action="store_true",
                   help="add the synthetic market data snapshot (labelled as synthetic) to show the register")
    p.add_argument("--rating"), p.add_argument("--outlook"), p.add_argument("--free-float")
    p.add_argument("--acquisition-price"), p.add_argument("--application-crore")
    p.add_argument("--cost-of-funds"), p.add_argument("--days-blocked"), p.add_argument("--tier1-crore")
    p.add_argument("--limits-book", help="JSON file outside the repository with the bank's limits")
    a = p.parse_args(argv)

    pdfs = sorted(a.docs.glob("*.pdf"))
    if not pdfs:
        sys.exit(f"no PDFs in {a.docs}")
    c = httpx.Client(base_url=a.url, verify=not a.insecure, timeout=300, headers={"X-Requested-With": "capcheck"})
    sign_in(c, a.user, a.demo_login)
    ipo, created = find_or_create(c, a.issuer, a.new)
    print(("created" if created else "using") + f" IPO {a.issuer} ({ipo})")
    for pdf in pdfs:
        upload(c, ipo, pdf.name, pdf.read_bytes())
    if a.conflict:
        from capcheck.demo.snapshot import snapshot_pdf

        upload(c, ipo, "Synthetic_market_snapshot.pdf", snapshot_pdf(issuer=a.issuer))
    run_and_wait(c, ipo)
    values = inputs_from(a)
    if values:
        r = c.put(f"/api/ipos/{ipo}/inputs", json={"values": values, "reason": "demonstration inputs"})
        if r.status_code != 200:
            sys.exit(f"inputs refused ({r.status_code}): {r.text}")
        print("inputs saved:", ", ".join(sorted(values)))
    counts = c.get(f"/api/ipos/{ipo}/fields").json()["counts"]
    print("values:", ", ".join(f"{k} {v}" for k, v in counts.items()))
    print(f"open {a.url.rstrip('/')}/ipos/{ipo}" if "8000" not in a.url else f"IPO id {ipo}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
