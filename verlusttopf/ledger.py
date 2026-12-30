"""Chronological loss-pot ledger and pending tax-correction estimate."""

from .constants import AGE_EVENT_TYPE, KEST_RATE
from .corrections import _attribute_tax_corrections
from .formatting import entry_label, format_dividend_calculation, format_sale_description
from .realized import _is_crypto_trade, _is_tax_free_distribution, avg_realized_detailed
from .taxstate import (
    TaxState,
    _ledger_dividend_income,
    estimate_dividend_tax_refund,
)


def build_loss_pot_history(trades, year, sales_entries=None, attribution=None):
    """Build the chronological loss-pot ledger for tax year `year`.

    The year starts with a 0 EUR loss pot (no carryforward). Events are processed
    in real chronological order: sale losses increase the pot; positive income
    (sale gains, dividends, AgE gross) consumes it. Excess positive income is
    tracked in a positive balance. Internally the two buckets stay separate so
    booked tax corrections can consume the taxed part; the CLI displays the net
    saldo (`positive_balance - loss_pot`) plus both buckets separately.
    Each income event stores its remaining refundable tax in a `TaxState` token:
    refunds of tax on the pot-covered share change neither bucket, refunds of
    tax on the taxed excess reduce the lot gross and `positive_balance`, and up
    to that gross the loss pot. Corrections without a unique source are booked
    against the aggregate refundable-tax pools of the year (pot-covered tax
    first, then lot tax proportionally by rate) without a source label.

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
        and not _is_crypto_trade(tr)
        and tr.get("shares") is not None
        and tr.get("total") is not None
    ]
    events = []
    for entry, tr in zip(sales_entries, sell_trades, strict=True):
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
            if _is_tax_free_distribution(tr):
                continue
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

    state = TaxState()
    history = []
    previous_display = 0.0
    previous_saldo = 0.0
    for event in events:
        timestamp = event["timestamp"]
        side = event["side"]
        pot_before = state.loss_pot
        pot_effect = 0.0
        pot_consumed = 0.0
        gross_consumed = 0.0
        offset_amount = 0.0
        tax_value = 0.0
        event_name = ""
        description = ""
        trade = event.get("trade")

        if side == "sell":
            entry = event["entry"]
            profit = event["profit"]
            kind = entry["kind"]
            description = format_sale_description(entry)
            if kind == "redemption":
                event_name = "Tilgung"
                label = f"Tilgung: {description}"
            else:
                event_name = "Verkauf"
                label = description
            amount = profit
            tax_value = float((trade or {}).get("tax") or 0.0)
            if profit < -1e-9:
                loss = -profit
                state.add_loss(loss)
                pot_effect = loss
                if tax_value > 1e-9:
                    state.add_refund_token(trade, tax_value)
            elif profit > 1e-9:
                offset = state.add_income(trade, profit, tax_value, KEST_RATE, is_sale=True)
                offset_amount = offset
                pot_consumed = offset
                pot_effect = -offset
            elif tax_value > 1e-9:
                state.add_refund_token(trade, tax_value)
        elif side == "dividend":
            gross = event["gross"]
            rate = event["rate"]
            kind = "age" if trade.get("event_type") == AGE_EVENT_TYPE else "dividend"
            event_name = "AgE" if kind == "age" else "Dividende"
            title = trade.get("title") or event_name
            description = title
            if kind == "dividend":
                calculation = format_dividend_calculation(trade)
                if calculation:
                    description = f"{title}, {calculation}"
            label = f"{event_name}: {description}"
            amount = gross
            tax_value = float(trade.get("tax") or 0.0)
            refundable = estimate_dividend_tax_refund(trade) if tax_value > 1e-9 else 0.0
            offset = state.add_income(trade, gross, refundable, rate, is_sale=False)
            offset_amount = offset
            pot_consumed = offset
            pot_effect = -offset
        else:
            amount = event["amount"]
            kind = "tax"
            event_name = "Tax Corr"
            description = references.get(id(trade)) or "keine genaue Zuordnung möglich"
            label = entry_label({"kind": "tax", "reference": references.get(id(trade))})
            tax_value = -amount
            if amount > 1e-9:
                source_items = sources.get(id(trade), [])
                result = None
                if source_items:
                    result = state.consume_sources(source_items, year=year)
                else:
                    result = state.consume_aggregate(amount)
                if result is not None:
                    pot_consumed = result["pot_consumed"]
                    gross_consumed = result["gross"]
                    pot_effect = -pot_consumed

        pot_emptied = pot_before > 1e-9 and state.loss_pot <= 1e-9
        if state.loss_pot <= 1e-9:
            state.loss_pot = 0.0
        if state.loss_pot > 1e-9:
            display_pot = state.loss_pot
            display_signed = -state.loss_pot
        else:
            display_pot = state.positive_balance
            display_signed = state.positive_balance
        display_change = display_signed - previous_display
        previous_display = display_signed
        saldo = state.positive_balance - state.loss_pot
        saldo_change = saldo - previous_saldo
        previous_saldo = saldo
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
                "pot_consumed": pot_consumed,
                "gross_consumed": gross_consumed,
                "offset_amount": offset_amount,
                "loss_pot": state.loss_pot,
                "positive_balance": state.positive_balance,
                "display_pot": display_pot,
                "display_signed": display_signed,
                "display_change": display_change,
                "saldo": saldo,
                "saldo_change": saldo_change,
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
