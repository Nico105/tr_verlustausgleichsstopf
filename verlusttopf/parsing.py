"""Parse Trade Republic timeline events into normalized trade records."""

import json
import re
from datetime import datetime
from pathlib import Path

from .constants import AGE_EVENT_TYPE, CANCEL_WORDS, ISIN_RE, THOUSANDS_RE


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
    """Parse a money/price text value into a float without currency conversion.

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


def parse_money_with_currency(text):
    """Parse money text into `(value, currency token)` from a TR export row."""
    if text is None:
        return None, None
    raw = str(text).replace("\xa0", " ")
    value = parse_money(raw)
    if value is None:
        return None, None
    currency = re.sub(r"[-\d.,\s]+", "", raw).strip()
    return value, currency or None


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


def extract_instrument_type(ev):
    """Find the TR instrument type (stock, fund, derivative, crypto) in an event.

    Newer templates store it deep in a nested support-chat payload.
    """
    stack = [ev]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            value = current.get("instrumentType")
            if isinstance(value, str) and value:
                return value.strip().lower()
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)
    return None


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


def _parse_timestamp(ts_raw):
    """Parse an ISO-8601 timestamp, including 'Z' and '+HHMM' offsets on Python 3.10."""
    if not ts_raw:
        return None
    text = str(ts_raw).strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    else:
        text = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", text)
    return datetime.fromisoformat(text)


def _normalize_title(title):
    """Replace Unicode whitespace other than spaces in a TR title with normal spaces."""
    if title is None:
        return None
    return re.sub(r"[^\S ]+", " ", str(title))


def parse_trade_event(ev):
    """Convert one timeline event into a normalized trade, dividend or tax record.

    Returns None for events that do not affect the tax calculation
    (cancelled/expired/rejected orders, non-executed orders, ...).
    Returned records use side='buy' | 'sell' | 'tax' | 'dividend'. Tax correction
    records (side='tax') represent withholding-tax credits/debits, not share
    trades. Dividend records (side='dividend') carry net/tax values; ordinary
    dividends also carry shares, per-share price and price_currency in the
    export's original currency for the table description.
    """
    subtitle = (ev.get("subtitle") or "").lower()
    event_type = ev.get("eventType") or ""
    title = _normalize_title(ev.get("title"))

    if event_type == "SSP_TAX_CORRECTION":
        status = (ev.get("status") or "").lower()
        if (status and status != "executed") or any(word in subtitle for word in CANCEL_WORDS):
            return None
        ts = _parse_timestamp(ev.get("timestamp"))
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
            "title": title or "Steuerkorrektur",
            "instrument_type": None,
        }

    is_dividend = event_type == AGE_EVENT_TYPE or (
        event_type == "SSP_CORPORATE_ACTION_CASH"
        and any(word in subtitle for word in ("dividend", "ausschüttung", "ausschuettung"))
    )
    if is_dividend:
        status = (ev.get("status") or "").lower()
        if (status and status != "executed") or any(word in subtitle for word in CANCEL_WORDS):
            return None
        ts = _parse_timestamp(ev.get("timestamp"))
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
        dividend_shares = None
        dividend_per_share = None
        dividend_currency = None
        if event_type != AGE_EVENT_TYPE:
            dividend_shares = parse_shares(
                rows.get("Aktien") or rows.get("Anteile") or rows.get("Stück")
            )
            per_share_text = (
                rows.get("Dividende pro Aktie")
                or rows.get("Dividende je Aktie")
                or rows.get("Ausschüttung pro Aktie")
                or rows.get("Ausschüttung je Aktie")
            )
            dividend_per_share, dividend_currency = parse_money_with_currency(per_share_text)
        return {
            "timestamp": ts,
            "side": "dividend",
            "isin": isin,
            "shares": dividend_shares,
            "price": dividend_per_share,
            "price_currency": dividend_currency,
            "total": net,
            "net": net,
            "fee": 0.0,
            "tax": tax,
            "gross_total": None,
            "title": title or "Dividende",
            "redemption": False,
            "event_type": event_type,
            "instrument_type": extract_instrument_type(ev),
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

    ts = _parse_timestamp(ev.get("timestamp"))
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
        gross_from_row = parse_money(rows.get("Bruttoertrag"))
        if gross_from_row is not None:
            total = gross_from_row
            gross_total = gross_from_row
        else:
            # Fallback rows are net; leave gross_total unset so realized adds tax back.
            gross_total = None
            total = parse_money(rows.get("Gesamt") or rows.get("Summe"))
            if total is None and amount_net is not None:
                total = amount_net
        fee = 0.0
        tax_raw = parse_money(rows.get("Steuer") if "Steuer" in rows else rows.get("Steuern"))
        tax = abs(tax_raw or 0.0)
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
        "title": title,
        "redemption": redemption,
        "instrument_type": extract_instrument_type(ev),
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
    trades.sort(
        key=lambda x: (
            x["timestamp"] is None,
            x["timestamp"].timestamp() if x["timestamp"] is not None else 0.0,
        )
    )
    return trades
