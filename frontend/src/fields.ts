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
  employee_discount: "Employee discount",
  offer_size_at_cap_million: "Offer size at cap price",
  offer_size_at_floor_million: "Offer size at floor price",
  market_cap_at_cap_million: "Market cap at cap price",
  market_cap_at_floor_million: "Market cap at floor price",
  pe_diluted_at_cap: "P/E at cap price (diluted)",
  pe_diluted_at_floor: "P/E at floor price (diluted)",
  peer_average_pe: "Peer average P/E",
  weighted_average_ronw: "Weighted average RoNW",
};

export function fieldName(id: string): string {
  return NAMES[id] ?? id.replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase());
}

export const DOC_TYPES: [string, string][] = [
  ["rhp", "Red herring prospectus (RHP)"],
  ["drhp", "Draft red herring prospectus (DRHP)"],
  ["price_band_ad", "Price band advertisement"],
  ["abridged_prospectus", "Abridged prospectus"],
  ["anchor_letter", "Anchor allocation letter"],
  ["investment_policy", "Investment policy"],
  ["exposure_summary", "Exposure summary"],
  ["market_snapshot", "Market snapshot"],
  ["peer_data", "Peer data"],
  ["other", "Other"],
];

export const EXTRACTABLE = new Set(["rhp", "drhp", "price_band_ad"]);
