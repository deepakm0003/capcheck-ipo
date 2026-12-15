// Display names for the fields the extractor reads (ids from backend/capcheck/extract/*.yaml).
const NAMES: Record<string, string> = {
  revenue_from_operations: "Revenue from operations",
  other_income: "Other income",
  total_income: "Total income",
  total_expenses: "Total expenses",
  finance_costs: "Finance costs",
  depreciation_amortisation: "Depreciation and amortisation",
  profit_before_exceptional_items_and_tax: "Profit before exceptional items and tax",
  profit_before_tax: "Profit before tax",
  pat: "Profit after tax",
  eps_basic: "EPS, basic",
  eps_diluted: "EPS, diluted",
  total_assets: "Total assets",
  total_equity: "Total equity",
  equity_share_capital: "Equity share capital",
  long_term_borrowings: "Long-term borrowings",
  short_term_borrowings: "Short-term borrowings",
  cash_and_bank_balances: "Cash and bank balances",
  ebitda_reported: "EBITDA (as reported)",
  pat_margin_reported: "PAT margin (as reported)",
  roe_reported: "Return on equity (as reported)",
  order_book: "Order book",
  other_equity: "Other equity",
  instruments_entirely_equity: "Instruments entirely equity in nature",
  ebitda_margin_reported: "EBITDA margin (as reported)",
  roce_reported: "Return on capital employed (as reported)",
  ronw_reported: "Return on net worth (Basis for Offer Price)",
  nav_per_share: "NAV per share",
  weighted_average_eps_basic: "Weighted average EPS, basic",
  weighted_average_eps_diluted: "Weighted average EPS, diluted",
  peer_pe_highest: "Highest peer P/E",
  peer_pe_lowest: "Lowest peer P/E",
  // the peer comparison table in Basis for Offer Price: one row per listed peer
  ...Object.fromEntries(Array.from({ length: 20 }, (_, i) => i + 1).flatMap((n) => Object.entries({
    name: "name", basis: "basis (consolidated / standalone)", revenue: "revenue from operations", face_value: "face value",
    price: "closing price", pe: "P/E", eps_basic: "EPS, basic", eps_diluted: "EPS, diluted", ronw: "RoNW", nav: "NAV per share",
  }).map(([cell, label]) => [`peer_${String(n).padStart(2, "0")}_${cell}`, `Peer ${n}, ${label}`]))),
  offer_for_sale_shares: "Offer for sale, shares",
  employee_reservation_shares: "Employee reservation, shares",
  post_offer_shares: "Shares after the offer",
  issued_capital_shares: "Issued capital, shares",
  face_value: "Face value",
  cap_price_times_face_value: "Cap price as multiple of face value",
  floor_price_times_face_value: "Floor price as multiple of face value",
  price_band_lower: "Price band, floor",
  price_band_upper: "Price band, cap",
  min_bid_lot: "Minimum bid lot",
  qib_portion_pct: "QIB portion, % of the net offer",
  anchor_portion_pct_of_qib: "Anchor portion, % of the QIB portion",
  nii_portion_pct: "Non-institutional portion, % of the net offer",
  retail_portion_pct: "Retail portion, % of the net offer",
  employee_discount: "Employee discount",
  offer_size_at_cap_million: "Offer size at cap price",
  offer_size_at_floor_million: "Offer size at floor price",
  market_cap_at_cap_million: "Market cap at cap price",
  market_cap_at_floor_million: "Market cap at floor price",
  pe_diluted_at_cap: "P/E at cap price (diluted)",
  pe_diluted_at_floor: "P/E at floor price (diluted)",
  peer_average_pe: "Peer average P/E",
  weighted_average_ronw: "Weighted average RoNW",
  // offer timetable (RHP cover, NSE issue snapshot)
  anchor_bidding_date: "Anchor investor bidding date",
  offer_open_date: "Bid/offer opening date",
  offer_close_date: "Bid/offer closing date",
  // anchor allocation letter
  anchor_allocation_date: "Anchor allocation date (letter)",
  anchor_shares_allocated: "Shares allocated to anchor investors",
  anchor_allocation_price: "Anchor allocation price",
  anchor_share_premium: "Share premium in the anchor price",
  anchor_total_amount: "Anchor allocation, total amount",
  anchor_mf_shares: "Shares to domestic mutual fund schemes",
  anchor_mf_pct: "Domestic mutual funds, % of the anchor book",
  anchor_mf_count: "Domestic mutual funds (houses), as stated",
  anchor_mf_schemes: "Mutual fund schemes, as stated",
  anchor_mf_amount: "Amount to domestic mutual fund schemes",
  anchor_insurer_shares: "Shares to life insurers",
  anchor_insurer_pct: "Life insurers, % of the anchor book",
  anchor_insurer_count: "Life insurance companies, as stated",
  anchor_insurer_schemes: "Life insurer schemes, as stated",
  anchor_insurer_amount: "Amount to life insurers",
  // NSE security parameters (post anchor)
  qib_shares_net_of_anchor: "QIB portion after anchor, shares",
  nii_shares: "Non-institutional portion, shares",
  nii_big_shares: "Non-institutional above ₹10 lakh, shares",
  nii_small_shares: "Non-institutional ₹2 to 10 lakh, shares",
  retail_shares: "Retail portion, shares",
  total_issue_shares_ex_anchor: "Issue size after anchor, shares",
  qib_max_bid_shares: "Maximum QIB bid, shares",
  nii_max_bid_shares: "Maximum non-institutional bid, shares",
};

const ROW_CELLS: Record<string, string> = {
  name: "name", shares: "shares", pct: "share of the anchor portion, as printed", price: "price", amount: "amount",
  category: "category",
};

export function fieldName(id: string): string {
  const row = /^anchor_investor_(\d{3})_(\w+)$/.exec(id);
  if (row) return `Anchor investor ${Number(row[1])}, ${ROW_CELLS[row[2]] ?? row[2]}`;
  return NAMES[id] ?? id.replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase());
}

/** A field's value for display: numbers in Indian grouping, dates and names as they are. */
export function isText(unit: string | null): boolean {
  return unit === "date" || unit === "text";
}

export const DOC_TYPES: [string, string][] = [
  ["rhp", "Red herring prospectus (RHP)"],
  ["drhp", "Draft red herring prospectus (DRHP)"],
  ["price_band_ad", "Price band advertisement"],
  ["abridged_prospectus", "Abridged prospectus"],
  ["anchor_letter", "Anchor allocation letter"],
  ["nse_post_anchor", "NSE issue snapshot (post-anchor parameters / issue information)"],
  ["investment_policy", "Investment policy"],
  ["exposure_summary", "Exposure summary"],
  ["market_snapshot", "Market snapshot"],
  ["peer_data", "Peer data"],
  ["other", "Other"],
];

export const EXTRACTABLE = new Set(["rhp", "drhp", "price_band_ad", "anchor_letter", "nse_post_anchor"]);
