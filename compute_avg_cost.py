#!/usr/bin/env python3
"""Austrian moving-average (gleitender Durchschnitt) gain calculator for TR timeline exports.

Pipeline:
  1. load_trades(): parse executed trade-like events from all_events.json.
  2. avg_realized_detailed(): replay buys/sells chronologically per ISIN and
     apply moving-average cost with Austrian rules (fees ignored, one 27.5 % pot).
  3. main(): print aligned summaries/details and write a sales-only CSV.

This is a calculator, not tax advice. Keep tax rules in sync with README.md and
AGENTS.md when Trade Republic changes its event templates.
"""

import argparse
import csv
import json
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path

# ISIN: 2 letters, 9 alphanumeric characters, 1 numeric check digit.
ISIN_RE = re.compile(r"\b[A-Z]{2}[A-Z0-9]{9}[0-9]\b")
# German integer amounts like '1.000' (non-zero leading group, no decimal part).
# The non-zero start avoids treating English decimals like '0.641' as 641.
THOUSANDS_RE = re.compile(r"^-?[1-9]\d{0,2}(?:\.\d{3})+$")


def _clean_number(text):
    """Normalize German or English number formatting for float parsing.

    Rules:
    - If both ',' and '.' exist, the last one is the decimal separator and the
      other is a thousands separator: '1.234,56' and '1,234.56' -> '1234.56'.
    - A lone ',' is a decimal separator (German): '0,641' -> '0.641'.
    - A lone '.' stays decimal unless it is a pure thousands group:
      '1.000' -> '1000' (German integer share counts), while '0.641' and
      '0.014888' stay decimal values.
    """
    clean = str(text).replace("\xa0", "").replace("€", "").replace("$", "").replace(" ", "")
    if "," in clean and "." in clean:
        if clean.rfind(",") < clean.rfind("."):
            clean = clean.replace(",", "")
        else:
            clean = clean.replace(".", "").replace(",", ".")
    elif "," in clean:
        clean = clean.replace(",", ".")
    elif THOUSANDS_RE.match(clean):
        clean = clean.replace(".", "")
    return clean


def parse_money(text):
    """Parse a money/price text value into a float (EUR).

    Handles German and English TR templates, currency symbols and fee labels
    such as 'Kostenlos'. Returns None if no number is found.
    """
    if text is None:
        return None
    if str(text).strip().lower() in ("kostenlos", "kostenfrei", "free"):
        return 0.0
    clean = _clean_number(text)
    try:
        return float(clean)
    except ValueError:
        # Some templates wrap the value in extra text; extract the first number.
        m = re.search(r"-?\d+(?:\.\d+)?", clean)
        return float(m.group(0)) if m else None


def parse_shares(text):
    """Parse a share/quantity text value (German or English format) into a float."""
    if text is None:
        return None
    clean = _clean_number(text)
    try:
        return float(clean)
    except ValueError:
        # Some templates wrap the quantity in extra text; extract the first number.
        m = re.search(r"-?\d+(?:\.\d+)?", clean)
        return float(m.group(0)) if m else None


def extract_isin(ev, sections):
    """Extract the traded instrument's ISIN from a timeline event.

    Priority matters for redemptions (Tilgung): the top-level icon/avatar often
    points to the underlying stock (e.g. Microsoft), while the details header
    icon holds the certificate ISIN. Only details sections are searched.
    """
    isin = None
    # 1) Explicit details action payload (trades, savings plans, Saveback).
    for sec in sections:
        act = sec.get("action") or {}
        payload = act.get("payload") if isinstance(act, dict) else None
        if isinstance(payload, str) and ISIN_RE.fullmatch(payload):
            isin = payload
            break
    # 2) header icon asset (used by Tilgung / corporate action events, where the
    #    top-level avatar points at the underlying stock, not the certificate ISIN)
    if not isin:
        for sec in sections:
            data = sec.get("data")
            if isinstance(data, dict):
                asset = (data.get("icon") or {}).get("asset") or ""
                m = re.search(r"logos/([A-Z0-9]{12})/", asset)
                if m and ISIN_RE.fullmatch(m.group(1)):
                    isin = m.group(1)
                    break
    # 3) fallback: first ISIN in the details block
    if not isin:
        m = ISIN_RE.search(json.dumps(ev.get("details") or {}, ensure_ascii=False))
        if m:
            isin = m.group(0)
    return isin


def extract_rows(sections):
    """Collect a title -> text map from all table sections, including nested payloads.

    `setdefault` keeps the first occurrence, so outer overview rows win over
    duplicate labels in nested transaction tables (outer net 'Summe' vs inner
    gross 'Summe').
    """
    rows = {}

    def add_table(data):
        if not isinstance(data, list):
            return
        for entry in data:
            if not isinstance(entry, dict):
                continue
            title = entry.get("title") or ""
            if not title:
                continue
            detail = entry.get("detail", {})
            if isinstance(detail, dict):
                val = detail.get("text")
                if val is None:
                    val = (detail.get("displayValue") or {}).get("text")
                if val is None and isinstance(detail.get("action"), dict):
                    inner = detail["action"].get("payload")
                    if isinstance(inner, dict):
                        for s2 in inner.get("sections", []):
                            add_table(s2.get("data"))
            else:
                val = detail
            rows.setdefault(title, val)

    for sec in sections:
        add_table(sec.get("data"))
    return rows


def extract_gross_total(sections):
    """Gross value from the nested transaction table (shares x price), if present.

    The outer overview 'Summe' is the net cash amount and can be misleading
    when fees exceed a tiny proceeds amount (e.g. worthless certificates sold
    for 0.01 EUR with a 1 EUR fee). The nested table holds the correct gross
    proceeds.
    """
    for sec in sections:
        data = sec.get("data")
        if not isinstance(data, list):
            continue
        for entry in data:
            if not isinstance(entry, dict) or entry.get("title") != "Transaktion":
                continue
            detail = entry.get("detail") or {}
            action = detail.get("action") if isinstance(detail, dict) else None
            payload = action.get("payload") if isinstance(action, dict) else None
            if not isinstance(payload, dict):
                continue
            for s2 in payload.get("sections", []):
                data2 = s2.get("data")
                if not isinstance(data2, list):
                    continue
                for entry2 in data2:
                    if isinstance(entry2, dict) and entry2.get("title") == "Summe":
                        d2 = entry2.get("detail") or {}
                        text = d2.get("text") if isinstance(d2, dict) else d2
                        value = parse_money(text)
                        if value is not None:
                            return value
    return None


def parse_trade_event(ev):
    """Convert one timeline event into a normalized trade or tax record.

    Returns None for events that do not affect the tax calculation (dividends,
    cancelled/expired/rejected orders, non-executed orders, ...).
    Returned records use side='buy' | 'sell' | 'tax'. Tax correction records
    (side='tax') represent withholding-tax credits/debits, not share trades.
    """
    subtitle = (ev.get("subtitle") or "").lower()
    event_type = ev.get("eventType") or ""

    if event_type == "SSP_TAX_CORRECTION":
        ts_raw = ev.get("timestamp")
        ts = datetime.fromisoformat(ts_raw.replace("+0000", "+00:00")) if ts_raw else None
        amount = (ev.get("amount") or {}).get("value")
        return {
            "timestamp": ts,
            "side": "tax",
            "isin": None,
            "shares": None,
            "price": None,
            "total": amount,
            "fee": 0.0,
            "tax": 0.0,
            "title": ev.get("title") or "Steuerkorrektur",
        }

    # Ignore cancelled, expired, rejected or otherwise non-executed orders.
    if event_type in ("TRADING_ORDER_CANCELLED", "TRADING_ORDER_EXPIRED", "TRADING_ORDER_REJECTED"):
        return None
    if any(
        word in subtitle
        for word in (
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
    ):
        return None
    if (
        event_type
        and not event_type.endswith("_EXECUTED")
        and event_type != "SAVEBACK_AGGREGATE"
        and not (event_type.startswith("SSP_CORPORATE_ACTION_CASH") and "tilgung" in subtitle)
    ):
        return None

    status = (ev.get("status") or "").lower()
    if status and status != "executed":
        return None
    # Cancelled/expired events have no status; require EXECUTED or a known executed type.
    known_executed = event_type in (
        "TRADING_TRADE_EXECUTED",
        "TRADING_SAVINGSPLAN_EXECUTED",
        "SAVEBACK_AGGREGATE",
    ) or (event_type.startswith("SSP_CORPORATE_ACTION_CASH") and "tilgung" in subtitle)
    if not known_executed and status != "executed":
        return None

    redemption = "tilgung" in subtitle
    if redemption:
        side = "sell"
    elif (
        event_type in ("TRADING_SAVINGSPLAN_EXECUTED", "SAVEBACK_AGGREGATE")
        or "sparplan" in subtitle
        or "saveback" in subtitle
    ):
        side = "buy"
    elif "verkauf" in subtitle or "sell" in subtitle:
        side = "sell"
    elif "kauf" in subtitle or "buy" in subtitle:
        side = "buy"
    else:
        return None

    ts_raw = ev.get("timestamp")
    ts = datetime.fromisoformat(ts_raw.replace("+0000", "+00:00")) if ts_raw else None
    amount_net = (ev.get("amount") or {}).get("value")

    sections = (ev.get("details") or {}).get("sections", [])
    rows = extract_rows(sections)
    isin = extract_isin(ev, sections)

    shares = price_per_share = fee = total = tax = None
    gross_total = extract_gross_total(sections)

    # Field layout differs by event template:
    # - Tilgung: shares from 'Aktien entfernt', proceeds from 'Bruttoertrag'.
    # - Trades/Sparplan/Saveback: 'shares × price' line plus outer net total.
    if redemption:
        shares = parse_shares(rows.get("Aktien entfernt"))
        if shares is None:
            shares = parse_shares(rows.get("Aktien") or rows.get("Stück") or rows.get("Anteile"))
        total = parse_money(rows.get("Bruttoertrag"))
        if total is None:
            total = parse_money(rows.get("Gesamt") or rows.get("Summe"))
        if total is None and amount_net is not None:
            total = amount_net
        fee = 0.0
        tax = 0.0
    else:
        # transaction line like "50 ×  11,74 €" or "0.124930 x  9,04 €"
        trow = rows.get("Transaktion") or ""
        m = re.search(r"([-+]?[\d.,]+)\s*[×xX]\s*([-+]?[\d.,]+)", str(trow))
        if m:
            shares = parse_shares(m.group(1))
            price_per_share = parse_money(m.group(2))

        # fallback for older/nested transaction tables
        if shares is None:
            shares = parse_shares(rows.get("Aktien") or rows.get("Stück") or rows.get("Anteile"))
        if price_per_share is None:
            price_per_share = parse_money(
                rows.get("Aktienkurs") or rows.get("Preis") or rows.get("Ausführungskurs")
            )

        fee = parse_money(rows.get("Gebühr"))
        if fee is None:
            fee = 0.0
        tax = parse_money(rows.get("Steuer") if "Steuer" in rows else rows.get("Steuern"))
        if tax is None:
            tax = 0.0
        tax = abs(tax)

        total = parse_money(rows.get("Summe"))
        if total is None:
            total = parse_money(rows.get("Gesamt"))
        if total is None and amount_net is not None:
            total = amount_net

    return {
        "timestamp": ts,
        "side": side,
        "isin": isin,
        "shares": shares,
        "price": price_per_share,
        "total": total,
        "fee": fee,
        "tax": tax,
        "gross_total": gross_total,
        "title": ev.get("title"),
        "redemption": redemption,
    }


def load_trades(events_path: Path):
    """Load all_events.json, parse relevant events, and sort them chronologically."""
    if not events_path.exists():
        raise SystemExit(
            f"{events_path} not found. Run 'pytr dl_docs <outdir>' to get all_events.json."
        )
    with open(events_path, encoding="utf-8") as f:
        events = json.load(f)
    trades = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        t = parse_trade_event(ev)
        if t:
            trades.append(t)
    trades.sort(key=lambda x: x["timestamp"])
    return trades


def avg_realized_detailed(trades, year=2025, include_tax_entries=False):
    """Compute realized gains using Austrian moving-average method per ISIN.

    - One pool (27.5 % KESt) across instruments.
    - Fees/spesen are ignored (not deductible for private capital assets).
    - Savings plans, Saveback purchases and redemptions (Tilgung) are included.
    - Tax corrections (Steuerkorrektur) are returned separately and included in
      the total (`realized_total = securities_total + tax_corrections`).
    - With `include_tax_entries=True`, tax corrections are also appended to the
      returned entries list (kind='tax') for the full ledger view.
    - Inventory is updated for all years; only realizations in `year` are reported.

    Returns (realized_total, entries, warnings, tax_corrections). `entries`
    holds sales/redemptions for the year; with `include_tax_entries=True` it
    also holds tax correction entries (kind='tax') in chronological order.
    """

    # Moving-average inventory per ISIN: qty = remaining shares, cost = total basis.
    positions = defaultdict(lambda: {"qty": 0.0, "cost": 0.0})
    securities_total = 0.0
    tax_corrections = 0.0
    per_sale = []
    warnings = []

    for tr in trades:
        if tr["side"] == "tax":
            # Tax corrections affect the yearly total but never the average cost.
            if tr["timestamp"] and tr["timestamp"].year == year and tr["total"] is not None:
                tax_corrections += tr["total"]
                if include_tax_entries:
                    per_sale.append(
                        {
                            "date": tr["timestamp"].date(),
                            "isin": None,
                            "title": tr.get("title") or "Steuerkorrektur",
                            "shares": None,
                            "proceeds": tr["total"],
                            "cost_basis": 0.0,
                            "profit": tr["total"],
                            "kind": "tax",
                        }
                    )
            continue

        if tr["shares"] is None or tr["total"] is None:
            continue

        fee = tr.get("fee") or 0.0
        tax = tr.get("tax") or 0.0
        if tr["side"] == "buy":
            # Purchase "total" is negative net (including fee); Austrian cost
            # basis ignores fees, so subtract fee from the absolute net amount.
            cost_add = max(0.0, abs(tr["total"]) - fee)
            pos = positions[tr["isin"]]
            pos["qty"] += tr["shares"]
            pos["cost"] += cost_add
        else:  # sell or redemption
            # Taxable proceeds are gross before fees and withholding tax. Prefer
            # the nested transaction table; older events only have outer net
            # "Summe", so add fee and tax back there.
            if not tr.get("redemption") and tr.get("gross_total") is not None:
                proceeds = tr["gross_total"]
            else:
                proceeds = tr["total"] + fee + tax

            # Use only shares actually held; missing history yields cost basis 0
            # for the uncovered part and a warning below.
            pos = positions[tr["isin"]]
            available = pos["qty"]
            avg_cost = (pos["cost"] / pos["qty"]) if pos["qty"] > 1e-9 else 0.0
            used_qty = min(tr["shares"], available)
            cost_basis = used_qty * avg_cost
            pos["qty"] -= used_qty
            pos["cost"] -= used_qty * avg_cost
            if pos["qty"] < 1e-9:
                pos["qty"] = 0.0
                pos["cost"] = 0.0

            if tr["shares"] - used_qty > 1e-6:
                missing = format_number(tr["shares"] - used_qty, 4)
                warnings.append(
                    f"Kein/zu wenig Bestand für {tr['title']} ({tr['isin']}) – {missing} Stück ohne Anschaffungskosten angesetzt."
                )

            if tr["timestamp"].year == year:
                profit = proceeds - cost_basis
                securities_total += profit
                per_sale.append(
                    {
                        "date": tr["timestamp"].date(),
                        "isin": tr["isin"],
                        "title": tr["title"],
                        "shares": tr["shares"],
                        "proceeds": proceeds,
                        "cost_basis": cost_basis,
                        "profit": profit,
                        "kind": "redemption" if tr.get("redemption") else "sale",
                    }
                )

    realized_total = securities_total + tax_corrections
    return realized_total, per_sale, warnings, tax_corrections


def avg_realized(trades, year=2025):
    """Backward-compatible wrapper returning (realized_total, per_sale, warnings)."""
    realized_total, per_sale, warnings, _ = avg_realized_detailed(trades, year=year)
    return realized_total, per_sale, warnings


def format_number(value, decimals=2, *, signed=False):
    """Format a number with a German decimal comma and avoid negative zero."""
    if abs(value) < 0.5 * 10**-decimals:
        value = 0.0
    pattern = f"+.{decimals}f" if signed else f".{decimals}f"
    return format(value, pattern).replace(".", ",")


def format_signed(value):
    """Format a PnL value with comma and an explicit plus sign for positive amounts."""
    if abs(value) < 0.005:
        return format_number(0, 2)
    return format_number(value, 2, signed=True)


def format_shares(value):
    """Format share counts with comma and without trailing zeros (up to 6 decimals)."""
    if value is None:
        return ""
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return (text or "0").replace(".", ",")


def entry_label(entry):
    """Build a human-readable product/event label for tables."""
    if entry.get("kind") == "tax":
        return "Steuerkorrektur"
    label = entry.get("title") or ""
    if entry.get("isin"):
        label += f" ({entry['isin']})"
    if entry.get("kind") == "redemption":
        label = "Tilgung: " + label
    return label


def print_table(headers, rows, right_align=()):
    """Print an ASCII table with fixed column widths and aligned '|' separators.

    Text columns are left-aligned; columns listed in `right_align` are right-aligned.
    """
    if not rows:
        print("  (keine Einträge)")
        return
    table = [[str(c) for c in headers]] + [[str(c) for c in row] for row in rows]
    widths = [max(len(row[i]) for row in table) for i in range(len(headers))]
    right = set(right_align)

    def format_row(cells, align_right):
        parts = []
        for i, cell in enumerate(cells):
            text = str(cell)
            if i in right and align_right:
                parts.append(text.rjust(widths[i]))
            else:
                parts.append(text.ljust(widths[i]))
        return " | ".join(parts)

    print(format_row(headers, False))
    print("-+-".join("-" * width for width in widths))
    for row in rows:
        print(format_row(row, True))


def main():
    """CLI entry point: parse arguments, calculate result, print report, write CSV."""
    parser = argparse.ArgumentParser(
        description="Compute Austrian KESt gains (gleitender Durchschnitt) from Trade Republic timeline JSON"
    )
    parser.add_argument(
        "--events",
        default="all_events.json",
        type=Path,
        help="Path to all_events.json from pytr dl_docs",
    )
    parser.add_argument(
        "--year",
        type=int,
        default=datetime.now().year,
        help="Tax year to evaluate (default: current year)",
    )
    parser.add_argument(
        "--list",
        "--all",
        dest="list_entries",
        action="store_true",
        help="Alle für den Topf gezählten Buchungen inkl. Steuerkorrekturen als Tabelle anzeigen",
    )
    args = parser.parse_args()

    # Compute once; --list adds tax rows to the returned ledger entries.
    trades = load_trades(args.events)
    realized, per_sale, warnings, tax_corrections = avg_realized_detailed(
        trades, year=args.year, include_tax_entries=args.list_entries
    )
    # Sales/redemptions only, so the CSV and securities subtotal stay consistent.
    sales_entries = (
        [s for s in per_sale if s.get("kind") != "tax"] if args.list_entries else per_sale
    )
    securities_total = sum(s["profit"] for s in sales_entries)

    if args.list_entries:
        print(f"Alle Buchungen {args.year} (inkl. Steuerkorrekturen):")
        rows = [[s["date"], entry_label(s), format_signed(s["profit"])] for s in per_sale]
        print_table(["Datum", "Produkt/Ereignis", "PnL (EUR)"], rows, right_align={2})
        print("\nGesamtrechnung:")
        print(f"  Wertpapiere (Verkäufe/Tilgungen): {format_number(securities_total)} EUR")
        print(f"  Steuerkorrekturen: {format_number(tax_corrections)} EUR")
        print(f"  Gesamt (Verlustausgleich): {format_number(realized)} EUR")
    else:
        print(f"Realisierte Gewinne/Verluste {args.year}")
        print(f"  Wertpapiere (Verkäufe/Tilgungen): {format_number(securities_total)} EUR")
        if abs(tax_corrections) > 1e-9:
            print(f"  Steuerkorrekturen: {format_number(tax_corrections)} EUR")
        print(f"  Gesamt (Verlustausgleich): {format_number(realized)} EUR")
        print("\nDetails pro Verkauf:")
        rows = [
            [
                s["date"],
                entry_label(s),
                format_shares(s["shares"]),
                format_number(s["proceeds"]),
                format_number(s["cost_basis"]),
                format_signed(s["profit"]),
            ]
            for s in sales_entries
        ]
        print_table(
            ["Datum", "Produkt/Ereignis", "Stück", "Erlös (EUR)", "Kosten (EUR)", "PnL (EUR)"],
            rows,
            right_align={2, 3, 4, 5},
        )

    # Write CSV for further analysis. It intentionally contains only realized
    # sales/redemptions, not tax corrections (those are in the --list view).
    out_path = Path(f"verlusttopf_{args.year}_sales.csv")
    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(
            ["date", "title", "isin", "shares", "proceeds_eur", "cost_basis_eur", "profit_eur"]
        )
        for s in sales_entries:
            w.writerow(
                [
                    s["date"],
                    s["title"],
                    s["isin"],
                    format_shares(s["shares"]),
                    format_number(s["proceeds"]),
                    format_number(s["cost_basis"]),
                    format_number(s["profit"]),
                ]
            )
    print(f"\nCSV gespeichert: {out_path}")
    if warnings:
        print("\nWARNUNGEN:")
        for msg in warnings:
            print(" -", msg)


if __name__ == "__main__":
    main()
