"""Command-line entry point: parse arguments, calculate results, report, write CSV."""

import argparse
import csv
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from .constants import (
    COLOR_GREEN,
    COLOR_MUTED_GREEN,
    COLOR_MUTED_RED,
    COLOR_RED,
    COLOR_SUMMARY_TAX,
    COLOR_TABLE_HEADER,
    CSV_DIR,
    EVENT_COLORS,
    MAX_DESCRIPTION_WIDTH,
)
from .corrections import _attribute_tax_corrections
from .formatting import (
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

COLUMN_LEGEND = (
    "Betrag - Gewinn/Verlust, Dividende/AgE brutto oder Korrekturbetrag",
    "Steuer - einbehaltene Steuer (positiv) oder Erstattung (negativ)",
    "T-Änderung - Änderung des Saldo gegenüber der vorherigen Zeile",
    "Guthaben - versteuerte Erträge, noch mit Verlusten verrechenbar",
    "V-Topf - offener Verlusttopf (noch nicht verrechnete Verluste)",
    "Saldo - Guthaben − V-Topf",
)
EVENT_TABLE_HEADERS = (
    "Datum",
    "Ereignis",
    "Produkt / Beschreibung",
    "Betrag",
    "Steuer",
    "T-Änderung",
    "Guthaben",
    "V-Topf",
    "Saldo",
)
CSV_EVENT_NAMES = {
    "Tax Corr": "TaxCorr",
    "Tax Corr est.": "TaxCorrEst",
}


def _write_event_csv(out_path, rows):
    """Write the topf-relevant event table as plain UTF-8 CSV (with BOM) without wrapping."""
    with out_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(EVENT_TABLE_HEADERS)
        for row in rows:
            csv_row = list(row)
            csv_row[1] = CSV_EVENT_NAMES.get(csv_row[1], csv_row[1])
            writer.writerow(csv_row)


def _format_csv_link(path, *, use_hyperlink=True):
    """Format the CSV path as an absolute path and optional OSC 8 file link."""
    resolved = path.resolve()
    label = str(resolved)
    if not use_hyperlink:
        return label
    uri = resolved.as_uri()
    return f"\033]8;;{uri}\033\\{label}\033]8;;\033\\"


def _has_tr_data(trades, year):
    """Return whether any parsed TR trade belongs to the requested year."""
    for trade in trades:
        timestamp = trade.get("timestamp")
        if timestamp is not None and timestamp.year == year:
            return True
    return False


def _default_dependencies():
    """Return the package functions and constants used directly by the CLI."""
    return SimpleNamespace(
        _attribute_tax_corrections=_attribute_tax_corrections,
        avg_realized_detailed=avg_realized_detailed,
        build_loss_pot_history=build_loss_pot_history,
        COLOR_GREEN=COLOR_GREEN,
        COLOR_MUTED_GREEN=COLOR_MUTED_GREEN,
        COLOR_MUTED_RED=COLOR_MUTED_RED,
        COLOR_RED=COLOR_RED,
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


def _parse_year(value):
    """Parse a tax year as full year (2025) or short form (25, 5 → 2005)."""
    text = str(value).strip()
    if (
        text.isascii()
        and text.isdigit()
        and (len(text) in (1, 2) or (len(text) == 4 and text[0] != "0"))
    ):
        number = int(text)
        return number + 2000 if len(text) <= 2 else number
    raise argparse.ArgumentTypeError(
        f"Ungültiges Jahr: {value!r}. Erlaubt: 2026, 26 oder 5 (für 2005)."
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
        "command",
        nargs="?",
        choices=("calc", "csv"),
        default="calc",
        help="calc (Standard) zeigt die Auswertung; csv schreibt die CSV der topfrelevanten Buchungen",
    )
    parser.add_argument(
        "--events",
        default="all_events.json",
        type=Path,
        help="Path to all_events.json from pytr dl_docs",
    )
    parser.add_argument(
        "-y",
        "--year",
        type=_parse_year,
        default=datetime.now().year,
        help="Tax year to evaluate: 2026, 26 or 5 (for 2005); default: current year",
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
    parser.add_argument(
        "-c",
        "--csv",
        "-e",
        "--export",
        dest="export_csv",
        action="store_true",
        help="calc: Auswertung anzeigen und CSV der topfrelevanten Buchungen schreiben",
    )
    parser.add_argument(
        "-d",
        "-s",
        "--display",
        "--show",
        dest="csv_display",
        action="store_true",
        help="csv: CSV schreiben und Auswertung anzeigen",
    )
    args = parser.parse_args()
    deps = _default_dependencies() if dependencies is None else dependencies
    use_color = True
    display_view = args.command == "calc" or args.csv_display
    export_csv = args.command == "csv" or args.export_csv

    def print_heading(text):
        print(deps.format_heading(text, use_color=use_color))

    # Attribute tax corrections once and reuse the result for display and estimate.
    trades = deps.load_trades(args.events)
    has_tr_data = _has_tr_data(trades, args.year)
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

    event_rows = None
    if not args.securities or export_csv:
        if display_view and not args.securities:
            print()
            print_heading(f"Topfrelevante Buchungen {args.year}:")
            for line in COLUMN_LEGEND:
                print(line)
            print()
        display_items = []
        for index, row in enumerate(history):
            display_items.append((row["date"], 0, row["timestamp"].isoformat(), index, row))
        for index, entry in enumerate(estimated_entries):
            display_items.append((entry["date"], 1, "", index, entry))
        display_items.sort(key=lambda item: item[:4])

        def buckets_at(day):
            guthaben = 0.0
            verlusttopf = 0.0
            for history_row in history:
                if history_row["date"] <= day:
                    guthaben = history_row["positive_balance"]
                    verlusttopf = history_row["loss_pot"]
            return guthaben, verlusttopf, guthaben - verlusttopf

        rows = [
            [
                f"{args.year}-01-01",
                "VT-Reset",
                "Jahresstart: V-Topf auf 0 gesetzt",
                "-",
                "-",
                "-",
                deps.format_number(0.0),
                deps.format_number(0.0),
                deps.format_signed_cell(0.0),
            ]
        ]
        cell_colors = {}
        prefix_colors = {}
        last_guthaben = 0.0
        last_verlusttopf = 0.0
        last_saldo_value = 0.0
        for _, _, _, _, item in display_items:
            if item.get("kind") == "tax_estimate":
                guthaben, verlusttopf, saldo = buckets_at(item["date"])
                last_guthaben = guthaben
                last_verlusttopf = verlusttopf
                last_saldo_value = saldo
                amount = item["profit"]
                description = item.get("title") or "Dividende"
                if item.get("isin"):
                    description += f" ({item['isin']})"
                row_index = len(rows)
                event_name = "Tax Corr est."
                rows.append(
                    [
                        item["date"],
                        event_name,
                        description,
                        deps.format_signed(amount),
                        "-",
                        "-",
                        deps.format_number(guthaben),
                        deps.format_number(verlusttopf),
                        deps.format_signed_cell(saldo),
                    ]
                )
                event_color = deps.EVENT_COLORS.get(event_name)
                if event_color:
                    cell_colors[(row_index, 1)] = event_color
                amount_color = deps.sign_color(amount)
                if amount_color:
                    cell_colors[(row_index, 3)] = amount_color
                if deps.display_sign(guthaben) > 0:
                    cell_colors[(row_index, 6)] = deps.COLOR_GREEN
                if deps.display_sign(verlusttopf) > 0:
                    cell_colors[(row_index, 7)] = deps.COLOR_RED
                saldo_color = deps.sign_color(saldo)
                if saldo_color:
                    cell_colors[(row_index, 8)] = saldo_color
                continue
            amount = item["amount"]
            change = item["saldo_change"]
            guthaben = item["positive_balance"]
            verlusttopf = item["loss_pot"]
            saldo = item["saldo"]
            last_guthaben = guthaben
            last_verlusttopf = verlusttopf
            last_saldo_value = saldo
            row_index = len(rows)
            is_age = item.get("kind") == "age"
            rows.append(
                [
                    item["date"],
                    item["event"],
                    item["description"],
                    deps.format_number(amount) if is_age else deps.format_signed(amount),
                    deps.format_tax_cell(item["tax"]),
                    (
                        "-"
                        if item.get("kind") == "tax" and deps.display_sign(change) == 0
                        else deps.format_signed_cell(change)
                    ),
                    deps.format_number(guthaben),
                    deps.format_number(verlusttopf),
                    deps.format_signed_cell(saldo),
                ]
            )
            event_color = deps.EVENT_COLORS.get(item["event"])
            if event_color:
                cell_colors[(row_index, 1)] = event_color
                if item["kind"] == "age":
                    cell_colors[(row_index, 2)] = event_color
                elif item["kind"] == "dividend":
                    title = str((item.get("trade") or {}).get("title") or item["event"])
                    prefix_len = (
                        len(title)
                        if item["description"].startswith(title)
                        else len(item["description"])
                    )
                    if prefix_len:
                        prefix_colors[(row_index, 2)] = (prefix_len, event_color)
            if is_age:
                if event_color:
                    cell_colors[(row_index, 3)] = event_color
                if deps.display_sign(item["tax"]) != 0:
                    cell_colors[(row_index, 4)] = deps.COLOR_RED
            else:
                amount_color = deps.sign_color(amount)
                if amount_color:
                    cell_colors[(row_index, 3)] = amount_color
            change_color = deps.sign_color(change, deps.COLOR_MUTED_GREEN, deps.COLOR_MUTED_RED)
            if change_color:
                cell_colors[(row_index, 5)] = change_color
            if item.get("kind") == "tax" and deps.display_sign(item["tax"]) < 0:
                cell_colors[(row_index, 4)] = deps.COLOR_MUTED_GREEN
            if deps.display_sign(guthaben) > 0:
                cell_colors[(row_index, 6)] = deps.COLOR_GREEN
            if deps.display_sign(verlusttopf) > 0:
                cell_colors[(row_index, 7)] = deps.COLOR_RED
            saldo_color = deps.sign_color(saldo)
            if saldo_color:
                cell_colors[(row_index, 8)] = saldo_color
        footer_rows = 0
        bold_cells = set()
        if rows:
            if len(rows) > 1:
                last_data_index = len(rows) - 1
                bold_cells.add((last_data_index, 8))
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
                    deps.format_number(last_guthaben),
                    deps.format_number(last_verlusttopf),
                    deps.format_signed_cell(last_saldo_value),
                ]
            )
            footer_rows = 1
            bold_cells.update(
                {
                    (footer_index, 3),
                    (footer_index, 4),
                    (footer_index, 6),
                    (footer_index, 7),
                    (footer_index, 8),
                }
            )
            amount_color = deps.sign_color(securities_total)
            if amount_color:
                cell_colors[(footer_index, 3)] = amount_color
            cell_colors[(footer_index, 4)] = deps.COLOR_SUMMARY_TAX
            if deps.display_sign(last_guthaben) > 0:
                cell_colors[(footer_index, 6)] = deps.COLOR_GREEN
            if deps.display_sign(last_verlusttopf) > 0:
                cell_colors[(footer_index, 7)] = deps.COLOR_RED
            saldo_color = deps.sign_color(last_saldo_value)
            if saldo_color:
                cell_colors[(footer_index, 8)] = saldo_color
        event_rows = rows
        if display_view and not args.securities:
            table_width = deps.print_table(
                EVENT_TABLE_HEADERS,
                rows,
                right_align={3, 4, 5, 6, 7, 8},
                cell_colors=cell_colors,
                cell_prefix_colors=prefix_colors,
                bold_cells=bold_cells,
                footer_rows=footer_rows,
                use_color=use_color,
                wrap_columns={2: MAX_DESCRIPTION_WIDTH},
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
    if display_view and args.securities:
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
            wrap_columns={2: MAX_DESCRIPTION_WIDTH},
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

    if export_csv:
        if display_view:
            print()
        if not has_tr_data:
            print(f"Keine TR-Daten für {args.year}: keine CSV erstellt.")
        else:
            deps.CSV_DIR.mkdir(parents=True, exist_ok=True)
            out_path = deps.CSV_DIR / f"verlusttopf_{args.year}.csv"
            assert event_rows is not None
            _write_event_csv(out_path, event_rows)
            link = _format_csv_link(out_path, use_hyperlink=sys.stdout.isatty())
            print(f"CSV gespeichert: {link}")
    if warnings and display_view:
        print("\nWARNUNGEN:")
        for msg in warnings:
            print(" -", msg)
