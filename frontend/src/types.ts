export type Role = "maker" | "checker" | "admin";
export interface Me { name: string; role: Role }

export interface Ipo { id: string; issuer_name: string; board: string; created_by: string }

export interface Doc {
  id: string; ipo_id: string; file_name: string; doc_type: string; confidentiality: string;
  sha256: string; size_bytes: number; page_count: number;
  source_url: string | null; retrieved_at: string | null;
  active_content_removed: string[]; warnings: string[];
  classified: Classification | null;
}

/** CapCheck's reading of a document's type from its own opening pages. */
export interface Classification { doc_type: string; sure: boolean; reason: string; issuer: string | null }

export interface RunOut { jobs: Job[]; skipped: { document_id: string; file_name: string; why: string }[] }

export interface NeededDoc { doc_type: string; label: string; required: boolean; have: boolean; how: string }

/** Where the one-step flow ends: what was read, the answer, and what a person still has to do. */
export interface Results {
  documents: Doc[]; jobs: Job[]; running: number; needed: NeededDoc[];
  counts: Record<Confidence, number>; open_items: number; open_critical: number;
  conflicts: number; conflicts_suggested: number; inputs_missing: string[];
  conclusion: string | null; binding_rule: string | null; tests: ComplianceTest[]; approval: string;
}

export interface Job {
  id: string; ipo_id: string; document_id: string; status: "queued" | "running" | "done" | "failed";
  summary: Record<string, unknown> | null; error: string | null;
}

export interface SourceRef {
  document_id: string; file_name: string; page: number;
  bbox: [number, number, number, number] | null; quote: string;
}

export type Confidence = "GREEN" | "AMBER" | "RED";

export interface Field {
  id: string; ipo_id: string; version: number; supersedes_id: string | null; created_at: string;
  field: string; value: string | null; unit: string | null; period: string | null; basis: string;
  source: SourceRef | null; extractors: string[]; confidence: Confidence; status: string;
  criticality: "critical" | "non_critical"; checks_passed: string[]; checks_failed: string[];
  note: string | null; reason: string | null; created_by: string; readings: SourceReading[];
}

/** One source's reading of a field the sources disagree on; rank 1 is the stock exchange. */
export interface SourceReading {
  value: string; unit: string | null; source: SourceRef; doc_type: string; rank: number; authority: string;
  suggested: boolean;
}

export interface FieldsOut { ipo_id: string; counts: Record<Confidence, number>; fields: Field[] }

export interface AiMode {
  ai_mode: "remote" | "local_only" | "deterministic_only";
  remote_model: string | null; local_model: string | null; label_check: boolean; virus_scan: boolean;
  max_upload_mb: number; max_pdf_pages: number;
}

export interface Approval {
  state: "draft" | "submitted" | "approved" | "returned" | "stale";
  label: string; current_sha256: string;
  submission: { id: string; submitted_by: string; snapshot_sha256: string; preparers: string[];
    note: string | null; field_count: number; created_at: string } | null;
  decision: { checker: string; decision: "approved" | "returned"; reason: string | null; created_at: string } | null;
  open_items: { field: string; period: string | null; confidence: Confidence; critical: boolean; why: string[] }[];
}

// --- IC note -------------------------------------------------------------------------
export type RefKind = "FACT" | "CALC" | "INPUT" | "AI TEXT";

export interface NoteRef {
  id: string; kind: RefKind; label: string; display: string; text: string; unit: string; period: string | null;
  source: SourceRef | null; field: string | null; version: number | null; confidence: string | null;
  confirmed_by: string | null; formula: string | null;
  inputs: { name: string; text: string; ref: string | null }[];
  exception: string | null; entered_by: string | null;
}

export interface Part { text?: string | null; ref?: string | null }
export interface Para { kind: "para"; heading?: string | null; labels: RefKind[]; tone: "plain" | "flag" | "ok"; parts: Part[]; bullet?: boolean }
export interface NoteTable {
  kind: "table"; columns: string[]; caption: string | null;
  rows: { label: string; labels: RefKind[]; cells: (Part | null)[] }[];
}

export interface ICNote {
  ipo_id: string; issuer: string; generated_at: string; generated_by: string;
  approval_state: string; approval_label: string; snapshot_sha256: string;
  policy_version: string; policy_conclusion: string; max_allotment_crore: string | null; binding_rule: string | null;
  sections: { id: string; title: string; blocks: (Para | NoteTable)[] }[];
  refs: Record<string, NoteRef>;
  stats: { facts: number; calcs: number; inputs: number; ai_texts: number; pages_cited: number };
  open_items: string[];
  documents: { id: string; file_name: string; doc_type: string; sha256: string; page_count: number }[];
}

// --- Valuation against peers (GET /api/ipos/{id}/valuation) ---
export interface ValFact { value: string; unit: string | null; period: string | null; field_id: string; confidence: Confidence; usable: boolean }
export interface ValMetric {
  id: string; metric: string; result: string | null; formula: string; inputs: Record<string, string>;
  input_record_ids: string[]; period: string | null; unit: string; exception: string | null;
}
export interface ValPeer {
  index: number; name: ValFact | null; basis: ValFact | null; revenue: ValFact | null; face_value: ValFact | null;
  price: ValFact | null; pe: ValFact | null; eps_basic: ValFact | null; eps_diluted: ValFact | null;
  ronw: ValFact | null; nav: ValFact | null; pb: ValMetric | null; not_stated: string[];
}
export interface ValCheck {
  name: string; computed: string | null; stated: string | null; unit: string; ok: boolean | null;
  stated_field_id: string | null; note: string;
}
export interface Valuation {
  ipo_id: string; available: boolean; latest_fy: string | null; stub: string | null; stub_months: number | null;
  cagr_span: string | null; peers: ValPeer[]; metrics: ValMetric[];
  points: { point: "floor" | "cap"; price: ValFact | null; metrics: ValMetric[] }[];
  checks: ValCheck[]; gaps: string[];
}

// --- policy ---------------------------------------------------------------------------
export type RuleStatus = "pass" | "fail" | "conditional" | "manual_review" | "monitoring";

export interface ComplianceTest {
  rule_id: string; description: string; clause: string; clause_section: string | null; clause_page: number | null;
  threshold: string; actual: string | null;
  status: RuleStatus; headroom_crore: string | null; binding: boolean; reason: string;
}

export interface PolicyResult {
  policy_version: string; policy_confirmed_by: string | null; policy_confirmed_at: string | null;
  price_point: string; conclusion: string; binding_rule: string | null; monitoring: string[];
  tests: ComplianceTest[]; gaps: string[];
  max_allotment_crore: string | null; capacity_rule: string | null; capacity_reason: string;
  facts: Record<string, unknown>;
  allotment: AllotmentPlan | null; allotment_source: string | null; limits: LimitResult[];
}

export interface Scenario {
  times: string; expected_allotment_crore: string | null; shares: string | null; lots: string | null;
  value_crore: string | null; face_value_lakh: string | null; pct_of_post_issue: string | null;
  holding_pct: string | null; holding_ok: boolean | null;
  paid_up_value_crore: string | null; statutory_ok: boolean | null;
}

export interface AllotmentPlan {
  application_crore: string | null; full_book_crore: string | null; within_full_book: boolean | null;
  application_shares: string | null; application_pct_of_post_issue: string | null;
  holding_limit_pct: string | null; holding_limit_shares: string | null;
  stop_loss_pct: string | null; stop_loss_per_share: string | null; stop_loss_trigger_price: string | null;
  scenarios: Scenario[]; largest_expected_allotment_crore: string | null; gaps: string[];
  company_paid_up_crore: string | null; statutory_limit_pct: string; statutory_limit_crore: string | null;
  statutory_limit_basis: string | null; statutory_clause: string;
  days_blocked: string | null; cost_of_funds_pct: string | null; cost_of_funds_crore: string | null;
  subscription?: SubscriptionStatus | null; actual?: Scenario | null;
}

export interface CategorySubscription {
  category: string; offered_shares: string | null; bid_shares: string | null; times: string | null;
  confirmed: boolean; source?: { file_name: string; page: number } | null;
}

export interface SubscriptionStatus {
  as_of: string | null; as_of_basis: string | null; file_name: string | null;
  categories: CategorySubscription[]; qib_times: string | null;
}

export interface LimitLine {
  id: string; name: string; kind: "regulatory" | "internal";
  basis: "net_worth" | "capital_and_reserves" | "capital_funds"; pct: string;
  current_exposure_crore?: string | null; applies_to?: "all" | "mainboard" | "sme"; clause?: string | null;
}

export interface LimitsBook {
  as_of?: string | null; source?: string | null; net_worth_crore?: string | null;
  capital_and_reserves_crore?: string | null; capital_funds_crore?: string | null; lines: LimitLine[];
  holdings?: Holding[];
  /** limit id -> which holdings sum makes up its current exposure */
  holdings_reconcile?: Record<string, "total" | Holding["group"]>;
}

/** One position behind the current exposure (the note's portfolio exposure table). */
export interface Holding {
  group: "existing_equity" | "mainboard_ipo" | "sme_ipo"; name: string; amount_crore: string;
}

export interface LimitResult {
  id: string; name: string; kind: string; basis: string; pct: string; base_crore: string | null;
  limit_crore: string | null; current_exposure_crore: string | null; available_crore: string | null;
  application_crore: string | null; after_application_crore: string | null;
  status: "pass" | "fail" | "manual_review" | "not_applicable"; reason: string; clause: string | null;
}

export interface AnalystInputs {
  rating?: string | null; rating_outlook?: string | null; free_float_pct?: string | null;
  bank_existing_shares?: string | null; proposed_allotment_crore?: string | null;
  group_existing_exposure_crore?: string | null; acquisition_price?: string | null; current_price?: string | null;
  application_crore?: string | null; oversubscription_times?: string[] | null; limits_book?: LimitsBook | null;
  cost_of_funds_pct?: string | null; days_blocked?: string | null;
  tier1_capital_crore?: string | null; cme_aggregate_exposure_crore?: string | null;
  cme_direct_exposure_crore?: string | null;
  sector_industry?: string | null; expected_listing_premium?: string | null; tentative_listing_date?: string | null;
  expected_pat_next_fy_crore?: string | null;
  rbi_defaulter_check?: "not on the list" | "on the list" | null; rbi_defaulter_checked_on?: string | null;
  analyst_rationale?: string | null;
}

export interface InputsOut {
  version: number; values: AnalystInputs; created_by: string | null; created_at: string | null; reason: string | null;
}

export type LearnedStatus = "proposed" | "approved" | "rejected" | "withdrawn";
export interface LearnedRule {
  id: string; spec: string; field: string; label: string; status: LearnedStatus;
  proposed_by: string; proposed_at: string; decided_by: string | null; decided_at: string | null;
  reason: string | null;
  example: { ipo_id: string; document_id: string; file_name: string; page: number; period: string | null;
    printed: string; quote: string };
}
export interface RulesOut { version: number; rules: LearnedRule[] }

export interface DashIpo {
  id: string; issuer_name: string; board: string; created_by: string; created_at: string;
  documents: { file_name: string; doc_type: string; page_count: number }[];
  counts: Record<"GREEN" | "AMBER" | "RED", number>;
  reviewed: number; open_items: number;
  approval_state: "draft" | "submitted" | "approved" | "returned" | "stale"; approval_label: string;
  last_activity: string | null;
}
export interface DashActivity {
  ts: string; actor: string; role: string; action: string;
  ipo_id: string | null; issuer_name: string | null; detail: string | null;
}
export interface Dashboard {
  totals: { ipos: number; documents: number; pages: number; values: number; green: number; amber: number;
    red: number; reviewed: number; open_items: number; awaiting_checker: number; approved: number };
  ipos: DashIpo[]; activity: DashActivity[];
  audit_ok: boolean; audit_checked: number; rules_approved: number; rules_proposed: number;
}

// --- Anchor book (GET /api/ipos/{id}/anchor) ---
export interface AnchorFact { value: string; unit: string | null; field_id: string; confidence: Confidence }
export interface CalculatedMetric {
  id: string; metric: string; result: string | null; formula: string; inputs: Record<string, string>;
  input_record_ids: string[]; period: string | null; unit: string; exception: string | null;
}
export interface AnchorInvestor {
  serial: number; name: AnchorFact | null; category: AnchorFact | null; shares: AnchorFact | null;
  price: AnchorFact | null; amount: AnchorFact | null; pct_stated: AnchorFact | null;
  share_pct: CalculatedMetric | null; usable: boolean;
}
export interface AnchorCheck {
  name: string; computed: string | null; stated: string | null; unit: string; relation: string;
  ok: boolean | null; stated_field_id: string | null; note: string;
}
export interface AnchorCategory {
  category: string; name: string; investors: number; shares: CalculatedMetric | null; pct: CalculatedMetric | null;
  stated_shares: AnchorFact | null; stated_pct: AnchorFact | null; stated_schemes: AnchorFact | null;
}
export interface AnchorAnalysis {
  ipo_id: string; available: boolean;
  allocation_date: AnchorFact | null; bidding_date: AnchorFact | null;
  offer_open_date: AnchorFact | null; offer_close_date: AnchorFact | null;
  price: AnchorFact | null; stated_shares: AnchorFact | null; stated_amount: AnchorFact | null;
  metrics: CalculatedMetric[]; investors: AnchorInvestor[]; checks: AnchorCheck[];
  category_split: AnchorCategory[]; classification_rules: Record<string, string>; gaps: string[];
}

/** GET /api/ipos/{id}/anchor/record: how past IPOs did when these anchors were in them. */
export interface PastHorizon {
  days: number; ipos: number; median_change_pct: string | null; rose: number; compared: number;
  median_vs_index: string | null; beat_index: number; beat_low_pct: string | null; beat_high_pct: string | null;
}
export interface PastOutcome { ipos: number; rose: number; median_gain_pct: string | null; later: PastHorizon[] }
export interface TrackRecord {
  available: boolean; as_of: string | null; sample: PastOutcome; every_ipo: PastOutcome;
  sectors: { sector: string; outcome: PastOutcome }[]; book_pct_covered: string;
  houses: { house: string; book_pct: string; outcome: PastOutcome | null; named_in: string[] }[];
  mf_split_pct: string | null; mf_above: PastOutcome | null; mf_below: PastOutcome | null;
  first_listed: string | null; last_listed: string | null; limits: string[];
}

export interface BandPrinted {
  end: "floor" | "cap"; stated: string | null; unit: string; computed: string | null; ok: boolean | null;
  field_id: string | null; file_name: string | null; page: number | null; note: string;
}

export interface BandRow {
  metric: string; period: string | null; unit: string; formula: string; floor: string | null; cap: string | null;
  change_pct: string | null; printed: BandPrinted[]; printed_at: "floor" | "cap" | "both" | null;
  exception: string | null; label: string | null; formula_text: string | null;
}

export interface BandPolicyLine {
  rule_id: string; description: string; floor: string; cap: string; floor_actual: string | null; cap_actual: string | null;
}

export interface PriceBand {
  floor_price: string | null; cap_price: string | null; used: "floor" | "cap"; width_pct: string | null;
  rows: BandRow[]; gaps: string[]; policy: BandPolicyLine[]; policy_differs: string[];
}
