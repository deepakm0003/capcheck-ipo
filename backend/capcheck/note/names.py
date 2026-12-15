"""Display names for fields, metrics and policy rules."""

from __future__ import annotations

FIELD_NAMES: dict[str, str] = {
    "revenue_from_operations": "Revenue from operations",
    "other_income": "Other income",
    "total_income": "Total income",
    "total_expenses": "Total expenses",
    "finance_costs": "Finance costs",
    "depreciation_amortisation": "Depreciation and amortisation",
    "profit_before_exceptional_items_and_tax": "Profit before exceptional items and tax",
    "profit_before_tax": "Profit before tax",
    "pat": "Profit after tax",
    "eps_basic": "EPS, basic",
    "eps_diluted": "EPS, diluted",
    "total_assets": "Total assets",
    "total_equity": "Total equity (net worth)",
    "equity_share_capital": "Equity share capital",
    "long_term_borrowings": "Long-term borrowings",
    "short_term_borrowings": "Short-term borrowings",
    "cash_and_bank_balances": "Cash and bank balances",
    "ebitda_reported": "EBITDA (as reported)",
    "pat_margin_reported": "PAT margin (as reported)",
    "roe_reported": "Return on equity (as reported)",
    "order_book": "Order book",
    "offer_for_sale_shares": "Shares offered for sale",
    "employee_reservation_shares": "Employee reservation shares",
    "post_offer_shares": "Shares after the offer",
    "issued_capital_shares": "Issued capital, shares",
    "face_value": "Face value",
    "cap_price_times_face_value": "Cap price as a multiple of face value",
    "floor_price_times_face_value": "Floor price as a multiple of face value",
    "price_band_lower": "Floor price",
    "price_band_upper": "Cap price",
    "min_bid_lot": "Minimum bid lot",
    "qib_portion_pct": "QIB portion, % of the net offer",
    "anchor_portion_pct_of_qib": "Anchor portion, % of the QIB portion",
    "nii_portion_pct": "Non-institutional portion, % of the net offer",
    "retail_portion_pct": "Retail portion, % of the net offer",
    "employee_discount": "Employee discount",
    "offer_size_at_cap_million": "Offer size at the cap price",
    "offer_size_at_floor_million": "Offer size at the floor price",
    "market_cap_at_cap_million": "Market capitalisation at the cap price",
    "market_cap_at_floor_million": "Market capitalisation at the floor price",
    "pe_diluted_at_cap": "P/E at the cap price (diluted)",
    "pe_diluted_at_floor": "P/E at the floor price (diluted)",
    "peer_average_pe": "Peer average P/E",
    "weighted_average_ronw": "Weighted average return on net worth",
    # offer timetable (RHP cover, NSE issue snapshot)
    "anchor_bidding_date": "Anchor investor bidding date",
    "offer_open_date": "Bid/offer opening date",
    "offer_close_date": "Bid/offer closing date",
    # anchor allocation letter
    "anchor_allocation_date": "Anchor allocation date (letter)",
    "anchor_shares_allocated": "Shares allocated to anchor investors",
    "anchor_allocation_price": "Anchor investor allocation price",
    "anchor_share_premium": "Share premium in the anchor price",
    "anchor_total_amount": "Anchor allocation, total amount",
    "anchor_mf_shares": "Shares allocated to domestic mutual fund schemes",
    "anchor_mf_pct": "Domestic mutual funds, share of the anchor book",
    "anchor_mf_count": "Domestic mutual funds (fund houses), as stated",
    "anchor_mf_schemes": "Mutual fund schemes, as stated",
    "anchor_mf_amount": "Amount allocated to domestic mutual fund schemes",
    "anchor_insurer_shares": "Shares allocated to life insurers",
    "anchor_insurer_pct": "Life insurers, share of the anchor book",
    "anchor_insurer_count": "Life insurance companies, as stated",
    "anchor_insurer_schemes": "Life insurer schemes, as stated",
    "anchor_insurer_amount": "Amount allocated to life insurers",
    # NSE security parameters (post anchor)
    "qib_shares_net_of_anchor": "QIB portion after the anchor allocation, shares",
    "nii_shares": "Non-institutional portion, shares",
    "nii_big_shares": "Non-institutional portion above 10 lakh, shares",
    "nii_small_shares": "Non-institutional portion 2 to 10 lakh, shares",
    "retail_shares": "Retail portion, shares",
    "total_issue_shares_ex_anchor": "Issue size after the anchor allocation, shares",
    "qib_max_bid_shares": "Maximum QIB bid, shares",
    "nii_max_bid_shares": "Maximum non-institutional bid, shares",
}

_ROW_CELLS = {"name": "name", "shares": "shares", "pct": "share of the anchor portion, as printed", "price": "price",
              "amount": "amount", "category": "category"}

# metric -> (name, formula in words)
METRICS: dict[str, tuple[str, str]] = {
    "market_cap": ("Market capitalisation", "shares after the offer × price ÷ 1,00,00,000"),
    "offer_size": ("Offer size",
                   "(shares offered × price − employee reservation shares × employee discount) ÷ 1,00,00,000"),
    "offer_pct_of_post_offer_shares": ("Shares offered as a share of post-offer capital",
                                       "shares offered ÷ shares after the offer × 100"),
    "pe": ("P/E", "price ÷ diluted EPS"),
    "net_offer_shares": ("Net offer (shares)", "shares offered − employee reservation shares"),
    "qib_portion_shares": ("QIB portion (shares)", "net offer × QIB portion % ÷ 100"),
    "anchor_portion_shares": ("Anchor portion, most allowed (shares)", "QIB portion × anchor portion % ÷ 100"),
    "full_book_shares": ("Full book (shares)", "net offer − anchor portion"),
    "full_book": ("Full book", "full book shares × price ÷ 1,00,00,000"),
    "pat_margin": ("PAT margin", "profit after tax ÷ revenue from operations × 100"),
    "ebitda_margin": ("EBITDA margin", "EBITDA ÷ revenue from operations × 100"),
    "ronw": ("Return on net worth", "profit after tax ÷ total equity × 100"),
    "debt_to_equity": ("Debt to equity", "(long-term + short-term borrowings) ÷ total equity"),
    "revenue_growth": ("Revenue growth", "(this year − previous year) ÷ previous year × 100"),
    "pat_growth": ("PAT growth", "(this year − previous year) ÷ previous year × 100"),
    # anchor book
    "anchor_book_shares": ("Anchor book (shares)", "sum of the shares allocated to each anchor investor"),
    "anchor_book_crore": ("Anchor book", "anchor book shares × allocation price ÷ 1,00,00,000"),
    "anchor_investor_count": ("Anchor investors", "rows in the allocation table"),
    "anchor_share_pct": ("Share of the anchor book", "shares ÷ anchor book shares × 100"),
    "anchor_top5_shares": ("Five largest allocations (shares)", "sum of the five largest allocations"),
    "anchor_top5_pct": ("Five largest allocations, share of the book", "five largest ÷ anchor book shares × 100"),
    "anchor_top10_shares": ("Ten largest allocations (shares)", "sum of the ten largest allocations"),
    "anchor_top10_pct": ("Ten largest allocations, share of the book", "ten largest ÷ anchor book shares × 100"),
    "anchor_domestic_mutual_fund_shares": ("Domestic mutual fund schemes (shares)",
                                           "sum over investors the letter lists as mutual fund schemes"),
    "anchor_domestic_mutual_fund_pct": ("Domestic mutual fund schemes, share of the book",
                                        "mutual fund shares ÷ anchor book shares × 100"),
    "anchor_life_insurer_shares": ("Life insurers (shares)", "sum over investors the letter lists as life insurers"),
    "anchor_life_insurer_pct": ("Life insurers, share of the book", "life insurer shares ÷ anchor book shares × 100"),
    "anchor_unclassified_shares": ("Not categorised in the letter (shares)",
                                   "sum over investors the letter lists in neither sub-table"),
    "anchor_unclassified_pct": ("Not categorised in the letter, share of the book",
                                "uncategorised shares ÷ anchor book shares × 100"),
    "anchor_allowed_shares": ("Anchor portion the RHP allows (shares)",
                              "net offer × QIB portion % ÷ 100 × anchor portion % ÷ 100"),
    "qib_shares_incl_anchor": ("QIB portion including anchor (shares)", "QIB after anchor + anchor allocation"),
    "non-institutional_portion_shares": ("Non-institutional portion per the RHP (shares)",
                                         "net offer × non-institutional portion % ÷ 100"),
    "retail_portion_shares": ("Retail portion per the RHP (shares)", "net offer × retail portion % ÷ 100"),
    "issue_shares_incl_anchor": ("Issue size including anchor (shares)", "issue after anchor + anchor allocation"),
}

RULE_NAMES: dict[str, str] = {
    "rating_floor": "Credit rating",
    "min_market_cap": "Market capitalisation",
    "profitability_3y": "Three-year profitability",
    "min_free_float": "Free float",
    "bank_holding_lt_1pct": "Bank holding",
    "group_industry_cap": "Group / industry exposure",
    "stop_loss_5pct": "Stop-loss",
}

STATUS_WORDS: dict[str, str] = {
    "pass": "✓ Pass",  # nosec B105 - status label, not a password
    "fail": "✕ Fail",
    "conditional": "! Reviewer decides",
    "manual_review": "? Input needed",
}

INPUT_NAMES: dict[str, tuple[str, str]] = {  # key -> (name, unit)
    "rating": ("Credit rating", "text"),
    "rating_outlook": ("Rating outlook", "text"),
    "free_float_pct": ("Free float after the offer", "percent"),
    "bank_existing_shares": ("Shares the bank already holds", "count"),
    "proposed_allotment_crore": ("Proposed allotment", "INR crore"),
    "group_existing_exposure_crore": ("Existing group / industry exposure", "INR crore"),
    "acquisition_price": ("Acquisition price", "INR"),
    "current_price": ("Current market price", "INR"),
    "application_crore": ("Application amount", "INR crore"),
    "cost_of_funds_pct": ("Cost of funds (a year)", "percent"),
    "days_blocked": ("Days the bid money is blocked", "count"),
}


def field_name(field: str) -> str:
    if field.startswith("anchor_investor_"):
        _, _, serial, cell = field.split("_", 3)
        return f"Anchor investor {int(serial)}, {_ROW_CELLS.get(cell, cell)}"
    return FIELD_NAMES.get(field, field.replace("_", " ").capitalize())
