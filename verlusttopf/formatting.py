"""Formatting, colors, breakdowns, tables and summary output."""

import os
import sys

from .constants import (
    AGE_EVENT_TYPE,
    ANSI_BOLD,
    ANSI_RESET,
    COLOR_GREEN,
    COLOR_MUTED_GREEN,
    COLOR_MUTED_RED,
    COLOR_RED,
    COLOR_SUMMARY_POT,
    COLOR_SUMMARY_TAX,
    COLOR_TABLE_HEADER,
    EVENT_COLORS,
    INSTRUMENT_TYPE_LABELS,
    MAX_DESCRIPTION_WIDTH,
    SECURITY_CATEGORY_ORDER,
    TAX_CORRECTION_CATEGORY_ORDER,
    WRAP_CONTINUATION_INDENT,
)

# Gap in spaces between the securities text block and the `|` separator of
# the tax-correction block in the summary (two 8-column tab stops).
SUMMARY_BLOCK_GAP = 16
# Prefixes on wrapped tax-reference continuation lines that use a hanging indent
# for further wrapped titles.
DIVS_LABEL = "Divs:"
HANGING_CONTINUATION_LABELS = (DIVS_LABEL, "AgE:")


def format_number(value, decimals=2, *, signed=False):
    """Format a number with a German decimal comma and avoid negative zero."""
    if abs(value) < 0.5 * 10**-decimals:
        value = 0.0
    pattern = f"+.{decimals}f" if signed else f".{decimals}f"
    return format(value, pattern).replace(".", ",")


def format_signed(value):
    """Format a profit/loss value with comma and an explicit plus sign for positive amounts."""
    if abs(value) < 0.005:
        return format_number(0, 2)
    return format_number(value, 2, signed=True)


def format_shares(value):
    """Format share counts with comma and without trailing zeros (up to 6 decimals)."""
    if value is None:
        return ""
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return (text or "0").replace(".", ",")


def _format_dividend_value(value, *, compact):
    """Format a dividend calculation number; compact drops a trailing zero cent."""
    text = format_number(value)
    if compact and text.endswith("0"):
        text = text[:-1]
    return text


def format_dividend_calculation(trade):
    """Format the per-share calculation shown in dividend descriptions."""
    shares = trade.get("shares")
    price = trade.get("price")
    if shares is None or price is None:
        return ""
    currency = str(trade.get("price_currency") or "").strip()
    suffix = f" {currency}" if currency else ""
    compact = len(currency) > 1
    price_text = _format_dividend_value(price, compact=compact)
    total_text = _format_dividend_value(shares * price, compact=compact)
    return f"{format_shares(shares)} Stk. * {price_text}{suffix} = {total_text}{suffix}"


def format_sale_description(entry):
    """Format a sale/redemption description; regular sales may add shares."""
    title = entry.get("title") or ""
    isin = entry.get("isin")
    description = title
    if isin:
        description += f" ({isin})"
    shares = entry.get("shares")
    if (
        entry.get("kind") == "sale"
        and title
        and shares is not None
        and not title.lower().startswith(("long", "short"))
    ):
        candidate = f"{title}, {format_shares(shares)} Stk."
        if isin:
            candidate += f" ({isin})"
        if len(candidate) <= MAX_DESCRIPTION_WIDTH:
            description = candidate
    return description


def entry_label(entry):
    """Build a human-readable product/event label for tables."""
    if entry.get("kind") == "tax":
        reference = entry.get("reference")
        return f"Steuerkorrektur ({reference})" if reference else "Steuerkorrektur"
    label = entry.get("title") or ""
    if entry.get("isin"):
        label += f" ({entry['isin']})"
    if entry.get("kind") == "redemption":
        label = "Tilgung: " + label
    if entry.get("kind") == "tax_estimate":
        label = "Steuerkorrektur (geschätzt): " + label
    return label


def _colors_enabled():
    """Use ANSI colors only in an interactive terminal unless NO_COLOR is set."""
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def security_category(entry):
    """Group a sale/redemption entry for the summary hierarchy."""
    instrument_type = str(entry.get("instrument_type") or "").strip().lower()
    category = INSTRUMENT_TYPE_LABELS.get(instrument_type)
    if category:
        return category
    title = str(entry.get("title") or "").strip().lower()
    if (
        entry.get("kind") == "redemption"
        or title.startswith(("long ", "short "))
        or any(word in title for word in ("zertifikat", "turbo", "optionsschein"))
    ):
        return "Derivate/Zertifikate"
    if any(word in title for word in ("etf", "fonds", "ucits", "(acc)", "(dist)", "msci", "stoxx")):
        return "ETF/Fonds"
    return "Sonstige"


def _security_breakdown(sales_entries):
    """Sum realized security results per product category."""
    totals = {}
    for entry in sales_entries:
        category = security_category(entry)
        totals[category] = totals.get(category, 0.0) + float(entry["profit"])
    return totals


def _dividend_breakdown(history):
    """Sum gross dividends and AgE income shown in the ledger."""
    totals = {}
    for row in history:
        if row["kind"] == "dividend":
            category = "Dividenden"
        elif row["kind"] == "age":
            category = "AgE"
        else:
            continue
        totals[category] = totals.get(category, 0.0) + float(row["amount"])
    return totals


def _dividend_product_totals(history):
    """Sum gross dividends and AgE income per product, split by category.

    Products are grouped by title and ISIN. If one title belongs to several
    ISINs, the ISIN is appended to distinguish the products.
    """
    raw = {"Dividenden": {}, "AgE": {}}
    isins_by_title = {"Dividenden": {}, "AgE": {}}
    for row in history:
        if row["kind"] == "dividend":
            category = "Dividenden"
        elif row["kind"] == "age":
            category = "AgE"
        else:
            continue
        trade = row.get("trade") or {}
        title = str(trade.get("title") or "").strip()
        if not title:
            title = str(row.get("description") or "").strip() or "?"
        isin = str(trade.get("isin") or "").strip()
        key = (title, isin)
        products = raw[category]
        products[key] = products.get(key, 0.0) + float(row["amount"])
        isins_by_title[category].setdefault(title, set()).add(isin)
    totals = {"Dividenden": {}, "AgE": {}}
    for category, products in raw.items():
        for (title, isin), amount in products.items():
            display = title
            if isin and len(isins_by_title[category][title]) > 1:
                display = f"{title} ({isin})"
            totals[category][display] = totals[category].get(display, 0.0) + amount
    return totals


def _tax_correction_breakdown(trades, year, attribution):
    """Sum booked tax corrections per attributed source type."""
    sources = attribution[2]
    totals = {}
    for tr in trades:
        timestamp = tr.get("timestamp")
        if (
            tr.get("side") != "tax"
            or not timestamp
            or timestamp.year != year
            or tr.get("total") is None
        ):
            continue
        categories = set()
        for item in sources.get(id(tr), []):
            source = item["trade"]
            if source.get("side") == "sell":
                categories.add("aus Tilgungen" if source.get("redemption") else "aus Verkäufen")
            elif source.get("event_type") == AGE_EVENT_TYPE:
                categories.add("aus AgE")
            else:
                categories.add("aus Dividenden")
        if not categories:
            category = "keine genaue Zuordnung möglich"
        elif len(categories) == 1:
            category = next(iter(categories))
        else:
            category = "gemischt"
        totals[category] = totals.get(category, 0.0) + float(tr["total"])
    return totals


def _styled(text, color=None, *, bold=False, use_color=True):
    """Wrap text in ANSI color and/or bold when styling is active."""
    if not use_color:
        return text
    prefix = ""
    if bold:
        prefix += ANSI_BOLD
    if color:
        prefix += color
    if not prefix:
        return text
    return f"{prefix}{text}{ANSI_RESET}"


def _colored(text, color, use_color):
    """Wrap text in an ANSI color when coloring is active."""
    return _styled(text, color, use_color=use_color)


def format_heading(text, use_color=True):
    """Return a bold heading in the shared table accent color."""
    return _styled(text, COLOR_TABLE_HEADER, bold=True, use_color=use_color)


def total_paid_tax(history):
    """Return total withheld taxes minus booked corrections, at least zero."""
    return max(0.0, sum(float(row.get("tax") or 0.0) for row in history))


def display_sign(value):
    """Return the sign shown by the formatter: 0 for values that display as 0,00."""
    if abs(value) < 0.005:
        return 0
    return 1 if value > 0 else -1


def sign_color(value, positive_color=COLOR_GREEN, negative_color=COLOR_RED):
    """Return the display color for a signed value, or None for displayed zero."""
    sign = display_sign(value)
    if sign > 0:
        return positive_color
    if sign < 0:
        return negative_color
    return None


def format_signed_cell(value):
    """Format a signed table value, showing plain zero for negligible amounts."""
    if display_sign(value) == 0:
        return format_number(0)
    return format_signed(value)


def format_tax_cell(value):
    """Format a numeric withheld-tax cell; zero is shown as plain '0'."""
    if display_sign(value) == 0:
        return "0"
    return format_number(value)


def _wrap_cell_text(text, max_width):
    """Wrap a cell into lines of at most `max_width`, preferring `; ` breaks.

    Multi-part references break at semicolon boundaries first. A single part
    that is still too long wraps at spaces; overlong words are hard-split.
    A continuation line starting with `Dividenden:` is shortened to `Divs:`.
    """
    if len(text) <= max_width:
        return [text]
    parts = text.split("; ")
    segments = [part + ";" for part in parts[:-1]] + [parts[-1]]
    lines = []
    for segment in segments:
        if len(segment) <= max_width:
            chunks = [segment]
        else:
            chunks = []
            current = ""
            for word in segment.split(" "):
                remaining = word
                while len(remaining) > max_width:
                    if current:
                        chunks.append(current)
                        current = ""
                    chunks.append(remaining[:max_width])
                    remaining = remaining[max_width:]
                if not remaining:
                    continue
                candidate = f"{current} {remaining}" if current else remaining
                if len(candidate) <= max_width:
                    current = candidate
                else:
                    if current:
                        chunks.append(current)
                    current = remaining
            if current:
                chunks.append(current)
        for chunk in chunks:
            if lines and len(lines[-1]) + 1 + len(chunk) <= max_width:
                lines[-1] += " " + chunk
            else:
                lines.append(chunk)
    for index in range(1, len(lines)):
        if lines[index].startswith("Dividenden:"):
            lines[index] = DIVS_LABEL + lines[index][len("Dividenden:") :]
    return lines or [""]


def print_table(
    headers,
    rows,
    right_align=(),
    cell_colors=None,
    cell_prefix_colors=None,
    bold_cells=None,
    footer_rows=0,
    use_color=None,
    wrap_columns=None,
):
    """Print an ASCII table with fixed column widths and aligned '|' separators.

    Text columns are left-aligned; columns listed in `right_align` are right-aligned.
    The column headers use `COLOR_TABLE_HEADER` when color is enabled. Optional
    `cell_colors` maps `(row_index, column_index)` to an ANSI color code;
    `cell_prefix_colors` maps `(row_index, column_index)` to `(length, color)`
    and colors only that many visible characters at the start of the cell;
    `bold_cells` is a set of `(row_index, column_index)` cells rendered bold.
    Optional `wrap_columns` maps column indices to a maximum visible width;
    longer data cells wrap into continuation rows where only the wrapped
    columns contain text. Continuation lines are indented by four spaces;
    lines after a `Divs:` or `AgE:` continuation get extra spaces (label width
    plus its trailing space) so they align under the first title. Footer rows
    are never wrapped.
    Every table has a border line before and after the header and is closed by a
    border line. The last `footer_rows` rows are also separated from the data
    rows by a border line. Styles are applied after padding so alignment stays
    intact. Returns the visible width of the printed table (None when empty).
    """
    if not rows:
        print("  (keine Einträge)")
        return None
    if use_color is None:
        use_color = _colors_enabled()
    headers = [str(c) for c in headers]
    logical_rows = [[str(c) for c in row] for row in rows]
    right = set(right_align)
    bold = set(bold_cells or ())
    footer_rows = max(0, min(footer_rows, len(logical_rows)))
    data_row_count = len(logical_rows) - footer_rows
    wrap = dict(wrap_columns or ())

    indent = " " * WRAP_CONTINUATION_INDENT
    prefix_specs = dict(cell_prefix_colors or ())
    wrapped = []
    wrapped_prefixes = []
    for row_index, row in enumerate(logical_rows):
        if row_index >= data_row_count:
            wrapped.append([[cell] for cell in row])
            wrapped_prefixes.append({})
        else:
            row_lines = []
            row_prefixes = {}
            for col, cell in enumerate(row):
                prefix_spec = prefix_specs.get((row_index, col))
                if col in wrap:
                    lines = _wrap_cell_text(cell, wrap[col])
                    formatted_lines = [lines[0]]
                    hanging_indent = ""
                    for line in lines[1:]:
                        formatted_lines.append(indent + hanging_indent + line)
                        for label in HANGING_CONTINUATION_LABELS:
                            if line.startswith(label):
                                hanging_indent = " " * (len(label) + 1)
                                break
                    row_lines.append(formatted_lines)
                    if prefix_spec:
                        prefix_len, prefix_color = prefix_spec
                        counts = []
                        pos = 0
                        for line in lines:
                            start = cell.find(line, pos)
                            if start < 0:
                                start = pos
                            end = start + len(line)
                            overlap = max(0, min(end, prefix_len) - start)
                            counts.append((overlap, prefix_color))
                            pos = end
                        row_prefixes[col] = counts
                else:
                    row_lines.append([cell])
                    if prefix_spec:
                        prefix_len, prefix_color = prefix_spec
                        row_prefixes[col] = [(min(len(cell), prefix_len), prefix_color)]
            wrapped.append(row_lines)
            wrapped_prefixes.append(row_prefixes)

    widths = []
    for col in range(len(headers)):
        width = len(headers[col])
        for cell_lines in wrapped:
            width = max(width, *(len(line) for line in cell_lines[col]))
        widths.append(width)

    physical_rows = []
    physical_colors = {}
    physical_prefix_colors = {}
    physical_bold = set()
    for logical_index, cell_lines in enumerate(wrapped):
        line_count = max(len(lines) for lines in cell_lines)
        for line_index in range(line_count):
            physical_index = len(physical_rows)
            physical_rows.append(
                [lines[line_index] if line_index < len(lines) else "" for lines in cell_lines]
            )
            for col in range(len(headers)):
                if line_index == 0 or (col in wrap and line_index < len(cell_lines[col])):
                    if cell_colors and (logical_index, col) in cell_colors:
                        physical_colors[(physical_index, col)] = cell_colors[(logical_index, col)]
                    if (logical_index, col) in bold:
                        physical_bold.add((physical_index, col))
                    prefix_counts = wrapped_prefixes[logical_index].get(col)
                    if prefix_counts and line_index < len(prefix_counts):
                        count, prefix_color = prefix_counts[line_index]
                        if count > 0:
                            physical_prefix_colors[(physical_index, col)] = (
                                count,
                                prefix_color,
                            )

    def format_row(cells, align_right, row_index):
        parts = []
        for i, cell in enumerate(cells):
            text = str(cell)
            stripped = text.lstrip(" ")
            leading_spaces = text[: len(text) - len(stripped)]
            color = COLOR_TABLE_HEADER if row_index < 0 else physical_colors.get((row_index, i))
            is_bold = row_index >= 0 and (row_index, i) in physical_bold
            prefix_style = physical_prefix_colors.get((row_index, i))
            if color is None and prefix_style and not is_bold:
                prefix_count, prefix_color = prefix_style
                prefix_count = max(0, min(prefix_count, len(stripped)))
                if use_color and prefix_count > 0:
                    styled = (
                        f"{prefix_color}{stripped[:prefix_count]}{ANSI_RESET}"
                        f"{stripped[prefix_count:]}"
                    )
                else:
                    styled = stripped
            else:
                styled = _styled(stripped, color, bold=is_bold, use_color=use_color)
            shown = leading_spaces + styled
            padding = widths[i] - len(text)
            if i in right and align_right:
                parts.append(" " * padding + shown)
            else:
                parts.append(shown + " " * padding)
        return " | ".join(parts)

    border = "-+-".join("-" * width for width in widths)
    print(border)
    print(format_row(headers, False, -1))
    print(border)
    physical_data_count = len(physical_rows) - footer_rows
    for index, row in enumerate(physical_rows[:physical_data_count]):
        print(format_row(row, True, index))
    if footer_rows:
        print(border)
        for index, row in enumerate(physical_rows[physical_data_count:], start=physical_data_count):
            print(format_row(row, True, index))
    print(border)
    return len(border)


def print_summary(
    year,
    trades,
    sales_entries,
    history,
    attribution,
    securities_total,
    tax_corrections,
    estimated_tax,
    total_realized=None,
    use_color=None,
    table_width=None,
):
    """Print the shared hierarchical summary for default and --securities output.

    The securities block has the booked tax corrections block to its right,
    separated by two tab stops after the securities text; the dividends
    block stays below the securities block with aligned sigma markers. The
    three aggregate rows (securities, booked tax corrections, dividends & AgE)
    show 'Σ = ' before their amount. `Dividenden & AgE (brutto)` is the sum of
    the gross dividend and AgE breakdown values; its `Dividenden` and `AgE`
    rows list each product's gross contribution in parentheses on the right
    (summed per product, largest first) and wrap within the summary width.
    Two separator lines precede the final loss-pot block. The hyphen lines
    extend at least to `table_width` (the visible width of the table printed
    above the summary).
    `total_realized` is accepted for backwards compatibility and ignored.
    """
    if use_color is None:
        use_color = _colors_enabled()
    security_breakdown = _security_breakdown(sales_entries)
    correction_breakdown = _tax_correction_breakdown(trades, year, attribution)
    dividend_breakdown = _dividend_breakdown(history)
    dividend_product_totals = _dividend_product_totals(history)
    paid_tax = total_paid_tax(history)
    final_guthaben = history[-1]["positive_balance"] if history else 0.0
    final_loss_pot = history[-1]["loss_pot"] if history else 0.0
    final_value = history[-1]["saldo"] if history else 0.0
    final_sign = display_sign(final_value)
    sale_color = EVENT_COLORS["Verkauf"]
    redemption_color = EVENT_COLORS["Tilgung"]
    dividend_color = EVENT_COLORS["Dividende"]
    age_color = EVENT_COLORS["AgE"]
    tax_color = EVENT_COLORS["Tax Corr"]
    estimate_color = EVENT_COLORS["Tax Corr est."]
    correction_colors = {
        "aus Verkäufen": sale_color,
        "aus Tilgungen": redemption_color,
        "aus Dividenden": dividend_color,
        "aus AgE": age_color,
        "gemischt": tax_color,
        "keine genaue Zuordnung möglich": tax_color,
    }

    def make_row(
        num_text,
        value,
        label,
        *,
        label_styled=None,
        sub=False,
        style="main",
        bold=False,
        color=None,
        sum_marker=False,
    ):
        return {
            "num_text": num_text,
            "marker": "Σ = " if sum_marker else "",
            "value": value,
            "label": label,
            "label_styled": label if label_styled is None else label_styled,
            "sub": sub,
            "style": style,
            "bold": bold,
            "color": color,
        }

    security_label = (
        f"Wertpapiere ({_colored('Verkäufe', sale_color, use_color)}/"
        f"{_colored('Tilgungen', redemption_color, use_color)})"
    )
    security_rows = [
        make_row(
            format_number(securities_total),
            securities_total,
            "Wertpapiere (Verkäufe/Tilgungen)",
            label_styled=security_label,
            sum_marker=True,
        )
    ]
    for category in SECURITY_CATEGORY_ORDER:
        if category in security_breakdown:
            value = security_breakdown[category]
            security_rows.append(
                make_row(format_number(value), value, category, sub=True, style="sub")
            )
    if not security_breakdown:
        security_rows.append(make_row("", None, "(keine Wertpapiere)", sub=True))

    tax_label = _colored("Steuerkorrekturen (Rückerstattungen)", tax_color, use_color)
    tax_rows = [
        make_row(
            format_number(tax_corrections),
            tax_corrections,
            "Steuerkorrekturen (Rückerstattungen)",
            label_styled=tax_label,
            sum_marker=True,
        )
    ]
    for category in TAX_CORRECTION_CATEGORY_ORDER:
        if category in correction_breakdown:
            value = correction_breakdown[category]
            label = _colored(category, correction_colors.get(category, tax_color), use_color)
            tax_rows.append(
                make_row(
                    format_number(value),
                    value,
                    category,
                    label_styled=label,
                    sub=True,
                    style="sub",
                )
            )
    if not correction_breakdown:
        tax_rows.append(make_row("", None, "(keine gebuchten Steuerkorrekturen)", sub=True))
    if abs(estimated_tax) > 1e-9:
        estimate_label = _colored(
            "Steuerkorrektur (geschätzt, noch nicht gebucht)", estimate_color, use_color
        )
        tax_rows.append(
            make_row(
                format_number(estimated_tax),
                estimated_tax,
                "Steuerkorrektur (geschätzt, noch nicht gebucht)",
                label_styled=estimate_label,
            )
        )

    dividend_label = _colored("Dividenden", dividend_color, use_color)
    age_label = _colored("AgE", age_color, use_color)
    dividend_total = sum(dividend_breakdown.values(), 0.0)
    dividend_total_row = make_row(
        format_number(dividend_total),
        dividend_total,
        "Dividenden & AgE (brutto)",
        label_styled=f"{dividend_label} & {age_label} (brutto)",
        sum_marker=True,
    )
    dividend_category_colors = {"Dividenden": dividend_color, "AgE": age_color}

    def wrap_product_items(items, available):
        """Pack product note items into lines of at most `available` characters."""
        lines = []
        current = ""
        for item in items:
            candidate = item if not current else f"{current}; {item}"
            if current and len(candidate) > available:
                lines.append(current + ";")
                current = item
            else:
                current = candidate
        if current:
            lines.append(current)
        return lines

    def make_dividend_rows(width=None, value_width=0):
        rows = [dividend_total_row]
        for category in ("Dividenden", "AgE"):
            if category not in dividend_breakdown:
                continue
            value = dividend_breakdown[category]
            styled = _colored(category, dividend_category_colors[category], use_color)
            products = sorted(
                dividend_product_totals.get(category, {}).items(),
                key=lambda item: (-item[1], item[0].casefold()),
            )
            if not products or width is None:
                rows.append(
                    make_row(
                        format_number(value),
                        value,
                        category,
                        label_styled=styled,
                        sub=True,
                        style="sub",
                    )
                )
                continue
            items = [f"{title} {format_number(amount)}" for title, amount in products]
            indent = " " * (2 + len(category) + 2)
            available = width - value_width - 3 - len(indent) - 1
            available = max(available, *(len(item) for item in items))
            lines = wrap_product_items(items, available)
            first_suffix = ")" if len(lines) == 1 else ""
            rows.append(
                make_row(
                    format_number(value),
                    value,
                    f"{category} ({lines[0]}{first_suffix}",
                    label_styled=f"{styled} ({lines[0]}{first_suffix}",
                    sub=True,
                    style="sub",
                )
            )
            for index, line in enumerate(lines[1:], start=1):
                suffix = ")" if index == len(lines) - 1 else ""
                continuation = f"{indent}{line}{suffix}"
                rows.append(
                    make_row("", None, continuation, label_styled=continuation, style="sub")
                )
        if not dividend_breakdown:
            rows.append(make_row("", None, "(keine Dividenden oder AgE)", sub=True))
        return rows

    dividend_rows = make_dividend_rows()

    topf_label = _styled(
        "Verlustausgleichstopf (vgl. Saldozeile Steuerreport)",
        COLOR_SUMMARY_POT,
        bold=True,
        use_color=use_color,
    )
    final_rows = [
        make_row(
            format_signed_cell(final_value),
            final_value,
            "Verlustausgleichstopf (vgl. Saldozeile Steuerreport)",
            label_styled=topf_label,
            bold=True,
        )
    ]
    if final_sign > 0:
        explanation = (
            'Positiv => versteuertes "Guthaben"; verrechenbar mit nachfolgenden '
            "Verlusten => Steuerrückerstattungen."
        )
    elif final_sign < 0:
        explanation = "Negativ => nachfolgende Gewinne sind bis zu diesem Betrag steuerfrei."
    else:
        explanation = "Ausgeglichen"
    final_rows.append(
        make_row(
            "",
            None,
            explanation,
            label_styled=_styled(explanation, COLOR_SUMMARY_POT, bold=True, use_color=use_color),
            sub=True,
        )
    )
    if display_sign(final_guthaben) > 0 and display_sign(final_loss_pot) > 0:
        split_note = (
            f"Aufschlüsselung: Guthaben {format_number(final_guthaben)} "
            f"− Verlusttopf (≈ TR-App) {format_number(final_loss_pot)} "
            "(noch nicht final ausgeglichen)"
        )
        final_rows.append(make_row("", None, split_note, label_styled=split_note, sub=True))
    if final_sign > 0:
        paid_label = _styled(
            "Gezahlte Gesamtsteuer auf Wertpapiere (vgl. Saldozeile Steuerreport)",
            COLOR_SUMMARY_TAX,
            bold=True,
            use_color=use_color,
        )
        final_rows.append(
            make_row(
                format_number(paid_tax),
                paid_tax,
                "Gezahlte Gesamtsteuer auf Wertpapiere (vgl. Saldozeile Steuerreport)",
                label_styled=paid_label,
                bold=True,
                color=COLOR_SUMMARY_TAX,
            )
        )
        tax_note = "inkl. einbehaltener ausl. Quellensteuer; geschätzte Korrekturen nicht abgezogen"
        final_rows.append(make_row("", None, tax_note, label_styled=tax_note, sub=True))

    def hierarchy_prefix(row):
        return "- " if row["sub"] else ""

    all_rows = security_rows + tax_rows + dividend_rows + final_rows
    marker_width = max((len(row["marker"]) for row in all_rows), default=len("Σ = "))

    def label_length(row):
        return len(hierarchy_prefix(row)) + len(row["label"])

    left_rows = security_rows + dividend_rows + final_rows
    left_num_width = max(
        (len(row["num_text"]) for row in left_rows if row["num_text"]),
        default=len("0,00"),
    )
    left_value_width = marker_width + left_num_width
    left_label_width = max(label_length(row) for row in security_rows)
    left_width = left_value_width + 3 + left_label_width
    base_dividend_label_width = max(left_label_width, *(label_length(row) for row in dividend_rows))

    right_num_width = max(
        (len(row["num_text"]) for row in tax_rows if row["num_text"]),
        default=len("0,00"),
    )
    right_value_width = marker_width + right_num_width
    right_label_width = max(label_length(row) for row in tax_rows)
    right_width = right_value_width + 3 + right_label_width

    content_width = max(
        left_width + SUMMARY_BLOCK_GAP + 3 + right_width,
        left_value_width + 3 + max(label_length(row) for row in final_rows),
        left_value_width + 3 + base_dividend_label_width,
    )
    total_width = max(content_width, table_width or 0)
    dividend_rows = make_dividend_rows(total_width, left_value_width)
    dividend_label_width = max(left_label_width, *(label_length(row) for row in dividend_rows))
    needed_width = left_value_width + 3 + dividend_label_width
    if needed_width > total_width:
        total_width = needed_width
        dividend_rows = make_dividend_rows(total_width, left_value_width)
        dividend_label_width = max(left_label_width, *(label_length(row) for row in dividend_rows))
    border = "-" * total_width

    def render_value(row, num_width):
        value_width = marker_width + num_width
        if row["value"] is None:
            return " " * value_width
        raw_value = row["marker"].ljust(marker_width) + row["num_text"].rjust(num_width)
        if row["color"]:
            color = row["color"]
        elif row["style"] == "sub":
            color = sign_color(row["value"], COLOR_MUTED_GREEN, COLOR_MUTED_RED)
        else:
            color = sign_color(row["value"])
        return _styled(raw_value, color, bold=row["bold"], use_color=use_color)

    def render_row(row, num_width, label_width):
        value_part = render_value(row, num_width)
        prefix = hierarchy_prefix(row)
        label_padding = " " * (label_width - label_length(row))
        label_part = prefix + row["label_styled"] + label_padding
        return f"{value_part} | {label_part}"

    def render_left(row):
        line = render_row(row, left_num_width, dividend_label_width)
        return line + " " * (total_width - left_value_width - 3 - dividend_label_width)

    def render_pair(left_row, right_row):
        if left_row is None:
            left_part = " " * left_width
        else:
            left_part = render_row(left_row, left_num_width, left_label_width)
        if right_row is None:
            return left_part + " " * (total_width - left_width)
        right_part = render_row(right_row, right_num_width, right_label_width)
        line = f"{left_part}{' ' * SUMMARY_BLOCK_GAP} | {right_part}"
        return line + " " * (total_width - left_width - SUMMARY_BLOCK_GAP - 3 - right_width)

    def render_final(row):
        return render_row(row, left_num_width, total_width - left_value_width - 3)

    print()
    print()
    print(format_heading("Gesamtrechnung", use_color=use_color))
    print(
        "Wertpapiere (realisiert) und Steuerkorrekturen oben; Dividenden & AgE "
        "(brutto, AgE aus Steuer geschätzt) darunter; unten der Jahresendstand "
        "(§ 93 Abs. 6 EStG, ohne Krypto)."
    )
    print(border)
    for index in range(max(len(security_rows), len(tax_rows))):
        left_row = security_rows[index] if index < len(security_rows) else None
        right_row = tax_rows[index] if index < len(tax_rows) else None
        print(render_pair(left_row, right_row))
    print(border)
    for row in dividend_rows:
        print(render_left(row))
    print(border)
    print(border)
    for row in final_rows:
        print(render_final(row))
    print(border)
