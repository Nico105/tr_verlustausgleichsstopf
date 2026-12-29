"""Moving-average realized gain calculation."""

from collections import defaultdict

from .constants import AGE_EVENT_TYPE
from .corrections import _age_gross_income, _attribute_tax_corrections
from .formatting import format_number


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
                        "tax": tax,
                        "kind": "redemption" if tr.get("redemption") else "sale",
                        "instrument_type": tr.get("instrument_type"),
                    }
                )

    realized_total = securities_total + tax_corrections
    return realized_total, per_sale, warnings, tax_corrections


def avg_realized(trades, year=2025):
    """Backward-compatible wrapper returning (realized_total, per_sale, warnings)."""
    realized_total, per_sale, warnings, _ = avg_realized_detailed(trades, year=year)
    return realized_total, per_sale, warnings
