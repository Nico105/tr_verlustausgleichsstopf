#!/usr/bin/env python3
"""Austrian moving-average (gleitender Durchschnitt) gain calculator for TR timeline exports.

Pipeline:
  1. load_trades(): parse executed trade-like events from all_events.json.
  2. avg_realized_detailed(): replay buys/sells chronologically per ISIN and
     apply moving-average cost with Austrian rules (fees ignored, one 27.5 % pot).
     Taxed ausschüttungsgleiche Erträge (AGE) increase the fund's cost basis by
     their gross income (estimated as withheld tax / 27.5 %).
  3. main(): print aligned summaries/details, include estimated pending tax
     corrections, and write a sales-only CSV into CSV/.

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
CSV_DIR = Path("CSV")
AGE_EVENT_TYPE = "SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT"
KEST_RATE = 0.275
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


def _clean_number(text):
    """Normalize German or English number formatting for float parsing.

    Rules:
    - If both ',' and '.' exist, the last one is the decimal separator and the
      other is a thousands separator: '1.234,56' and '1,234.56' -> '1234.56'.
    - A lone ',' is a decimal separator (German): '0,641' -> '0.641'.
    - A lone '.' stays decimal unless it is a pure thousands group:
      '1.000' -> '1000' (German integer share counts), while '0.641' and
      '0.012345' stay decimal values.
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
    points to an underlying stock, while the details header icon holds the
    certificate ISIN. Only details sections are searched.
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
                icon = data.get("icon")
                if isinstance(icon, dict):
                    asset = icon.get("asset") or ""
                elif isinstance(icon, str):
                    asset = icon
                else:
                    asset = ""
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
    """Convert one timeline event into a normalized trade, dividend or tax record.

    Returns None for events that do not affect the tax calculation
    (cancelled/expired/rejected orders, non-executed orders, ...).
    Returned records use side='buy' | 'sell' | 'tax' | 'dividend'. Tax correction
    records (side='tax') represent withholding-tax credits/debits, not share
    trades. Dividend records (side='dividend') carry net/tax values and are only
    used for the tax-correction estimate.
    """
    subtitle = (ev.get("subtitle") or "").lower()
    event_type = ev.get("eventType") or ""

    if event_type == "SSP_TAX_CORRECTION":
        status = (ev.get("status") or "").lower()
        if (status and status != "executed") or any(word in subtitle for word in CANCEL_WORDS):
            return None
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

    is_dividend = event_type == AGE_EVENT_TYPE or (
        event_type == "SSP_CORPORATE_ACTION_CASH"
        and any(word in subtitle for word in ("dividend", "ausschüttung", "ausschuettung"))
    )
    if is_dividend:
        status = (ev.get("status") or "").lower()
        if (status and status != "executed") or any(word in subtitle for word in CANCEL_WORDS):
            return None
        ts_raw = ev.get("timestamp")
        ts = datetime.fromisoformat(ts_raw.replace("+0000", "+00:00")) if ts_raw else None
        sections = (ev.get("details") or {}).get("sections", [])
        rows = extract_rows(sections)
        isin = extract_isin(ev, sections)
        amount_value = (ev.get("amount") or {}).get("value")
        if event_type == AGE_EVENT_TYPE:
            tax_raw = parse_money(rows.get("Steuer") if "Steuer" in rows else rows.get("Steuern"))
            tax = abs(tax_raw or 0.0)
            if tax == 0.0 and amount_value is not None and amount_value < 0:
                tax = abs(amount_value)
            net = 0.0
        else:
            tax_raw = parse_money(rows.get("Steuern") if "Steuern" in rows else rows.get("Steuer"))
            tax = abs(tax_raw or 0.0)
            net = float(amount_value) if amount_value is not None else 0.0
            net = max(0.0, net)
        return {
            "timestamp": ts,
            "side": "dividend",
            "isin": isin,
            "shares": None,
            "price": None,
            "total": net,
            "net": net,
            "fee": 0.0,
            "tax": tax,
            "gross_total": None,
            "title": ev.get("title") or "Dividende",
            "redemption": False,
            "event_type": event_type,
        }

    # Ignore cancelled, expired, rejected or otherwise non-executed orders.
    if event_type in ("TRADING_ORDER_CANCELLED", "TRADING_ORDER_EXPIRED", "TRADING_ORDER_REJECTED"):
        return None
    if any(word in subtitle for word in CANCEL_WORDS):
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
        # transaction line like "3.250000 × 12,40 €" or "0.123456 x 7,89 €"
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


def _age_gross_income(tr):
    """Gross AGE income estimated from withheld tax (tax / 27.5 %)."""
    return float(tr.get("tax") or 0.0) / KEST_RATE


def avg_realized_detailed(trades, year=2025, include_tax_entries=False, attribution=None):
    """Compute realized gains using Austrian moving-average method per ISIN.

    - One pool (27.5 % KESt) across instruments.
    - Fees/spesen are ignored (not deductible for private capital assets).
    - Savings plans, Saveback purchases and redemptions (Tilgung) are included.
    - Taxed ausschüttungsgleiche Erträge (AGE) increase the fund's cost basis by
      their gross income (estimated as tax / 27.5 %).
    - Tax corrections (Steuerkorrektur) are returned separately and included in
      the total (`realized_total = securities_total + tax_corrections`).
    - With `include_tax_entries=True`, tax corrections are also appended to the
      returned entries list (kind='tax') for the full ledger view.
    - Inventory is updated for all years; only realizations in `year` are reported.

    Returns (realized_total, entries, warnings, tax_corrections). `entries`
    holds sales/redemptions for the year; with `include_tax_entries=True` it
    also holds tax correction entries (kind='tax') in chronological order.
    A precomputed `attribution` from `_attribute_tax_corrections` avoids
    recomputing tax references.
    """

    # Moving-average inventory per ISIN: qty = remaining shares, cost = total basis.
    positions = defaultdict(lambda: {"qty": 0.0, "cost": 0.0})
    securities_total = 0.0
    tax_corrections = 0.0
    per_sale = []
    warnings = []
    tax_references = {}
    if include_tax_entries:
        if attribution is None:
            attribution = _attribute_tax_corrections(trades, year)
        tax_references = attribution[0]

    for tr in trades:
        if tr["side"] == "dividend":
            # Ordinary dividends are handled separately by the tax-correction
            # estimator. Taxed AGE increase the fund's acquisition cost.
            if tr.get("event_type") == AGE_EVENT_TYPE:
                gross = _age_gross_income(tr)
                if gross > 1e-9:
                    isin = tr.get("isin")
                    if isin and positions[isin]["qty"] > 1e-9:
                        positions[isin]["cost"] += gross
                    else:
                        warnings.append(
                            f"Kein Bestand für {tr.get('title')} ({isin or 'ISIN fehlt'}) – "
                            f"ausschüttungsgleicher Ertrag {format_number(gross)} EUR konnte "
                            "nicht den Anschaffungskosten hinzugerechnet werden."
                        )
            continue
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
                            "reference": tax_references.get(id(tr)),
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


def _dividend_tax_base(tr):
    """Return (gross income, Austrian KESt rate) for a dividend record."""
    tax = float(tr.get("tax") or 0.0)
    if tr.get("event_type") == AGE_EVENT_TYPE:
        return _age_gross_income(tr), KEST_RATE
    net_raw = tr.get("net")
    net = float(net_raw if net_raw is not None else (tr.get("total") or 0.0))
    gross = net + tax
    if str(tr.get("isin") or "").startswith("US"):
        if gross <= 0 or tax / gross < 0.20:
            return 0.0, 0.0
        return gross, 0.125
    return gross, KEST_RATE


def estimate_dividend_tax_refund(tr, available_loss_pot=None):
    """Estimate the refundable Austrian KESt part of a taxed dividend/distribution.

    US dividends normally combine 15 % US withholding and 12.5 % Austrian KESt
    (27.5 % total). Only the Austrian part is typically refunded by a
    Steuerkorrektur. For ETF distributions without foreign withholding the full
    withheld tax is estimated. Other countries fall back to the full withheld
    tax, which is only an approximation if foreign withholding applies.
    If `available_loss_pot` is given, the refund is capped by the part of the
    dividend that can be offset by that loss pot.
    """
    tax = float(tr.get("tax") or 0.0)
    if tax <= 1e-9:
        return 0.0
    gross, austrian_rate = _dividend_tax_base(tr)
    if gross <= 0 or austrian_rate <= 0:
        return 0.0
    if tr.get("event_type") == AGE_EVENT_TYPE:
        full_refund = round(tax, 2)
    elif austrian_rate < KEST_RATE:
        full_refund = round(gross * austrian_rate, 2)
    else:
        full_refund = round(min(tax, gross * austrian_rate), 2)
    if available_loss_pot is None:
        return full_refund
    offset = max(0.0, min(gross, available_loss_pot))
    return min(full_refund, round(offset * austrian_rate, 2))


def _format_tax_reference_date(tr):
    return tr["timestamp"].strftime("%d.%m.%Y")


def _tax_reference_label(items):
    """Build a short reference label for the trades behind a tax correction."""
    if all(tr.get("side") == "sell" for tr in items):
        if len(items) == 1:
            tr = items[0]
            kind = "Tilgung" if tr.get("redemption") else "Verkauf"
            parts = [tr.get("title") or kind]
            if tr.get("isin"):
                parts.append(tr["isin"])
            parts.append(_format_tax_reference_date(tr))
            return f"{kind}: " + ", ".join(parts)
        dates = sorted(
            {_format_tax_reference_date(tr) for tr in items},
            key=lambda date: (date[6:], date[3:5], date[:2]),
        )
        if len(dates) == 1:
            return f"Verkäufe vom {dates[0]}"
        return "Verkäufe vom " + ", ".join(dates[:-1]) + " und " + dates[-1]

    age_items = [tr for tr in items if tr.get("event_type") == AGE_EVENT_TYPE]
    other_items = [tr for tr in items if tr.get("event_type") != AGE_EVENT_TYPE]
    if len(items) == 1:
        tr = items[0]
        is_age = tr.get("event_type") == AGE_EVENT_TYPE
        prefix = "Ausschüttungsgleiche Erträge" if is_age else "Dividende"
        title = tr.get("title") or prefix
        return f"{prefix}: {title}, {_format_tax_reference_date(tr)}"
    titles = []
    for tr in items:
        title = tr.get("title") or "Ausschüttung"
        if title not in titles:
            titles.append(title)
    if age_items and not other_items:
        prefix = "Ausschüttungsgleiche Erträge"
    elif other_items and not age_items:
        prefix = "Dividenden"
    else:
        prefix = "Ausschüttungen"
    return f"{prefix}: {', '.join(titles)}"


def _matching_open_groups(lots, amount, value_key, tolerance, inclusive):
    """Return (start, end) slices of open lots that could explain `amount`."""

    def is_match(value):
        diff = abs(value - amount)
        return diff <= tolerance if inclusive else diff < tolerance

    groups = []
    for index, lot in enumerate(lots):
        if is_match(lot[value_key]):
            groups.append((index, index + 1))
    running = 0.0
    for index in range(len(lots) - 1, -1, -1):
        running += lots[index][value_key]
        if is_match(running):
            group = (index, len(lots))
            if group not in groups:
                groups.append(group)
    return groups


def _consume_partial_sale_refund(open_sales, amount):
    """Consume `amount` from the oldest open sale-tax lots (partial refund).

    Returns the consumed tax share per source trade for the loss-pot ledger.
    """
    remaining = amount
    consumed = []
    while remaining > 0.004 and open_sales:
        lot = open_sales[0]
        if lot["remaining"] <= remaining + 0.004:
            used = lot["remaining"]
            remaining -= used
            open_sales.pop(0)
        else:
            used = remaining
            lot["remaining"] -= remaining
            remaining = 0.0
        consumed.append({"trade": lot["trade"], "tax": used})
    return consumed


def _attribute_tax_corrections(trades, year):
    """Attribute positive tax corrections once for display and estimation.

    Returns ``(references, latest_dividend_correction, sources)``. `references`
    maps ``id(tax_record)`` to a label for target-year corrections with a clear
    source; `sources` maps the same key to the matched source trade records.
    `latest_dividend_correction` is the timestamp of the latest target-year
    correction not classified as a sale-tax refund; ambiguous or unmatched
    corrections count as dividend-related so pending estimates stay
    conservative.

    Priority per correction: one unique exact/suffix match among open sale
    taxes and dividend/AGE refund estimates; then one unique recent near-match
    for reduced dividend/AGE corrections; then a partial sale-tax refund
    against the oldest open sale lots. Multiple exact/suffix matches are
    ambiguous and stay without a reference. Open items from the previous
    December are considered for corrections in January of `year`.
    """

    def attribution_sort_key(tr):
        is_tax = 1 if tr.get("side") == "tax" else 0
        tax_amount = -abs(float(tr.get("total") or 0.0)) if is_tax else 0.0
        return tr["timestamp"], is_tax, tax_amount

    ordered = sorted(
        (
            tr
            for tr in trades
            if tr.get("timestamp")
            and (
                tr["timestamp"].year == year
                or (tr["timestamp"].year == year - 1 and tr["timestamp"].month == 12)
            )
        ),
        key=attribution_sort_key,
    )
    open_sales = []
    open_income = []
    references = {}
    sources = {}
    latest_dividend_correction = None
    for tr in ordered:
        timestamp = tr["timestamp"]
        if timestamp.year == year and timestamp.month > 1:
            open_sales = [lot for lot in open_sales if lot["trade"]["timestamp"].year == year]
            open_income = [item for item in open_income if item["trade"]["timestamp"].year == year]
        side = tr.get("side")
        if side == "sell" and (tr.get("tax") or 0.0) > 0:
            open_sales.append({"trade": tr, "remaining": float(tr["tax"])})
            continue
        if side == "dividend" and (tr.get("tax") or 0.0) > 0:
            estimate = estimate_dividend_tax_refund(tr)
            if estimate > 0.004:
                open_income.append({"trade": tr, "estimate": estimate})
            continue
        if side != "tax" or tr.get("total") is None:
            continue
        amount = round(float(tr["total"]), 2)
        if amount <= 0:
            continue

        candidates = []
        for start, end in _matching_open_groups(
            open_sales, amount, "remaining", 0.005, inclusive=False
        ):
            candidates.append(("sale", start, end))
        for start, end in _matching_open_groups(open_income, amount, "estimate", 0.05, True):
            candidates.append(("income", start, end))

        attribution = "ambiguous"
        if len(candidates) == 1:
            family, start, end = candidates[0]
            if family == "sale":
                source_lots = open_sales[start:end]
                source_entries = [
                    {"trade": lot["trade"], "tax": lot["remaining"]} for lot in source_lots
                ]
                del open_sales[start:end]
            else:
                source_items = open_income[start:end]
                source_entries = [
                    {"trade": item["trade"], "tax": item["estimate"]} for item in source_items
                ]
                del open_income[start:end]
            source_trades = [item["trade"] for item in source_entries]
            attribution = family
            if timestamp.year == year:
                references[id(tr)] = _tax_reference_label(source_trades)
                sources[id(tr)] = source_entries
        elif not candidates:
            recent_income = []
            for index, item in enumerate(open_income):
                source = item["trade"]
                days = (timestamp.date() - source["timestamp"].date()).days
                estimate = item["estimate"]
                if 0 <= days <= 31 and amount <= estimate + 0.05 and amount >= 0.5 * estimate:
                    recent_income.append(index)
            if len(recent_income) == 1:
                index = recent_income[0]
                source_trade = open_income[index]["trade"]
                source_tax = min(open_income[index]["estimate"], amount)
                open_income.pop(index)
                attribution = "income"
                if timestamp.year == year:
                    references[id(tr)] = _tax_reference_label([source_trade])
                    sources[id(tr)] = [{"trade": source_trade, "tax": source_tax}]
            elif (
                not recent_income
                and open_sales
                and amount <= sum(lot["remaining"] for lot in open_sales) + 0.005
            ):
                source_entries = _consume_partial_sale_refund(open_sales, amount)
                attribution = "sale"
                if timestamp.year == year:
                    sources[id(tr)] = source_entries

        if timestamp.year == year and attribution != "sale":
            latest_dividend_correction = timestamp
    return references, latest_dividend_correction, sources


def tax_correction_references(trades, year):
    """Return clear display references for booked tax corrections of `year`."""
    references, _, _ = _attribute_tax_corrections(trades, year)
    return references


def _latest_dividend_correction(trades, year):
    """Return the latest tax correction of `year` not attributed to a sale refund."""
    _, latest_dividend_correction, _ = _attribute_tax_corrections(trades, year)
    return latest_dividend_correction


def _ledger_dividend_income(tr):
    """Return (gross income, tax rate) for loss-pot consumption.

    Unlike the refund estimate, every positive dividend/AGE gross consumes the
    loss pot, even if a US dividend has only 15 % foreign withholding and no
    refundable Austrian KESt estimate.
    """
    tax = float(tr.get("tax") or 0.0)
    if tr.get("event_type") == AGE_EVENT_TYPE:
        return _age_gross_income(tr), KEST_RATE
    net_raw = tr.get("net")
    net = float(net_raw if net_raw is not None else (tr.get("total") or 0.0))
    gross = net + tax
    if gross <= 1e-9:
        return 0.0, 0.0
    rate = 0.125 if str(tr.get("isin") or "").startswith("US") else KEST_RATE
    return gross, rate


def _consume_taxed_lots(amount, source_entries, taxed_lots, available_pot):
    """Consume previously taxed income by a booked correction.

    Each source entry carries the tax share consumed from that source. Only
    positive income that was not covered by the loss pot at event time can be
    offset later by a newly created loss pot. The gross consumption is derived
    from the correction amount, the consumed tax shares and the tax rates of
    the source events, capped by the currently available loss pot. Returns the
    gross amount consumed (rounded to cents).
    """
    if not source_entries or amount <= 1e-9 or available_pot <= 1e-9:
        return 0.0
    lots = []
    weights = []
    total_tax = 0.0
    for entry in source_entries:
        source = entry["trade"]
        tax_share = float(entry.get("tax") or 0.0)
        lot = taxed_lots.get(id(source))
        if lot is None or tax_share <= 1e-9:
            continue
        remaining = lot["remaining"]
        rate = lot["rate"]
        if remaining <= 1e-9 or rate <= 1e-9:
            continue
        effective_tax = min(tax_share, remaining * rate)
        if effective_tax <= 1e-9:
            continue
        lots.append(lot)
        weights.append((effective_tax, rate))
        total_tax += effective_tax
    if not lots or total_tax <= 1e-9 or amount > total_tax + 0.05:
        return 0.0
    raw_shares = [amount * weight / total_tax / rate for weight, rate in weights]
    raw_total = sum(raw_shares)
    if raw_total <= 1e-9:
        return 0.0
    consumption = round(raw_total, 2)
    if consumption > available_pot:
        consumption = round(available_pot, 2)
    if consumption <= 1e-9:
        return 0.0
    scale = consumption / raw_total
    for lot, share in zip(lots, raw_shares, strict=True):
        lot["remaining"] = max(0.0, lot["remaining"] - share * scale)
    return consumption


def build_loss_pot_history(trades, year, sales_entries=None, attribution=None):
    """Build the chronological loss-pot ledger for tax year `year`.

    The year starts with a 0 EUR loss pot (no carryforward). Events are processed
    in real chronological order: sale losses increase the pot; positive income
    (sale gains, dividends, AGE gross) consumes it. While the pot is positive,
    the displayed value is the remaining loss pot. Once it is emptied, positive
    excess income is tracked as a positive balance and displayed instead of 0;
    a new loss can create a new pot later. Booked tax corrections consume the
    pot only when they offset positive income that was previously taxed rather
    than already covered by the pot. Ambiguous or unmatched corrections have no
    safe source and therefore do not consume the pot.

    Returns a list of history rows with display values and pot effects.
    """
    if attribution is None:
        attribution = _attribute_tax_corrections(trades, year)
    references = attribution[0]
    sources = attribution[2]
    if sales_entries is None:
        _, entries, _, _ = avg_realized_detailed(trades, year=year)
        sales_entries = [entry for entry in entries if entry.get("kind") in ("sale", "redemption")]

    sell_trades = [
        tr
        for tr in trades
        if tr.get("timestamp")
        and tr["timestamp"].year == year
        and tr.get("side") == "sell"
        and tr.get("shares") is not None
        and tr.get("total") is not None
    ]
    events = []
    for entry, tr in zip(sales_entries, sell_trades, strict=False):
        events.append(
            {
                "timestamp": tr["timestamp"],
                "side": "sell",
                "trade": tr,
                "entry": entry,
                "profit": entry["profit"],
            }
        )
    for tr in trades:
        timestamp = tr.get("timestamp")
        if not timestamp or timestamp.year != year:
            continue
        side = tr.get("side")
        if side == "dividend":
            gross, rate = _ledger_dividend_income(tr)
            if gross > 1e-9:
                events.append(
                    {
                        "timestamp": timestamp,
                        "side": "dividend",
                        "trade": tr,
                        "gross": gross,
                        "rate": rate,
                    }
                )
        elif side == "tax" and tr.get("total") is not None:
            events.append(
                {
                    "timestamp": timestamp,
                    "side": "tax",
                    "trade": tr,
                    "amount": round(float(tr["total"]), 2),
                }
            )

    def event_sort_key(event):
        is_tax = 1 if event["side"] == "tax" else 0
        tax_amount = -abs(event.get("amount", 0.0)) if is_tax else 0.0
        return event["timestamp"], is_tax, tax_amount

    events.sort(key=event_sort_key)

    loss_pot = 0.0
    positive_balance = 0.0
    taxed_lots = {}
    history = []
    for event in events:
        timestamp = event["timestamp"]
        side = event["side"]
        pot_before = loss_pot
        pot_effect = 0.0
        consumed = 0.0
        offset_amount = 0.0
        tax_value = 0.0
        trade = event.get("trade")

        if side == "sell":
            entry = event["entry"]
            profit = event["profit"]
            label = entry_label(entry)
            kind = entry["kind"]
            amount = profit
            tax_value = float((trade or {}).get("tax") or 0.0)
            if profit < -1e-9:
                loss = -profit
                loss_pot += loss
                pot_effect = loss
            elif profit > 1e-9:
                offset = min(loss_pot, profit)
                excess = profit - offset
                loss_pot -= offset
                offset_amount = offset
                consumed = offset
                pot_effect = -offset
                if excess > 1e-9:
                    positive_balance += excess
                    taxed_lots[id(trade)] = {"remaining": excess, "rate": KEST_RATE}
        elif side == "dividend":
            gross = event["gross"]
            rate = event["rate"]
            label = _tax_reference_label([trade])
            kind = "age" if trade.get("event_type") == AGE_EVENT_TYPE else "dividend"
            amount = gross
            tax_value = float(trade.get("tax") or 0.0)
            offset = min(loss_pot, gross)
            excess = gross - offset
            loss_pot -= offset
            offset_amount = offset
            consumed = offset
            pot_effect = -offset
            if excess > 1e-9:
                positive_balance += excess
                taxed_lots[id(trade)] = {
                    "remaining": excess,
                    "rate": rate if rate > 1e-9 else KEST_RATE,
                }
        else:
            amount = event["amount"]
            kind = "tax"
            label = entry_label({"kind": "tax", "reference": references.get(id(trade))})
            if amount > 1e-9:
                source_entries = [
                    entry
                    for entry in sources.get(id(trade), [])
                    if entry["trade"].get("timestamp") and entry["trade"]["timestamp"].year == year
                ]
                usage = _consume_taxed_lots(amount, source_entries, taxed_lots, loss_pot)
                if usage > 0:
                    consumed = usage
                    loss_pot -= consumed
                    positive_balance = max(0.0, positive_balance - consumed)
                    pot_effect = -consumed

        pot_emptied = pot_before > 1e-9 and loss_pot <= 1e-9
        if loss_pot <= 1e-9:
            loss_pot = 0.0
        display_pot = loss_pot if loss_pot > 1e-9 else positive_balance
        history.append(
            {
                "timestamp": timestamp,
                "date": timestamp.date(),
                "kind": kind,
                "label": label,
                "amount": amount,
                "tax": tax_value,
                "pot_before": pot_before,
                "pot_effect": pot_effect,
                "pot_consumed": consumed,
                "offset_amount": offset_amount,
                "loss_pot": loss_pot,
                "positive_balance": positive_balance,
                "display_pot": display_pot,
                "pot_emptied": pot_emptied,
                "trade": trade,
            }
        )
    return history


def estimate_pending_tax_corrections(trades, year=2025, history=None, attribution=None):
    """Estimate not-yet-booked tax corrections for taxed dividends in `year`.

    Uses the chronological loss-pot ledger: a dividend paid after the latest
    dividend-related booked correction is estimated only with the loss pot
    that was actually available at that dividend's point in the year. Tax
    corrections matching withheld sale taxes (single, bundled or partial) are
    treated as sale-tax refunds, not as dividend corrections.

    `history` and `attribution` are optional precomputed values to avoid
    rebuilding the ledger and attribution in the CLI.
    Returns (estimated_total, entries); entries use kind='tax_estimate'.
    """
    if attribution is None:
        attribution = _attribute_tax_corrections(trades, year)
    latest_correction = attribution[1]
    if history is None:
        history = build_loss_pot_history(trades, year, attribution=attribution)
    estimates = []
    total = 0.0
    for row in history:
        if row["kind"] not in ("dividend", "age"):
            continue
        tr = row["trade"]
        timestamp = row["timestamp"]
        if (tr.get("tax") or 0.0) <= 0:
            continue
        if latest_correction is not None and timestamp <= latest_correction:
            continue
        amount = estimate_dividend_tax_refund(tr, available_loss_pot=row["offset_amount"])
        if amount <= 0.004:
            continue
        total += amount
        estimates.append(
            {
                "date": timestamp.date(),
                "isin": tr.get("isin"),
                "title": tr.get("title") or "Dividende",
                "shares": None,
                "proceeds": amount,
                "cost_basis": 0.0,
                "profit": amount,
                "kind": "tax_estimate",
            }
        )
    return total, estimates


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
        reference = entry.get("reference")
        return f"Steuerkorrektur ({reference})" if reference else "Steuerkorrektur"
    label = entry.get("title") or ""
    if entry.get("isin"):
        label += f" ({entry['isin']})"
    if entry.get("kind") == "redemption":
        label = "Tilgung: " + label
    if entry.get("kind") == "tax_estimate":
        label = "Steuerkorrektur (geschätzt): " + label
    return label


def print_table(headers, rows, right_align=(), separators_before=None):
    """Print an ASCII table with fixed column widths and aligned '|' separators.

    Text columns are left-aligned; columns listed in `right_align` are right-aligned.
    Optional `separators_before` maps a row index to a line printed before that row.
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
    for index, row in enumerate(rows):
        if separators_before and index in separators_before:
            print(separators_before[index])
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

    # Attribute tax corrections once and reuse the result for display and estimate.
    trades = load_trades(args.events)
    attribution = _attribute_tax_corrections(trades, args.year)
    realized, per_sale, warnings, tax_corrections = avg_realized_detailed(
        trades, year=args.year, include_tax_entries=args.list_entries, attribution=attribution
    )
    # Sales/redemptions only, so the CSV and securities subtotal stay consistent.
    sales_entries = [s for s in per_sale if s.get("kind") in ("sale", "redemption")]
    securities_total = sum(s["profit"] for s in sales_entries)
    history = build_loss_pot_history(
        trades, args.year, sales_entries=sales_entries, attribution=attribution
    )
    estimated_tax, estimated_entries = estimate_pending_tax_corrections(
        trades, year=args.year, history=history, attribution=attribution
    )
    total_realized = realized + estimated_tax

    if args.list_entries:
        print(f"Alle Buchungen {args.year} (inkl. Steuerkorrekturen):")
        display_items = []
        for index, row in enumerate(history):
            display_items.append((row["date"], 0, row["timestamp"].isoformat(), index, row, False))
        for index, entry in enumerate(estimated_entries):
            display_items.append((entry["date"], 1, "", index, entry, True))
        display_items.sort(key=lambda item: (item[0], item[1], item[2], item[3]))

        def pot_value_at(day):
            value = 0.0
            for history_row in history:
                if history_row["date"] <= day:
                    value = history_row["display_pot"]
            return value

        rows = []
        separators = {}
        for _, _, _, _, item, is_estimate in display_items:
            if is_estimate:
                rows.append(
                    [
                        item["date"],
                        entry_label(item),
                        format_signed(item["profit"]),
                        "",
                        format_number(pot_value_at(item["date"])),
                    ]
                )
                continue
            if item["pot_emptied"]:
                separators[len(rows)] = (
                    "Verlustausgleichstopf geleert, ab jetzt werden wieder Steuern gezahlt"
                )
            effect = item["pot_effect"]
            effect_text = format_signed(effect) if abs(effect) >= 0.005 else format_number(0)
            rows.append(
                [
                    item["date"],
                    item["label"],
                    format_signed(item["amount"]),
                    effect_text,
                    format_number(item["display_pot"]),
                ]
            )
        print_table(
            [
                "Datum",
                "Produkt/Ereignis",
                "Betrag (EUR)",
                "Topf-Wirkung (EUR)",
                "Verlusttopf (EUR)",
            ],
            rows,
            right_align={2, 3, 4},
            separators_before=separators,
        )
        print("\nGesamtrechnung:")
        print(f"  Wertpapiere (Verkäufe/Tilgungen): {format_number(securities_total)} EUR")
        print(f"  Steuerkorrekturen: {format_number(tax_corrections)} EUR")
        if abs(estimated_tax) > 1e-9:
            print(f"  Steuerkorrektur (geschätzt): {format_number(estimated_tax)} EUR")
        print(f"  Gesamt (Verlustausgleich): {format_number(total_realized)} EUR")
    else:
        print(f"Realisierte Gewinne/Verluste {args.year}")
        print(f"  Wertpapiere (Verkäufe/Tilgungen): {format_number(securities_total)} EUR")
        if abs(tax_corrections) > 1e-9:
            print(f"  Steuerkorrekturen: {format_number(tax_corrections)} EUR")
        if abs(estimated_tax) > 1e-9:
            print(f"  Steuerkorrektur (geschätzt): {format_number(estimated_tax)} EUR")
        print(f"  Gesamt (Verlustausgleich): {format_number(total_realized)} EUR")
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
    CSV_DIR.mkdir(parents=True, exist_ok=True)
    out_path = CSV_DIR / f"verlusttopf_{args.year}_sales.csv"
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
