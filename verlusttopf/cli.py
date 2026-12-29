"""Command-line entry point: parse arguments, calculate results, report, write CSV."""

import argparse
import csv
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from .constants import (
    COLOR_MUTED_GREEN,
    COLOR_MUTED_RED,
    COLOR_SUMMARY_TAX,
    COLOR_TABLE_HEADER,
    CSV_DIR,
    EVENT_COLORS,
)
from .corrections import _attribute_tax_corrections
from .formatting import (
    _colors_enabled,
    display_sign,
    format_heading,
    format_number,
    format_shares,
    format_signed,
    format_signed_cell,
    format_tax_cell,
    print_summary,
    print_table,
    sign_color,
    total_paid_tax,
)
from .ledger import build_loss_pot_history, estimate_pending_tax_corrections
from .parsing import load_trades
from .realized import avg_realized_detailed


def _default_dependencies():
    """Return the package functions and constants used directly by the CLI."""
    return SimpleNamespace(
        _attribute_tax_corrections=_attribute_tax_corrections,
        _colors_enabled=_colors_enabled,
        avg_realized_detailed=avg_realized_detailed,
        build_loss_pot_history=build_loss_pot_history,
        COLOR_MUTED_GREEN=COLOR_MUTED_GREEN,
        COLOR_MUTED_RED=COLOR_MUTED_RED,
        COLOR_SUMMARY_TAX=COLOR_SUMMARY_TAX,
        COLOR_TABLE_HEADER=COLOR_TABLE_HEADER,
        CSV_DIR=CSV_DIR,
        EVENT_COLORS=EVENT_COLORS,
        display_sign=display_sign,
        estimate_pending_tax_corrections=estimate_pending_tax_corrections,
        format_heading=format_heading,
        format_number=format_number,
        format_shares=format_shares,
        format_signed=format_signed,
        format_signed_cell=format_signed_cell,
        format_tax_cell=format_tax_cell,
        load_trades=load_trades,
        print_summary=print_summary,
        print_table=print_table,
        sign_color=sign_color,
        total_paid_tax=total_paid_tax,
    )


def main(dependencies=None):
    """CLI entry point: parse arguments, calculate result, print report, write CSV.

    A compatibility facade can pass its module namespace as `dependencies`, so
    monkeypatches on that facade affect the CLI flow.
    """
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
    view_group = parser.add_mutually_exclusive_group()
    view_group.add_argument(
        "--list",
        "--all",
        dest="securities",
        action="store_false",
        help=(
            "Topfrelevante Buchungen (ohne Käufe) inkl. Steuerkorrekturen als Tabelle "
            "anzeigen (Standard)"
        ),
    )
    view_group.add_argument(
        "--securities",
        "--sec",
        dest="securities",
        action="store_true",
        help=(
            "Wertpapier-Tabelle: realisierte Gewinne/Verluste aus Verkäufen und Tilgungen "
            "mit Details pro Verkauf/Tilgung; die Gesamtrechnung bleibt vollständig"
        ),
    )
    parser.set_defaults(securities=False)
    args = parser.parse_args()
    deps = _default_dependencies() if dependencies is None else dependencies
    use_color = deps._colors_enabled()

    def print_heading(text):
        print(deps.format_heading(text, use_color=use_color))

    # Attribute tax corrections once and reuse the result for display and estimate.
    trades = deps.load_trades(args.events)
    attribution = deps._attribute_tax_corrections(trades, args.year)
    _, per_sale, warnings, tax_corrections = deps.avg_realized_detailed(
        trades, year=args.year, include_tax_entries=not args.securities, attribution=attribution
    )
    # Sales/redemptions only, so the CSV and securities subtotal stay consistent.
    sales_entries = [s for s in per_sale if s.get("kind") in ("sale", "redemption")]
    securities_total = sum(s["profit"] for s in sales_entries)
    history = deps.build_loss_pot_history(
        trades, args.year, sales_entries=sales_entries, attribution=attribution
    )
    estimated_tax, estimated_entries = deps.estimate_pending_tax_corrections(
        trades, year=args.year, history=history, attribution=attribution
    )

    if not args.securities:
        print()
        print_heading(f"Topfrelevante Buchungen {args.year}:")
        display_items = []
        for index, row in enumerate(history):
            display_items.append((row["date"], 0, row["timestamp"].isoformat(), index, row))
        for index, entry in enumerate(estimated_entries):
            display_items.append((entry["date"], 1, "", index, entry))
        display_items.sort(key=lambda item: item[:4])

        def signed_display_at(day):
            value = 0.0
            for history_row in history:
                if history_row["date"] <= day:
                    value = history_row["display_signed"]
            return value

        rows = [
            [
                f"{args.year}-01-01",
                "Initialisierung",
                "Verlustausgleichstopf",
                "-",
                "-",
                "-",
                deps.format_signed_cell(0.0),
            ]
        ]
        cell_colors = {}
        last_pot_value = 0.0
        for _, _, _, _, item in display_items:
            if item.get("kind") == "tax_estimate":
                signed_pot = signed_display_at(item["date"])
                last_pot_value = signed_pot
                amount = item["profit"]
                description = item.get("title") or "Dividende"
                if item.get("isin"):
                    description += f" ({item['isin']})"
                row_index = len(rows)
                event_name = "Steuerkorrektur (geschätzt)"
                rows.append(
                    [
                        item["date"],
                        event_name,
                        description,
                        deps.format_signed(amount),
                        "-",
                        "-",
                        deps.format_signed_cell(signed_pot),
                    ]
                )
                event_color = deps.EVENT_COLORS.get(event_name)
                if event_color:
                    cell_colors[(row_index, 1)] = event_color
                amount_color = deps.sign_color(amount)
                if amount_color:
                    cell_colors[(row_index, 3)] = amount_color
                pot_color = deps.sign_color(signed_pot)
                if pot_color:
                    cell_colors[(row_index, 6)] = pot_color
                continue
            amount = item["amount"]
            change = item["display_change"]
            signed_pot = item["display_signed"]
            last_pot_value = signed_pot
            row_index = len(rows)
            rows.append(
                [
                    item["date"],
                    item["event"],
                    item["description"],
                    deps.format_signed(amount),
                    deps.format_tax_cell(item["tax"]),
                    (
                        "-"
                        if item.get("kind") == "tax" and deps.display_sign(change) == 0
                        else deps.format_signed_cell(change)
                    ),
                    deps.format_signed_cell(signed_pot),
                ]
            )
            event_color = deps.EVENT_COLORS.get(item["event"])
            if event_color:
                cell_colors[(row_index, 1)] = event_color
                if item["kind"] in ("dividend", "age"):
                    cell_colors[(row_index, 2)] = event_color
            amount_color = deps.sign_color(amount)
            if amount_color:
                cell_colors[(row_index, 3)] = amount_color
            change_color = deps.sign_color(change, deps.COLOR_MUTED_GREEN, deps.COLOR_MUTED_RED)
            if change_color:
                cell_colors[(row_index, 5)] = change_color
            if item.get("kind") == "tax" and deps.display_sign(item["tax"]) < 0:
                cell_colors[(row_index, 4)] = deps.COLOR_MUTED_GREEN
            pot_color = deps.sign_color(signed_pot)
            if pot_color:
                cell_colors[(row_index, 6)] = pot_color
        footer_rows = 0
        bold_cells = set()
        if rows:
            if len(rows) > 1:
                last_data_index = len(rows) - 1
                bold_cells.add((last_data_index, 6))
            footer_index = len(rows)
            paid_tax = deps.total_paid_tax(history)
            rows.append(
                [
                    "",
                    "Gesamt",
                    "Wertpapiere",
                    deps.format_signed_cell(securities_total),
                    deps.format_tax_cell(paid_tax),
                    "-",
                    rows[-1][6],
                ]
            )
            footer_rows = 1
            bold_cells.update({(footer_index, 3), (footer_index, 4), (footer_index, 6)})
            amount_color = deps.sign_color(securities_total)
            if amount_color:
                cell_colors[(footer_index, 3)] = amount_color
            cell_colors[(footer_index, 4)] = deps.COLOR_SUMMARY_TAX
            pot_color = deps.sign_color(last_pot_value)
            if pot_color:
                cell_colors[(footer_index, 6)] = pot_color
        table_width = deps.print_table(
            [
                "Datum",
                "Ereignis",
                "Produkt / Beschreibung",
                "Betrag",
                "Steuer",
                "T-Änderung",
                "Verlusttopf",
            ],
            rows,
            right_align={3, 4, 5, 6},
            cell_colors=cell_colors,
            bold_cells=bold_cells,
            footer_rows=footer_rows,
            use_color=use_color,
        )
        deps.print_summary(
            args.year,
            trades,
            sales_entries,
            history,
            attribution,
            securities_total,
            tax_corrections,
            estimated_tax,
            use_color=use_color,
            table_width=table_width,
        )
    else:
        print()
        print_heading(f"Realisierte Gewinne/Verluste {args.year}")
        print_heading("Details pro Verkauf/Tilgung:")
        rows = []
        cell_colors = {}
        for s in sales_entries:
            event_name = "Tilgung" if s.get("kind") == "redemption" else "Verkauf"
            description = s.get("title") or ""
            if s.get("isin"):
                description += f" ({s['isin']})"
            row_index = len(rows)
            rows.append(
                [
                    s["date"],
                    event_name,
                    description,
                    deps.format_shares(s["shares"]),
                    deps.format_number(s["proceeds"]),
                    deps.format_number(s["cost_basis"]),
                    deps.format_signed(s["profit"]),
                    deps.format_tax_cell(float(s.get("tax") or 0.0)),
                ]
            )
            event_color = deps.EVENT_COLORS.get(event_name)
            if event_color:
                cell_colors[(row_index, 1)] = event_color
            profit_color = deps.sign_color(s["profit"])
            if profit_color:
                cell_colors[(row_index, 6)] = profit_color
        table_width = deps.print_table(
            [
                "Datum",
                "Ereignis",
                "Produkt / Beschreibung",
                "Stück",
                "Erlös",
                "Einstandskosten",
                "Gewinn / Verlust",
                "Steuer",
            ],
            rows,
            right_align={3, 4, 5, 6, 7},
            cell_colors=cell_colors,
            use_color=use_color,
        )
        deps.print_summary(
            args.year,
            trades,
            sales_entries,
            history,
            attribution,
            securities_total,
            tax_corrections,
            estimated_tax,
            use_color=use_color,
            table_width=table_width,
        )

    # Write CSV for further analysis. It intentionally contains only realized
    # sales/redemptions, not tax corrections (those are in the default view).
    deps.CSV_DIR.mkdir(parents=True, exist_ok=True)
    out_path = deps.CSV_DIR / f"verlusttopf_{args.year}_sales.csv"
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
                    deps.format_shares(s["shares"]),
                    deps.format_number(s["proceeds"]),
                    deps.format_number(s["cost_basis"]),
                    deps.format_number(s["profit"]),
                ]
            )
    print(f"\nCSV gespeichert: {out_path}")
    if warnings:
        print("\nWARNUNGEN:")
        for msg in warnings:
            print(" -", msg)
