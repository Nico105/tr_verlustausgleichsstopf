"""Moving-average realized gain calculation."""

from collections import defaultdict

from .constants import AGE_EVENT_TYPE
from .corrections import _attribute_tax_corrections
from .formatting import format_number
from .taxstate import _age_gross_income


def _is_crypto_trade(tr):
    """Return True for crypto trades, which use a separate pot (§ 93 Abs. 7 EStG)."""
    return str(tr.get("instrument_type") or "").strip().lower() == "crypto"


def _is_tax_free_distribution(tr):
    """Return True for non-AgE dividends without tax (likely Einlagenrückgewähr)."""
    if tr.get("side") != "dividend" or tr.get("event_type") == AGE_EVENT_TYPE:
        return False
    tax = float(tr.get("tax") or 0.0)
    net_raw = tr.get("net")
    net = float(net_raw if net_raw is not None else (tr.get("total") or 0.0))
    return tax <= 1e-9 and net > 1e-9


def _scan_sales(trades, year):
    """Run the moving-average inventory and return realized sale entries.

    Applies AgE cost-basis increases chronologically. Excludes crypto trades
    from the automatic securities loss pot (§ 93 Abs. 6 vs. Abs. 7 EStG) and
    warns about non-AgE distributions without withheld tax (likely tax-free
    Einlagenrückgewähr under § 4 Abs. 12 EStG). Returns
    ``(securities_total, entries, warnings, sale_profits)``: `entries` holds
    sale/redemption entries for `year`; `sale_profits` maps ``id(trade)`` to
    the realized profit of every sell/redemption trade across all years so the
    tax state can replay the pot without recomputing the inventory.
    """
    positions = defaultdict(lambda: {"qty": 0.0, "cost": 0.0})
    securities_total = 0.0
    per_sale = []
    warnings = []
    sale_profits = {}

    for tr in trades:
        if _is_crypto_trade(tr):
            if (
                tr.get("side") == "sell"
                and tr.get("timestamp") is not None
                and tr["timestamp"].year == year
            ):
                warnings.append(
                    f"Kryptowährung {tr.get('title')} ({tr.get('isin') or 'ISIN fehlt'}) – "
                    "nicht im automatischen Wertpapier-Verlustausgleichstopf "
                    "(§ 93 Abs. 6 EStG) berücksichtigt (eigener Topf nach § 93 Abs. 7 EStG)."
                )
            continue
        if tr["side"] == "dividend":
            # Ordinary dividends are handled separately by the tax-correction
            # estimator. Taxed AgE increase the fund's acquisition cost.
            if tr.get("event_type") == AGE_EVENT_TYPE:
                gross = _age_gross_income(tr)
                if gross > 1e-9:
                    isin = tr.get("isin")
                    if isin and positions[isin]["qty"] > 1e-9:
                        positions[isin]["cost"] += gross
                    else:
                        warnings.append(
                            f"Kein Bestand für {tr.get('title')} ({isin or 'ISIN fehlt'}) – "
                            f"AgE {format_number(gross)} € konnte "
                            "nicht den Anschaffungskosten hinzugerechnet werden."
                        )
            elif (
                _is_tax_free_distribution(tr)
                and tr.get("timestamp") is not None
                and tr["timestamp"].year == year
            ):
                net_raw = tr.get("net")
                net = float(net_raw if net_raw is not None else (tr.get("total") or 0.0))
                warnings.append(
                    f"Ausschüttung ohne Steuerabzug für {tr.get('title')} "
                    f"({tr.get('isin') or 'ISIN fehlt'}) am "
                    f"{tr['timestamp'].strftime('%d.%m.%Y')} ({format_number(net)} €) – "
                    "vermutlich steuerfreie Einlagenrückgewähr (§ 4 Abs. 12 EStG); "
                    "nicht im Verlusttopf angesetzt, Anschaffungskosten ggf. prüfen."
                )
            continue
        if tr["side"] == "tax":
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
            # gross_total (nested transaction table or redemption 'Bruttoertrag');
            # older events only have outer net 'Summe', so add fee and tax back.
            if tr.get("gross_total") is not None:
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
                    f"Kein/zu wenig Bestand für {tr['title']} ({tr['isin']}) – {missing} Stück "
                    "ohne Anschaffungskosten angesetzt."
                )

            profit = proceeds - cost_basis
            sale_profits[id(tr)] = profit
            if tr["timestamp"] is not None and tr["timestamp"].year == year:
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
                        "tax": tax,
                        "kind": "redemption" if tr.get("redemption") else "sale",
                        "instrument_type": tr.get("instrument_type"),
                    }
                )
    return securities_total, per_sale, warnings, sale_profits


def _all_sale_profits(trades):
    """Return ``{id(trade): profit}`` for all sell/redemption trades."""
    return _scan_sales(trades, None)[3]


def avg_realized_detailed(trades, year=2025, include_tax_entries=False, attribution=None):
    """Compute realized gains using Austrian moving-average method per ISIN.

    - One pool (27.5 % KESt) across instruments.
    - Fees/spesen are ignored (not deductible for private capital assets).
    - Savings plans, Saveback purchases and redemptions (Tilgung) are included.
    - Taxed AgE (ausschüttungsgleiche Erträge) increase the fund's cost basis by
      their gross income (estimated as tax / 27.5 %).
    - Tax corrections (Steuerkorrektur) are returned separately and included in
      the total (`realized_total = securities_total + tax_corrections`).
    - With `include_tax_entries=True`, tax corrections are also appended to the
      returned entries list (kind='tax') in chronological order.
    - Inventory is updated for all years; only realizations in `year` are reported.

    Returns (realized_total, entries, warnings, tax_corrections). `entries`
    holds sales/redemptions for the year; with `include_tax_entries=True` it
    also holds tax correction entries (kind='tax') in chronological order.
    A precomputed `attribution` from `_attribute_tax_corrections` avoids
    recomputing tax references.
    """
    securities_total, per_sale, warnings, sale_profits = _scan_sales(trades, year)
    if include_tax_entries and attribution is None:
        attribution = _attribute_tax_corrections(trades, year, sale_profits=sale_profits)
    tax_references = attribution[0] if include_tax_entries and attribution else {}
    tax_corrections = 0.0
    tax_entries = []
    for tr in trades:
        if tr["side"] != "tax":
            continue
        # Tax corrections affect the yearly total but never the average cost.
        if tr["timestamp"] and tr["timestamp"].year == year and tr["total"] is not None:
            tax_corrections += tr["total"]
            if include_tax_entries:
                tax_entries.append(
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
    if tax_entries:
        per_sale = sorted(
            per_sale + tax_entries,
            key=lambda entry: (entry["date"], 1 if entry["kind"] == "tax" else 0),
        )
    realized_total = securities_total + tax_corrections
    return realized_total, per_sale, warnings, tax_corrections


def avg_realized(trades, year=2025):
    """Backward-compatible wrapper returning (realized_total, per_sale, warnings)."""
    realized_total, per_sale, warnings, _ = avg_realized_detailed(trades, year=year)
    return realized_total, per_sale, warnings
