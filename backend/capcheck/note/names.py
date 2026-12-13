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
}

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
    return FIELD_NAMES.get(field, field.replace("_", " ").capitalize())
