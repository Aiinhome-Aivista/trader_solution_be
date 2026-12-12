"""Canonical statement schema. Every provider is mapped onto these keys; the UI renders from them.

Sign conventions: income-statement expenses are positive numbers; cash-flow outflows (capex, repurchases,
dividends, debt repaid, acquisitions) are negative, inflows positive.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    section: str
    total: bool = False  # highlighted subtotal / total row
    fmt: str = "currency"  # currency | per_share | shares | percent | ratio


def _f(section: str, rows: list[tuple]) -> list[Field]:
    out = []
    for r in rows:
        key, label, *rest = r
        out.append(
            Field(
                key,
                label,
                section,
                total="total" in rest,
                fmt=next((x for x in rest if x in ("per_share", "shares")), "currency"),
            )
        )
    return out


INCOME = (
    _f(
        "Revenue",
        [
            ("total_revenue", "Total Revenue", "total"),
            ("operating_revenue", "Operating Revenue"),
            ("cost_of_revenue", "Cost of Revenue"),
            ("gross_profit", "Gross Profit", "total"),
        ],
    )
    + _f(
        "Operating Performance",
        [
            ("research_and_development", "Research & Development"),
            ("selling_general_admin", "Selling, General & Administrative"),
            ("other_operating_expenses", "Other Operating Expenses"),
            ("total_operating_expenses", "Total Operating Expenses", "total"),
            ("operating_income", "Operating Income", "total"),
        ],
    )
    + _f(
        "Profitability",
        [
            ("ebitda", "EBITDA"),
            ("depreciation_amortization", "Depreciation & Amortization"),
            ("ebit", "EBIT"),
            ("interest_expense", "Interest Expense"),
            ("income_before_tax", "Income Before Tax"),
            ("income_tax_expense", "Income Tax Expense"),
            ("net_income", "Net Income", "total"),
            ("net_income_common", "Net Income Available to Common"),
            ("net_income_diluted", "Diluted Net Income"),
        ],
    )
    + _f(
        "Per-Share Metrics",
        [
            ("eps_basic", "Basic EPS", "per_share"),
            ("eps_diluted", "Diluted EPS", "per_share"),
            ("shares_basic", "Weighted Avg Shares Outstanding", "shares"),
            ("shares_diluted", "Diluted Avg Shares Outstanding", "shares"),
        ],
    )
)

BALANCE = (
    _f(
        "Current Assets",
        [
            ("cash_and_equivalents", "Cash & Cash Equivalents"),
            ("short_term_investments", "Short-Term Investments"),
            ("accounts_receivable", "Accounts Receivable"),
            ("inventory", "Inventory"),
            ("other_current_assets", "Other Current Assets"),
            ("total_current_assets", "Total Current Assets", "total"),
        ],
    )
    + _f(
        "Non-Current Assets",
        [
            ("ppe_net", "Property, Plant & Equipment"),
            ("goodwill", "Goodwill"),
            ("intangible_assets", "Intangible Assets"),
            ("long_term_investments", "Long-Term Investments"),
            ("other_non_current_assets", "Other Non-Current Assets"),
            ("total_non_current_assets", "Total Non-Current Assets", "total"),
            ("total_assets", "Total Assets", "total"),
        ],
    )
    + _f(
        "Current Liabilities",
        [
            ("accounts_payable", "Accounts Payable"),
            ("short_term_debt", "Short-Term Debt"),
            ("current_portion_ltd", "Current Portion of Long-Term Debt"),
            ("other_current_liabilities", "Other Current Liabilities"),
            ("total_current_liabilities", "Total Current Liabilities", "total"),
        ],
    )
    + _f(
        "Non-Current Liabilities",
        [
            ("long_term_debt", "Long-Term Debt"),
            ("deferred_tax_liabilities", "Deferred Tax Liabilities"),
            ("other_non_current_liabilities", "Other Non-Current Liabilities"),
            ("total_non_current_liabilities", "Total Non-Current Liabilities", "total"),
            ("total_liabilities", "Total Liabilities", "total"),
        ],
    )
    + _f(
        "Shareholders' Equity",
        [
            ("common_stock", "Common Stock"),
            ("retained_earnings", "Retained Earnings"),
            ("additional_paid_in_capital", "Additional Paid-In Capital"),
            ("treasury_stock", "Treasury Stock"),
            ("other_equity", "Other Equity"),
            ("total_equity", "Total Shareholders' Equity", "total"),
            ("total_liabilities_and_equity", "Total Liabilities & Equity", "total"),
        ],
    )
)

CASHFLOW = (
    _f(
        "Operating Activities",
        [
            ("net_income", "Net Income"),
            ("depreciation_amortization", "Depreciation & Amortization"),
            ("stock_based_compensation", "Stock-Based Compensation"),
            ("deferred_taxes", "Deferred Taxes"),
            ("change_in_working_capital", "Changes in Working Capital"),
            ("other_operating", "Other Operating Adjustments"),
            ("operating_cash_flow", "Net Cash from Operating Activities", "total"),
        ],
    )
    + _f(
        "Investing Activities",
        [
            ("capex", "Capital Expenditures"),
            ("acquisitions", "Acquisitions"),
            ("investments_purchased", "Investments Purchased"),
            ("investments_sold", "Investments Sold"),
            ("other_investing", "Other Investing Activities"),
            ("investing_cash_flow", "Net Cash from Investing Activities", "total"),
        ],
    )
    + _f(
        "Financing Activities",
        [
            ("debt_issued", "Debt Issued"),
            ("debt_repaid", "Debt Repaid"),
            ("net_debt_issuance", "Net Debt Issued / (Repaid)"),
            ("stock_issuance", "Stock Issuance"),
            ("stock_repurchased", "Stock Repurchases"),
            ("dividends_paid", "Dividends Paid"),
            ("other_financing", "Other Financing Activities"),
            ("financing_cash_flow", "Net Cash from Financing Activities", "total"),
        ],
    )
    + _f(
        "Cash Position",
        [
            ("beginning_cash", "Beginning Cash Balance"),
            ("net_change_in_cash", "Net Change in Cash"),
            ("ending_cash", "Ending Cash Balance", "total"),
        ],
    )
)

STATEMENTS: dict[str, list[Field]] = {"income": INCOME, "balance": BALANCE, "cashflow": CASHFLOW}
KEYS: dict[str, set[str]] = {k: {f.key for f in v} for k, v in STATEMENTS.items()}
