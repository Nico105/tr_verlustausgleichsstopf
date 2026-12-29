"""Dividend/AgE tax refund estimates and tax-correction attribution."""

from .constants import AGE_EVENT_TYPE, KEST_RATE


def _age_gross_income(tr):
    """Gross AgE income estimated from withheld tax (tax / 27.5 %)."""
    return float(tr.get("tax") or 0.0) / KEST_RATE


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
    taxes and dividend/AgE refund estimates; then one unique recent near-match
    for reduced dividend/AgE corrections; then a partial sale-tax refund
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
                    references[id(tr)] = _tax_reference_label(
                        [item["trade"] for item in source_entries]
                    )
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
