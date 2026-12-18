#!/usr/bin/env python3
"""Austrian moving-average (gleitender Durchschnitt) gain calculator for TR timeline exports."""

import csv
import json
import re
import argparse
from datetime import datetime
from collections import defaultdict
from pathlib import Path

ISIN_RE = re.compile(r'\b[A-Z]{2}[A-Z0-9]{9}[0-9]\b')
THOUSANDS_RE = re.compile(r'^-?\d{1,3}(?:\.\d{3})+$')


def _clean_number(text):
    """Normalize German or English formatted numbers to a Python float string.

    German: '1.234,56' -> '1234.56'; English: '1,234.56' -> '1234.56'.
    A single separator followed by exactly 3 digits with no decimal part is
    treated as a thousands separator ('1.000' -> '1000', '1,000' -> '1000').
    Plain decimals like '0.014888' stay unchanged.
    """
    clean = str(text).replace('\xa0', '').replace('€', '').replace('$', '').replace(' ', '')
    if ',' in clean and '.' in clean:
        if clean.rfind(',') < clean.rfind('.'):
            clean = clean.replace(',', '')
        else:
            clean = clean.replace('.', '').replace(',', '.')
    elif ',' in clean:
        clean = clean.replace(',', '.')
    elif THOUSANDS_RE.match(clean):
        clean = clean.replace('.', '')
    return clean


def parse_money(text):
    if text is None:
        return None
    if str(text).strip().lower() in ('kostenlos', 'kostenfrei', 'free'):
        return 0.0
    clean = _clean_number(text)
    try:
        return float(clean)
    except ValueError:
        # fall back to regex extraction
        m = re.search(r'-?\d+(?:\.\d+)?', clean)
        return float(m.group(0)) if m else None


def parse_shares(text):
    if text is None:
        return None
    clean = _clean_number(text)
    try:
        return float(clean)
    except ValueError:
        m = re.search(r'-?\d+(?:\.\d+)?', clean)
        return float(m.group(0)) if m else None


def find_instrument_type(obj):
    if isinstance(obj, dict):
        if 'instrumentType' in obj:
            return obj['instrumentType']
        for v in obj.values():
            found = find_instrument_type(v)
            if found:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = find_instrument_type(v)
            if found:
                return found
    return None


def extract_isin(ev, sections):
    """Extract ISIN from header action payload or instrument logo/header icon."""
    isin = None
    # 1) explicit header action payload (standard for trades, savings plans, saveback)
    for sec in sections:
        act = sec.get('action') or {}
        payload = act.get('payload') if isinstance(act, dict) else None
        if isinstance(payload, str) and ISIN_RE.fullmatch(payload):
            isin = payload
            break
    # 2) header icon asset (used by Tilgung / corporate action events, where the
    #    top-level avatar points at the underlying stock, not the certificate ISIN)
    if not isin:
        for sec in sections:
            data = sec.get('data')
            if isinstance(data, dict):
                asset = ((data.get('icon') or {}).get('asset') or '')
                m = re.search(r'logos/([A-Z0-9]{12})/', asset)
                if m and ISIN_RE.fullmatch(m.group(1)):
                    isin = m.group(1)
                    break
    # 3) fallback: first ISIN in the details block
    if not isin:
        m = ISIN_RE.search(json.dumps(ev.get('details') or {}, ensure_ascii=False))
        if m:
            isin = m.group(0)
    return isin


def extract_rows(sections):
    """Collect title -> text rows from all table sections (including nested payloads)."""
    rows = {}

    def add_table(data):
        if not isinstance(data, list):
            return
        for entry in data:
            if not isinstance(entry, dict):
                continue
            title = entry.get('title') or ''
            if not title:
                continue
            detail = entry.get('detail', {})
            if isinstance(detail, dict):
                val = detail.get('text')
                if val is None:
                    val = (detail.get('displayValue') or {}).get('text')
                if val is None and isinstance(detail.get('action'), dict):
                    inner = detail['action'].get('payload')
                    if isinstance(inner, dict):
                        for s2 in inner.get('sections', []):
                            add_table(s2.get('data'))
            else:
                val = detail
            rows.setdefault(title, val)

    for sec in sections:
        add_table(sec.get('data'))
    return rows


def extract_gross_total(sections):
    """Gross value from the nested transaction table (shares x price), if present.

    The outer overview 'Summe' is the net cash amount and can be misleading
    when fees exceed a tiny proceeds amount (e.g. worthless certificates sold
    for 0.01 EUR with a 1 EUR fee). The nested table holds the correct gross
    proceeds.
    """
    for sec in sections:
        data = sec.get('data')
        if not isinstance(data, list):
            continue
        for entry in data:
            if not isinstance(entry, dict) or entry.get('title') != 'Transaktion':
                continue
            detail = entry.get('detail') or {}
            action = detail.get('action') if isinstance(detail, dict) else None
            payload = action.get('payload') if isinstance(action, dict) else None
            if not isinstance(payload, dict):
                continue
            for s2 in payload.get('sections', []):
                data2 = s2.get('data')
                if not isinstance(data2, list):
                    continue
                for entry2 in data2:
                    if isinstance(entry2, dict) and entry2.get('title') == 'Summe':
                        d2 = entry2.get('detail') or {}
                        text = d2.get('text') if isinstance(d2, dict) else d2
                        value = parse_money(text)
                        if value is not None:
                            return value
    return None


def parse_trade_event(ev):
    subtitle = (ev.get('subtitle') or '').lower()
    event_type = ev.get('eventType') or ''

    # Tax corrections are credits/debits of withholding tax, not share trades.
    if event_type == 'SSP_TAX_CORRECTION':
        ts_raw = ev.get('timestamp')
        ts = datetime.fromisoformat(ts_raw.replace('+0000', '+00:00')) if ts_raw else None
        amount = (ev.get('amount') or {}).get('value')
        return {
            'timestamp': ts,
            'side': 'tax',
            'isin': None,
            'instrument_type': 'tax',
            'shares': None,
            'price': None,
            'total': amount,
            'fee': 0.0,
            'tax': 0.0,
            'title': ev.get('title') or 'Steuerkorrektur'
        }

    # Ignore cancelled, expired, rejected or otherwise non-executed orders.
    if event_type in ('TRADING_ORDER_CANCELLED', 'TRADING_ORDER_EXPIRED', 'TRADING_ORDER_REJECTED'):
        return None
    if any(word in subtitle for word in (
        'storniert', 'abgebrochen', 'abgelaufen', 'gelöscht', 'abgelehnt',
        'canceled', 'cancelled', 'expired', 'rejected'
    )):
        return None
    if event_type and not event_type.endswith('_EXECUTED') and event_type != 'SAVEBACK_AGGREGATE' and not (
        event_type.startswith('SSP_CORPORATE_ACTION_CASH') and 'tilgung' in subtitle
    ):
        return None

    status = (ev.get('status') or '').lower()
    if status and status != 'executed':
        return None
    # Cancelled/expired events have no status; require EXECUTED or a known executed type.
    known_executed = event_type in (
        'TRADING_TRADE_EXECUTED', 'TRADING_SAVINGSPLAN_EXECUTED', 'SAVEBACK_AGGREGATE'
    ) or (event_type.startswith('SSP_CORPORATE_ACTION_CASH') and 'tilgung' in subtitle)
    if not known_executed and status != 'executed':
        return None

    redemption = 'tilgung' in subtitle
    if redemption:
        side = 'sell'
    elif event_type == 'TRADING_SAVINGSPLAN_EXECUTED' or 'sparplan' in subtitle:
        side = 'buy'
    elif event_type == 'SAVEBACK_AGGREGATE' or 'saveback' in subtitle:
        side = 'buy'
    elif 'verkauf' in subtitle or 'sell' in subtitle:
        side = 'sell'
    elif 'kauf' in subtitle or 'buy' in subtitle:
        side = 'buy'
    else:
        return None

    ts_raw = ev.get('timestamp')
    ts = datetime.fromisoformat(ts_raw.replace('+0000', '+00:00')) if ts_raw else None
    amount_net = (ev.get('amount') or {}).get('value')

    sections = (ev.get('details') or {}).get('sections', [])
    rows = extract_rows(sections)
    isin = extract_isin(ev, sections)

    instrument_type = find_instrument_type(ev) or 'stock'
    if redemption and (ev.get('title') or '').startswith(('Long ', 'Short ')):
        instrument_type = 'derivative'

    shares = price_per_share = fee = total = tax = None
    gross_total = extract_gross_total(sections)

    if redemption:
        shares = parse_shares(rows.get('Aktien entfernt'))
        if shares is None:
            shares = parse_shares(rows.get('Aktien') or rows.get('Stück') or rows.get('Anteile'))
        total = parse_money(rows.get('Bruttoertrag'))
        if total is None:
            total = parse_money(rows.get('Gesamt') or rows.get('Summe'))
        if total is None and amount_net is not None:
            total = amount_net
        fee = 0.0
        tax = 0.0
    else:
        # transaction line like "50 ×  11,74 €" or "0.124930 x  9,04 €"
        trow = rows.get('Transaktion') or ''
        m = re.search(r'([-+]?[\d.,]+)\s*[×xX]\s*([-+]?[\d.,]+)', str(trow))
        if m:
            shares = parse_shares(m.group(1))
            price_per_share = parse_money(m.group(2))

        # fallback for older/nested transaction tables
        if shares is None:
            shares = parse_shares(rows.get('Aktien') or rows.get('Stück') or rows.get('Anteile'))
        if price_per_share is None:
            price_per_share = parse_money(rows.get('Aktienkurs') or rows.get('Preis') or rows.get('Ausführungskurs'))

        fee = parse_money(rows.get('Gebühr'))
        if fee is None:
            fee = 0.0
        tax = parse_money(rows.get('Steuer') if 'Steuer' in rows else rows.get('Steuern'))
        if tax is None:
            tax = 0.0
        tax = abs(tax)

        total = parse_money(rows.get('Summe'))
        if total is None:
            total = parse_money(rows.get('Gesamt'))
        if total is None and amount_net is not None:
            total = amount_net

    return {
        'timestamp': ts,
        'side': side,
        'isin': isin,
        'instrument_type': instrument_type,
        'shares': shares,
        'price': price_per_share,
        'total': total,
        'fee': fee,
        'tax': tax,
        'gross_total': gross_total,
        'title': ev.get('title'),
        'redemption': redemption,
    }


def load_trades(events_path: Path):
    if not events_path.exists():
        raise SystemExit(f"{events_path} not found. Run 'pytr dl_docs <outdir>' to get all_events.json.")
    with open(events_path, 'r', encoding='utf-8') as f:
        events = json.load(f)
    trades = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        t = parse_trade_event(ev)
        if t:
            trades.append(t)
    trades.sort(key=lambda x: x['timestamp'])
    return trades


def avg_realized_detailed(trades, year=2025):
    """Compute realized gains using Austrian moving-average method per ISIN.

    - One pool (27.5 % KESt) across instruments.
    - Fees/spesen are ignored (not deductible for private capital assets).
    - Savings plans, Saveback purchases and redemptions (Tilgung) are included.
    - Tax corrections (Steuerkorrektur) are returned separately and included in
      the total (`realized_total = securities_total + tax_corrections`).
    - Inventory is updated for all years; only realizations in `year` are reported.
    """

    positions = defaultdict(lambda: {'qty': 0.0, 'cost': 0.0})
    securities_total = 0.0
    tax_corrections = 0.0
    per_sale = []
    warnings = []
    nonstock_warned = set()
    nonstock_counts = defaultdict(int)

    for tr in trades:
        if tr['side'] == 'tax':
            if tr['timestamp'] and tr['timestamp'].year == year and tr['total'] is not None:
                tax_corrections += tr['total']
            continue

        if tr['shares'] is None or tr['total'] is None:
            continue

        instrument_type = tr.get('instrument_type')
        if instrument_type != 'stock' and tr['isin'] not in nonstock_warned:
            nonstock_warned.add(tr['isin'])
            nonstock_counts[instrument_type] += 1

        fee = tr.get('fee') or 0.0
        tax = tr.get('tax') or 0.0
        if tr['side'] == 'buy':
            # total is net (negative). For Austrian law exclude fees.
            cost_add = max(0.0, abs(tr['total']) - fee)
            pos = positions[tr['isin']]
            pos['qty'] += tr['shares']
            pos['cost'] += cost_add
        else:  # sell or redemption
            # Prefer the gross value from the nested transaction table. Older
            # events only have the outer net "Summe": add fee and tax back there.
            if not tr.get('redemption') and tr.get('gross_total') is not None:
                proceeds = tr['gross_total']
            else:
                proceeds = tr['total'] + fee + tax

            pos = positions[tr['isin']]
            available = pos['qty']
            avg_cost = (pos['cost'] / pos['qty']) if pos['qty'] > 1e-9 else 0.0
            used_qty = min(tr['shares'], available)
            cost_basis = used_qty * avg_cost
            pos['qty'] -= used_qty
            pos['cost'] -= used_qty * avg_cost
            if pos['qty'] < 1e-9:
                pos['qty'] = 0.0
                pos['cost'] = 0.0

            if tr['shares'] - used_qty > 1e-6:
                warnings.append(
                    f"Kein/zu wenig Bestand für {tr['title']} ({tr['isin']}) – {tr['shares'] - used_qty:.4f} Stück ohne Anschaffungskosten angesetzt."
                )

            if tr['timestamp'].year == year:
                profit = proceeds - cost_basis
                securities_total += profit
                per_sale.append({
                    'date': tr['timestamp'].date(),
                    'isin': tr['isin'],
                    'title': tr['title'],
                    'shares': tr['shares'],
                    'proceeds': proceeds,
                    'cost_basis': cost_basis,
                    'profit': profit,
                })

    # Aggregate the non-stock pool hint per instrument type to keep CLI output readable.
    hints = [
        f"Instrumententyp '{typ}' ({cnt} ISIN(s)): kein separater Topf implementiert – alles im 27,5%-Pool."
        for typ, cnt in sorted(nonstock_counts.items())
    ]
    warnings = hints + warnings

    realized_total = securities_total + tax_corrections
    return realized_total, per_sale, warnings, tax_corrections


def avg_realized(trades, year=2025):
    """Backward-compatible wrapper returning (realized_total, per_sale, warnings)."""
    realized_total, per_sale, warnings, _ = avg_realized_detailed(trades, year=year)
    return realized_total, per_sale, warnings


def main():
    parser = argparse.ArgumentParser(description="Compute Austrian KESt gains (gleitender Durchschnitt) from Trade Republic timeline JSON")
    parser.add_argument('--events', default='all_events.json', type=Path, help="Path to all_events.json from pytr dl_docs")
    parser.add_argument('--year', type=int, default=datetime.now().year, help="Tax year to evaluate (default: current year)")
    args = parser.parse_args()

    trades = load_trades(args.events)
    realized, per_sale, warnings, tax_corrections = avg_realized_detailed(trades, year=args.year)
    securities_total = sum(s['profit'] for s in per_sale)

    print(f'Realisierte Gewinne/Verluste {args.year}')
    print(f"  Wertpapiere (Verkäufe/Tilgungen): {securities_total:.2f} EUR")
    if abs(tax_corrections) > 1e-9:
        print(f"  Steuerkorrekturen: {tax_corrections:.2f} EUR")
    print(f"  Gesamt (Verlustausgleich): {realized:.2f} EUR")
    print('\nDetails pro Verkauf:')
    for s in per_sale:
        print(f"  {s['date']} {s['title']} ({s['isin']}) | {s['shares']} Stk | Erlös {s['proceeds']:.2f} | Kosten {s['cost_basis']:.2f} | PnL {s['profit']:.2f}")

    # Write CSV for further analysis
    out_path = Path(f'verlusttopf_{args.year}_sales.csv')
    with out_path.open('w', newline='', encoding='utf-8') as f:
        w = csv.writer(f, delimiter=';')
        w.writerow(['date', 'title', 'isin', 'shares', 'proceeds_eur', 'cost_basis_eur', 'profit_eur'])
        for s in per_sale:
            w.writerow([s['date'], s['title'], s['isin'], s['shares'], f"{s['proceeds']:.2f}", f"{s['cost_basis']:.2f}", f"{s['profit']:.2f}"])
    print(f"\nCSV gespeichert: {out_path}")
    if warnings:
        print("\nWARNUNGEN:")
        for msg in warnings:
            print(" -", msg)


if __name__ == '__main__':
    main()
