# CapCheck IPO

**No cap. Every number checked.**

Evidence-grounded decision support for AU Small Finance Bank's Debt Capital Markets team.
CapCheck reads an IPO offer document, extracts every required fact with a page-level
citation, runs all calculations in deterministic code, applies the bank's Investment
Policy as versioned rules, and drafts the IPO Working, IC Note, exception report and
audit trail for people to review and approve.

> AI reads, code calculates, a person decides. The language model never produces a number,
> and CapCheck never makes or suggests an investment decision.

Team IIIT Delhi · AUreka 2026 · UC2 (AI-Powered IPO Note and Investment Working Automation)

## Status

Round 3 prototype (submission 20 Dec 2026). Scored against hand-built answer keys on 19 December 2026:

| Document set | Values in key | Wrong values marked verified | Verified automatically | Right or sent to a person |
|---|---|---|---|---|
| Tonbo: RHP, price band ad, anchor letter, two NSE sheets | 510 | 0 | 432 of 504 (85.7%) | 100% |
| GVF RHP | 117 | 0 | 89 of 115 (77.4%) | 99.1% |
| Encube RHP | 207 | 0 | 137 of 203 (67.5%) | 100% |
| Svatantra RHP | 128 | 0 | 104 of 123 (84.6%) | 100% |
| Jindal Supreme RHP | 131 | 0 | 107 of 130 (82.3%) | 100% |
| Molbio Diagnostics RHP | 120 | 0 | 84 of 118 (71.2%) | 100% |
| Carlsberg India RHP, held out (key written first, scored once, no code changed afterwards) | 153 | 0 | 78 of 153 (51.0%) | 86.9% |

A value printed once with nothing to check it against goes to a person even when it is right, which is why
coverage is lower on RHPs whose peer and KPI figures appear only once. A figure invented where the document
prints [●] counts as a wrong value. Every RHP except Carlsberg is a development score (the extractor was
improved while it was measured). Svatantra, Jindal Supreme and Molbio were each first scored once as held out
(60.2%, 3.1% and 9.3% verified automatically; 100%, 61.5% and 54.2% right or sent to a person); their misses were
then fixed with general rules, so all three are now development documents.

Carlsberg India (downloaded from SEBI) is the current held-out result. No value was marked verified wrongly:
78 were verified automatically, 39 correct values and 6 wrongly read values went to a person, and 30 were not
read or were withheld. The causes, found after the run and not yet fixed: the KPI table was not read because
each row's note number sits on its own line; rows labelled with workings such as "(VII + VIII = IX)" were not
read, so total income and profit were withheld; borrowings labelled "i. Borrowings" were not read; and total
expenses and the QIB share were read wrongly (caught, sent to a person).

| Component | State |
|---|---|
| Number normaliser (Indian grouping, brackets, ₹ lakh / million / crore) | done, tested |
| Decimal calculation engine with lineage and math exceptions | done, tested |
| Policy-as-code engine: 7 mandatory checks, headroom, binding limit | done, tested |
| Tamper-evident audit log (hash chain, verified through the API) | done, tested |
| Ed25519-signed checkpoints | signed after each checker decision and checked by `/api/audit/verify`; kept on the `audit` volume (S3 Object Lock on AWS not built yet) |
| API skeleton (health, AI kill switch, policy, audit verify) | done, tested |
| PostgreSQL schema, append-only triggers, maker-checker constraint | done, tested |
| Secure upload: PDF checks, removal of active content (scripts, launch and link actions, also inline), file registry | done, tested |
| Virus scan of every upload (ClamAV; the compose stack runs it, and an upload records when no scanner is set) | done, tested |
| PDF reader: word positions, hidden-text removal, section locator (43/43 Tonbo sections confirmed) | done, tested |
| Table reader and rules extractor: 27 RHP fields with page, box and quote for every value | done, tested |
| Verification tiers: anchor, round trip, agreement across pages, accounting identities (Tonbo: 81 GREEN, 0 conflicts) | done, tested |
| Price band advertisement: price band, lot, market cap, offer size, P/E (no RED fields) | done, tested |
| Extraction jobs (Redis worker), versioned fields, IPO and fields API | done, tested |
| IPO working: metrics from verified fields only; document figures recomputed and matched | done, tested |
| Excel IPO Working: live formulas reconciled to the engine, exception report, conflict register | done, tested |
| Accuracy scoring against hand-built answer keys (six IPOs, 1,213 values, 0 silent errors; Molbio held out) | done, tested |
| LLM gateway: three AI modes, public-only remote routing, audit, token cap, number guard | done, tested |
| AI label check in its own worker (second reader; can only downgrade, never introduces a number) | done, tested with a stub model |
| Sign-in, sessions and roles (maker, checker, admin), lock-out after failed sign-ins | done, tested |
| Maker-checker: field review, versioned analyst inputs, hashed submission, independent approval, stale detection | done, tested (incl. PostgreSQL) |
| Sanitised PDF for the viewer; per-IPO audit trail | done, tested |
| Offer structure (fresh issue + offer for sale), full book, allotment scenarios, stop-loss, exposure limits table | done, tested |
| Price band: every price-based figure at both ends, decision at the upper band | done, tested |
| Anchor book, valuation against peers, actual subscription from NSE bid details | done, tested |
| Source ranking for conflicts (exchange, then offer documents, then market data sites); a person chooses | done, tested |
| Scanned pages read on this machine with Tesseract (values held for review) | done, tested |
| Abridged prospectus read as a second source after the RHP (Tonbo: 36 values, all correct; Steamhouse India: verified values 63 to 72) | done, tested |
| Quick check: drop the files or paste SEBI/BSE links, one button, results; company name read from the cover | done, tested |
| Open-weight model through Ollama (Qwen3 8B, Apache 2.0) for local-only mode | done, run on Tonbo |
| IC note, review UI, decision page, approval flow | done |

## Design principles

- **Every number has a receipt:** source file, page, bounding box and verbatim quote.
- **The LLM picks, it never writes numbers:** it chooses among candidate spans found by
  the rules extractor; values are copied from the document and checked in code.
- **Never guess, never silently choose:** missing fields stay blank and flagged;
  conflicting sources go to a conflict register for a reviewer.
- **Policy as code:** versioned YAML rules with clause references, confirmed by a checker
  before the engine gives an automated conclusion.
- **Tamper-evident history:** every event is hash-chained to the one before. After each checker
  decision the app signs a checkpoint with an Ed25519 key the database never holds; the audit check
  compares the log with it, which catches deleted recent events and a rebuilt chain.
- **Data stays in the bank:** confidential documents are processed only by local models;
  an AI kill switch offers remote, local-only and deterministic-only modes.

## AI models

The AI does two jobs only: a second check of table row labels (it can send a value to review,
never verify one) and short background paragraphs for the IC note (rejected if they contain a
number or advice wording). Every figure is read by rules in code, so accuracy is the same with
the AI off. Measured on the five Tonbo documents, 18 December 2026:

| Mode | Model | Values changed | Background paragraphs kept | Time | Cost |
|---|---|---|---|---|---|
| remote (public documents only) | OpenAI, configured in `CAPCHECK_OPENAI_MODEL` | 0 | 6 of 6 | about 1.5 minutes | about USD 0.013 per IPO |
| local_only | Qwen3 8B through Ollama, on a laptop CPU without a GPU | 0 | 3 of 6 (3 rejected by the number and advice guards) | about 7 minutes | none |
| deterministic_only | none | n/a | RHP passages shown as printed | about 30 seconds | none |

To run the local model: install [Ollama](https://ollama.com), run `ollama pull qwen3:8b`, and
set `CAPCHECK_AI_MODE=local_only` (`CAPCHECK_OLLAMA_URL` and `CAPCHECK_OLLAMA_MODEL` choose the
server and model). A server with a GPU brings the local time close to the remote one.

## Repository layout

```
backend/
  capcheck/
    domain/     records (the brief's 5 record types) and number parsing
    engine/     Decimal metrics and identity checks
    policy/     policy engine and rules/policy_v1.yaml
    audit/      hash-chained audit log and signed checkpoints
    api/        FastAPI application
  tests/        unit tests (pytest)
db/init/        least-privilege database roles
deploy/         Caddy reverse proxy with security headers
docker-compose.yml
```

## Run the tests

```bash
cd backend
uv venv .venv && uv pip install --python .venv -e ".[dev]"
.venv/Scripts/python -m pytest        # Windows (use .venv/bin/python on Linux/macOS)
```

## Run the stack

```bash
cp .env.example .env      # fill in passwords and keys; never commit .env
mkdir -p local/users      # on Linux also: sudo chown 10001 local/users (the containers run as user 10001)
docker compose run --rm manage python -m capcheck.auth add-user maker.1 maker     # asks for a password
docker compose run --rm manage python -m capcheck.auth add-user checker.1 checker
docker compose up --build
```

On start, a one-off service creates the database schema (as the schema owner); the API waits
for it and for the virus scanner. Documents are kept on the shared `documents` volume; on AWS set
`CAPCHECK_STORAGE_BACKEND=s3` for a bucket with SSE-KMS reached through the instance role. The
app is served behind Caddy at `https://localhost` (health check: `/health`). Tested end to end on
16 Dec 2026: sign-in, five Tonbo documents uploaded, scanned and read by the Redis workers into
PostgreSQL, the EICAR test file refused by ClamAV, Excel and Word exports, audit chain intact. The
idle stack uses about 1.4 GB of memory, 1 GB of it ClamAV.

To set up the Tonbo demonstration, put the public Tonbo PDFs in a folder outside the repository and
run the setup script. It uploads and reads them through the API, and `--conflict` adds a synthetic
market data snapshot (labelled as synthetic on its face, with a lot size one share off) so the
conflict register has something to show. It never accepts a value; a person does that. The bank's
own figures (application amount, limits book) are passed from files outside the repository.

```bash
cd backend
python scripts/demo_setup.py --url https://localhost --insecure --docs ../../data_pack/public \
    --conflict --rating "CRISIL BBB+" --outlook Stable     # asks for maker.1's password
```

## Security notes

- Containers run as non-root with read-only filesystems, all Linux capabilities dropped
  and `no-new-privileges`.
- The PDF-parsing worker sits on an internal network with no internet access.
- The application database role can insert and read evidence and audit rows but cannot
  update, delete or truncate them.
- Secrets are read from the environment only; `.env` is git-ignored. Outside development the API
  refuses to start without a session secret of at least 32 characters, and one-click demo sign-in
  is refused unless `CAPCHECK_ENV` is `dev`, `test` or `demo`.
- Failed sign-ins are limited per user name and address, and per address across names, so a
  guesser is stopped without locking a colleague out from elsewhere.
- Designed to align with RBI's Guidance on Model Risk Management (Dec 2026), the RBI IT
  Governance Master Direction (2023), CERT-In Directions (2022) and the OWASP Top 10 for
  LLM Applications (2025).
