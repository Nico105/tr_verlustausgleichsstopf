"""Tax-correction attribution and dividend/AgE refund helpers.

The dividend/AgE refund estimate and `TaxState` are re-exported from
`taxstate.py` for existing imports.
"""

from .constants import AGE_EVENT_TYPE, KEST_RATE
from .taxstate import (  # noqa: F401  (re-exported for existing imports)
    TaxState,
    _age_gross_income,
    _dividend_tax_base,
    _ledger_dividend_income,
    estimate_dividend_tax_refund,
)


def _format_reference_day(value):
    """Format a date or datetime as day.month without the year."""
    return f"{value.day:02d}.{value.month:02d}."


def _format_tax_reference_date(tr):
    return _format_reference_day(tr["timestamp"])


def _tax_reference_label(items):
    """Build a short reference label for the trades behind a tax correction."""
    if not items:
        return ""
    if all(tr.get("side") == "sell" for tr in items):
        if len(items) == 1:
            tr = items[0]
            kind = "Tilgung" if tr.get("redemption") else "Verkauf"
            parts = [tr.get("title") or kind]
            if tr.get("isin"):
                parts.append(tr["isin"])
            parts.append(_format_tax_reference_date(tr))
            return f"{kind}: " + ", ".join(parts)
        dated = sorted({tr["timestamp"].date() for tr in items})
        dates = list(dict.fromkeys(_format_reference_day(day) for day in dated))
        if len(dates) == 1:
            return f"Verkäufe vom {dates[0]}"
        return "Verkäufe vom " + ", ".join(dates[:-1]) + " und " + dates[-1]

    if all(tr.get("side") == "dividend" for tr in items):
        age_items = [tr for tr in items if tr.get("event_type") == AGE_EVENT_TYPE]
        other_items = [tr for tr in items if tr.get("event_type") != AGE_EVENT_TYPE]
        if len(items) == 1:
            tr = items[0]
            is_age = tr.get("event_type") == AGE_EVENT_TYPE
            prefix = "AgE" if is_age else "Dividende"
            title = tr.get("title") or prefix
            return f"{prefix}: {title}, {_format_tax_reference_date(tr)}"
        titles = []
        for tr in items:
            title = tr.get("title") or "Ausschüttung"
            if title not in titles:
                titles.append(title)
        if age_items and not other_items:
            prefix = "AgE"
        elif other_items and not age_items:
            prefix = "Dividenden"
        else:
            prefix = "Ausschüttungen"
        return f"{prefix}: {', '.join(titles)}"

    sell_items = [tr for tr in items if tr.get("side") == "sell"]
    income_items = [tr for tr in items if tr.get("side") != "sell"]
    parts = []
    if sell_items:
        parts.append(_tax_reference_label(sell_items))
    if income_items:
        parts.append(_tax_reference_label(income_items))
    return "; ".join(part for part in parts if part)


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


def _partial_sale_shares(open_sales, amount):
    """Return ``[(token, tax_share)]`` from the oldest open sale tokens."""
    remaining = amount
    consumed = []
    for token in open_sales:
        if remaining <= 0.004:
            break
        available = token["total"]
        if available <= 1e-9:
            continue
        used = min(available, remaining)
        consumed.append((token, used))
        remaining -= used
    return consumed


def _consume_partial_sale_refund(open_sales, amount):
    """Return source entries for a partial sale-tax refund (oldest first)."""
    return [
        {"trade": token["trade"], "tax": used}
        for token, used in _partial_sale_shares(open_sales, amount)
    ]


def _subset_sum_matches(tokens, amount):
    """Return up to two token subsets whose tax totals equal `amount` in cents."""
    target = round(amount * 100)
    if target <= 0:
        return []
    values = []
    for token in tokens:
        cents = round(token["total"] * 100)
        if 0 < cents <= target:
            values.append((cents, token))
    values.sort(key=lambda item: item[0], reverse=True)
    count = len(values)
    suffix = [0] * (count + 1)
    for index in range(count - 1, -1, -1):
        suffix[index] = suffix[index + 1] + values[index][0]
    results = []
    dead = set()

    def search(index, remaining, chosen):
        if remaining == 0:
            results.append(list(chosen))
            return len(results) >= 2
        if index >= count or remaining < 0 or suffix[index] < remaining:
            return False
        key = (index, remaining)
        if key in dead:
            return False
        found_before = len(results)
        cents, token = values[index]
        if cents <= remaining:
            chosen.append(token)
            if search(index + 1, remaining - cents, chosen):
                return True
            chosen.pop()
        if search(index + 1, remaining, chosen):
            return True
        if len(results) == found_before:
            dead.add(key)
        return False

    search(0, target, [])
    return results


def _shares_for_group(tokens, amount):
    total = sum(token["total"] for token in tokens)
    if total <= 1e-9:
        return []
    if amount >= total - 1e-9:
        return [(token, token["total"]) for token in tokens]
    return [(token, token["total"] * amount / total) for token in tokens]


def _match_correction(open_tokens, amount, timestamp):
    """Return ``[(token, tax_share)]`` for a positive tax correction.

    Priority: one unique exact subset-sum match among all open refundable-tax
    remainders; then one unique exact/suffix match among open sale taxes and
    dividend/AgE remainders; then one unique recent near-match for reduced
    dividend/AgE corrections; then a partial sale-tax refund against the oldest
    open sale tokens. Returns an empty list for ambiguous or unmatched
    corrections.
    """
    subsets = _subset_sum_matches(open_tokens, amount)
    if len(subsets) == 1:
        return [(token, token["total"]) for token in subsets[0]]
    if len(subsets) > 1:
        return []

    open_sales = [token for token in open_tokens if token["trade"].get("side") == "sell"]
    open_income = [token for token in open_tokens if token["trade"].get("side") == "dividend"]
    candidates = []
    for start, end in _matching_open_groups(open_sales, amount, "total", 0.005, False):
        candidates.append(("sale", start, end))
    for start, end in _matching_open_groups(open_income, amount, "total", 0.05, True):
        candidates.append(("income", start, end))
    if len(candidates) == 1:
        family, start, end = candidates[0]
        tokens = open_sales[start:end] if family == "sale" else open_income[start:end]
        return _shares_for_group(tokens, amount)
    if candidates:
        return []

    recent_income = []
    for token in open_income:
        source = token["trade"]
        days = (timestamp.date() - source["timestamp"].date()).days
        total = token["total"]
        if (
            0 <= days <= 31
            and token["total"] > 1e-9
            and amount <= total + 0.05
            and amount >= 0.5 * total
        ):
            recent_income.append(token)
    if len(recent_income) == 1:
        token = recent_income[0]
        return [(token, min(token["total"], amount))]
    if recent_income:
        return []

    if open_sales and amount <= sum(token["total"] for token in open_sales) + 0.005:
        shares = _partial_sale_shares(open_sales, amount)
        if shares:
            return shares
    return []


def _source_is_open(trade, timestamp):
    """Return whether a source trade is still open at `timestamp`.

    Sources stay open within their own year and through January of the
    following year, so January corrections can be assigned to their previous
    year's sources.
    """
    source_timestamp = trade["timestamp"]
    if source_timestamp.year == timestamp.year:
        return True
    return timestamp.month == 1 and source_timestamp.year == timestamp.year - 1


def _attribute_tax_corrections(trades, year, sale_profits=None):
    """Attribute positive tax corrections once for display and estimation.

    Returns ``(references, latest_dividend_correction, sources)``. `references`
    maps ``id(tax_record)`` to a label for target-year corrections with a clear
    source; `sources` maps the same key to the matched source trades with the
    consumed tax share. `latest_dividend_correction` is the timestamp of the
    latest target-year correction not classified as a sale-tax refund; ambiguous
    or unmatched corrections count as dividend-related so pending estimates stay
    conservative.

    Attribution replays all trades chronologically with one `TaxState` per year
    so open refundable-tax remainders match the loss-pot ledger. A share pays
    down the pot-covered tax of a source first, then its taxed-lot tax. If no
    unique source matches, the correction is booked against the aggregate open
    refundable-tax pools of its booking year (without a reference). Open items
    from the previous December are considered for corrections in January of
    `year`.
    """
    if sale_profits is None:
        from .realized import _all_sale_profits

        sale_profits = _all_sale_profits(trades)

    def attribution_sort_key(tr):
        is_tax = 1 if tr.get("side") == "tax" else 0
        tax_amount = -abs(float(tr.get("total") or 0.0)) if is_tax else 0.0
        return tr["timestamp"], is_tax, tax_amount

    ordered = sorted(
        (
            tr
            for tr in trades
            if tr.get("timestamp") and tr.get("side") in ("sell", "dividend", "tax")
        ),
        key=attribution_sort_key,
    )
    states = {}
    open_tokens = []
    references = {}
    sources = {}
    latest_dividend_correction = None

    def state_for(state_year):
        state = states.get(state_year)
        if state is None:
            state = TaxState()
            states[state_year] = state
        return state

    for tr in ordered:
        timestamp = tr["timestamp"]
        if str(tr.get("instrument_type") or "").strip().lower() == "crypto":
            continue
        open_tokens[:] = [
            token
            for token in open_tokens
            if token["total"] > 0.004 and _source_is_open(token["trade"], timestamp)
        ]
        side = tr.get("side")
        if side == "sell":
            if tr.get("shares") is None or tr.get("total") is None or id(tr) not in sale_profits:
                continue
            profit = sale_profits[id(tr)]
            state = state_for(timestamp.year)
            tax = float(tr.get("tax") or 0.0)
            token = None
            if profit < -1e-9:
                state.add_loss(-profit)
                if tax > 1e-9:
                    token = state.add_refund_token(tr, tax)
            elif profit > 1e-9:
                state.add_income(tr, profit, tax, KEST_RATE, is_sale=True)
                token = state.tokens.get(id(tr))
            elif tax > 1e-9:
                token = state.add_refund_token(tr, tax)
            if token is not None and token["total"] > 0.005:
                open_tokens.append(token)
            continue

        if side == "dividend":
            tax = float(tr.get("tax") or 0.0)
            if tr.get("event_type") != AGE_EVENT_TYPE and tax <= 1e-9:
                continue
            state = state_for(timestamp.year)
            gross, rate = _ledger_dividend_income(tr)
            refundable = estimate_dividend_tax_refund(tr) if tax > 1e-9 else 0.0
            token = None
            if gross > 1e-9:
                state.add_income(tr, gross, refundable, rate, is_sale=False)
                token = state.tokens.get(id(tr))
            elif refundable > 0.004:
                token = state.add_refund_token(tr, refundable)
            if token is not None and token["total"] > 0.004:
                open_tokens.append(token)
            continue

        if side != "tax" or tr.get("total") is None:
            continue
        amount = round(float(tr["total"]), 2)
        if amount <= 0:
            continue
        entries = _match_correction(open_tokens, amount, timestamp)
        source_list = []
        if entries:
            by_year = {}
            for token, raw_share in entries:
                share = min(max(0.0, float(raw_share)), token["total"])
                if share <= 1e-9:
                    continue
                token_year = token["trade"]["timestamp"].year
                by_year.setdefault(token_year, []).append((token, share))
            for token_year, items in by_year.items():
                state_for(token_year).consume(items)
                source_list.extend(
                    {"trade": token["trade"], "tax": share} for token, share in items
                )
        else:
            state_for(timestamp.year).consume_aggregate(amount)

        if timestamp.year == year:
            if source_list:
                sources[id(tr)] = source_list
                references[id(tr)] = _tax_reference_label([item["trade"] for item in source_list])
            is_sale_refund = bool(source_list) and all(
                item["trade"].get("side") == "sell" for item in source_list
            )
            if not is_sale_refund and (
                latest_dividend_correction is None or timestamp > latest_dividend_correction
            ):
                latest_dividend_correction = timestamp
        open_tokens[:] = [token for token in open_tokens if token["total"] > 0.004]
    return references, latest_dividend_correction, sources


def tax_correction_references(trades, year):
    """Return clear display references for booked tax corrections of `year`."""
    references, _, _ = _attribute_tax_corrections(trades, year)
    return references


def _latest_dividend_correction(trades, year):
    """Return the latest tax correction of `year` not attributed to a sale refund."""
    _, latest_dividend_correction, _ = _attribute_tax_corrections(trades, year)
    return latest_dividend_correction
