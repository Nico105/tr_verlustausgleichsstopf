"""Shared constants for parsing, calculation, formatting and CLI output."""

import re
from pathlib import Path

ISIN_RE = re.compile(r"\b[A-Z]{2}[A-Z0-9]{9}[0-9]\b")
# German integer amounts like '1.000' (non-zero leading group, no decimal part).
# The non-zero start avoids treating English decimals like '0.641' as 641.
THOUSANDS_RE = re.compile(r"^-?[1-9]\d{0,2}(?:\.\d{3})+$")
CSV_DIR = Path("CSV")
AGE_EVENT_TYPE = "SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT"
KEST_RATE = 0.275
# Maximum visible width of the description column before a cell wraps onto
# continuation rows that only contain text in the description column.
MAX_DESCRIPTION_WIDTH = 60
# Continuation lines of wrapped cells are indented by four spaces.
WRAP_CONTINUATION_INDENT = 4
ANSI_RESET = "\033[0m"
ANSI_BOLD = "\033[1m"
# Readable 256-color values for dark and light terminals; muted tones mark
# changes and breakdown subvalues in the summary.
COLOR_GREEN = "\033[38;5;35m"
COLOR_RED = "\033[38;5;203m"
COLOR_MUTED_GREEN = "\033[38;5;71m"
COLOR_MUTED_RED = "\033[38;5;167m"
# Event-group colors for the event column, product labels and summary.
COLOR_EVENT_SALE = "\033[38;5;39m"
COLOR_EVENT_REDEMPTION = "\033[38;5;141m"
COLOR_EVENT_DIVIDEND = "\033[38;5;178m"
COLOR_EVENT_AGE = "\033[38;5;80m"
COLOR_EVENT_TAX = "\033[38;5;208m"
COLOR_EVENT_TAX_ESTIMATE = "\033[38;5;173m"
# Striking colors for the bold loss-pot notes in the summary.
COLOR_SUMMARY_POT = "\033[38;5;51m"
COLOR_SUMMARY_TAX = "\033[38;5;220m"
# Accent for the event-table heading, column headers and summary heading.
COLOR_TABLE_HEADER = "\033[38;5;51m"
EVENT_COLORS = {
    "Verkauf": COLOR_EVENT_SALE,
    "Tilgung": COLOR_EVENT_REDEMPTION,
    "Dividende": COLOR_EVENT_DIVIDEND,
    "AgE": COLOR_EVENT_AGE,
    "Tax Corr": COLOR_EVENT_TAX,
    "Tax Corr est.": COLOR_EVENT_TAX_ESTIMATE,
}
SECURITY_CATEGORY_ORDER = (
    "ETF/Fonds",
    "Aktien",
    "Derivate/Zertifikate",
    "Krypto",
    "Sonstige",
)
INSTRUMENT_TYPE_LABELS = {
    "fund": "ETF/Fonds",
    "stock": "Aktien",
    "derivative": "Derivate/Zertifikate",
    "crypto": "Krypto",
}
TAX_CORRECTION_CATEGORY_ORDER = (
    "aus Verkäufen",
    "aus Tilgungen",
    "aus Dividenden",
    "aus AgE",
    "gemischt",
    "keine genaue Zuordnung möglich",
)
CANCEL_WORDS = (
    "storniert",
    "abgebrochen",
    "abgelaufen",
    "gelöscht",
    "abgelehnt",
    "canceled",
    "cancelled",
    "expired",
    "rejected",
)
