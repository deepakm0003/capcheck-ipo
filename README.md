# CapCheck IPO

**No cap. Every number checked.**

CapCheck reads an IPO's public offer documents and prepares the first draft of the bank's IPO Working (Excel)
and Investment Committee note (Word). Every figure carries its file, page and exact quote, every calculation
runs in code, the investment policy is tested as versioned rules, and a second person must approve the work.

> **AI reads, code calculates, a person decides.** The language model never produces a number, and CapCheck
> never makes or suggests an investment decision.

Team IIIT Delhi · AUreka 2026 · UC2: AI-Powered IPO Note and Investment Working Automation

**Live demonstration:** <https://dcf5te1lax01l.cloudfront.net> (press "Open the live demo"; no password needed)

## Contents

- [What it does](#what-it-does)
- [Results](#results)
- [System design](#system-design)
- [Design principles](#design-principles)
- [AI models](#ai-models)
- [Security](#security)
- [Run it](#run-it)
- [Deploy on AWS](#deploy-on-aws)
- [Repository layout](#repository-layout)
- [What is built](#what-is-built)
- [Known limits](#known-limits)

## What it does

| Step | What happens | Who |
|---|---|---|
| 1. Upload | Add the RHP, abridged prospectus, price band advertisement, anchor letter and exchange sheets, as files or SEBI/BSE links | Analyst (maker) |
| 2. Read and check | Each figure is read by rules with its page and quote, then confirmed by a second check or sent to a person | CapCheck |
| 3. Review | Settle the values CapCheck was not sure about, and any conflict between documents | Analyst |
| 4. Policy checks | Seven policy rules and the capital market exposure limits, with the room left under each | CapCheck; a checker confirms the rules |
| 5. Note and working | Download the Excel working with live formulas and the Word note with a source for every number | Analyst |
| 6. Approve | Approve the exact version submitted, or return it with a reason | Checker, never the person who prepared it |

## Results

Scored against answer keys built by hand from the printed pages, 19 and 20 December 2026. **Across ten IPOs and
1,797 values, no wrong value is marked verified by the current code.**

| Document set | Values in key | Wrong values marked verified | Verified automatically | Right or sent to a person |
|---|---|---|---|---|
| Tonbo: RHP, price band ad, anchor letter, two NSE sheets | 510 | 0 | 432 of 504 (85.7%) | 100% |
| GVF RHP | 117 | 0 | 93 of 115 (80.9%) | 99.1% |
| Encube RHP | 207 | 0 | 137 of 203 (67.5%) | 100% |
| Svatantra RHP | 128 | 0 | 104 of 123 (84.6%) | 100% |
| Jindal Supreme RHP | 131 | 0 | 107 of 130 (82.3%) | 100% |
| Molbio Diagnostics RHP | 120 | 0 | 84 of 118 (71.2%) | 100% |
| Carlsberg India RHP | 153 | 0 | 109 of 153 (71.2%) | 100% |
| Krishna Buildspace RHP | 151 | 0 | 111 of 150 (74.0%) | 100% |
| Atomberg Technologies RHP | 115 | 0 | 75 of 113 (66.4%) | 91.2% |
| **Sagar Defence Engineering RHP (held out)** | 165 | 0 | 100 of 157 (63.7%) | 96.8% |

A value printed once, with nothing to check it against, goes to a person even when it is right. That is why
coverage is lower on RHPs whose peer and KPI figures appear only once. A figure invented where the document
prints [●] counts as a wrong value. All but the last row are development scores: the extractor was improved
while it was measured on those documents. Nothing in it has been changed because of Sagar Defence.

<details>
<summary><b>First runs on prospectuses CapCheck had never seen</b></summary>

For six RHPs the key was written by hand before CapCheck had seen the document, and CapCheck was then scored on it
once. For the first five, the misses were fixed afterwards with general rules.

| RHP, first run | Values in key | Wrong values marked verified | Verified automatically | Right or sent to a person |
|---|---|---|---|---|
| Svatantra | 128 | 0 | 60.2% | 100% |
| Jindal Supreme | 131 | 0 | 3.1% | 61.5% |
| Molbio Diagnostics | 120 | 0 | 9.3% | 54.2% |
| Carlsberg India | 153 | 0 | 51.0% | 86.9% |
| Krishna Buildspace | 151 | 3 | 32.0% | 80.7% |
| Sagar Defence Engineering (latest) | 165 | 0 | 63.7% | 96.8% |

On the last three first runs, between a third and two thirds of the values were verified automatically. That, not
the first table, is what to expect on an RHP whose layout CapCheck has not met. The three wrong values on Krishna
Buildspace were peer company names, each joined from parts of two names that wrap over several lines; no figure was
wrong and marked verified. The reader now splits such names correctly, and a name that reads like parts of two
names can no longer be marked verified.

</details>

## System design

### 1. Overview

```mermaid
flowchart LR
    U["Analyst and checker<br/>(browser)"] -->|HTTPS| C["Caddy<br/>web app, security headers"]
    C -->|/api| A["API<br/>FastAPI, roles, review rules"]
    A -->|scan every upload| V["ClamAV"]
    A -->|queue| Q[("Redis")]
    Q --> P["Parsing worker<br/>reads the PDFs<br/>no internet access"]
    Q --> L["AI worker<br/>optional"]
    A --> D[("PostgreSQL<br/>insert and read only<br/>for evidence and audit")]
    P --> D
    L --> D
    A --> F[("Documents<br/>originals and<br/>cleaned copies")]
    P --> F
    L -.->|public documents only| M["OpenAI"]
    L -.->|or a local model| O["Ollama, Qwen3 8B"]
    A --> X["Excel working<br/>Word note<br/>exception report"]
```

The parsing worker opens files that come from outside, so it has no route to the internet. Only Caddy publishes
ports. With the AI off, the AI worker makes no calls and every figure is still read.

### 2. From a PDF to a checked working

```mermaid
flowchart TD
    A["Upload"] --> B["Check the file<br/>real PDF, size, virus scan,<br/>scripts and links removed"]
    B --> C["Recognise the document type<br/>and find its chapters"]
    C --> D["Read each field by rules<br/>value, page, box, quote"]
    D --> E["Verify<br/>second printing or arithmetic"]
    E --> F["Compare documents<br/>exchange, then offer documents,<br/>then market data sites"]
    F --> G["A person settles<br/>what is open"]
    G --> H["Calculate in Decimal<br/>offer, valuation, anchor book,<br/>allotment, limits"]
    H --> I["Test the policy rules"]
    I --> J["Excel working with live formulas<br/>reconciled to the engine"]
    I --> K["IC note<br/>every number is a reference"]
```

### 3. How one value is trusted

```mermaid
flowchart TD
    S["A value is read"] --> Q1{"Is the quote on<br/>the cited page?"}
    Q1 -->|no| R["RED<br/>withheld"]
    Q1 -->|yes| Q2{"Do all sources<br/>agree?"}
    Q2 -->|no| X["Conflict register<br/>withheld until a person chooses"]
    Q2 -->|yes| Q3{"Printed again elsewhere,<br/>or proved by arithmetic?"}
    Q3 -->|yes| G["GREEN<br/>verified"]
    Q3 -->|no| Y["AMBER<br/>sent to a person"]
    Y --> H["Accept as printed, or correct<br/>with a reason"]
    R --> H
    X --> H
    H --> N["New version saved<br/>the old one is kept"]
    style G fill:#d8f3e3,stroke:#14804a,color:#111
    style Y fill:#fff0c2,stroke:#b07a00,color:#111
    style R fill:#fbdcdc,stroke:#b42323,color:#111
    style X fill:#fbdcdc,stroke:#b42323,color:#111
```

Only verified values, or values a person has settled, enter the calculations.

### 4. Two people, one decision

```mermaid
sequenceDiagram
    actor M as Maker
    participant A as CapCheck API
    participant L as Audit log
    actor K as Checker
    M->>A: Review values and enter the bank's inputs
    A->>L: Record each change
    M->>A: Submit for approval
    alt Critical values are still open
        A-->>M: Refused unless a written reason is given
        M->>A: Submit with a reason
    end
    A->>A: Freeze the exact versions and hash them
    A->>L: Record the submission
    K->>A: Open the submission
    alt Checker prepared part of it
        A-->>K: Refused
    else Independent checker
        K->>A: Approve, or return with a reason
        A->>L: Record the decision and sign a checkpoint
    end
    Note over M,K: Any later change makes the approval stale, and the outputs say so
```

Approving while critical values are open also needs a written reason from the checker. Those values stay marked as
open, and the Excel working, the note and the audit log say so.

### 5. Where the AI is allowed

```mermaid
flowchart LR
    T["Text of a document"] --> K{"AI mode"}
    K -->|deterministic_only| N["No AI<br/>RHP passages shown as printed"]
    K -->|local_only| O["Open model on<br/>the bank's own server"]
    K -->|remote| P{"Marked public?"}
    P -->|yes| R["OpenAI"]
    P -->|no| O2["Never sent outside"]
    O --> G["Guards<br/>fixed reply format, no numbers,<br/>no advice wording"]
    R --> G
    G --> W["1. Label check: can only send a value to review<br/>2. Background text: a person accepts it first"]
```

### 6. On AWS

```mermaid
flowchart LR
    J["Judges and users"] -->|HTTPS| CF["CloudFront<br/>HTTPS both ways,<br/>nothing cached"]
    CF --> E
    subgraph R["AWS Mumbai, ap-south-1"]
        subgraph E["One EC2 server, encrypted disk"]
            D["Docker Compose<br/>Caddy, API, workers,<br/>PostgreSQL, Redis, ClamAV"]
        end
        S["SSM Parameter Store<br/>passwords, optional AI key"]
        B["Private S3 bucket<br/>code bundle"]
        MM["Systems Manager<br/>installs, no SSH"]
    end
    S --> E
    B --> E
    MM --> E
```

One small server is enough for the demonstration. To read more IPOs at once, add parsing workers; the API keeps no
state apart from the sign-in throttle. For production, move the database to RDS and the documents to S3 with SSE-KMS
(S3 storage is already supported by one setting).

## Design principles

- **Every number has a receipt:** source file, page, bounding box and verbatim quote.
- **The AI never writes a number:** figures are read by rules from the document and checked in code.
- **Never guess, never silently choose:** missing fields stay blank and flagged, and conflicting sources go to a
  conflict register for a reviewer.
- **Open values stay visible:** nothing is marked verified just because it was submitted or approved.
- **Policy as code:** versioned YAML rules with clause references, confirmed by a checker before the engine gives an
  automated conclusion.
- **Tamper-evident history:** every event is hash-chained to the one before. After each checker decision the app signs
  a checkpoint with an Ed25519 key the database never holds; the audit check compares the log with it, which catches
  deleted recent events and a rebuilt chain.
- **Data stays in the bank:** confidential documents are processed only by local models, and a kill switch turns the
  AI off entirely.

## AI models

The AI does two jobs only: a second check of table row labels (it can send a value to review, never verify one) and
short background paragraphs for the IC note (rejected if they contain a number or advice wording). Accuracy is the
same with the AI off. Measured on the five Tonbo documents, 18 December 2026:

| Mode | Model | Values changed | Background paragraphs kept | Time | Cost |
|---|---|---|---|---|---|
| remote (public documents only) | OpenAI, configured in `CAPCHECK_OPENAI_MODEL` | 0 | 6 of 6 | about 1.5 minutes | about USD 0.013 per IPO |
| local_only | Qwen3 8B through Ollama, on a laptop CPU without a GPU | 0 | 3 of 6 (3 rejected by the number and advice guards) | about 7 minutes | none |
| deterministic_only | none | n/a | RHP passages shown as printed | about 30 seconds | none |

Two open-weight models were then measured on the eight RHPs scored by then, on one Tesla P100 GPU (19 and 20 December
2026, Ollama 0.12.6, `python -m capcheck.evaluation.ai_check`). Swapped labels are real row labels offered on
purpose as a field they are easily confused with; the model should reject them.

| Measure | Qwen3 8B (default) | Qwen3 14B |
|---|---|---|
| Correct labels accepted | 245 of 257 (95.3%) | 209 of 257 (81.3%) |
| False alarms (a correct label sent to a person) | 12 | 48 |
| Swapped labels caught | 187 of 228 (82.0%) | 213 of 228 (93.4%) |
| Background paragraphs kept by the guards | 17 of 33 | 21 of 33 |
| Average model time per RHP | 33 seconds | 57 seconds |

The 8B model is the default: it is faster and raises far fewer false alarms. The 14B model misses fewer swaps.
Neither reads or changes a figure, so neither changes the accuracy scores above.

To run the local model, install [Ollama](https://ollama.com), run `ollama pull qwen3:8b`, and set
`CAPCHECK_AI_MODE=local_only` (`CAPCHECK_OLLAMA_URL` and `CAPCHECK_OLLAMA_MODEL` choose the server and model).

## Security

| Area | Control |
|---|---|
| Uploads | Must be a real, unencrypted PDF within the size and page limits; scanned by ClamAV; scripts, launch and link actions and embedded files are removed from the copy people open |
| Isolation | The parsing worker, database and queue sit on an internal network with no internet access; containers run as non-root with read-only file systems and no Linux capabilities |
| Sign-in | scrypt password hashes, signed HttpOnly and SameSite=Strict cookies, limits on failed sign-ins per name and per address |
| Roles | Checked on every request; nobody can approve work they prepared |
| Evidence | The application's database role can insert and read evidence and audit rows but cannot update, delete or truncate them |
| Audit | SHA-256 hash chain with signed checkpoints, checked at `/api/audit/verify` |
| Secrets | Read from the environment only; `.env` is git-ignored; on AWS they come from SSM Parameter Store. Outside development the API refuses to start without a session secret of at least 32 characters |
| Demonstration mode | One-click sign-in is refused unless `CAPCHECK_ENV` is `dev`, `test` or `demo` |

Designed to align with RBI's Guidance on Model Risk Management (Dec 2026), the RBI IT Governance Master Direction
(2023), CERT-In Directions (2022) and the OWASP Top 10 for LLM Applications (2025). This is not a certification.

## Run it

You need Docker. The idle stack uses about 1.4 GB of memory, 1 GB of it ClamAV.

```bash
cp .env.example .env      # the first lines say what to fill in; never commit .env
mkdir -p local/users      # on Linux also: sudo chown 10001 local/users (the containers run as user 10001)
docker compose run --rm manage python -m capcheck.auth add-user maker.1 maker     # asks for a password
docker compose run --rm manage python -m capcheck.auth add-user checker.1 checker
docker compose up --build
```

Open `https://localhost` (health check: `/health`). On start, a one-off service creates the database schema as the
schema owner; the API waits for it and for the virus scanner. Documents are kept on the shared `documents` volume; set
`CAPCHECK_STORAGE_BACKEND=s3` for a bucket with SSE-KMS reached through the instance role.

### Run the tests

```bash
cd backend
uv venv .venv && uv pip install --python .venv -e ".[dev]"
.venv/Scripts/python -m pytest        # Windows (use .venv/bin/python on Linux/macOS)
```

Tests that need the RHP files skip themselves, because the PDFs are not in the repository. GitHub runs the lint, the
tests, the database rules on PostgreSQL and the web build on every push.

### Set up the Tonbo demonstration

Put the public Tonbo PDFs in a folder outside the repository and run the setup script. It uploads and reads them
through the API, and `--conflict` adds a synthetic market data snapshot (labelled as synthetic on its face, with a lot
size one share off) so the conflict register has something to show. It never accepts a value; a person does that. The
bank's own figures (application amount, limits book) are passed from files outside the repository.

```bash
cd backend
python scripts/demo_setup.py --url https://localhost --insecure --docs ../../data_pack/public \
    --conflict --rating "CRISIL BBB+" --outlook Stable     # asks for maker.1's password
```

## Deploy on AWS

One CloudFormation stack (`deploy/aws/stack.yaml`): a t3a.large in Mumbai with an encrypted disk, only
ports 80 and 443 open, no SSH and no access keys. The same compose stack runs on it, and Caddy obtains
the HTTPS certificate. Run from Git Bash on Windows, or any Linux or macOS shell:

```bash
aws configure sso --profile capcheck        # once; later: aws sso login --profile capcheck
bash deploy/aws/deploy.sh OWNER             # creates the server once, installs the code, prints the address
bash deploy/aws/deploy.sh --delete          # removes everything
```

Some office networks block `sslip.io` addresses. `deploy/aws/cdn.yaml` adds a `cloudfront.net` address in
front of the same server (nothing is cached):

```bash
aws cloudformation deploy --profile capcheck --region ap-south-1 --stack-name capcheck-ipo-cdn \
    --template-file deploy/aws/cdn.yaml --parameter-overrides Site=HOST --tags Owner=OWNER Project=capcheck-ipo
```

The server makes the passwords for `maker.1` and `checker.1` and keeps them in SSM Parameter Store
under `/capcheck/password/`. With `--demo` after the owner's name, the sign-in page also opens those two
accounts with one click, so anyone with the address can use the site: for a demonstration with public
documents only. Run it again without `--demo` to require passwords. Without `/capcheck/openai-api-key` (a SecureString) the AI stays off.

## Repository layout

```
backend/
  capcheck/
    ingest/     upload checks, virus scan, storage
    pdf/        page text, tables, chapter locator, OCR
    extract/    rules that read each field, with its page and quote
    pipeline/   document type, reading jobs, links
    domain/     records (the brief's 5 record types) and number parsing
    engine/     Decimal metrics, valuation, anchor book, allotment, identity checks
    policy/     policy engine, exposure limits and rules/policy_v1.yaml
    llm/        AI gateway, label check and background text (optional)
    note/       IC note, built from references to facts and calculations
    exports/    Excel IPO Working with live formulas
    store/, db/ repository, tables, migrations, append-only rules
    audit/      hash-chained audit log and signed checkpoints
    evaluation/ scoring against the answer keys
    review.py   maker-checker rules
    api/        FastAPI application
  eval/         answer keys
  scripts/      demonstration set-up, database tests
  tests/        unit tests (pytest)
frontend/       React web app
db/init/        least-privilege database roles
deploy/         Caddy reverse proxy with security headers; aws/ has the CloudFormation stacks and install scripts
.github/        tests and build on every push
docker-compose.yml
```

## What is built

<details>
<summary><b>Every component and its state</b></summary>

| Component | State |
|---|---|
| Number normaliser (Indian grouping, brackets, ₹ lakh / million / crore) | done, tested |
| Decimal calculation engine with lineage and math exceptions | done, tested |
| Policy-as-code engine: 7 mandatory checks, headroom, binding limit | done, tested |
| Tamper-evident audit log (hash chain, verified through the API) | done, tested |
| Ed25519-signed checkpoints | signed after each checker decision and checked by `/api/audit/verify`; kept on the `audit` volume (S3 Object Lock not built yet) |
| API skeleton (health, AI kill switch, policy, audit verify) | done, tested |
| PostgreSQL schema, append-only triggers, maker-checker constraint | done, tested |
| Secure upload: PDF checks, removal of active content (scripts, launch and link actions, also inline), file registry | done, tested |
| Virus scan of every upload (ClamAV; the compose stack runs it, and an upload records when no scanner is set) | done, tested |
| PDF reader: word positions, hidden-text removal, section locator (43/43 Tonbo sections confirmed) | done, tested |
| Table reader and rules extractor, with page, box and quote for every value | done, tested |
| Verification tiers: anchor, round trip, agreement across pages, accounting identities | done, tested |
| Price band advertisement: price band, lot, market cap, offer size, P/E (no RED fields) | done, tested |
| Extraction jobs (Redis worker), versioned fields, IPO and fields API | done, tested |
| IPO working: metrics from verified fields only; document figures recomputed and matched | done, tested |
| Excel IPO Working: live formulas reconciled to the engine, exception report, conflict register | done, tested |
| Accuracy scoring against hand-built answer keys (ten IPOs, 1,797 values; six RHPs first scored once as held out) | done, tested |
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
| Open-weight model through Ollama (Qwen3 8B, Apache 2.0) for local-only mode | done, measured on eight RHPs |
| IC note, review UI, decision page, approval flow | done |

</details>

## Known limits

- Accuracy on a new prospectus layout varies; see the first runs under [Results](#results).
- The answer keys were built by the team and have not yet been checked by a second person.
- Values read from scanned pages always go to a person.
- The time saved has not been measured yet.
- The bank-side limits and exposures on the live demonstration are synthetic.
- It has not been tested with many people at once, and signed checkpoints are not yet kept in S3 Object Lock.
- CapCheck supports the decision. It is not investment advice, and the committee decides.
