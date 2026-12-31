#!/usr/bin/env python3
"""Compatibility entry point for the split ``verlusttopf`` package.

The implementation lives in the ``verlusttopf`` package. This module keeps the
historical script path (``python compute_avg_cost.py``) and re-exports the names
used by tests and callers that import it as a module.
"""

import sys

from verlusttopf.cli import _format_csv_link
from verlusttopf.cli import main as _cli_main
from verlusttopf.constants import (
    AGE_EVENT_TYPE,
    ANSI_BOLD,
    ANSI_RESET,
    CANCEL_WORDS,
    COLOR_EVENT_AGE,
    COLOR_EVENT_DIVIDEND,
    COLOR_EVENT_REDEMPTION,
    COLOR_EVENT_SALE,
    COLOR_EVENT_TAX,
    COLOR_EVENT_TAX_ESTIMATE,
    COLOR_GREEN,
    COLOR_MUTED_GREEN,
    COLOR_MUTED_RED,
    COLOR_RED,
    COLOR_SUMMARY_POT,
    COLOR_SUMMARY_TAX,
    COLOR_TABLE_HEADER,
    CSV_DIR,
    EVENT_COLORS,
    INSTRUMENT_TYPE_LABELS,
    ISIN_RE,
    KEST_RATE,
    MAX_DESCRIPTION_WIDTH,
    SECURITY_CATEGORY_ORDER,
    TAX_CORRECTION_CATEGORY_ORDER,
    THOUSANDS_RE,
    WRAP_CONTINUATION_INDENT,
)
from verlusttopf.corrections import (
    _age_gross_income,
    _attribute_tax_corrections,
    _consume_partial_sale_refund,
    _dividend_tax_base,
    _format_tax_reference_date,
    _latest_dividend_correction,
    _matching_open_groups,
    _tax_reference_label,
    estimate_dividend_tax_refund,
    tax_correction_references,
)
from verlusttopf.formatting import (
    _dividend_breakdown,
    _dividend_product_totals,
    _security_breakdown,
    _tax_correction_breakdown,
    display_sign,
    entry_label,
    format_heading,
    format_number,
    format_sale_description,
    format_shares,
    format_signed,
    format_signed_cell,
    format_tax_cell,
    print_summary,
    print_table,
    security_category,
    sign_color,
    total_paid_tax,
)
from verlusttopf.ledger import (
    _ledger_dividend_income,
    build_loss_pot_history,
    estimate_pending_tax_corrections,
)
from verlusttopf.parsing import (
    _clean_number,
    extract_gross_total,
    extract_instrument_type,
    extract_isin,
    extract_rows,
    load_trades,
    parse_money,
    parse_money_with_currency,
    parse_shares,
    parse_trade_event,
)
from verlusttopf.realized import _all_sale_profits, avg_realized, avg_realized_detailed
from verlusttopf.taxstate import TaxState

__all__ = [
    "AGE_EVENT_TYPE",
    "ANSI_BOLD",
    "ANSI_RESET",
    "CANCEL_WORDS",
    "COLOR_EVENT_AGE",
    "COLOR_EVENT_DIVIDEND",
    "COLOR_EVENT_REDEMPTION",
    "COLOR_EVENT_SALE",
    "COLOR_EVENT_TAX",
    "COLOR_EVENT_TAX_ESTIMATE",
    "COLOR_GREEN",
    "COLOR_MUTED_GREEN",
    "COLOR_MUTED_RED",
    "COLOR_RED",
    "COLOR_SUMMARY_POT",
    "COLOR_SUMMARY_TAX",
    "COLOR_TABLE_HEADER",
    "CSV_DIR",
    "EVENT_COLORS",
    "INSTRUMENT_TYPE_LABELS",
    "ISIN_RE",
    "KEST_RATE",
    "MAX_DESCRIPTION_WIDTH",
    "SECURITY_CATEGORY_ORDER",
    "TAX_CORRECTION_CATEGORY_ORDER",
    "THOUSANDS_RE",
    "WRAP_CONTINUATION_INDENT",
    "TaxState",
    "_age_gross_income",
    "_all_sale_profits",
    "_attribute_tax_corrections",
    "_clean_number",
    "_consume_partial_sale_refund",
    "_dividend_breakdown",
    "_dividend_product_totals",
    "_dividend_tax_base",
    "_format_csv_link",
    "_format_tax_reference_date",
    "_latest_dividend_correction",
    "_ledger_dividend_income",
    "_matching_open_groups",
    "_security_breakdown",
    "_tax_correction_breakdown",
    "_tax_reference_label",
    "avg_realized",
    "avg_realized_detailed",
    "build_loss_pot_history",
    "display_sign",
    "entry_label",
    "estimate_dividend_tax_refund",
    "estimate_pending_tax_corrections",
    "extract_gross_total",
    "extract_instrument_type",
    "extract_isin",
    "extract_rows",
    "format_heading",
    "format_number",
    "format_sale_description",
    "format_shares",
    "format_signed",
    "format_signed_cell",
    "format_tax_cell",
    "load_trades",
    "main",
    "parse_money",
    "parse_money_with_currency",
    "parse_shares",
    "parse_trade_event",
    "print_summary",
    "print_table",
    "security_category",
    "sign_color",
    "tax_correction_references",
    "total_paid_tax",
]


def main():
    """Run the CLI with this module's namespace so monkeypatches keep working."""
    return _cli_main(sys.modules[__name__])


if __name__ == "__main__":
    main()
