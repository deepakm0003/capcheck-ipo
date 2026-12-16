# CapCheck IPO: project context

This file is for anyone joining the project. It explains what we are building, what is already
built, how to run it, the rules the code follows, and what is worth working on next.
Read it before changing anything. The README has the short version.

---

## 1. The competition

- **Event:** AUreka 2026, AU Small Finance Bank's hackathon, run on HackerEarth.
- **Use case:** UC2, *AI-Powered IPO Note and Investment Working Automation*.
- **Reference case:** Tonbo Imaging India Limited. Its Red Herring Prospectus (RHP) is 554 pages,
  and it has a separate price band advertisement.
- **Dates:** the prototype is due on **20 Dec 2026**. The finale is around **28 Dec 2026** in Jaipur.
- **Judging:** besides the product, judges score production readiness, scalability, security,
  deployment feasibility and cost.

### The problem

The bank's Debt Capital Markets team reads a long IPO offer document by hand. From it they
build an Excel "IPO Working", check the issue against the bank's Investment Policy, and write
an Investment Committee (IC) note. This is slow, and every number has to be traced back to a
page by hand.

### Our answer

CapCheck reads the offer document and pulls out every required figure with its page, its
position on the page and the exact quote. It then:

- does every calculation in deterministic code;
- applies the policy as versioned rules;
- drafts the IPO Working (Excel), the IC note (Word), an exception report and an audit trail.

People review and approve all of it.

> **AI reads, code calculates, a person decides.**
> The language model never produces a number, and CapCheck never makes or suggests an
> investment decision.

---

## 2. Non-negotiable rules

These are design decisions, not preferences. Please keep to them; the pitch depends on them.

1. **The LLM never writes a number.** Values are copied from the document by the rules
   extractor. The AI may only choose among candidates or downgrade confidence, never add a
   value. Calculations use Python `Decimal`, never floats.
2. **Every number has a receipt:** file, page, bounding box and verbatim quote.
3. **Never guess.** A missing field stays blank and is flagged. Conflicting sources go to the
   conflict register for a person to decide.
4. **No investment advice.** Wording is "the policy checks pass or fail", never "invest" or
   "buy".
5. **Compliance wording:** say "designed to align with" RBI guidance. Never say
   "RBI-compliant".
6. **No AU Bank logo and no impersonation** of the bank in the UI or the deck.
7. **Never invent statistics.** Every accuracy figure must come from a run we can repeat (see
   the evaluation section).
8. **Never commit:**
   - `.env`, keys or passwords;
   - `data_pack/` (bank documents);
   - `backend/data/` (users, stored files);
   - planning files: `BUILD_PLAN.md`, booklets, `research_notes/`, `reports/`, `deck_source/`.

   The `.gitignore` already covers these. Check `git status` before every commit anyway.
9. **One font:** Inter (variable, self-hosted via `@fontsource-variable/inter`). Do not add
   other fonts.
10. **Maker-checker:** the person who submits can never approve their own submission. This
    is enforced in the backend and the database, not just the UI.

---

## 3. Architecture

```
Browser (React + PDF.js)
   |  same origin; /api is proxied by Vite (dev) or Caddy (prod)
FastAPI api  ──>  repository (memory in dev | PostgreSQL)
   |              object storage (local folder in dev | MinIO / S3 SSE-KMS)
   |              audit log (hash chain + Ed25519-signed checkpoints)
   └─ jobs ─> worker-parse  (PDF parsing; internal network, no internet)
            > worker-llm    (LLM gateway; only public documents may go to a remote model)
```

### Backend

- Python 3.11+, FastAPI and Pydantic v2.
- PyMuPDF reads the PDFs.
- openpyxl writes the Excel IPO Working, with live formulas.
- docxtpl writes the IC note as Word.
- RQ on Redis runs jobs in production. In dev, jobs run on a thread.

### Frontend

- Vite, React 19, TypeScript, react-router, TanStack Query and pdfjs-dist.
- Plain CSS, with one file per page.

### AI modes (the "kill switch")

Set `CAPCHECK_AI_MODE` to one of:

- `remote`: OpenAI API, for public documents only.
- `local_only`: Ollama with Qwen.
- `deterministic_only`: no AI at all. The whole pipeline still works without AI; the AI is a
  second reader only.

### Deployment target

- Docker Compose locally: Postgres, Redis, MinIO, api, the two workers, the web app and Caddy.
- The same images are meant for AWS ap-south-1: EC2 + RDS + S3.

---

## 4. What is built (all on `main`)

### Backend (`backend/capcheck/`)

| Area | Folder / file | What it does |
|---|---|---|
| Numbers | `domain/numbers.py` | Parses Indian number formats: lakh/crore grouping, brackets for negatives, ₹ million / lakh / crore, nil dashes |
| Records | `domain/records.py` | The brief's 5 record types |
| Upload safety | `ingest/validate.py`, `ingest/scan.py`, `ingest/storage.py` | PDF checks, active-content removal, ClamAV scan, content-addressed storage |
| PDF reading | `pdf/` | Word positions, hidden-text removal (a minus printed a space before its figure, "- 63.22", is joined to it), table reader ("Fiscal 2026", "FY 2026" and "Financial Year 2026" headers are FY26), section locator from the RHP table of contents (43/43 Tonbo sections found; contents pages without dot leaders are read; "THE ISSUE" is found for "THE OFFER"; an empty map is a warning on the Documents page) |
| OCR | `pdf/ocr.py` | Tesseract on this machine reads pages that have no text layer (the newspaper scans, the policy extract): words with boxes and a confidence, the same `Page` model. A value read this way is AMBER until a document with a text layer prints the same figure; nothing read from a scan is sent to a model |
| Extraction | `extract/candidates.py`, `extract/fields_v1.yaml`, `extract/price_band_ad_v1.yaml` | Rules extractor for the RHP fields plus the price band ad; each value carries page, box and quote. Patterns accept "Issue" where an RHP with a fresh issue says it instead of "Offer"; `fresh_issue_shares` is the fresh-issue count, 0 when the RHP states the offer is only an offer for sale (`zero_when` in the YAML), blank otherwise |
| Verification | `extract/verify.py` | GREEN / AMBER / RED tiers: anchor, round trip, agreement across pages, accounting identities; the record cites the printing whose text holds the stored value (the precise one) |
| Learning | `extract/learning.py`, `api/learning.py` | When a maker corrects a value, CapCheck proposes the row name as a new label. A different checker approves it; no model training is involved |
| Pipeline | `pipeline/` | Extraction jobs and the job runner |
| Metrics | `engine/metrics.py`, `engine/working.py` | Decimal metrics with lineage; document figures are recomputed and matched |
| Valuation | `extract/basis_tables.py`, `engine/valuation.py` | Reads the Basis for Offer Price chapter cell by cell (peer table, EPS / RoNW / NAV by date with weights, stated P/E statistics); P/E, annualised stub EPS, price-to-book, EV, EV/EBITDA, same-basis CAGR, peer median and premium/discount at the floor and the cap. Decision-page card, Excel "Valuation" sheet (live formulas) and IC note section |
| Allotment and limits | `engine/allotment.py` | Full book (offer less anchor and employee portions, from cited QIB/anchor % in the RHP); expected allotment per QIB-subscription scenario rounded to whole lots; stop-loss per share; limits table from the bank's limits book (an analyst input, loaded as JSON). Shown on the decision page, in the Excel "Allotment" sheet (live formulas) and in the IC note |
| Policy | `policy/engine.py`, `policy/rules/policy_v1.yaml` | 7 checks: BBB- rating, ₹2,000 cr market cap, 3-year profit, 10% free float, <1% bank holding, ₹50 cr group cap, 5% stop-loss. Also computes headroom and the binding limit. Before listing the stop-loss is a `monitoring` item (shown with its trigger, never a pass, never a block); profitability needs consecutive financial years. The policy file's capital-market limits (40% / 20% of Tier 1) are tested from analyst inputs in `policy/limits.py` and join the limits table. The conclusion stays "blocked" until a checker confirms the policy version (`POST /api/policy/confirm`, a repository record and an audit event; the YAML is never edited at run time). Each rule carries a clause reference (section and page of the bank's policy extract, never its wording), linked with `policy/clauses.py` on the machine that holds the extract |
| Excel | `exports/excel.py` | IPO Working with live formulas reconciled to the engine, exception report and conflict register |
| IC note | `note/`, `extract/passages.py`, `llm/background.py` | Note model, builder and DOCX export in the bank's order: header, executive summary, background, points, limits, proposal, policy guidelines, deviation and regulatory limits, committee decision with sign-off, annexure (directors, share capital, shareholding, P/E, financials, peers). Each line is labelled FACT, CALC, INPUT or AI TEXT. Background prose is written by a model over verbatim, cited RHP passages only, refused if it carries a figure or a word of advice, stored AMBER until a person reviews it |
| LLM | `llm/gateway.py`, `llm/label_check.py`, `llm/safety.py` | One gateway for every model call: routing by data class, JSON schema output, token and USD caps, number guard, audit |
| Auth | `auth.py` | Sessions; maker, checker and admin roles; lock-out after failed sign-ins; demo sign-in |
| Review | `review.py`, `api/review.py` | Field review (accept, correct, reject), versioned analyst inputs, hashed submission, independent approval, stale detection |
| Audit | `audit/chain.py`, `db/audit_store.py` | Hash-chained events with signed checkpoints; `/api/audit/verify` checks the chain |
| Storage | `store/repo.py` (memory), `store/sql.py` + `db/` (Postgres + Alembic) | Append-only evidence; the database role cannot update or delete audit rows |
| Evaluation | `evaluation/score.py`, `eval/answer_keys/` | Scores extraction against hand-built answer keys. Tonbo: 250 of 250 right (RHP 236: 195 GREEN, 35 correct and sent to review, 6 [●] recognised; price band ad 14; each newspaper scan 12 of 17, all sent to review, 0 wrong), 0 silent errors |

### API (all under `/api`; POSTs need the header `X-Requested-With: capcheck`)

**Auth**
- `POST auth/login`, `POST auth/logout`, `GET auth/me`
- `GET|POST auth/demo`: one-click demo accounts, only when `CAPCHECK_DEMO_USERS` is set

**IPOs and extraction**
- `POST|GET ipos`, `GET ipos/{id}`
- `POST|GET ipos/{id}/documents`
- `GET documents/{id}/file`: the sanitised PDF
- `POST documents/{id}/extract`, then poll `GET jobs/{id}`
- `GET ipos/{id}/fields`, `GET ipos/{id}/fields/{name}/history`
- `POST ipos/{id}/fields/{name}/review`
- `POST ipos/{id}/fields/{name}/teach`

**Working, policy and exports**
- `GET ipos/{id}/working`
- `GET|PUT ipos/{id}/inputs`: analyst inputs such as the proposed allotment and the exposure book
- `POST ipos/{id}/policy/evaluate`
- `GET policy`: the rules in use, their clause references and who confirmed the version
- `POST policy/confirm` (checker): confirms the policy version once; recorded in the repository and the audit log
- `POST ipos/{id}/exports/working.xlsx`
- `GET ipos/{id}/note`, `POST ipos/{id}/exports/note.docx`

**Approval**
- `POST ipos/{id}/submissions`
- `POST submissions/{id}/decision`
- `GET ipos/{id}/approval`

**Learning, dashboard and audit**
- `GET learning/rules`, `POST learning/rules/{id}/decision`
- `GET dashboard`
- `GET ipos/{id}/audit`, `GET audit`, `GET audit/verify`

**Other**
- `GET /health`, `GET ai-mode`

Interactive docs are at `http://127.0.0.1:8000/docs` while the API runs.

### Frontend (`frontend/src/`)

| Route | Page | What it shows |
|---|---|---|
| `/` | `Landing.tsx` | Animated hero that traces a number to its page; the product story |
| `/signin` | `SignIn.tsx` | Password sign-in plus one-click demo accounts (maker.1, checker.1) |
| `/ipos` | `Home.tsx` | Dashboard: IPOs, their state, open work |
| `/ipos/:id/documents` | `Documents.tsx` | Drag-and-drop upload (guesses the document type) and a "What CapCheck needs" checklist |
| `/ipos/:id/review` | `Review.tsx` | Every value with its status. Filters: all / open / auto / confirmed. The cited quote sits beside the PDF with the box highlighted. Keys: `j`/`k` move, `a` accept, `e` correct |
| `/ipos/:id/decision` | `Decision.tsx` | "Policy checks": results ring, verdict, capacity gauge (proposed allotment against the limit), key facts, rules sorted fail-first |
| `/ipos/:id/note` | `Note.tsx` | IC note with a table of contents. Click a figure to see its fact or calculation; download XLSX or DOCX |
| `/learning` | `Learning.tsx` | Proposed and approved learned labels |

On every IPO tab, `components/ApprovalFlow.tsx` shows four steps: Documents → Values reviewed →
Submitted → Approved/Returned. The maker submits there; the checker approves (with a confirm
step) or returns the work with a reason.

**Look and feel:** white background, navy text and buttons, a yellow highlighter accent and
Inter only.

**CSS warning:** all stylesheets load globally, so class names must be unique across files.
Clashes have already broken pages twice (`.fact`, `.bar`, `.eyebrow`). Prefix new classes per
page.

---

## 5. Run it locally (Windows dev setup)

**Prerequisites:** Python 3.11+ with `uv`, and Node 20+.

### 1. Backend

```powershell
cd backend
uv venv .venv
uv pip install --python .venv -e ".[dev]"
.venv\Scripts\python -m capcheck.auth add-user maker.1 maker
.venv\Scripts\python -m capcheck.auth add-user checker.1 checker
```

The `add-user` command asks for a password. Users are stored in `backend/data/users.json`,
which is git-ignored.

### 2. Start the API (dev mode: in-memory store, no Docker, no AI)

```powershell
$env:CAPCHECK_COOKIE_SECURE="false"; $env:CAPCHECK_JOB_BACKEND="thread"; $env:CAPCHECK_AI_MODE="deterministic_only"; $env:CAPCHECK_DEMO_USERS="maker.1,checker.1"; .venv\Scripts\python -m uvicorn capcheck.api.main:app --host 127.0.0.1 --port 8000
```

### 3. Start the web app

In a second terminal:

```powershell
cd frontend
npm install
npm run dev
```

Open http://localhost:5173.

### 4. Load the Tonbo case

1. Get the input files from the official UC2 resource pack (see section 10), which Deepak
   shares outside GitHub. A text-layer copy of the price band ad that the extractor reads is
   in Deepak's `data_pack/public/`; the newspaper scans in the pack have no text layer.
2. Keep them in `data_pack/public/`, which is git-ignored. Never commit anything from the pack.
3. Sign in as maker.1, create an IPO, and upload both files on the Documents tab with the
   document types `rhp` and `price_band_ad`.
4. Extraction runs on its own. On the full RHP it takes a little while.

**Note:** the dev store is in memory, so restarting the API wipes IPOs and sessions.

### 5. OCR for scanned documents (optional, local only)

The two newspaper price band ads in the pack and the bank's policy extract are scans with no
text layer. CapCheck reads such pages with Tesseract (Apache-2.0) on the machine that runs the
API. No image or text leaves that machine, and nothing read from a scan is ever sent to a model.

**Windows**
1. Install Tesseract 5 from the UB Mannheim build: https://github.com/UB-Mannheim/tesseract/wiki
   (keep the English language data ticked; the default folder is `C:\Program Files\Tesseract-OCR`).
2. Add that folder to PATH, or tell CapCheck where the executable is:
   `$env:CAPCHECK_TESSERACT_CMD="C:\Program Files\Tesseract-OCR\tesseract.exe"`
3. Check in a new terminal: `tesseract --version` prints `tesseract 5.x`.

macOS: `brew install tesseract`. Debian/Ubuntu: `apt install tesseract-ocr`.

**Settings:** `CAPCHECK_OCR` (default `true`; `false` leaves scans unread and lists their pages as
needing OCR), `CAPCHECK_OCR_LANGUAGES` (default `eng`), `CAPCHECK_OCR_TIMEOUT_S` (per page, default
300), `CAPCHECK_TESSDATA_DIR` (only when Tesseract cannot find its `.traineddata` files).

**What it gives.** Upload `Tonbo_Price_Band_Ad_FE_scan.pdf` or the Jansatta scan as
`price_band_ad`; six newspaper pages take about 45 seconds. The headline figures are read:
price band, lot size, floor and cap as multiples of the face value, P/E at both ends, the peer
average P/E, the weighted average RoNW and the three timetable dates. The small-print table
of offer size and market capitalisation is not read from the scans: at their resolution its
digits misread, so those fields stay blank and come from the RHP (recomputed) or a text-layer
ad. On the Documents tab the job shows "OCR 6 pages"; on the Review tab such a value carries
"Read by OCR" and stays amber until a document with a text layer prints the same figure, or
a person confirms it. Two scans that agree with each other stay amber. In a conflict the OCR
reading ranks below any text layer.

**Policy clauses (Deepak, on the machine that holds the extract):**
```powershell
.venv\Scripts\python -m capcheck.policy.clauses find path\to\policy_extract.pdf          # proposals
.venv\Scripts\python -m capcheck.policy.clauses find path\to\policy_extract.pdf --write  # write them
.venv\Scripts\python -m capcheck.policy.clauses show
```
It reads the extract (OCR when scanned), finds the page that carries each rule's `locate`
words and the numbered heading above them, and writes only that section number and page into
`policy/rules/policy_v1.yaml`. Open the extract at each page and correct the section by hand
where needed. The decision page and the IC note then show "clause 4.2, page 7 of the policy
extract" on each rule; until then they say the clause is not yet linked. No sentence of the
policy is printed or stored.

### Full stack (Postgres, Redis, MinIO, workers, Caddy)

Copy `.env.example` to `.env`, fill in the passwords, then run `docker compose up --build`.

### Tests and checks (run before every push)

```powershell
cd backend
.venv\Scripts\python -m pytest
.venv\Scripts\python -m ruff check .
cd ..\frontend
npx tsc -b
npm run build
```

**Expected results:**
- **pytest:** around 380 tests pass (a few are skipped without Tesseract or the Tonbo files). Postgres tests are skipped unless a test database is
  running (`backend/scripts/test-db.sh`).
- **ruff:** clean.
- **tsc and the build:** no errors.

---

## 6. The demo story (what judges see)

1. The landing page shows the hero trace: a figure in the IC note goes back to its page in
   the RHP.
2. Sign in as **maker.1**. Open Tonbo; Documents shows the two files and their extraction
   results.
3. **Review:**
   - Most values are already GREEN, confirmed in two places.
   - The maker works through the AMBER ones, each with its quote and highlighted box beside
     the PDF.
   - The maker corrects one value, and CapCheck proposes a learned label.
4. **Decision:** the policy checks, the capacity against the ₹50 cr cap, headroom and key
   facts.
5. **IC note:** every figure is clickable to its source or formula. Download the Excel (live
   formulas) and the Word note.
6. The maker submits; this freezes a hashed snapshot.
7. Sign in as **checker.1** and approve. The maker cannot approve their own work.
8. **Audit:** `/api/audit/verify` shows that the chain is intact. Every AI call is logged by
   hash.

**Before the demo:** delete any leftover learned rules from test runs in
`backend/data/objects/learning`.

---

## 7. Known gaps and limits

These are honest; say them if a judge asks.

- **Policy clauses are not linked yet.** The decision page and the IC note say "not yet linked
  to the policy extract" on every rule until the clause tool (section 5) has been run on the
  bank's extract. Every conclusion is "blocked" until a checker presses "Confirm policy" on
  the decision page (once per policy version, recorded in the audit log); do that before the demo.
- **Scanned ads give the headline only.** OCR reads the price band, lot size, dates and ratios
  from the newspaper scans; the offer-size table misreads at the scans' resolution and is left
  blank. Every OCR value waits for a text-layer document or a person.
- **One reference RHP.** The extractor and answer keys are tuned on Tonbo. A second RHP with a
  different layout is the biggest unknown.
- **AI paths need live keys.** The AI label check is tested with a stub model. The remote
  OpenAI path has not been run end to end with a real key in the demo build.
- **Docker / Postgres untested from the UI.** Dev runs on the in-memory store. The full
  Docker stack and Postgres repository are tested by the test suite, but not yet driven
  through the UI.
- **No deployment yet.** AWS is planned, not live.
- **README status table is out of date.** It still says the IC note and review UI are "in
  progress"; both are done.
- **No browser end-to-end tests.** The UI was checked by hand at 1920, 1366 and 1024 px wide.

---

## 8. Where to help: enhancement ideas

Roughly in order of value for the judges. Pick one, tell Deepak, and work on a branch.

**Read section 10 first.** The bank's own spec and expected output show bigger gaps than the
list below: missing fields, the full-book and allotment calculations, anchor analysis, the
exposure limits table and the IC note sections. Those gaps carry the scoring weight, so they
come before polish.

### High value

1. **Second RHP.**
   - Run CapCheck on a different recent mainboard IPO RHP.
   - Fix what breaks, mostly label patterns in `fields_v1.yaml` and table reading in `pdf/`.
   - Add an answer key in `eval/answer_keys/` and report the score honestly.
   - This is the strongest proof that it generalises.
2. **Policy clause linking.**
   - OCR the policy extract (it stays local and never goes to a remote model).
   - Fill each rule's `clause` in `policy_v1.yaml`.
   - Show the clause on the decision page and in the IC note.
3. **Repeatable demo seed.**
   - Write a `backend/scripts/seed_demo.py` that signs in, creates the Tonbo IPO, uploads both
     PDFs from `data_pack/public/`, waits for extraction and optionally accepts AMBER values.
   - Use the CSRF header `X-Requested-With: capcheck`.
4. **Deploy.**
   - Bring up the Docker stack on one small EC2 instance in ap-south-1 behind Caddy with HTTPS,
     with Postgres and S3 with SSE-KMS.
   - Add a budget alarm and write down the monthly cost.
   - Judges score deployment feasibility and cost.
5. **Measured time saving.**
   - Time a manual working of the Tonbo figures against CapCheck (upload to approved note).
   - Report only what we measured.

### Medium value

6. **End-to-end tests** with Playwright for the demo path: sign in → review → submit → approve
   → download.
7. **Live AI run.**
   - Run `remote` mode on the public RHP with a real key, then `local_only` with Ollama.
   - Record tokens and cost per IPO from the audit log.
8. **Conflict register in the UI.**
   - Show the conflicting sources side by side and let the maker pick one, recording the reason.
9. **Done (14 Dec): peer comparison** on the decision page, in the Excel working and in the IC
   note, from the RHP's Basis for Offer Price section, with citations. Still open: the peer
   figures printed once (revenue, face value, basic EPS, NAV) stay AMBER until a person confirms them.
10. **Exposure book upload.**
    - Upload the bank's current exposure book (CSV/Excel) instead of typing inputs.
    - Headroom and the group cap then come from real data.

### Polish

11. **Accessibility pass:** keyboard focus, contrast, ARIA on the review list and PDF viewer.
12. **Narrow-screen layout:** tablet width for the review and note pages.
13. **README:** refresh the status table and add screenshots.
14. **Short demo video** (2–3 minutes) as a backup for the finale.

---

## 9. How we work together

- **`main` is what we demo.** Work on a branch (`feature/<short-name>`) and open a pull
  request; Deepak merges.
- **Commits:** keep them small, with a clear message in plain English. Add no AI
  co-author/attribution lines.
- **Before pushing:**
  - run the tests and checks in section 5;
  - check `git status` for anything secret or from `data_pack/`.
- **Secrets:** the OpenAI key lives only in `.env` on your own machine. Never paste it into
  chat, issues or code.
- **Backend changes:** add or update a test in `backend/tests/`. The engine, policy and
  extraction are all covered.
- **UI changes:** keep the white, navy and yellow style with Inter only, keep page-prefixed
  class names, and check the page at 1366 px and 1920 px wide.

---

## 10. The official UC2 resource pack, and where CapCheck falls short of it

The organisers gave every team a resource pack: a folder named `Hackathon Final/`, with
`usecase 2_IPO Working Note/` inside. It is **classified Confidential** by the bank. Rules
for it:

- It lives outside the repo. Never commit it, never paste its contents into issues or chat
  tools, and never send any file to a remote AI service.
- The two governance documents are the real marking scheme, so read them first.
- The bank's expected output contains internal figures and one sheet of unrelated personal
  notes. Use it only to learn the structure and method. Do not copy its internal numbers or
  that sheet anywhere.

### What is in it

| Folder | File | What it is | Text layer |
|---|---|---|---|
| 01_Governance | Detailed Problem Statement | Scope, MVP stages, controls, **evaluation weights**, demo scenario, deliverables | docx |
| 01_Governance | Detailed Data Document | **Field dictionary**, formulas, source hierarchy, data-quality rules, output schema | docx |
| 01_Governance | Read Me | Package guide, permitted use, final submission checklist | docx |
| 02_Public_Input_Data | Tonbo RHP (554 pages) | Same file we already use | yes |
| 02_Public_Input_Data | Price band ads (FE, Jansatta) | Newspaper scans | **no, needs OCR** |
| 02_Public_Input_Data | Anchor Intimation Letter | Anchor investor list: name, shares, price, value | yes |
| 02_Public_Input_Data | POSTANCHOR_PARAMETERS_TONBO | NSE security parameters after the anchor book | yes |
| 02_Public_Input_Data | Issue Information - NSE India | NSE issue page snapshot | yes |
| 02_Public_Input_Data | Rating Rationale | Crisil rating rationale (gives the rating for the BBB- check) | yes |
| 02_Public_Input_Data | Chittorgarh / InvestorGain / NSE links | Links only; we need dated snapshots, not live scraping | docx |
| 03_Redacted_Internal_Data | Equity_Investments_IPO_Extract (13 pages) | The bank's Investment Policy extract | **no, scanned: OCR locally** |
| 03_Redacted_Internal_Data | Capital Market Exposure (pptx) | Regulatory and internal capital-market limits and current utilisation | yes |
| 04 Expected Output | Tonbo .xlsx and .docx | The bank's own IPO Working and IC note, which is our target format | yes |

### How the bank will score (Problem Statement, section 10)

| Area | Weight | Bank's acceptance bar | CapCheck today |
|---|---|---|---|
| Extraction accuracy | 20% | ≥95% of mandatory fields | Strong on RHP financials (108/108 on our key); several mandatory fields not extracted yet (see below) |
| Numerical accuracy | 20% | 100% of formula-driven calcs | Decimal engine with lineage; missing several bank calcs (see below) |
| Source traceability | 15% | 100% of material facts linked | Strong: page, box and quote for every value |
| Policy compliance | 15% | All applicable limits tested | 7 checks done; regulatory and internal exposure limits missing; clauses still "TBC" |
| Output completeness | 10% | ≥90% of standard note sections | Note lacks several of the bank's sections (see below) |
| Productivity | 10% | ≥60% less first-draft time | Not measured yet |
| Usability and auditability | 10% | Correct, approve, regenerate, version history | Strong: review, maker-checker, versions, audit chain |

The demo the bank asks for must show:
- one extracted-table validation;
- one valuation calculation;
- one policy-limit check;
- **one source conflict**;
- one reviewer override.

The pack itself contains real conflicts we can use, for example:
- the P/E is printed slightly differently in two places in the expected note;
- capital-market exposure has different figures in the exposure deck and in the working;
- the profitability rule reads differently in two places.

### Gaps against the bank's field dictionary and expected output

**Extraction** (Data Document 4.1–4.4):
- **Done (15 Dec):** issuer and issue facts (incorporation date, offices, CIN, open and
  close dates, listing exchanges, lead managers, registrar, underwriters, objects of the
  issue as printed), promoters, and promoter / promoter group / public / employee trust
  holding before the issue. Sector and issue type are analyst inputs. Post-issue holdings
  are not printed in the RHP (placeholders), so they stay blank;
- operating cash flow and contingent liabilities;
- **Done (14 Dec):** NAV per share, RoNW, weighted averages and the peer comparison table,
  from Basis for Offer Price (peer RoNW is printed NA for four of five peers: blank, flagged);
- the anchor book, from the anchor letter;
- the credit rating, from the rating rationale;
- the issue split by category (QIB / NII / retail / employee) and the anchor portion, from
  the NSE post-anchor parameters.

**Calculations** (Data Document 4.2–4.5 and the expected working):
- **Done (13 Dec):** the full book; allotment scenarios (expected allotment, whole lots,
  face value, % of the company); the 1% holding test on the expected allotment; stop-loss per
  share; and the limits table, loaded from a limits-book JSON. They reproduce the bank's
  Tonbo working to the share. The demo limits book lives outside the repo in
  `data_pack/internal/`.
- **Done (14 Dec):** annualised stub EPS and P/E at both ends of the band (the stub is a
  loss, so the stub P/E is shown as not meaningful), plus price-to-book on the stated NAV.
- **Free float:** offered shares over total shares.
- **Done (14 Dec):** EV, EV/EBITDA and CAGR (FY25-FY26 only: FY24 is standalone), peer
  median P/E and the premium or discount to it; the stated average, highest and lowest P/E
  are recomputed and compared.
- **Anchor analysis:** allocation value, share of the anchor book, domestic institutional
  share, top-5 and top-10 concentration, and the count of mutual fund schemes.
- **Done (13 Dec):** the statutory 30% shareholding limit (Banking Regulation Act section
  19(2), at paid-up value) and the cost of funds while the bid money is blocked.

**Policy checks:**
- **Done (15 Dec):** an "RBI defaulter list" check, recorded by a person as an analyst input
  and shown in the policy guidelines table;
- profitability for 3 years, or 2 for tech-led companies;
- every check needs its exact clause from the OCR'd policy, and the policy version must be
  set. The bank says an uncertain policy version blocks any automated conclusion; we already
  do that.

**IC note sections in the bank's format:** **Done (15 Dec)**, all of the below; the
regulatory limits are a paragraph from the statutory limit and the limits table rather than
a separate table.
- the memo header (Date, To, From, Subject);
- an executive summary table;
- promoter background;
- the business overview;
- competitive strengths and strategies, as AI TEXT with citations;
- the limits table and current exposure summary;
- the proposal: QIB, anchor, full book, expected oversubscription and allotment, days the
  money is blocked, listing date, stop-loss;
- the policy guidelines table and deviations;
- the regulatory limits table;
- recommendation fields, left blank for the committee, because CapCheck never recommends;
- an annexure: directors, key financial numbers, shareholding before and after, P/E, and
  the peer comparison.

**Other inputs:**
- **Public snapshots:** NSE, Chittorgarh and InvestorGain, uploaded as dated files with the
  time they were taken. GMP must be shown with its source, timestamp and a non-reliance
  caveat.
- **Exception report:** it must also list stale market data and unsupported calculations.

**Deliverables still to write:**
- the evaluation report: accuracy, latency, completeness and failure cases;
- a technical note;
- the sample outputs.

---

## 11. AWS sandbox rules (from the organisers' participant guide)

**Account and region**
- Each team gets one AWS account in ap-south-1 (Mumbai) with a **USD 100** budget for
  everything.
- At 100% of the budget the account is suspended, and EC2 and RDS are stopped.
- Billing lags by hours, so aim to finish under USD 90.

**Sign-in**
- Sign in only through the IAM Identity Center portal, with MFA.
- Everyone has their own login. Never share a sign-in.
- Creating IAM users and access keys is blocked. The app must use an **IAM role** (an EC2
  instance role or task role).
- Our S3 storage already falls back to the role when no keys are set, so leave
  `CAPCHECK_S3_ACCESS_KEY` empty on AWS.

**Allowed resources**
- EC2: only t2/t3/t3a/t4g, or m5/m6i/c5 in large or xlarge.
- RDS: only db.t3/db.t4g.
- No Reserved Instances, Bedrock provisioned throughput or fine-tuning.

**Avoid (they drain the budget)**
- NAT gateways, load balancers, idle Elastic IPs and public IPv4 addresses;
- EKS, OpenSearch Serverless, and SageMaker endpoints;
- anything left running overnight.
- Stop or delete resources after every session, and tag everything `Owner=<name>` and
  `Project=<team>`.

**Security**
- Secrets go in SSM Parameter Store (SecureString) or Secrets Manager, never in code.
- S3 Block Public Access stays on.
- No SSH open to 0.0.0.0/0; use Session Manager.

**Data**
- Use only synthetic or public data in the sandbox.
- Do not upload the bank's internal files there. Demo with the public Tonbo files and type
  the internal limits as analyst inputs.

**Bedrock**
- Bedrock on-demand is available in the account. It would let the AI stay inside AWS in
  India, which is a better story than an external API.
- Adding it as a route in `llm/gateway.py` is a good task.
- Check model access and region first.

**Support**
- The organisers' Google Chat space (via a shared request sheet), 10am–6pm, with a response
  within about 2 hours.

**Cleanup checklist before the finale:** delete stacks, EC2, RDS, S3 buckets, secrets and
Elastic IPs. Then confirm the next day that spend has stopped growing.

---

## 12. What the bank told participants on the clarification call (14 Dec 2026)

Notes from the bank's use-case owner on the call. They change priorities, so read them
before picking work.

**What the first prototype round expects**
- Cover what the pack asks for in its current form, aiming for roughly 75–80% of it with
  accuracy; later rounds make it more accurate and usable. Breadth of coverage matters more
  than perfecting one area now.

**Upper vs lower price band**
- The bank always evaluates an investment at the **upper** price band.
- Exchange data and other sources are often published at the **lower** band, so the desk
  converts figures from the lower to the upper band by hand today. CapCheck should do this:
  every price-dependent figure at both ends of the band, the upper band used for the
  decision, and any figure a source prints at the lower band recomputed and shown at the
  upper band with its formula.
- **Done (15 Dec):** `engine/band.py` builds the working at both ends. Every metric whose
  inputs include the price (market cap, offer size, P/E, full book, and any valuation ratio
  added later) is shown at the lower and upper band, with the change, and each figure a
  document prints at either end is recomputed and checked. The policy is also run at both
  ends and any check whose result differs is named. Shown on the decision page
  (`GET /api/ipos/{id}/price-band`), in a "Price band" Excel sheet with live formulas, and in
  an IC note section.
- **Done (15 Dec):** source ranking for conflicts (`domain/sources.py`). Stock exchange (NSE
  files) ranks first, then offer documents (RHP, price band ad, abridged prospectus, anchor
  letter), then the DRHP, then market data sites. A conflict keeps every source's reading
  (`ExtractedField.readings`, migration 0003), best ranked first, and marks a suggestion when one
  source outranks all that disagree with it; equal ranks get none. A third document joins an open
  conflict instead of replacing it. Nothing is applied automatically: on the review page a maker
  picks a source ("Use this value") with a reason (review action `resolve`), the readings set
  aside stay on record, and the Excel conflict register shows the suggestion, or the value
  chosen, by whom and why.
- **Done (15 Dec): one-step flow, "Upload and results" tab.** The maker drops every file at
  once (PDFs and the limits-book JSON) and pastes links; CapCheck works out each PDF's type from
  its opening pages (`pipeline/classify.py`, rules, offline: all six Tonbo public files are
  typed correctly) and asks only when unsure, before storing. Links to public PDFs (SEBI, BSE,
  issuer) are downloaded once on the click (`pipeline/links.py`: https only, public addresses
  only, each redirect re-checked, size cap, must be a PDF); NSE links are refused by design and
  shown as "open in your browser, then upload the saved file", which records the link and the
  time (`documents.source_url`, `retrieved_at`). New types `nse_pre_anchor` and `nse_ratios`
  are kept as evidence. "Read everything" (`POST /api/ipos/{id}/run`) reads each document in
  order (RHP, DRHP, price band ad, anchor letter, NSE), one after another so each is
  cross-checked against the earlier ones; `GET /api/ipos/{id}/results` returns the policy
  answer, what is still to do (values to confirm, conflicts, missing inputs and documents) and
  the downloads. On the real Tonbo files: 352 values verified by the checks, 39 to confirm, no
  conflicts. The AI still never supplies a number; maker review and checker approval are unchanged.

**Which source wins a conflict**
- The stock exchanges (NSE/BSE) and the offer documents are the primary sources; the
  exchange data is treated as correct. Investor sites such as Chittorgarh also publish IPO
  data and often disagree; when they do, the bank goes back to the exchange.
- CapCheck still never picks a value silently (the pack requires an exception), but the
  conflict register should rank the sources and propose the exchange or offer-document value
  as the default resolution, with the reason.

**Getting NSE data (no API)**
- NSE has no public API. For the prototype, download the files manually and build around
  them; the bank may arrange API access later if the solution works. Do not build a bot
  against nseindia: it blocks automated access.
- The NSE "Issue Information" page for each IPO has: price range, employee discount, face
  value, tick size, bid lot, minimum order quantity, maximum retail amount, and downloads
  for the Ratios / Basis of Issue Price, the RHP, bidding centres, sample application forms,
  Security Parameters (Pre Anchor), Security Parameters (Post Anchor) and the anchor
  allocation report.
- The NSE upcoming-issues page shows live bid details: bids and subscription (number of
  times) on NSE and consolidated across exchanges. That is the real subscription to compare
  with the allotment scenarios.
- Every downloaded file should carry its source URL and the date and time it was downloaded
  (the pack's Read Me requires this for public snapshots).

**AI models**
- For the prototype, Claude, Gemini or open-source models are fine. Inside the bank they
  work with Microsoft Copilot. CapCheck's model-agnostic gateway (and the rule that the
  model never produces a number) fits this; an Azure OpenAI route would match the bank's
  own stack.
