"""Chronological loss-pot ledger and pending tax-correction estimate."""

from .constants import AGE_EVENT_TYPE, KEST_RATE
from .corrections import (
    _age_gross_income,
    _attribute_tax_corrections,
    _tax_reference_label,
    estimate_dividend_tax_refund,
)
from .formatting import entry_label
from .realized import avg_realized_detailed


def _ledger_dividend_income(tr):
    """Return (gross income, tax rate) for loss-pot consumption.

    Unlike the refund estimate, every positive dividend/AgE gross consumes the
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
    (sale gains, dividends, AgE gross) consumes it. While the pot is positive,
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
    previous_display = 0.0
    for event in events:
        timestamp = event["timestamp"]
        side = event["side"]
        pot_before = loss_pot
        pot_effect = 0.0
        consumed = 0.0
        offset_amount = 0.0
        tax_value = 0.0
        event_name = ""
        description = ""
        trade = event.get("trade")

        if side == "sell":
            entry = event["entry"]
            profit = event["profit"]
            label = entry_label(entry)
            kind = entry["kind"]
            if kind == "redemption":
                event_name = "Tilgung"
                description = label.removeprefix("Tilgung: ")
            else:
                event_name = "Verkauf"
                description = label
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
            if kind == "age":
                event_name = "AgE"
                description = label.removeprefix("AgE: ")
            else:
                event_name = "Dividende"
                description = label.removeprefix("Dividende: ")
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
            event_name = "Steuerkorrektur"
            description = references.get(id(trade)) or "keine genaue Zuordnung möglich"
            label = entry_label({"kind": "tax", "reference": references.get(id(trade))})
            tax_value = -amount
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
        display_signed = -loss_pot if loss_pot > 1e-9 else positive_balance
        display_change = display_signed - previous_display
        previous_display = display_signed
        history.append(
            {
                "timestamp": timestamp,
                "date": timestamp.date(),
                "kind": kind,
                "event": event_name,
                "description": description,
                "label": label,
                "amount": amount,
                "tax": tax_value,
                "instrument_type": (trade or {}).get("instrument_type"),
                "pot_before": pot_before,
                "pot_effect": pot_effect,
                "pot_consumed": consumed,
                "offset_amount": offset_amount,
                "loss_pot": loss_pot,
                "positive_balance": positive_balance,
                "display_pot": display_pot,
                "display_signed": display_signed,
                "display_change": display_change,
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
