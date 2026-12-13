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
| PDF reading | `pdf/` | Word positions, hidden-text removal, table reader, section locator from the RHP table of contents (43/43 Tonbo sections found) |
| Extraction | `extract/candidates.py`, `extract/fields_v1.yaml`, `extract/price_band_ad_v1.yaml` | Rules extractor for 27 RHP fields plus the price band ad; each value carries page, box and quote |
| Verification | `extract/verify.py` | GREEN / AMBER / RED tiers: anchor, round trip, agreement across pages, accounting identities |
| Learning | `extract/learning.py`, `api/learning.py` | When a maker corrects a value, CapCheck proposes the row name as a new label. A different checker approves it; no model training is involved |
| Pipeline | `pipeline/` | Extraction jobs and the job runner |
| Metrics | `engine/metrics.py`, `engine/working.py` | Decimal metrics with lineage; document figures are recomputed and matched |
| Policy | `policy/engine.py`, `policy/rules/policy_v1.yaml` | 7 checks: BBB- rating, ₹2,000 cr market cap, 3-year profit, 10% free float, <1% bank holding, ₹50 cr group cap, 5% stop-loss. Also computes headroom and the binding limit |
| Excel | `exports/excel.py` | IPO Working with live formulas reconciled to the engine, exception report and conflict register |
| IC note | `note/` | Note model, builder and DOCX export. Each line is labelled FACT, CALC, INPUT or AI TEXT |
| LLM | `llm/gateway.py`, `llm/label_check.py`, `llm/safety.py` | One gateway for every model call: routing by data class, JSON schema output, token and USD caps, number guard, audit |
| Auth | `auth.py` | Sessions; maker, checker and admin roles; lock-out after failed sign-ins; demo sign-in |
| Review | `review.py`, `api/review.py` | Field review (accept, correct, reject), versioned analyst inputs, hashed submission, independent approval, stale detection |
| Audit | `audit/chain.py`, `db/audit_store.py` | Hash-chained events with signed checkpoints; `/api/audit/verify` checks the chain |
| Storage | `store/repo.py` (memory), `store/sql.py` + `db/` (Postgres + Alembic) | Append-only evidence; the database role cannot update or delete audit rows |
| Evaluation | `evaluation/score.py`, `eval/answer_keys/` | Scores extraction against hand-built answer keys. Tonbo: 104 of 104 right, 0 silent errors |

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
| `/ipos/:id/decision` | `Decision.tsx` | "Can AU invest?": results ring, verdict, capacity gauge (proposed allotment against the limit), key facts, rules sorted fail-first |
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

1. Download the Tonbo Imaging RHP and its price band advertisement. Both are public, from
   SEBI or the stock exchanges.
2. Keep them in `data_pack/public/`, which is git-ignored.
3. Sign in as maker.1, create an IPO, and upload both files on the Documents tab with the
   document types `rhp` and `price_band_ad`.
4. Extraction runs on its own. On the full RHP it takes a little while.

**Note:** the dev store is in memory, so restarting the API wipes IPOs and sessions.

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
- **pytest:** around 246 tests pass. Postgres tests are skipped unless a test database is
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

- **Policy clauses read "TBC".** The scanned Investment Policy extract has not been OCR'd and
  linked yet, so the decision page hides the clause column. Rules are marked draft until a
  checker confirms them (`confirmed_by: null` in `policy_v1.yaml`).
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
9. **Peer comparison** on the decision page: P/E and other multiples against listed peers, as
   printed in the RHP's Basis for Offer Price section, with citations.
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
