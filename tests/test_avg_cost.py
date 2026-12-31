import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import compute_avg_cost as cv  # noqa: E402

EXPECTED_COLUMN_LEGEND = [
    "Betrag - Gewinn/Verlust, Dividende/AgE brutto oder Korrekturbetrag",
    "Steuer - einbehaltene Steuer (positiv) oder Erstattung (negativ)",
    "T-Änderung - Änderung des Saldo gegenüber der vorherigen Zeile",
    "Guthaben - versteuerte Erträge, noch mit Verlusten verrechenbar",
    "V-Topf - offener Verlusttopf (noch nicht verrechnete Verluste)",
    "Saldo - Guthaben − V-Topf",
]
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(text):
    return ANSI_RE.sub("", text)


def make_event(
    side: str,
    *,
    isin: str,
    shares: float,
    price: float,
    fee: float = 0.0,
    dt: str = "2025-01-01T10:00:00.000+0000",
    instrument_type: str | None = None,
):
    """Build a minimal TR-like event with net cash totals.

    Buys: -(price*shares + fee); Sells: price*shares - fee (fees reduce proceeds).
    """

    subtitle = "Kauforder" if side == "buy" else "Verkaufsorder"
    total = -(price * shares + fee) if side == "buy" else price * shares - fee

    # Build a minimal event matching TR structure that our parser expects
    # Use German number format (comma as decimal separator)
    def fmt(val):
        return f"{val:.2f}".replace(".", ",")

    transaction_rows = [
        {"title": "Aktien", "detail": {"text": str(shares), "displayValue": {"text": str(shares)}}},
        {
            "title": "Aktienkurs",
            "detail": {"text": fmt(price), "displayValue": {"text": fmt(price)}},
        },
        {
            "title": "Summe",
            "detail": {"text": fmt(price * shares), "displayValue": {"text": fmt(price * shares)}},
        },
    ]
    inner_payload = {"sections": [{"type": "table", "data": transaction_rows}]}

    overview = [
        {
            "title": "Transaktion",
            "detail": {"action": {"payload": inner_payload}, "text": f"{shares} × {fmt(price)}"},
        },
        {"title": "Gebühr", "detail": {"text": fmt(fee), "displayValue": {"text": fmt(fee)}}},
        {"title": "Summe", "detail": {"text": fmt(total), "displayValue": {"text": fmt(total)}}},
    ]

    if instrument_type:
        overview[0]["instrumentType"] = instrument_type

    event = {
        "id": "dummy",
        "timestamp": dt,
        "title": "TEST",
        "subtitle": subtitle,
        "status": "EXECUTED",
        "amount": {"currency": "EUR", "value": total, "fractionDigits": 2},
        "action": {"type": "timelineDetail", "payload": "dummy"},
        "details": {
            "sections": [
                {"type": "header", "title": "header", "action": {"payload": isin}},
                {"type": "table", "title": "Übersicht", "data": overview},
            ]
        },
    }
    return event


def parse(ev: Any) -> dict[str, Any] | None:
    return cv.parse_trade_event(ev)


def parse_ok(ev: Any) -> dict[str, Any]:
    result = cv.parse_trade_event(ev)
    assert result is not None
    return result


def test_parse_basic_buy_sell(anonymized_test_data):
    events = anonymized_test_data["events"]
    buy = parse_ok(events["trade_buy"])
    sell = parse_ok(events["trade_sell"])
    assert buy["side"] == "buy"
    assert sell["side"] == "sell"
    assert buy["isin"] == "XX0000000101"
    assert sell["isin"] == "XX0000000101"
    assert abs(buy["fee"] - 0.20) < 1e-6
    assert abs(buy["total"] - 25.20) < 1e-6
    assert abs(sell["fee"] - 0.20) < 1e-6
    assert abs(sell["total"] - 17.80) < 1e-6  # net after fee
    assert abs(sell["gross_total"] - 18.00) < 1e-6  # nested gross proceeds


def test_parse_normalizes_special_whitespace_in_titles():
    sell = make_event(
        "sell",
        isin="US0000000014",
        shares=10,
        price=12,
        fee=0,
        dt="2026-01-02T10:00:00.000+0000",
    )
    sell["title"] = "Long  1\u00a0234,567\u202f€\tÄnderung"
    correction = make_tax_correction_event(5.5, "2026-01-15T10:00:00.000+0000")
    correction["title"] = "Steuer\u2009korrektur\u00a0Muster"
    dividend = make_dividend_event(title="Muster\u00a0Dividende\u3000ä")
    assert parse_ok(sell)["title"] == "Long  1 234,567 € Änderung"
    assert parse_ok(correction)["title"] == "Steuer korrektur Muster"
    assert parse_ok(dividend)["title"] == "Muster Dividende ä"


def test_avg_cost_profit():
    trades = [
        parse_ok(make_event("buy", isin="US0000000001", shares=10, price=100, fee=0)),
        parse_ok(
            make_event(
                "sell",
                isin="US0000000001",
                shares=4,
                price=150,
                fee=0,
                dt="2025-03-01T00:00:00.000+0000",
            )
        ),
    ]
    realized, per_sale, warnings = cv.avg_realized(trades, year=2025)
    assert not warnings
    # average cost stays 100 → cost basis 4*100=400, profit 200
    assert abs(realized - 200.0) < 1e-6
    assert len(per_sale) == 1


def test_single_pot_and_derivatives():
    stock_sell = parse_ok(
        make_event(
            "sell",
            isin="US0000000002",
            shares=1,
            price=50,
            fee=0,
            dt="2025-04-01T00:00:00.000+0000",
        )
    )
    stock_buy = parse_ok(
        make_event(
            "buy", isin="US0000000002", shares=1, price=30, fee=0, dt="2025-03-01T00:00:00.000+0000"
        )
    )
    deriv_buy = parse_ok(
        make_event(
            "buy",
            isin="DE000DERIV01",
            shares=2,
            price=10,
            fee=0,
            dt="2025-03-02T00:00:00.000+0000",
            instrument_type="derivative",
        )
    )
    deriv_sell = parse_ok(
        make_event(
            "sell",
            isin="DE000DERIV01",
            shares=2,
            price=15,
            fee=0,
            dt="2025-04-02T00:00:00.000+0000",
            instrument_type="derivative",
        )
    )
    trades = [stock_buy, stock_sell, deriv_buy, deriv_sell]
    realized, _, warnings = cv.avg_realized(trades, year=2025)
    assert not warnings  # one common pot is intentional; no non-stock warning
    # single pot: profit 20 + 10 = 30 regardless of instrument_type
    assert abs(realized - 30.0) < 1e-6


def test_warning_on_inventory_shortage():
    buy = parse_ok(make_event("buy", isin="US0000000003", shares=1, price=10, fee=0))
    sell = parse_ok(
        make_event(
            "sell",
            isin="US0000000003",
            shares=2,
            price=12,
            fee=0,
            dt="2025-05-01T00:00:00.000+0000",
        )
    )
    _, per_sale, warnings = cv.avg_realized([buy, sell], year=2025)
    assert any("1,0000 Stück" in warning for warning in warnings)
    assert len(per_sale) == 1


def test_avg_cost_multiple_buys():
    """Average cost method pools lots; cost basis uses weighted average."""
    trades = [
        parse_ok(
            make_event(
                "buy",
                isin="US0000000004",
                shares=10,
                price=100,
                fee=0,
                dt="2025-01-01T00:00:00.000+0000",
            )
        ),
        parse_ok(
            make_event(
                "buy",
                isin="US0000000004",
                shares=5,
                price=120,
                fee=0,
                dt="2025-02-01T00:00:00.000+0000",
            )
        ),
        parse_ok(
            make_event(
                "sell",
                isin="US0000000004",
                shares=12,
                price=150,
                fee=0,
                dt="2025-03-01T00:00:00.000+0000",
            )
        ),
    ]
    realized, per_sale, warnings = cv.avg_realized(trades, year=2025)
    assert not warnings
    # avg cost = (10*100 + 5*120) / 15 = 106.666..., cost basis 12*avg = 1280
    # Proceeds: 12*150 = 1800, profit 520
    assert abs(realized - 520.0) < 1e-6
    assert len(per_sale) == 1
    assert abs(per_sale[0]["cost_basis"] - 1280.0) < 1e-6


def test_realized_loss_negative():
    """Losses stay negative with average cost."""
    trades = [
        parse_ok(make_event("buy", isin="US0000000005", shares=10, price=100, fee=0)),
        parse_ok(
            make_event(
                "sell",
                isin="US0000000005",
                shares=10,
                price=80,
                fee=0,
                dt="2025-03-01T00:00:00.000+0000",
            )
        ),
    ]
    realized, per_sale, warnings = cv.avg_realized(trades, year=2025)
    assert not warnings
    # cost basis 10*100=1000, proceeds 10*80=800 → loss -200
    assert abs(realized - (-200.0)) < 1e-6
    assert len(per_sale) == 1
    assert per_sale[0]["profit"] < 0


def test_year_filtering():
    """Test that only sales in the target year are counted."""
    trades = [
        parse_ok(
            make_event(
                "buy",
                isin="US0000000006",
                shares=10,
                price=100,
                fee=0,
                dt="2024-01-01T00:00:00.000+0000",
            )
        ),
        parse_ok(
            make_event(
                "sell",
                isin="US0000000006",
                shares=5,
                price=160,
                fee=0,
                dt="2024-12-01T00:00:00.000+0000",
            )
        ),
        parse_ok(
            make_event(
                "sell",
                isin="US0000000006",
                shares=3,
                price=150,
                fee=0,
                dt="2025-03-01T00:00:00.000+0000",
            )
        ),
    ]
    # Calculate for 2025 only
    realized, per_sale, warnings = cv.avg_realized(trades, year=2025)
    assert not warnings
    # 2024 sale consumed 5 shares from inventory (not counted in 2025 profit)
    # 2025 sale: 3 @ 150 = 450, cost basis 3 @ 100 = 300 → profit 150
    assert abs(realized - 150.0) < 1e-6
    assert len(per_sale) == 1  # only 2025 sale


def test_partial_consumption_avg_cost():
    """Average cost remains unchanged until new buys; partial sells reduce quantity and cost proportionally."""
    trades = [
        parse_ok(
            make_event(
                "buy",
                isin="US0000000007",
                shares=10,
                price=100,
                fee=0,
                dt="2025-01-01T00:00:00.000+0000",
            )
        ),
        parse_ok(
            make_event(
                "sell",
                isin="US0000000007",
                shares=3,
                price=150,
                fee=0,
                dt="2025-02-01T00:00:00.000+0000",
            )
        ),
        parse_ok(
            make_event(
                "sell",
                isin="US0000000007",
                shares=5,
                price=140,
                fee=0,
                dt="2025-03-01T00:00:00.000+0000",
            )
        ),
    ]
    realized, per_sale, warnings = cv.avg_realized(trades, year=2025)
    assert not warnings
    # First sale: 3 @ 150 - 3 @ 100 = 150 profit
    # Second sale: 5 @ 140 - 5 @ 100 = 200 profit
    assert abs(realized - 350.0) < 1e-6
    assert len(per_sale) == 2
    assert abs(per_sale[0]["profit"] - 150.0) < 1e-6
    assert abs(per_sale[1]["profit"] - 200.0) < 1e-6


def test_fees_in_cost_basis():
    """Fees are ignored for cost/proceeds (Austrian private capital assets)."""
    trades = [
        parse_ok(
            make_event(
                "buy",
                isin="US0000000008",
                shares=10,
                price=100,
                fee=5,
                dt="2025-01-01T00:00:00.000+0000",
            )
        ),
        parse_ok(
            make_event(
                "sell",
                isin="US0000000008",
                shares=10,
                price=150,
                fee=3,
                dt="2025-02-01T00:00:00.000+0000",
            )
        ),
    ]
    realized, per_sale, warnings = cv.avg_realized(trades, year=2025)
    assert not warnings
    # Buy cost excludes fee: 10*100 = 1000
    # Sell proceeds exclude fee: 10*150 = 1500
    # Profit: 500
    assert abs(realized - 500.0) < 1e-6
    assert len(per_sale) == 1


def test_multiple_isins_separate_pools():
    """Average cost tracking stays per ISIN but results aggregate into one pot."""
    trades = [
        parse_ok(
            make_event(
                "buy",
                isin="US0000000009",
                shares=10,
                price=100,
                fee=0,
                dt="2025-01-01T00:00:00.000+0000",
            )
        ),
        parse_ok(
            make_event(
                "buy",
                isin="US0000000010",
                shares=10,
                price=50,
                fee=0,
                dt="2025-01-02T00:00:00.000+0000",
            )
        ),
        parse_ok(
            make_event(
                "sell",
                isin="US0000000009",
                shares=5,
                price=150,
                fee=0,
                dt="2025-02-01T00:00:00.000+0000",
            )
        ),
        parse_ok(
            make_event(
                "sell",
                isin="US0000000010",
                shares=5,
                price=80,
                fee=0,
                dt="2025-02-02T00:00:00.000+0000",
            )
        ),
    ]
    realized, per_sale, warnings = cv.avg_realized(trades, year=2025)
    assert not warnings
    # ISIN 009 profit 250, ISIN 010 profit 150, total 400
    assert abs(realized - 400.0) < 1e-6
    assert len(per_sale) == 2


def test_fractional_shares():
    """Test that fractional shares are handled correctly (common with TR savings plans)."""
    trades = [
        parse_ok(
            make_event(
                "buy",
                isin="US0000000011",
                shares=10.5,
                price=100,
                fee=0,
                dt="2025-01-01T00:00:00.000+0000",
            )
        ),
        parse_ok(
            make_event(
                "sell",
                isin="US0000000011",
                shares=3.7,
                price=150,
                fee=0,
                dt="2025-02-01T00:00:00.000+0000",
            )
        ),
    ]
    realized, per_sale, warnings = cv.avg_realized(trades, year=2025)
    assert not warnings
    # Cost basis: 3.7 * 100 = 370
    # Proceeds: 3.7 * 150 = 555
    # Profit: 555 - 370 = 185
    assert abs(realized - 185.0) < 1e-6
    assert len(per_sale) == 1
    assert abs(per_sale[0]["cost_basis"] - 370.0) < 1e-6


def test_parse_shares_german_and_english_formats():
    """A leading zero with three decimals is a decimal, not a thousands value."""
    cases = [
        ("0.641", 0.641),
        ("0,641", 0.641),
        ("0.012345", 0.012345),
        ("42.000000", 42.0),
        ("1.000", 1000.0),
    ]
    for text, expected in cases:
        value = cv.parse_shares(text)
        assert value is not None
        assert abs(value - expected) < 1e-9


def test_cancelled_expired_rejected_and_deleted_orders_ignored():
    cases = [
        ("TRADING_ORDER_CANCELLED", "Limit Sell Order gelöscht", None),
        ("TRADING_ORDER_EXPIRED", "Limit Sell Order abgelaufen", None),
        ("TRADING_ORDER_REJECTED", "Verkaufsorder abgelehnt", None),
        (None, "Limit Sell Order gelöscht", None),
    ]
    for event_type, subtitle, status in cases:
        ev = make_event("sell", isin="US0000000012", shares=10, price=100)
        ev["subtitle"] = subtitle
        ev["status"] = status
        if event_type:
            ev["eventType"] = event_type
        assert parse(ev) is None


def test_savings_plan_and_saveback_buys(anonymized_test_data):
    events = anonymized_test_data["events"]
    sp_event = events["savings_plan"]
    sp = parse_ok(sp_event)
    sp_gross = cv.extract_gross_total(sp_event["details"]["sections"])
    assert sp_gross is not None
    assert abs(sp_gross - 29.98) < 1e-6
    assert sp["side"] == "buy"
    assert sp["isin"] == "XX0000000102"
    assert abs(sp["shares"] - 4.123456) < 1e-6
    assert abs(sp["price"] - 7.27) < 1e-6
    assert abs(sp["total"] - 30.00) < 1e-6

    sb = parse_ok(events["saveback"])
    assert sb["side"] == "buy"
    assert sb["isin"] == "XX0000000102"
    assert abs(sb["shares"] - 0.5) < 1e-6
    assert abs(sb["total"] - 1.00) < 1e-6


def test_savings_plan_fallback_reads_nested_transaction_table(anonymized_test_data):
    ev = json.loads(json.dumps(anonymized_test_data["events"]["savings_plan"]))
    del ev["details"]["sections"][1]["data"][3]["detail"]["text"]
    sp = parse_ok(ev)
    assert sp["side"] == "buy"
    assert sp["isin"] == "XX0000000102"
    assert abs(sp["shares"] - 4.123456) < 1e-6
    assert abs(sp["price"] - 7.27) < 1e-6
    assert abs(sp["total"] - 29.98) < 1e-6


def test_tilgung_uses_certificate_isin_and_gross_proceeds(anonymized_test_data):
    ev = anonymized_test_data["events"]["tilgung"]
    t = parse_ok(ev)
    assert t["side"] == "sell"
    assert t["redemption"] is True
    assert t["isin"] == "XX0000000104"
    assert abs(t["shares"] - 12.0) < 1e-6
    assert abs(t["total"] - 7.50) < 1e-6


def test_tax_correction_included_in_total(anonymized_test_data):
    ev = anonymized_test_data["events"]["tax_correction"]
    t = parse_ok(ev)
    assert t["side"] == "tax"
    realized, per_sale, warnings = cv.avg_realized([t], year=2026)
    assert not warnings
    assert per_sale == []
    assert abs(realized - 42.50) < 1e-6
    realized, _, _, tax_corrections = cv.avg_realized_detailed([t], year=2026)
    assert abs(realized - 42.50) < 1e-6
    assert abs(tax_corrections - 42.50) < 1e-6
    realized, entries, _, tax_corrections = cv.avg_realized_detailed(
        [t], year=2026, include_tax_entries=True
    )
    assert abs(realized - 42.50) < 1e-6
    assert abs(tax_corrections - 42.50) < 1e-6
    assert len(entries) == 1
    assert entries[0]["kind"] == "tax"
    assert abs(entries[0]["profit"] - 42.50) < 1e-6


def test_tiny_sell_uses_nested_gross_proceeds():
    buy = parse_ok(
        make_event(
            "buy",
            isin="US0000000013",
            shares=10,
            price=10,
            fee=0,
            dt="2025-01-01T00:00:00.000+0000",
        )
    )
    sell = parse_ok(
        make_event(
            "sell",
            isin="US0000000013",
            shares=10,
            price=0.001,
            fee=1,
            dt="2025-02-01T00:00:00.000+0000",
        )
    )
    assert abs(sell["total"] + 0.99) < 1e-6
    realized, per_sale, warnings = cv.avg_realized([buy, sell], year=2025)
    assert not warnings
    assert abs(per_sale[0]["proceeds"] - 0.01) < 1e-6
    assert abs(realized - (0.01 - 100.0)) < 1e-6


def test_cli_list_output_aligned_and_includes_tax(tmp_path):
    buy = make_event(
        "buy", isin="US0000000014", shares=10, price=10, fee=0, dt="2026-01-01T00:00:00.000+0000"
    )
    sell = make_event(
        "sell", isin="US0000000014", shares=10, price=12, fee=0, dt="2026-02-01T00:00:00.000+0000"
    )
    sell["title"] = "Musterzertifikat 12,50 $"
    tax = {
        "timestamp": "2026-03-01T10:00:00.000+0000",
        "title": "Steuerkorrektur",
        "eventType": "SSP_TAX_CORRECTION",
        "amount": {"currency": "EUR", "value": 5.50, "fractionDigits": 2},
    }
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([buy, sell, tax]), encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--list",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=tmp_path,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "\x1b[" in result.stdout
    out = strip_ansi(result.stdout)
    table_lines = [line for line in out.splitlines() if line.count("|") == 8]
    assert len(table_lines) == 5  # header + init + sale + tax correction + total
    pipe_positions = [{i for i, char in enumerate(line) if char == "|"} for line in table_lines]
    assert all(positions == pipe_positions[0] for positions in pipe_positions)
    assert "Ereignis" in table_lines[0]
    assert "Produkt / Beschreibung" in table_lines[0]
    assert "Steuer" in table_lines[0]
    assert "T-Änderung" in table_lines[0]
    assert "Guthaben" in table_lines[0]
    assert "V-Topf" in table_lines[0]
    assert "Saldo" in table_lines[0]
    assert "€" not in table_lines[0]
    assert "(" not in table_lines[0]
    init_cells = [cell.strip() for cell in table_lines[1].split("|")]
    assert init_cells == [
        "2026-01-01",
        "VT-Reset",
        "Jahresstart: V-Topf auf 0 gesetzt",
        "-",
        "-",
        "-",
        "0,00",
        "0,00",
        "0,00",
    ]
    assert "Kauf" not in out
    sale_line = next(line for line in table_lines if line.startswith("2026-02-01"))
    sale_cells = [cell.strip() for cell in sale_line.split("|")]
    assert sale_cells[1] == "Verkauf"
    assert sale_cells[2] == "Musterzertifikat 12,50 $, 10 Stk. (US0000000014)"
    assert sale_cells[3:] == ["+20,00", "0", "+20,00", "20,00", "0,00", "+20,00"]
    correction_line = next(line for line in table_lines if line.startswith("2026-03-01"))
    correction_cells = [cell.strip() for cell in correction_line.split("|")]
    assert correction_cells[1] == "Tax Corr"
    assert correction_cells[2] == "keine genaue Zuordnung möglich"
    assert correction_cells[3:] == ["+5,50", "-5,50", "-", "20,00", "0,00", "+20,00"]
    total_line = table_lines[-1]
    total_cells = [cell.strip() for cell in total_line.split("|")]
    assert total_cells == [
        "",
        "Gesamt",
        "Wertpapiere",
        "+20,00",
        "0",
        "-",
        "20,00",
        "0,00",
        "+20,00",
    ]
    lines = out.splitlines()
    assert lines[0] == ""
    assert lines[1] == "Topfrelevante Buchungen 2026:"
    assert "(" not in lines[1]
    assert lines[2:8] == EXPECTED_COLUMN_LEGEND
    assert lines[8] == ""
    assert lines[9].startswith("---") and "+" in lines[9]
    total_index = lines.index(total_line)
    assert lines[total_index + 1].startswith("---")
    assert lines[total_index + 2] == ""
    assert lines[total_index + 3] == ""
    assert lines[total_index + 4] == "Gesamtrechnung"
    assert "Gesamtrechnung:" not in out
    assert sum(line.startswith("---") and "+" in line for line in lines) == 4
    assert "Musterzertifikat 12,50 $, 10 Stk. (US0000000014)" in out  # product label stays original
    assert "+20,00" in out
    assert "Σ =  20,00 | Wertpapiere (Verkäufe/Tilgungen)" in out
    assert "20,00 | - Derivate/Zertifikate" in out
    assert "Σ = 5,50 | Steuerkorrekturen (Rückerstattungen)" in out
    assert "5,50 | - keine genaue Zuordnung möglich" in out
    assert "Σ =   0,00 | Dividenden & AgE (brutto)" in out
    assert "Gesamt (Verlustausgleich)" not in out
    assert "+20,00 | Verlustausgleichstopf" in out
    assert "0,00 | Gezahlte Gesamtsteuer auf Wertpapiere" in out
    summary = out[out.index("Gesamtrechnung") :]
    summary_lines = summary.splitlines()
    assert "€" not in summary
    assert "" not in summary_lines
    border_lines = [line for line in summary_lines if line and set(line) == {"-"}]
    assert len(border_lines) == 5
    assert len({len(line) for line in border_lines}) == 1
    summary_rows = [line for line in summary_lines if "|" in line]
    assert summary_rows
    assert all(line.count("|") in (1, 2, 3) for line in summary_rows)
    assert all(not line.startswith("|") and not line.endswith("|") for line in summary_rows)
    assert all(len(line) == len(border_lines[0]) for line in summary_rows)
    assert len(border_lines[0]) >= len(lines[9])
    security_line = next(
        line for line in summary_rows if "Wertpapiere (Verkäufe/Tilgungen)" in line
    )
    dividend_line = next(line for line in summary_rows if "Dividenden & AgE (brutto)" in line)
    assert "Steuerkorrekturen (Rückerstattungen)" in security_line
    assert security_line.index("Σ") == dividend_line.index("Σ")
    securities_label = "Wertpapiere (Verkäufe/Tilgungen)"
    securities_text_end = security_line.index(securities_label) + len(securities_label)
    block_pipe = security_line.index("|", securities_text_end)
    assert block_pipe - securities_text_end == 17  # 16 spaces gap plus one before '|'
    assert re.findall(r"Σ = +([-+]?\d[\d.,]*)", "\n".join(summary_rows)) == [
        "20,00",
        "5,50",
        "0,00",
    ]
    assert "CSV gespeichert:" not in out
    assert not (tmp_path / "CSV").exists()

    default_result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=tmp_path,
        check=False,
    )
    assert default_result.returncode == 0, default_result.stderr
    assert "\x1b[" in default_result.stdout
    assert strip_ansi(default_result.stdout) == out
    assert not (tmp_path / "CSV").exists()


def test_summary_hyphen_lines_match_table_width_and_block_gap(tmp_path, monkeypatch, capsys):
    buy = make_event(
        "buy",
        isin="US0000000015",
        shares=10,
        price=10,
        dt="2026-01-01T10:00:00.000+0000",
    )
    sell = make_event(
        "sell",
        isin="US0000000015",
        shares=10,
        price=12,
        dt="2026-02-01T10:00:00.000+0000",
    )
    sell["title"] = "Sehr langes Musterzertifikat mit langem Namen"
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([buy, sell]), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--list",
        ],
    )
    cv.main()
    out = strip_ansi(capsys.readouterr().out)
    lines = out.splitlines()
    summary_index = lines.index("Gesamtrechnung")
    table_border = lines[9]
    summary_lines = lines[summary_index:]
    border_lines = [line for line in summary_lines if line and set(line) == {"-"}]
    assert border_lines
    assert len({len(line) for line in border_lines}) == 1
    assert len(border_lines[0]) == len(table_border)
    security_line = next(
        line for line in summary_lines if "Wertpapiere (Verkäufe/Tilgungen)" in line
    )
    label = "Wertpapiere (Verkäufe/Tilgungen)"
    text_end = security_line.index(label) + len(label)
    block_pipe = security_line.index("|", text_end)
    assert block_pipe - text_end == 17  # 16 spaces gap plus one before '|'


def test_print_table_wraps_long_descriptions_into_continuation_rows(capsys):
    assert cv.WRAP_CONTINUATION_INDENT == 4
    headers = [
        "Datum",
        "Ereignis",
        "Produkt / Beschreibung",
        "Betrag",
        "Steuer",
        "T-Änderung",
        "Guthaben",
        "V-Topf",
        "Saldo",
    ]
    descriptions = [
        "Verkäufe vom 10.01. und 11.01.; AgE: SYNTHETISCHER FONDS (Acc), 17.12.",
        "Verkäufe vom 12.05.; Dividenden: Muster Alpha, Muster Beta, Muster Gamma",
        "Musterfonds mit sehr langem Namen und zusaetzlicher Beschreibung",
    ]
    rows = [
        [
            f"2026-01-0{index + 1}",
            "Steuerkorrektur",
            description,
            "+1,00",
            "-1,00",
            "-",
            "0,00",
            "0,00",
            "0,00",
        ]
        for index, description in enumerate(descriptions)
    ]
    width = cv.print_table(
        headers,
        rows,
        right_align={3, 4, 5, 6, 7, 8},
        use_color=False,
        wrap_columns={2: cv.MAX_DESCRIPTION_WIDTH},
    )
    lines = capsys.readouterr().out.splitlines()
    assert width == len(lines[0])
    assert all(len(line) == width for line in lines)
    assert len(lines) == 10  # top border, header, border, 3 rows x 2 lines, bottom border
    content = [line.split("|") for line in lines[3:-1]]

    first = [cell.strip() for cell in content[0]]
    first_cont = [cell.strip() for cell in content[1]]
    assert first[0] == "2026-01-01"
    assert first[1] == "Steuerkorrektur"
    assert first[2] == "Verkäufe vom 10.01. und 11.01.;"
    assert first[3:] == ["+1,00", "-1,00", "-", "0,00", "0,00", "0,00"]
    assert first_cont[0] == ""
    assert first_cont[1] == ""
    assert first_cont[2] == "AgE: SYNTHETISCHER FONDS (Acc), 17.12."
    assert content[1][2].startswith(" " * (1 + cv.WRAP_CONTINUATION_INDENT) + first_cont[2])
    assert first_cont[3:] == [""] * 6

    second = [cell.strip() for cell in content[2]]
    second_cont = [cell.strip() for cell in content[3]]
    assert second[2] == "Verkäufe vom 12.05.;"
    assert second_cont[2] == "Divs: Muster Alpha, Muster Beta, Muster Gamma"
    assert content[3][2].startswith(" " * (1 + cv.WRAP_CONTINUATION_INDENT) + second_cont[2])
    assert second_cont[0] == ""
    assert second_cont[1] == ""
    assert second_cont[3:] == [""] * 6

    third = [cell.strip() for cell in content[4]]
    third_cont = [cell.strip() for cell in content[5]]
    assert third[2] == "Musterfonds mit sehr langem Namen und zusaetzlicher"
    assert third_cont[2] == "Beschreibung"
    assert content[5][2].startswith(" " * (1 + cv.WRAP_CONTINUATION_INDENT) + third_cont[2])
    assert third_cont[0] == ""
    assert third_cont[1] == ""
    assert third_cont[3:] == [""] * 6


def test_print_table_shortens_dividends_only_on_continuation_rows(capsys):
    short = "Verkäufe vom 12.05.; Dividenden: Alpha"
    long = "Verkäufe vom 12.05.; Dividenden: Muster Alpha, Muster Beta, Muster Gamma"
    cv.print_table(
        ["Produkt / Beschreibung"],
        [["Kurz"], [short], [long]],
        use_color=False,
        wrap_columns={0: cv.MAX_DESCRIPTION_WIDTH},
    )
    lines = capsys.readouterr().out.splitlines()
    assert lines[4].strip() == short
    assert "Divs:" not in lines[4]
    assert lines[5].strip() == "Verkäufe vom 12.05.;"
    assert lines[6].startswith(" " * cv.WRAP_CONTINUATION_INDENT + "Divs: ")
    assert lines[6].strip() == "Divs: Muster Alpha, Muster Beta, Muster Gamma"


def test_print_table_colors_only_a_prefix_across_wrapped_lines(capsys):
    color = cv.COLOR_EVENT_DIVIDEND
    title = "A" * 70
    description = f"{title}, 10 Stk. * 1,00 € = 10,00 €"
    cv.print_table(
        ["Produkt / Beschreibung"],
        [[description]],
        cell_prefix_colors={(0, 0): (len(title), color)},
        use_color=True,
        wrap_columns={0: cv.MAX_DESCRIPTION_WIDTH},
    )
    lines = capsys.readouterr().out.splitlines()
    first = lines[3]
    assert first == f"{color}{'A' * 60}{cv.ANSI_RESET}"
    second = lines[4]
    assert second.startswith(
        " " * cv.WRAP_CONTINUATION_INDENT
        + f"{color}{'A' * 10}{cv.ANSI_RESET}, 10 Stk. * 1,00 € = 10,00 €"
    )
    assert color not in second.split(cv.ANSI_RESET, 1)[1]


def test_print_table_aligns_titles_after_divs_line(capsys):
    description = (
        "Verkäufe vom 12.05.; Dividenden: Alpha Company, Beta Company, Gamma Company, Delta Company"
    )
    cv.print_table(
        ["Produkt / Beschreibung"],
        [[description]],
        use_color=False,
        wrap_columns={0: cv.MAX_DESCRIPTION_WIDTH},
    )
    lines = capsys.readouterr().out.splitlines()
    divs_line = lines[4]
    fourth_line = lines[5]
    assert divs_line.startswith(
        " " * cv.WRAP_CONTINUATION_INDENT + "Divs: Alpha Company, Beta Company, Gamma Company,"
    )
    assert fourth_line.startswith(
        " " * (cv.WRAP_CONTINUATION_INDENT + len("Divs: ")) + "Delta Company"
    )
    assert fourth_line.index("Delta Company") == divs_line.index("Alpha Company")


def test_print_table_aligns_titles_after_age_line(capsys):
    description = (
        "Verkäufe vom 12.05.; AgE: Musterfirma mit sehr langem Namen fuer den Test, Zweitfirma"
    )
    cv.print_table(
        ["Produkt / Beschreibung"],
        [[description]],
        use_color=False,
        wrap_columns={0: cv.MAX_DESCRIPTION_WIDTH},
    )
    lines = capsys.readouterr().out.splitlines()
    age_line = lines[4]
    second_title_line = lines[5]
    assert age_line.startswith(
        " " * cv.WRAP_CONTINUATION_INDENT + "AgE: Musterfirma mit sehr langem Namen fuer den Test,"
    )
    assert second_title_line.startswith(
        " " * (cv.WRAP_CONTINUATION_INDENT + len("AgE: ")) + "Zweitfirma"
    )
    assert second_title_line.index("Zweitfirma") == age_line.index("Musterfirma mit")


def test_print_table_wrapping_preserves_colors_bold_and_footer(capsys):
    headers = [
        "Datum",
        "Ereignis",
        "Produkt / Beschreibung",
        "Betrag",
        "Steuer",
        "T-Änderung",
        "Guthaben",
        "V-Topf",
        "Saldo",
    ]
    color = cv.COLOR_EVENT_DIVIDEND
    rows = [
        [
            "2026-01-01",
            "Dividende",
            "X" * 60,
            "+1,00",
            "0",
            "+1,00",
            "1,00",
            "0,00",
            "+1,00",
        ],
        [
            "2026-01-02",
            "Dividende",
            "Y" * 61,
            "+2,00",
            "0",
            "+2,00",
            "3,00",
            "0,00",
            "+3,00",
        ],
        ["", "Gesamt", "Wertpapiere", "+3,00", "0", "-", "3,00", "0,00", "+3,00"],
    ]
    cv.print_table(
        headers,
        rows,
        right_align={3, 4, 5, 6, 7, 8},
        cell_colors={(0, 2): color, (1, 2): color},
        bold_cells={(1, 8), (2, 3)},
        footer_rows=1,
        use_color=True,
        wrap_columns={2: cv.MAX_DESCRIPTION_WIDTH},
    )
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 9
    assert lines[6].startswith("---")
    exact = [cell.strip() for cell in lines[3].split("|")]
    assert exact[2] == f"{color}{'X' * 60}{cv.ANSI_RESET}"
    wrapped = [cell.strip() for cell in lines[4].split("|")]
    assert wrapped[2] == f"{color}{'Y' * 60}{cv.ANSI_RESET}"
    assert wrapped[8] == f"{cv.ANSI_BOLD}+3,00{cv.ANSI_RESET}"
    continuation = [cell.strip() for cell in lines[5].split("|")]
    assert continuation[0] == ""
    assert continuation[1] == ""
    assert continuation[2] == f"{color}Y{cv.ANSI_RESET}"
    raw_continuation = lines[5].split("|")[2]
    assert raw_continuation.startswith(
        " " * (1 + cv.WRAP_CONTINUATION_INDENT) + f"{color}Y{cv.ANSI_RESET}"
    )
    assert continuation[3:] == [""] * 6
    footer = [cell.strip() for cell in lines[7].split("|")]
    assert footer[1] == "Gesamt"
    assert footer[3] == f"{cv.ANSI_BOLD}+3,00{cv.ANSI_RESET}"


def test_loss_pot_history_is_chronological():
    buy = parse_ok(
        make_event(
            "buy",
            isin="US0000000030",
            shares=10,
            price=100,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    sell = parse_ok(
        make_event(
            "sell",
            isin="US0000000030",
            shares=10,
            price=90,
            dt="2026-01-02T10:00:00.000+0000",
        )
    )
    div1 = parse_ok(make_dividend_event(dt="2026-02-01T10:00:00.000+0000"))
    buy_gain = parse_ok(
        make_event(
            "buy",
            isin="US0000000031",
            shares=1,
            price=100,
            dt="2026-02-02T10:00:00.000+0000",
        )
    )
    sell_gain = parse_ok(
        make_event(
            "sell",
            isin="US0000000031",
            shares=1,
            price=300,
            dt="2026-03-01T10:00:00.000+0000",
        )
    )
    div2 = parse_ok(make_dividend_event(dt="2026-04-01T10:00:00.000+0000"))
    buy_loss = parse_ok(
        make_event(
            "buy",
            isin="US0000000032",
            shares=1,
            price=100,
            dt="2026-05-01T10:00:00.000+0000",
        )
    )
    sell_loss = parse_ok(
        make_event(
            "sell",
            isin="US0000000032",
            shares=1,
            price=50,
            dt="2026-05-02T10:00:00.000+0000",
        )
    )
    history = cv.build_loss_pot_history(
        [buy, sell, div1, buy_gain, sell_gain, div2, buy_loss, sell_loss], year=2026
    )
    assert [row["kind"] for row in history] == ["sale", "dividend", "sale", "dividend", "sale"]
    assert abs(history[0]["display_pot"] - 100.0) < 1e-6
    assert abs(history[1]["pot_effect"] + 10.0) < 1e-6
    assert abs(history[1]["display_pot"] - 90.0) < 1e-6
    assert abs(history[2]["pot_effect"] + 90.0) < 1e-6
    assert history[2]["pot_emptied"] is True
    assert abs(history[2]["loss_pot"]) < 1e-6
    assert abs(history[2]["positive_balance"] - 110.0) < 1e-6
    assert abs(history[2]["display_pot"] - 110.0) < 1e-6
    assert abs(history[3]["pot_effect"]) < 1e-6
    assert abs(history[3]["display_pot"] - 120.0) < 1e-6
    assert abs(history[4]["pot_effect"] - 50.0) < 1e-6
    assert history[4]["pot_emptied"] is False
    assert abs(history[4]["display_pot"] - 50.0) < 1e-6
    assert abs(history[4]["positive_balance"] - 120.0) < 1e-6
    assert abs(history[4]["saldo"] - 70.0) < 1e-6
    assert abs(history[4]["saldo_change"] + 50.0) < 1e-6


def test_tax_correction_consumes_only_previously_taxed_income():
    buy_gain = parse_ok(
        make_event(
            "buy",
            isin="US0000000040",
            shares=1,
            price=100,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    sell_gain_ev = make_event(
        "sell",
        isin="US0000000040",
        shares=1,
        price=200,
        dt="2026-01-02T10:00:00.000+0000",
    )
    sell_gain_ev["details"]["sections"][1]["data"].append(
        {"title": "Steuer", "detail": {"text": "27,50 €"}}
    )
    sell_gain = parse_ok(sell_gain_ev)
    buy_loss = parse_ok(
        make_event(
            "buy",
            isin="US0000000041",
            shares=5,
            price=100,
            dt="2026-01-03T10:00:00.000+0000",
        )
    )
    sell_loss = parse_ok(
        make_event(
            "sell",
            isin="US0000000041",
            shares=5,
            price=50,
            dt="2026-01-04T10:00:00.000+0000",
        )
    )
    correction = parse_ok(make_tax_correction_event(27.50, "2026-01-05T10:00:00.000+0000"))
    trades = [buy_gain, sell_gain, buy_loss, sell_loss, correction]
    history = cv.build_loss_pot_history(trades, year=2026)
    assert len(history) == 3
    assert abs(history[0]["positive_balance"] - 100.0) < 1e-6
    assert abs(history[1]["loss_pot"] - 250.0) < 1e-6
    assert history[2]["kind"] == "tax"
    assert abs(history[2]["pot_effect"] + 100.0) < 1e-6
    assert abs(history[2]["pot_consumed"] - 100.0) < 1e-6
    assert abs(history[2]["loss_pot"] - 150.0) < 1e-6
    assert abs(history[2]["positive_balance"]) < 1e-6
    assert abs(history[2]["display_pot"] - 150.0) < 1e-6


def test_tax_correction_for_already_offset_dividend_keeps_loss_pot():
    buy, sell = make_loss_pair()
    div = parse_ok(make_dividend_event())
    correction = parse_ok(make_tax_correction_event(1.25, "2026-02-02T10:00:00.000+0000"))
    history = cv.build_loss_pot_history([buy, sell, div, correction], year=2026)
    assert history[-1]["kind"] == "tax"
    assert abs(history[-1]["pot_effect"]) < 1e-6
    assert abs(history[-1]["pot_consumed"]) < 1e-6
    assert abs(history[-1]["loss_pot"] - 90.0) < 1e-6
    assert abs(history[-1]["display_pot"] - 90.0) < 1e-6


def test_partial_sale_tax_refund_consumes_loss_pot():
    buy_gain = parse_ok(
        make_event(
            "buy",
            isin="US0000000045",
            shares=1,
            price=100,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    sell_gain_ev = make_event(
        "sell",
        isin="US0000000045",
        shares=1,
        price=200,
        dt="2026-01-02T10:00:00.000+0000",
    )
    sell_gain_ev["details"]["sections"][1]["data"].append(
        {"title": "Steuer", "detail": {"text": "20,00 €"}}
    )
    sell_gain = parse_ok(sell_gain_ev)
    buy_loss = parse_ok(
        make_event(
            "buy",
            isin="US0000000046",
            shares=5,
            price=100,
            dt="2026-01-03T10:00:00.000+0000",
        )
    )
    sell_loss = parse_ok(
        make_event(
            "sell",
            isin="US0000000046",
            shares=5,
            price=50,
            dt="2026-01-04T10:00:00.000+0000",
        )
    )
    partial = parse_ok(make_tax_correction_event(8.0, "2026-01-05T10:00:00.000+0000"))
    trades = [buy_gain, sell_gain, buy_loss, sell_loss, partial]
    history = cv.build_loss_pot_history(trades, year=2026)
    assert history[-1]["kind"] == "tax"
    assert abs(history[-1]["pot_effect"] + 8.0 / 0.275) < 0.01
    assert abs(history[-1]["pot_consumed"] - round(8.0 / 0.275, 2)) < 0.01
    assert abs(history[-1]["loss_pot"] - (250.0 - round(8.0 / 0.275, 2))) < 0.01
    assert abs(history[-1]["positive_balance"] - (100.0 - round(8.0 / 0.275, 2))) < 0.01
    references = cv.tax_correction_references(trades, year=2026)
    assert references[id(partial)] == "Verkauf: TEST, US0000000045, 02.01."


def test_us_dividend_with_foreign_withholding_consumes_loss_pot():
    buy = parse_ok(
        make_event(
            "buy",
            isin="US0000000047",
            shares=10,
            price=10,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    sell = parse_ok(
        make_event(
            "sell",
            isin="US0000000047",
            shares=10,
            price=0.0,
            dt="2026-01-02T10:00:00.000+0000",
        )
    )
    dividend = parse_ok(
        make_dividend_event(
            isin="US0000000048",
            net=85.0,
            tax=15.0,
            dt="2026-02-01T10:00:00.000+0000",
        )
    )
    history = cv.build_loss_pot_history([buy, sell, dividend], year=2026)
    assert [row["kind"] for row in history] == ["sale", "dividend"]
    assert abs(history[1]["amount"] - 100.0) < 1e-6
    assert abs(history[1]["pot_effect"] + 100.0) < 1e-6
    assert abs(history[1]["loss_pot"]) < 1e-6
    assert history[1]["pot_emptied"] is True


def test_pending_tax_estimate_ignores_later_losses():
    buy = parse_ok(
        make_event(
            "buy",
            isin="US0000000050",
            shares=1,
            price=100,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    div = parse_ok(make_dividend_event(dt="2026-02-01T10:00:00.000+0000"))
    later_buy = parse_ok(
        make_event(
            "buy",
            isin="US0000000051",
            shares=2,
            price=100,
            dt="2026-02-02T10:00:00.000+0000",
        )
    )
    later_sell = parse_ok(
        make_event(
            "sell",
            isin="US0000000051",
            shares=2,
            price=50,
            dt="2026-03-01T10:00:00.000+0000",
        )
    )
    estimated, entries = cv.estimate_pending_tax_corrections(
        [buy, div, later_buy, later_sell], year=2026
    )
    assert estimated == 0.0
    assert entries == []


def test_cli_list_positive_balance_without_separator(tmp_path, monkeypatch, capsys):
    events = [
        make_event(
            "buy",
            isin="US0000000030",
            shares=10,
            price=100,
            dt="2026-01-01T10:00:00.000+0000",
        ),
        make_event(
            "sell",
            isin="US0000000030",
            shares=10,
            price=90,
            dt="2026-01-02T10:00:00.000+0000",
        ),
        make_dividend_event(dt="2026-02-01T10:00:00.000+0000"),
        make_event(
            "buy",
            isin="US0000000031",
            shares=1,
            price=100,
            dt="2026-02-02T10:00:00.000+0000",
        ),
        make_event(
            "sell",
            isin="US0000000031",
            shares=1,
            price=300,
            dt="2026-03-01T10:00:00.000+0000",
        ),
        make_dividend_event(dt="2026-04-01T10:00:00.000+0000"),
        make_event(
            "buy",
            isin="US0000000032",
            shares=1,
            price=100,
            dt="2026-05-01T10:00:00.000+0000",
        ),
        make_event(
            "sell",
            isin="US0000000032",
            shares=1,
            price=50,
            dt="2026-05-02T10:00:00.000+0000",
        ),
    ]
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps(events), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--list",
        ],
    )
    cv.main()
    out = strip_ansi(capsys.readouterr().out)
    lines = out.splitlines()
    assert "Verlustausgleichstopf geleert" not in out
    gain_line = next(line for line in lines if line.startswith("2026-03-01"))
    assert gain_line.split("|")[-1].strip() == "+110,00"
    div2_line = next(line for line in lines if line.startswith("2026-04-01"))
    assert div2_line.split("|")[-1].strip() == "+120,00"
    loss_line = next(line for line in lines if line.startswith("2026-05-02"))
    loss_cells = [cell.strip() for cell in loss_line.split("|")]
    assert loss_cells[6] == "120,00"
    assert loss_cells[7] == "50,00"
    assert loss_cells[8] == "+70,00"


def test_cli_list_colors_and_hierarchical_summary(tmp_path, monkeypatch, capsys):
    stock_buy = make_event(
        "buy",
        isin="US0000000060",
        shares=1,
        price=100,
        dt="2026-01-01T10:00:00.000+0000",
    )
    fund_buy = make_event(
        "buy",
        isin="IE000TEST060",
        shares=1,
        price=100,
        dt="2026-01-02T10:00:00.000+0000",
    )
    stock_sell_ev = make_event(
        "sell",
        isin="US0000000060",
        shares=1,
        price=200,
        dt="2026-02-01T10:00:00.000+0000",
        instrument_type="stock",
    )
    stock_sell_ev["details"]["sections"][1]["data"].append(
        {"title": "Steuer", "detail": {"text": "27,50 €"}}
    )
    fund_sell = make_event(
        "sell",
        isin="IE000TEST060",
        shares=1,
        price=80,
        dt="2026-03-01T10:00:00.000+0000",
        instrument_type="fund",
    )
    sale_correction = make_tax_correction_event(27.50, "2026-04-01T10:00:00.000+0000")
    dividend = make_dividend_event(
        isin="US0000000061",
        net=7.25,
        tax=2.75,
        dt="2026-05-01T10:00:00.000+0000",
        title="TESTDIV",
    )
    dividend_correction = make_tax_correction_event(1.25, "2026-05-02T10:00:00.000+0000")
    age = make_dividend_event(
        isin="IE000TEST061",
        net=0.0,
        tax=11.00,
        dt="2026-06-01T10:00:00.000+0000",
        title="TESTETF",
        event_type="SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT",
        subtitle="Ausschüttung / Ausschüttungsgleicher Ertrag",
    )
    age_correction = make_tax_correction_event(11.00, "2026-06-02T10:00:00.000+0000")
    events = [
        stock_buy,
        fund_buy,
        stock_sell_ev,
        fund_sell,
        sale_correction,
        dividend,
        dividend_correction,
        age,
        age_correction,
    ]
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps(events), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--list",
        ],
    )
    cv.main()
    out = capsys.readouterr().out
    lines = out.splitlines()

    assert lines[0] == ""
    assert lines[1] == (
        f"{cv.ANSI_BOLD}{cv.COLOR_TABLE_HEADER}Topfrelevante Buchungen 2026:{cv.ANSI_RESET}"
    )
    assert "(" not in lines[1]
    assert lines[2:8] == EXPECTED_COLUMN_LEGEND
    assert lines[8] == ""
    assert lines[9].startswith("---") and "+" in lines[9]
    event_header = next(line for line in lines if "Datum" in line and "Ereignis" in line)
    assert [cell.strip() for cell in event_header.split("|")] == [
        f"{cv.COLOR_TABLE_HEADER}{label}{cv.ANSI_RESET}"
        for label in (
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
    ]
    assert "Kauf" not in out
    init_line = next(line for line in lines if line.startswith("2026-01-01"))
    init_cells = [cell.strip() for cell in init_line.split("|")]
    assert init_cells == [
        "2026-01-01",
        "VT-Reset",
        "Jahresstart: V-Topf auf 0 gesetzt",
        "-",
        "-",
        "-",
        "0,00",
        "0,00",
        "0,00",
    ]
    assert "\x1b[" not in init_line
    sale_color = cv.COLOR_EVENT_SALE
    redemption_color = cv.COLOR_EVENT_REDEMPTION
    dividend_color = cv.COLOR_EVENT_DIVIDEND
    age_color = cv.COLOR_EVENT_AGE
    tax_color = cv.COLOR_EVENT_TAX
    stock_line = next(line for line in lines if line.startswith("2026-02-01"))
    assert stock_line.count(f"{cv.COLOR_GREEN}+100,00{cv.ANSI_RESET}") == 2
    assert stock_line.count(f"{cv.COLOR_MUTED_GREEN}+100,00{cv.ANSI_RESET}") == 1
    stock_cells = [cell.strip() for cell in stock_line.split("|")]
    assert stock_cells[1] == f"{sale_color}Verkauf{cv.ANSI_RESET}"
    assert stock_cells[2] == "TEST, 1 Stk. (US0000000060)"
    fund_line = next(line for line in lines if line.startswith("2026-03-01"))
    assert fund_line.count(f"{cv.COLOR_RED}-20,00{cv.ANSI_RESET}") == 1
    assert fund_line.count(f"{cv.COLOR_MUTED_RED}-20,00{cv.ANSI_RESET}") == 1
    assert f"{cv.COLOR_GREEN}100,00{cv.ANSI_RESET}" in fund_line
    assert f"{cv.COLOR_RED}20,00{cv.ANSI_RESET}" in fund_line
    assert f"{cv.COLOR_GREEN}+80,00{cv.ANSI_RESET}" in fund_line
    fund_cells = [cell.strip() for cell in fund_line.split("|")]
    assert fund_cells[1] == f"{sale_color}Verkauf{cv.ANSI_RESET}"
    assert fund_cells[2] == "TEST, 1 Stk. (IE000TEST060)"
    correction_line = next(line for line in lines if line.startswith("2026-04-01"))
    assert f"{cv.COLOR_GREEN}+27,50{cv.ANSI_RESET}" in correction_line
    assert f"{cv.COLOR_MUTED_GREEN}-27,50{cv.ANSI_RESET}" in correction_line
    assert f"{cv.COLOR_MUTED_RED}-80,00{cv.ANSI_RESET}" in correction_line
    correction_cells = [cell.strip() for cell in correction_line.split("|")]
    assert correction_cells[1] == f"{tax_color}Tax Corr{cv.ANSI_RESET}"
    assert correction_cells[2] == "Verkauf: TEST, US0000000060, 01.02."
    assert correction_cells[4] == f"{cv.COLOR_MUTED_GREEN}-27,50{cv.ANSI_RESET}"
    assert correction_cells[5] == f"{cv.COLOR_MUTED_RED}-80,00{cv.ANSI_RESET}"
    assert correction_cells[6:] == ["0,00", "0,00", "0,00"]
    dividend_correction_line = next(line for line in lines if line.startswith("2026-05-02"))
    dividend_correction_cells = [cell.strip() for cell in dividend_correction_line.split("|")]
    assert dividend_correction_cells[4] == f"{cv.COLOR_MUTED_GREEN}-1,25{cv.ANSI_RESET}"
    age_correction_line = next(line for line in lines if line.startswith("2026-06-02"))
    age_correction_cells = [cell.strip() for cell in age_correction_line.split("|")]
    assert age_correction_cells[4] == f"{cv.COLOR_MUTED_GREEN}-11,00{cv.ANSI_RESET}"
    dividend_line = next(line for line in lines if line.startswith("2026-05-01"))
    dividend_cells = [cell.strip() for cell in dividend_line.split("|")]
    assert dividend_cells[1] == f"{dividend_color}Dividende{cv.ANSI_RESET}"
    assert (
        dividend_cells[2] == f"{dividend_color}TESTDIV{cv.ANSI_RESET}, 10 Stk. * 1,00 € = 10,00 €"
    )
    assert dividend_cells[4] == "2,75"
    age_line = next(line for line in lines if line.startswith("2026-06-01"))
    age_cells = [cell.strip() for cell in age_line.split("|")]
    assert age_cells[1] == f"{age_color}AgE{cv.ANSI_RESET}"
    assert age_cells[2] == f"{age_color}TESTETF{cv.ANSI_RESET}"
    assert age_cells[3] == f"{age_color}40,00{cv.ANSI_RESET}"
    assert age_cells[4] == f"{cv.COLOR_RED}11,00{cv.ANSI_RESET}"

    assert (
        f"{cv.COLOR_GREEN}Σ =  80,00{cv.ANSI_RESET} | Wertpapiere ({sale_color}Verkäufe"
        f"{cv.ANSI_RESET}/{redemption_color}Tilgungen{cv.ANSI_RESET})" in out
    )
    assert f"{cv.COLOR_MUTED_RED}    -20,00{cv.ANSI_RESET} | - ETF/Fonds" in out
    assert f"{cv.COLOR_MUTED_GREEN}    100,00{cv.ANSI_RESET} | - Aktien" in out
    assert (
        f"{cv.COLOR_GREEN}Σ = 39,75{cv.ANSI_RESET} | "
        f"{tax_color}Steuerkorrekturen (Rückerstattungen){cv.ANSI_RESET}" in out
    )
    assert (
        f"{cv.COLOR_MUTED_GREEN}    27,50{cv.ANSI_RESET} | - "
        f"{sale_color}aus Verkäufen{cv.ANSI_RESET}" in out
    )
    assert (
        f"{cv.COLOR_MUTED_GREEN}     1,25{cv.ANSI_RESET} | - "
        f"{dividend_color}aus Dividenden{cv.ANSI_RESET}" in out
    )
    assert f"- {dividend_color}Dividenden{cv.ANSI_RESET} (TESTDIV 10,00)" in out
    assert f"- {age_color}AgE{cv.ANSI_RESET} (TESTETF 40,00)" in out
    assert (
        f"{cv.COLOR_MUTED_GREEN}    11,00{cv.ANSI_RESET} | - {age_color}aus AgE{cv.ANSI_RESET}"
        in out
    )
    assert (
        f"{cv.COLOR_GREEN}Σ =  50,00{cv.ANSI_RESET} | "
        f"{dividend_color}Dividenden{cv.ANSI_RESET} & {age_color}AgE{cv.ANSI_RESET} (brutto)" in out
    )
    assert (
        f"{cv.COLOR_MUTED_GREEN}     10,00{cv.ANSI_RESET} | - "
        f"{dividend_color}Dividenden{cv.ANSI_RESET}" in out
    )
    assert (
        f"{cv.COLOR_MUTED_GREEN}     40,00{cv.ANSI_RESET} | - {age_color}AgE{cv.ANSI_RESET}" in out
    )
    assert "Gesamt (Verlustausgleich)" not in out
    assert (
        f"{cv.ANSI_BOLD}      0,00{cv.ANSI_RESET} | "
        f"{cv.ANSI_BOLD}{cv.COLOR_SUMMARY_POT}Verlustausgleichstopf (vgl. Saldozeile Steuerreport)"
        f"{cv.ANSI_RESET}" in out
    )
    assert f"- {cv.ANSI_BOLD}{cv.COLOR_SUMMARY_POT}Ausgeglichen{cv.ANSI_RESET}" in out
    assert "Gezahlte Gesamtsteuer auf Wertpapiere (vgl. Saldozeile Steuerreport)" not in out
    topf_line = next(
        line for line in lines if "Verlustausgleichstopf (vgl. Saldozeile Steuerreport)" in line
    )
    topf_index = lines.index(topf_line)
    assert lines[topf_index - 1].startswith("---")
    assert lines[topf_index - 2].startswith("---")
    assert not lines[topf_index - 3].startswith("---")
    total_line = next(line for line in lines if "| Gesamt" in line and line.count("|") == 8)
    total_cells = [cell.strip() for cell in total_line.split("|")]
    assert total_cells[0] == ""
    assert total_cells[1] == "Gesamt"
    assert total_cells[2] == "Wertpapiere"
    assert total_cells[3] == f"{cv.ANSI_BOLD}{cv.COLOR_GREEN}+80,00{cv.ANSI_RESET}"
    assert total_cells[4] == f"{cv.ANSI_BOLD}{cv.COLOR_SUMMARY_TAX}1,50{cv.ANSI_RESET}"
    assert total_cells[5] == "-"
    assert total_cells[6] == f"{cv.ANSI_BOLD}0,00{cv.ANSI_RESET}"
    assert total_cells[7] == f"{cv.ANSI_BOLD}0,00{cv.ANSI_RESET}"
    assert total_cells[8] == f"{cv.ANSI_BOLD}0,00{cv.ANSI_RESET}"
    steuer_sum = 0.0
    for line in lines:
        if line[:4].isdigit() and line.count("|") == 8:
            tax_cell = re.sub(r"\x1b\[[0-9;]*m", "", line.split("|")[4]).strip()
            if tax_cell != "-":
                steuer_sum += float(tax_cell.replace(".", "").replace(",", "."))
    assert steuer_sum == 1.50
    total_index = lines.index(total_line)
    assert lines[total_index - 1].startswith("---")
    assert lines[total_index + 1].startswith("---")
    assert lines[total_index + 2] == ""
    assert lines[total_index + 3] == ""
    assert lines[total_index + 4] == (
        f"{cv.ANSI_BOLD}{cv.COLOR_TABLE_HEADER}Gesamtrechnung{cv.ANSI_RESET}"
    )
    assert "Gesamtrechnung:" not in re.sub(r"\x1b\[[0-9;]*m", "", out)
    last_event_cells = [cell.strip() for cell in lines[total_index - 2].split("|")]
    assert last_event_cells[8] == f"{cv.ANSI_BOLD}0,00{cv.ANSI_RESET}"

    summary_lines = out[out.index("Gesamtrechnung") :].split("\n\nWARNUNGEN:")[0].splitlines()
    visible_lines = [re.sub(r"\x1b\[[0-9;]*m", "", line) for line in summary_lines]
    assert "€" not in "\n".join(visible_lines)
    assert "" not in visible_lines
    border_lines = [line for line in visible_lines if line and set(line) == {"-"}]
    assert len(border_lines) == 5
    assert len({len(line) for line in border_lines}) == 1
    row_lines = [line for line in visible_lines if "|" in line]
    assert row_lines
    assert all(line.count("|") in (1, 2, 3) for line in row_lines)
    assert all(not line.startswith("|") and not line.endswith("|") for line in row_lines)
    assert all(len(line) == len(border_lines[0]) for line in row_lines)
    security_line = next(line for line in row_lines if "Wertpapiere (Verkäufe/Tilgungen)" in line)
    tax_line = next(line for line in row_lines if "Steuerkorrekturen (Rückerstattungen)" in line)
    dividend_line = next(line for line in row_lines if "Dividenden & AgE (brutto)" in line)
    assert security_line == tax_line
    assert security_line.index("Σ") == dividend_line.index("Σ")
    assert re.findall(r"Σ = +([-+]?\d[\d.,]*)", "\n".join(row_lines)) == [
        "80,00",
        "39,75",
        "50,00",
    ]

    list_summary = out[out.index("Gesamtrechnung") :].split("\n\nWARNUNGEN:")[0]
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--securities",
        ],
    )
    cv.main()
    normal_out = capsys.readouterr().out
    normal_summary = normal_out[normal_out.index("Gesamtrechnung") :].split("\n\nWARNUNGEN:")[0]

    def summary_content(text):
        # Border and trailing padding follow the table width before the summary.
        return ["---" if line.startswith("---") else line.rstrip() for line in text.splitlines()]

    assert summary_content(normal_summary) == summary_content(list_summary)
    assert "Details pro Verkauf/Tilgung:" in normal_out
    assert normal_out.index("Details pro Verkauf/Tilgung:") < normal_out.index("Gesamtrechnung")
    normal_lines = normal_out.splitlines()
    assert normal_lines[0] == ""
    assert normal_lines[1] == (
        f"{cv.ANSI_BOLD}{cv.COLOR_TABLE_HEADER}Realisierte Gewinne/Verluste 2026{cv.ANSI_RESET}"
    )
    assert normal_lines[2] == (
        f"{cv.ANSI_BOLD}{cv.COLOR_TABLE_HEADER}Details pro Verkauf/Tilgung:{cv.ANSI_RESET}"
    )
    assert normal_lines[3].startswith("---") and "+" in normal_lines[3]
    detail_header = next(line for line in normal_lines if "Datum" in line and "Ereignis" in line)
    assert [cell.strip() for cell in detail_header.split("|")] == [
        f"{cv.COLOR_TABLE_HEADER}{label}{cv.ANSI_RESET}"
        for label in (
            "Datum",
            "Ereignis",
            "Produkt / Beschreibung",
            "Stück",
            "Erlös",
            "Einstandskosten",
            "Gewinn / Verlust",
            "Steuer",
        )
    ]
    assert "Produkt / Beschreibung" in detail_header
    assert "Einstandskosten" in detail_header
    assert "Gewinn / Verlust" in detail_header
    assert "Steuer" in detail_header
    assert "PnL" not in detail_header
    assert "€" not in detail_header
    assert "(" not in detail_header
    stock_detail_line = next(
        line for line in normal_out.splitlines() if line.startswith("2026-02-01")
    )
    stock_detail_cells = [cell.strip() for cell in stock_detail_line.split("|")]
    assert stock_detail_cells[1] == f"{sale_color}Verkauf{cv.ANSI_RESET}"
    assert stock_detail_cells[2] == "TEST (US0000000060)"
    assert stock_detail_cells[5] == "100,00"
    assert stock_detail_cells[6] == f"{cv.COLOR_GREEN}+100,00{cv.ANSI_RESET}"
    assert stock_detail_cells[7] == "27,50"
    assert stock_detail_line.count(f"{cv.COLOR_GREEN}+100,00{cv.ANSI_RESET}") == 1


def test_summary_dividend_block_lists_product_amounts(tmp_path, monkeypatch, capsys):
    events = [
        make_event(
            "buy",
            isin="IE000TEST090",
            shares=1,
            price=100,
            dt="2026-01-01T10:00:00.000+0000",
        ),
        make_dividend_event(title="ALPHA", net=7.25, tax=2.75, dt="2026-02-01T10:00:00.000+0000"),
        make_dividend_event(title="ALPHA", net=3.63, tax=1.37, dt="2026-03-01T10:00:00.000+0000"),
        make_dividend_event(title="BETA", net=5.50, tax=2.00, dt="2026-04-01T10:00:00.000+0000"),
        make_dividend_event(title="GAMMA", net=2.20, tax=0.80, dt="2026-05-01T10:00:00.000+0000"),
        make_dividend_event(title="DELTA", net=1.50, tax=0.50, dt="2026-06-01T10:00:00.000+0000"),
        make_dividend_event(title="EPSILON", net=0.75, tax=0.25, dt="2026-07-01T10:00:00.000+0000"),
        make_dividend_event(title="ZETA", net=0.36, tax=0.14, dt="2026-08-01T10:00:00.000+0000"),
        make_dividend_event(
            title="LONG DIVIDEND NAME",
            net=0.07,
            tax=0.03,
            dt="2026-09-01T10:00:00.000+0000",
        ),
        make_dividend_event(
            title="GAMMA ETF",
            isin="IE000TEST090",
            net=0.0,
            tax=11.00,
            dt="2026-10-01T10:00:00.000+0000",
            event_type="SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT",
            subtitle="Ausschüttung / Ausschüttungsgleicher Ertrag",
        ),
    ]
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps(events), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--list",
        ],
    )
    cv.main()
    out = strip_ansi(capsys.readouterr().out)
    assert "Σ =  69,10 | Dividenden & AgE (brutto)" in out
    labels = re.sub(
        r"\s+",
        " ",
        " ".join(line.split("|", 1)[1] for line in out.splitlines() if "|" in line),
    )
    assert (
        "- Dividenden (ALPHA 15,00; BETA 7,50; GAMMA 3,00; DELTA 2,00; "
        "EPSILON 1,00; ZETA 0,50; LONG DIVIDEND NAME 0,10)" in labels
    )
    assert "- AgE (GAMMA ETF 40,00)" in labels
    summary = out[out.index("Gesamtrechnung") :]
    summary_lines = summary.splitlines()
    border_lines = [line for line in summary_lines if line and set(line) == {"-"}]
    assert border_lines
    first_border = summary_lines.index(border_lines[0])
    body_lines = [line for line in summary_lines[first_border:] if line]
    assert body_lines
    assert all(len(line) == len(border_lines[0]) for line in body_lines)


def test_dividend_product_totals_disambiguates_same_title_by_isin():
    first = parse_ok(
        make_dividend_event(
            title="SAME",
            isin="US0000000020",
            net=9.0,
            tax=1.0,
            dt="2026-02-01T10:00:00.000+0000",
        )
    )
    second = parse_ok(
        make_dividend_event(
            title="SAME",
            isin="US0000000021",
            net=4.5,
            tax=0.5,
            dt="2026-03-01T10:00:00.000+0000",
        )
    )
    history = cv.build_loss_pot_history([first, second], year=2026)
    assert cv._dividend_product_totals(history) == {
        "Dividenden": {
            "SAME (US0000000020)": 10.0,
            "SAME (US0000000021)": 5.0,
        },
        "AgE": {},
    }


def make_dividend_event(
    *,
    isin: str = "US0000000020",
    net: float = 7.25,
    tax: float = 2.75,
    dt: str = "2026-02-01T10:00:00.000+0000",
    title: str = "TESTDIV",
    event_type: str = "SSP_CORPORATE_ACTION_CASH",
    subtitle: str = "Bardividende",
    shares: float = 10.0,
    per_share: str | None = None,
):
    tax_text = f"{tax:.2f}".replace(".", ",")
    if event_type == "SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT":
        amount = {"currency": "EUR", "value": -tax, "fractionDigits": 2}
        rows = [{"title": "Steuer", "detail": {"text": f"-{tax_text} €"}}]
    else:
        amount = {"currency": "EUR", "value": net, "fractionDigits": 2}
        rows = [{"title": "Steuern", "detail": {"text": f"-{tax_text} €"}}]
        if per_share is None:
            per_share_value = max(0.0, net + tax) / shares
            per_share = f"{per_share_value:.2f}".replace(".", ",") + " €"
        rows.extend(
            [
                {"title": "Aktien", "detail": {"text": f"{shares:.6f}"}},
                {"title": "Dividende je Aktie", "detail": {"text": per_share}},
            ]
        )
    return {
        "id": "dummy-div",
        "timestamp": dt,
        "title": title,
        "subtitle": subtitle,
        "status": "EXECUTED",
        "eventType": event_type,
        "amount": amount,
        "details": {
            "sections": [
                {"type": "header", "title": "header", "action": {"payload": isin}},
                {"type": "table", "title": "Übersicht", "data": rows},
            ]
        },
    }


def make_tax_correction_event(amount: float, dt: str):
    return {
        "timestamp": dt,
        "title": "Steuerkorrektur",
        "eventType": "SSP_TAX_CORRECTION",
        "amount": {"currency": "EUR", "value": amount, "fractionDigits": 2},
    }


def make_loss_pair():
    buy = parse_ok(
        make_event(
            "buy",
            isin="US0000000020",
            shares=10,
            price=100,
            fee=0,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    sell = parse_ok(
        make_event(
            "sell",
            isin="US0000000020",
            shares=10,
            price=90,
            fee=0,
            dt="2026-01-02T10:00:00.000+0000",
        )
    )
    return buy, sell


def test_dividend_parse_and_pending_tax_estimate():
    buy, sell = make_loss_pair()
    div = parse_ok(make_dividend_event())
    assert div["side"] == "dividend"
    assert div["isin"] == "US0000000020"
    assert abs(div["tax"] - 2.75) < 1e-6
    trades = [buy, sell, div]
    realized, per_sale, warnings = cv.avg_realized(trades, year=2026)
    assert not warnings
    assert len(per_sale) == 1
    assert abs(realized - (-100.0)) < 1e-6
    estimated, entries = cv.estimate_pending_tax_corrections(trades, year=2026)
    assert abs(estimated - 1.25) < 1e-6
    assert len(entries) == 1
    assert entries[0]["kind"] == "tax_estimate"
    assert abs(entries[0]["profit"] - 1.25) < 1e-6


def test_parse_money_with_currency_reads_export_wording():
    cases = [
        ("2,20 €", 2.20, "€"),
        ("0,26 $", 0.26, "$"),
        ("10,00 NOK", 10.0, "NOK"),
        ("$ 0,26", 0.26, "$"),
    ]
    for text, expected_value, expected_currency in cases:
        value, currency = cv.parse_money_with_currency(text)
        assert value == pytest.approx(expected_value)
        assert currency == expected_currency
    assert cv.parse_money_with_currency(None) == (None, None)


@pytest.mark.parametrize(
    ("shares", "per_share", "expected"),
    [
        (10.0, "1,20 €", "10 Stk. * 1,20 € = 12,00 €"),
        (5.0, "0,26 $", "5 Stk. * 0,26 $ = 1,30 $"),
        (0.760167, "10,00 NOK", "0,760167 Stk. * 10,0 NOK = 7,6 NOK"),
        (2.0, "1,25 CHF", "2 Stk. * 1,25 CHF = 2,5 CHF"),
        (0.340251, "2,20 €", "0,340251 Stk. * 2,20 € = 0,75 €"),
        (1.0, "0,25 €", "1 Stk. * 0,25 € = 0,25 €"),
    ],
)
def test_dividend_description_includes_share_calculation(shares, per_share, expected):
    div = parse_ok(make_dividend_event(shares=shares, per_share=per_share))
    history = cv.build_loss_pot_history([div], 2026)
    assert history[0]["description"] == f"TESTDIV, {expected}"
    assert div["price_currency"] == per_share.split()[-1]


def _sale_description(title: str, *, shares: float = 10, isin: str = "US0000000030"):
    sell = make_event("sell", isin=isin, shares=shares, price=20, dt="2026-01-02T10:00:00.000+0000")
    sell["title"] = title
    parsed = parse_ok(sell)
    history = cv.build_loss_pot_history([parsed], 2026)
    return history[0]["description"]


def test_sale_description_adds_shares_before_isin_for_regular_sales():
    assert _sale_description("Musteraktie AG") == "Musteraktie AG, 10 Stk. (US0000000030)"
    assert _sale_description("TEST", shares=0.340251) == "TEST, 0,340251 Stk. (US0000000030)"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Long 1234 $", "Long 1234 $ (US0000000030)"),
        ("Short 1234 $", "Short 1234 $ (US0000000030)"),
        ("long 1234 $", "long 1234 $ (US0000000030)"),
        ("A" * 36, "A" * 36 + ", 10 Stk. (US0000000030)"),
        ("A" * 37, "A" * 37 + " (US0000000030)"),
    ],
)
def test_sale_description_skips_excluded_or_too_long_titles(title, expected):
    assert _sale_description(title) == expected


def test_redemption_description_has_no_shares():
    entry = {
        "kind": "redemption",
        "title": "Musterzertifikat",
        "isin": "US0000000030",
        "shares": 10,
    }
    assert cv.format_sale_description(entry) == "Musterzertifikat (US0000000030)"


def test_age_description_has_no_share_calculation():
    age = parse_ok(
        make_dividend_event(
            title="TESTETF",
            event_type="SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT",
            subtitle="Ausschüttung / Ausschüttungsgleicher Ertrag",
        )
    )
    assert age["shares"] is None
    assert age["price"] is None
    assert age["price_currency"] is None
    history = cv.build_loss_pot_history([age], 2026)
    assert history[0]["description"] == "TESTETF"


def test_anonymized_fixture_dividends_parse_and_estimate(anonymized_test_data):
    events = anonymized_test_data["events"]
    div = parse_ok(events["dividend"])
    assert div["side"] == "dividend"
    assert div["isin"] == "US0000000105"
    assert abs(div["net"] - 8.70) < 1e-6
    assert abs(div["tax"] - 3.30) < 1e-6
    assert abs(div["shares"] - 10.0) < 1e-9
    assert abs(div["price"] - 1.20) < 1e-9
    assert div["price_currency"] == "€"
    history = cv.build_loss_pot_history([div], 2026)
    assert history[0]["description"] == "Musterdividende AG, 10 Stk. * 1,20 € = 12,00 €"

    etf = parse_ok(events["dividend_equivalent"])
    assert etf["side"] == "dividend"
    assert etf["isin"] == "XX0000000106"
    assert etf["shares"] is None
    assert etf["price"] is None
    assert etf["price_currency"] is None
    assert etf["net"] == 0.0
    assert abs(etf["tax"] - 12.0) < 1e-6

    legacy = parse_ok(events["dividend_legacy"])
    assert legacy["side"] == "dividend"
    assert legacy["isin"] == "US0000000107"
    assert abs(legacy["net"] - 14.50) < 1e-6
    assert abs(legacy["tax"] - 5.50) < 1e-6

    loss_buy = parse_ok(
        make_event(
            "buy",
            isin="XX0000000199",
            shares=10,
            price=100,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    loss_sell = parse_ok(
        make_event(
            "sell",
            isin="XX0000000199",
            shares=10,
            price=90,
            dt="2026-01-02T10:00:00.000+0000",
        )
    )
    estimated, entries = cv.estimate_pending_tax_corrections(
        [loss_buy, loss_sell, div, etf, legacy], year=2026
    )
    assert abs(estimated - 16.00) < 1e-6
    assert len(entries) == 3
    assert abs(entries[0]["profit"] - 1.50) < 1e-6
    assert abs(entries[1]["profit"] - 12.0) < 1e-6
    assert abs(entries[2]["profit"] - 2.50) < 1e-6


def test_no_tax_estimate_when_pot_is_positive():
    buy = parse_ok(
        make_event(
            "buy",
            isin="US0000000020",
            shares=10,
            price=100,
            fee=0,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    sell = parse_ok(
        make_event(
            "sell",
            isin="US0000000020",
            shares=10,
            price=120,
            fee=0,
            dt="2026-01-02T10:00:00.000+0000",
        )
    )
    div = parse_ok(make_dividend_event())
    estimated, entries = cv.estimate_pending_tax_corrections([buy, sell, div], year=2026)
    assert estimated == 0.0
    assert entries == []


def test_booked_dividend_correction_consumes_loss_pot():
    buy = parse_ok(
        make_event(
            "buy",
            isin="US0000000020",
            shares=1,
            price=100,
            fee=0,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    sell = parse_ok(
        make_event(
            "sell",
            isin="US0000000020",
            shares=1,
            price=90,
            fee=0,
            dt="2026-01-02T10:00:00.000+0000",
        )
    )
    div1 = parse_ok(make_dividend_event(dt="2026-02-01T10:00:00.000+0000"))
    correction = parse_ok(make_tax_correction_event(1.25, "2026-02-02T10:00:00.000+0000"))
    div2 = parse_ok(make_dividend_event(dt="2026-03-01T10:00:00.000+0000"))
    estimated, entries = cv.estimate_pending_tax_corrections(
        [buy, sell, div1, correction, div2], year=2026
    )
    assert estimated == 0.0
    assert entries == []


def test_cancelled_tax_correction_is_ignored():
    event = make_tax_correction_event(42.5, "2026-02-02T10:00:00.000+0000")
    assert cv.parse_trade_event({**event, "status": "CANCELLED"}) is None
    assert cv.parse_trade_event({**event, "subtitle": "Steuerkorrektur storniert"}) is None
    assert parse_ok({**event, "status": "EXECUTED"})["side"] == "tax"


def test_tax_estimate_skips_booked_dividend_correction():
    buy, sell = make_loss_pair()
    div1 = parse_ok(make_dividend_event(dt="2026-02-01T10:00:00.000+0000"))
    correction = parse_ok(make_tax_correction_event(1.25, "2026-02-02T10:00:00.000+0000"))
    div2 = parse_ok(make_dividend_event(dt="2026-03-01T10:00:00.000+0000"))
    estimated, entries = cv.estimate_pending_tax_corrections(
        [buy, sell, div1, correction, div2], year=2026
    )
    assert abs(estimated - 1.25) < 1e-6
    assert len(entries) == 1
    assert str(entries[0]["date"]) == "2026-03-01"


def test_sale_tax_refund_does_not_hide_pending_dividend():
    buy, _ = make_loss_pair()
    sell_ev = make_event(
        "sell",
        isin="US0000000020",
        shares=10,
        price=90,
        fee=0,
        dt="2026-01-02T10:00:00.000+0000",
    )
    sell_ev["details"]["sections"][1]["data"].append(
        {"title": "Steuer", "detail": {"text": "20,00 €"}}
    )
    sell = parse_ok(sell_ev)
    assert abs(sell["tax"] - 20.0) < 1e-6
    div = parse_ok(make_dividend_event())
    correction = parse_ok(make_tax_correction_event(20.0, "2026-02-02T10:00:00.000+0000"))
    estimated, entries = cv.estimate_pending_tax_corrections(
        [buy, sell, div, correction], year=2026
    )
    assert abs(estimated - 1.25) < 1e-6
    assert len(entries) == 1


def test_dividend_equivalent_tax_estimate():
    buy, sell = make_loss_pair()
    etf = parse_ok(
        make_dividend_event(
            isin="IE000TEST001",
            net=0.0,
            tax=8.0,
            dt="2026-02-01T10:00:00.000+0000",
            title="TESTETF",
            event_type="SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT",
            subtitle="Ausschüttung / Ausschüttungsgleicher Ertrag",
        )
    )
    assert etf["side"] == "dividend"
    assert abs(etf["tax"] - 8.0) < 1e-6
    estimated, entries = cv.estimate_pending_tax_corrections([buy, sell, etf], year=2026)
    assert abs(estimated - 8.0) < 1e-6
    assert len(entries) == 1


def test_cli_creates_csv_folder_and_includes_estimated_tax(tmp_path):
    buy = make_event(
        "buy",
        isin="US0000000020",
        shares=10,
        price=100,
        fee=0,
        dt="2026-01-01T10:00:00.000+0000",
    )
    sell = make_event(
        "sell",
        isin="US0000000020",
        shares=10,
        price=90,
        fee=0,
        dt="2026-01-02T10:00:00.000+0000",
    )
    div = make_dividend_event()
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([buy, sell, div]), encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--csv",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=tmp_path,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    out = strip_ansi(result.stdout)
    assert "Topfrelevante Buchungen" in out
    estimate_line = next(
        line
        for line in out.splitlines()
        if line.startswith("2026-02-01") and "Tax Corr est." in line
    )
    estimate_cells = [cell.strip() for cell in estimate_line.split("|")]
    assert estimate_cells[1] == "Tax Corr est."
    assert estimate_cells[2] == "TESTDIV (US0000000020)"
    assert estimate_cells[3:] == ["+1,25", "-", "-", "0,00", "90,00", "-90,00"]
    assert "1,25 | Steuerkorrektur (geschätzt, noch nicht gebucht)" in out
    assert "Gesamt (Verlustausgleich)" not in out
    assert "-90,00 | Verlustausgleichstopf" in out
    assert "Gezahlte Gesamtsteuer auf Wertpapiere" not in out
    csv_path = tmp_path / "CSV" / "verlusttopf_2026.csv"
    assert csv_path.is_file()
    csv_text = csv_path.read_text(encoding="utf-8-sig")
    csv_lines = csv_text.splitlines()
    assert csv_lines[0] == (
        "Datum;Ereignis;Produkt / Beschreibung;Betrag;Steuer;T-Änderung;Guthaben;V-Topf;Saldo"
    )
    assert (
        "2026-01-02;Verkauf;TEST, 10 Stk. (US0000000020);-100,00;0;-100,00;0,00;100,00;-100,00"
        in csv_lines
    )
    estimate_csv = next(line for line in csv_lines if line.startswith("2026-02-01;TaxCorrEst;"))
    assert estimate_csv.split(";")[2] == "TESTDIV (US0000000020)"
    assert ";Tax Corr" not in csv_text
    assert "\x1b[" not in csv_text
    assert not (tmp_path / "verlusttopf_2026.csv").exists()

    details_result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--sec",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=tmp_path,
        check=False,
    )
    assert details_result.returncode == 0, details_result.stderr
    details_out = strip_ansi(details_result.stdout)
    assert "1,25 | Steuerkorrektur (geschätzt, noch nicht gebucht)" in details_out
    assert "Gesamt (Verlustausgleich)" not in details_out
    assert "-90,00 | Verlustausgleichstopf" in details_out
    assert "Gezahlte Gesamtsteuer auf Wertpapiere" not in details_out
    assert "Details pro Verkauf/Tilgung:" in details_out
    assert "VT-Reset" not in details_out
    detail_line = next(line for line in details_out.splitlines() if line.startswith("2026-01-02"))
    detail_cells = [cell.strip() for cell in detail_line.split("|")]
    assert detail_cells[1] == "Verkauf"
    assert detail_cells[2] == "TEST (US0000000020)"
    assert detail_cells[5] == "1000,00"
    assert detail_cells[6] == "-100,00"
    assert detail_cells[7] == "0"


def test_format_csv_link_returns_absolute_path_without_hyperlink(tmp_path):
    path = tmp_path / "CSV" / "verlusttopf 2026.csv"
    resolved = path.resolve()
    assert cv._format_csv_link(path, use_hyperlink=False) == str(resolved)


def test_format_csv_link_wraps_absolute_file_uri_in_osc8(tmp_path):
    path = tmp_path / "CSV" / "verlusttopf 2026.csv"
    resolved = path.resolve()
    link = cv._format_csv_link(path, use_hyperlink=True)
    assert link == f"\x1b]8;;{resolved.as_uri()}\x1b\\{resolved}\x1b]8;;\x1b\\"
    assert resolved.as_uri().startswith("file:///")
    assert "%20" in resolved.as_uri()


def test_csv_command_is_quiet_and_uses_taxcorr_event_names(tmp_path):
    buy = make_event(
        "buy",
        isin="US0000000020",
        shares=10,
        price=100,
        fee=0,
        dt="2026-01-01T10:00:00.000+0000",
    )
    sell = make_event(
        "sell",
        isin="US0000000020",
        shares=10,
        price=90,
        fee=0,
        dt="2026-01-02T10:00:00.000+0000",
    )
    correction = make_tax_correction_event(5.5, "2026-01-15T10:00:00.000+0000")
    dividend = make_dividend_event(dt="2026-02-01T10:00:00.000+0000")
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([buy, sell, correction, dividend]), encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "compute_avg_cost.py"),
            "csv",
            "--events",
            str(events_path),
            "-y",
            "2026",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=tmp_path,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    csv_path = tmp_path / "CSV" / "verlusttopf_2026.csv"
    assert result.stdout.splitlines() == [f"CSV gespeichert: {csv_path.resolve()}"]
    assert "Topfrelevante Buchungen" not in result.stdout
    assert "Gesamtrechnung" not in result.stdout
    assert "\x1b[" not in result.stdout
    assert csv_path.is_file()
    csv_text = csv_path.read_text(encoding="utf-8-sig")
    csv_lines = csv_text.splitlines()
    assert csv_lines[0] == (
        "Datum;Ereignis;Produkt / Beschreibung;Betrag;Steuer;T-Änderung;Guthaben;V-Topf;Saldo"
    )
    assert any(line.startswith("2026-01-15;TaxCorr;") for line in csv_lines)
    assert any(line.startswith("2026-02-01;TaxCorrEst;") for line in csv_lines)
    assert ";Tax Corr" not in csv_text
    assert "\x1b[" not in csv_text
    assert csv_lines[-1].startswith(";Gesamt;Wertpapiere;")


def test_csv_written_with_utf8_bom_and_normalized_title(tmp_path, monkeypatch, capsys):
    buy = make_event(
        "buy",
        isin="US0000000014",
        shares=10,
        price=100,
        fee=0,
        dt="2026-01-01T10:00:00.000+0000",
    )
    sell = make_event(
        "sell",
        isin="US0000000014",
        shares=10,
        price=90,
        fee=0,
        dt="2026-01-02T10:00:00.000+0000",
    )
    sell["title"] = "Long 1\u00a0234,567 € Änderung"
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([buy, sell]), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "csv",
            "--events",
            str(events_path),
            "-y",
            "2026",
        ],
    )
    cv.main()
    capsys.readouterr()
    csv_path = tmp_path / "CSV" / "verlusttopf_2026.csv"
    raw = csv_path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    csv_text = raw.decode("utf-8-sig")
    csv_lines = csv_text.splitlines()
    assert csv_lines[0] == (
        "Datum;Ereignis;Produkt / Beschreibung;Betrag;Steuer;T-Änderung;Guthaben;V-Topf;Saldo"
    )
    sell_line = next(line for line in csv_lines if line.startswith("2026-01-02;Verkauf;"))
    assert sell_line.split(";")[2] == "Long 1 234,567 € Änderung (US0000000014)"
    assert "\u00a0" not in csv_text
    assert "€" in csv_text
    assert "Änderung" in csv_text


def test_calc_and_csv_display_aliases_match(tmp_path, monkeypatch, capsys):
    buy = make_event(
        "buy",
        isin="US0000000014",
        shares=10,
        price=10,
        fee=0,
        dt="2026-01-01T10:00:00.000+0000",
    )
    sell = make_event(
        "sell",
        isin="US0000000014",
        shares=10,
        price=12,
        fee=0,
        dt="2026-02-01T10:00:00.000+0000",
    )
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([buy, sell]), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    outputs = []
    cases = [
        ["calc", "-c"],
        ["calc", "--csv"],
        ["calc", "-e"],
        ["calc", "--export"],
        ["csv", "-d"],
        ["csv", "-s"],
        ["csv", "--display"],
        ["csv", "--show"],
    ]
    for case in cases:
        csv_path = tmp_path / "CSV" / "verlusttopf_2026.csv"
        if csv_path.exists():
            csv_path.unlink()
        monkeypatch.setattr(
            sys,
            "argv",
            [str(ROOT / "compute_avg_cost.py"), *case, "--events", str(events_path), "-y", "2026"],
        )
        cv.main()
        out = capsys.readouterr().out
        assert "Topfrelevante Buchungen 2026:" in out
        assert "Gesamtrechnung" in out
        assert out.rstrip().endswith(f"CSV gespeichert: {csv_path.resolve()}")
        assert csv_path.is_file()
        outputs.append(out)
    assert len(set(outputs)) == 1


def test_csv_command_emits_osc8_link_in_tty(tmp_path, monkeypatch, capsys):
    event = make_event(
        "buy",
        isin="US0000000014",
        shares=10,
        price=10,
        fee=0,
        dt="2026-01-01T10:00:00.000+0000",
    )
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([event]), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [str(ROOT / "compute_avg_cost.py"), "csv", "--events", str(events_path), "-y", "2026"],
    )
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    cv.main()
    out = capsys.readouterr().out
    csv_path = tmp_path / "CSV" / "verlusttopf_2026.csv"
    resolved = csv_path.resolve()
    expected_link = f"\x1b]8;;{resolved.as_uri()}\x1b\\{resolved}\x1b]8;;\x1b\\"
    assert out.splitlines() == [f"CSV gespeichert: {expected_link}"]


def test_csv_command_suppresses_warnings_unless_displaying(tmp_path, monkeypatch, capsys):
    age = make_dividend_event(
        isin="IE000TEST080",
        net=0.0,
        tax=11.0,
        dt="2026-04-01T10:00:00.000+0000",
        title="TESTETF",
        event_type="SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT",
        subtitle="Ausschüttung / Ausschüttungsgleicher Ertrag",
    )
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([age]), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    base_argv = [
        str(ROOT / "compute_avg_cost.py"),
        "csv",
        "--events",
        str(events_path),
        "-y",
        "2026",
    ]
    monkeypatch.setattr(sys, "argv", base_argv)
    cv.main()
    out = capsys.readouterr().out
    csv_path = tmp_path / "CSV" / "verlusttopf_2026.csv"
    assert out.splitlines() == [f"CSV gespeichert: {csv_path.resolve()}"]
    assert csv_path.is_file()

    monkeypatch.setattr(sys, "argv", [*base_argv, "-d"])
    cv.main()
    out = capsys.readouterr().out
    assert "Topfrelevante Buchungen 2026:" in out
    assert "WARNUNGEN:" in out
    assert "Kein Bestand für TESTETF" in out


def test_calc_securities_with_csv_exports_event_table(tmp_path, monkeypatch, capsys):
    buy = make_event(
        "buy",
        isin="US0000000014",
        shares=10,
        price=10,
        fee=0,
        dt="2026-01-01T10:00:00.000+0000",
    )
    sell = make_event(
        "sell",
        isin="US0000000014",
        shares=10,
        price=12,
        fee=0,
        dt="2026-02-01T10:00:00.000+0000",
    )
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([buy, sell]), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "-y",
            "2026",
            "--securities",
            "-c",
        ],
    )
    cv.main()
    out = capsys.readouterr().out
    assert "Details pro Verkauf/Tilgung:" in out
    assert "Topfrelevante Buchungen" not in out
    csv_path = tmp_path / "CSV" / "verlusttopf_2026.csv"
    assert out.rstrip().endswith(f"CSV gespeichert: {csv_path.resolve()}")
    csv_text = csv_path.read_text(encoding="utf-8-sig")
    assert "2026-01-01;VT-Reset;Jahresstart: V-Topf auf 0 gesetzt" in csv_text
    assert "2026-02-01;Verkauf;TEST, 10 Stk. (US0000000014);+20,00" in csv_text


def test_csv_not_created_for_year_without_tr_data(tmp_path, monkeypatch, capsys):
    event = make_event(
        "buy",
        isin="US0000000014",
        shares=10,
        price=10,
        fee=0,
        dt="2026-01-01T10:00:00.000+0000",
    )
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([event]), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "csv",
            "--events",
            str(events_path),
            "-y",
            "2025",
        ],
    )
    cv.main()
    out = capsys.readouterr().out
    assert out.splitlines() == ["Keine TR-Daten für 2025: keine CSV erstellt."]
    assert not (tmp_path / "CSV").exists()

    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "calc",
            "-c",
            "--events",
            str(events_path),
            "-y",
            "2025",
        ],
    )
    cv.main()
    out = strip_ansi(capsys.readouterr().out)
    assert "Topfrelevante Buchungen 2025:" in out
    assert "Keine TR-Daten für 2025: keine CSV erstellt." in out
    assert not (tmp_path / "CSV").exists()


def test_csv_command_defaults_to_current_year(tmp_path):
    year = datetime.now().year
    event = make_event(
        "buy",
        isin="US0000000014",
        shares=10,
        price=10,
        fee=0,
        dt=f"{year}-01-15T10:00:00.000+0000",
    )
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([event]), encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "compute_avg_cost.py"),
            "csv",
            "--events",
            str(events_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=tmp_path,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    csv_path = tmp_path / "CSV" / f"verlusttopf_{year}.csv"
    assert result.stdout.splitlines() == [f"CSV gespeichert: {csv_path.resolve()}"]
    assert csv_path.is_file()


def test_tr_py_csv_command_forwards_subcommand(monkeypatch):
    import tr

    calls = []

    def fake_run(cmd, cwd, check):
        calls.append((cmd, cwd, check))
        return __import__("types").SimpleNamespace(returncode=0)

    monkeypatch.setattr(tr.subprocess, "run", fake_run)
    with pytest.raises(SystemExit) as exc:
        tr.main(["csv", "-y", "26", "-d"])
    assert exc.value.code == 0
    cmd, cwd, check = calls[0]
    assert cmd[:3] == [sys.executable, str(tr.ROOT / "compute_avg_cost.py"), "csv"]
    assert cmd[3:5] == ["--events", str(tr.ROOT / "tr_export" / "all_events.json")]
    assert cmd[5:] == ["-y", "26", "-d"]
    assert cwd == tr.ROOT
    assert check is False


def test_short_commands_use_project_local_pytr(tmp_path):
    import tr

    api: Any = __import__("types").SimpleNamespace()
    account: Any = __import__("types").SimpleNamespace()
    tr.configure_pytr_paths(api, account, root=tmp_path)
    assert tmp_path / ".pytr" == api.BASE_DIR
    assert tmp_path / ".pytr" / "credentials" == api.CREDENTIALS_FILE
    assert tmp_path / ".pytr" / "cookies.txt" == api.COOKIES_FILE
    assert tmp_path / ".pytr" == account.BASE_DIR
    assert tmp_path / ".pytr" / "credentials" == account.CREDENTIALS_FILE


def test_tax_estimate_capped_by_available_loss_pot():
    buy = parse_ok(
        make_event(
            "buy",
            isin="US0000000020",
            shares=10,
            price=100,
            fee=0,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    sell = parse_ok(
        make_event(
            "sell",
            isin="US0000000020",
            shares=10,
            price=99,
            fee=0,
            dt="2026-01-02T10:00:00.000+0000",
        )
    )
    etf = parse_ok(
        make_dividend_event(
            isin="IE000TEST001",
            net=0.0,
            tax=100.0,
            dt="2026-02-01T10:00:00.000+0000",
            title="TESTETF",
            event_type="SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT",
            subtitle="Ausschüttung / Ausschüttungsgleicher Ertrag",
        )
    )
    estimated, entries = cv.estimate_pending_tax_corrections([buy, sell, etf], year=2026)
    assert abs(estimated - 2.75) < 1e-6
    assert len(entries) == 1
    assert abs(entries[0]["profit"] - 2.75) < 1e-6


def test_partial_sale_tax_refund_does_not_hide_pending_dividend():
    buy, _ = make_loss_pair()
    sell_ev = make_event(
        "sell",
        isin="US0000000020",
        shares=10,
        price=90,
        fee=0,
        dt="2026-01-02T10:00:00.000+0000",
    )
    sell_ev["details"]["sections"][1]["data"].append(
        {"title": "Steuer", "detail": {"text": "20,00 €"}}
    )
    sell = parse_ok(sell_ev)
    div = parse_ok(make_dividend_event())
    partial = parse_ok(make_tax_correction_event(8.0, "2026-02-02T10:00:00.000+0000"))
    rest = parse_ok(make_tax_correction_event(12.0, "2026-02-03T10:00:00.000+0000"))
    estimated, entries = cv.estimate_pending_tax_corrections(
        [buy, sell, div, partial, rest], year=2026
    )
    assert abs(estimated - 1.25) < 1e-6
    assert len(entries) == 1


def test_age_cost_basis_increase_estimates_gross_income():
    buy = parse_ok(
        make_event(
            "buy",
            isin="IE000TEST001",
            shares=10,
            price=100,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    age = parse_ok(
        make_dividend_event(
            isin="IE000TEST001",
            net=0.0,
            tax=27.5,
            dt="2026-02-01T10:00:00.000+0000",
            title="TESTETF",
            event_type="SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT",
            subtitle="Ausschüttung / Ausschüttungsgleicher Ertrag",
        )
    )
    sell = parse_ok(
        make_event(
            "sell",
            isin="IE000TEST001",
            shares=10,
            price=150,
            dt="2026-03-01T10:00:00.000+0000",
        )
    )
    realized, per_sale, warnings = cv.avg_realized([buy, age, sell], year=2026)
    assert not warnings
    assert abs(per_sale[0]["cost_basis"] - 1100.0) < 1e-6
    assert abs(realized - 400.0) < 1e-6


def test_tax_correction_reference_links_booked_age_correction():
    buy = parse_ok(
        make_event(
            "buy",
            isin="IE000TEST001",
            shares=10,
            price=100,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    age = parse_ok(
        make_dividend_event(
            isin="IE000TEST001",
            net=0.0,
            tax=218.85,
            dt="2026-12-17T10:00:00.000+0000",
            title="TESTETF",
            event_type="SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT",
            subtitle="Ausschüttung / Ausschüttungsgleicher Ertrag",
        )
    )
    correction = parse_ok(make_tax_correction_event(198.60, "2026-12-18T10:00:00.000+0000"))
    _, entries, _, _ = cv.avg_realized_detailed(
        [buy, age, correction], year=2026, include_tax_entries=True
    )
    tax_entries = [entry for entry in entries if entry["kind"] == "tax"]
    assert len(tax_entries) == 1
    assert cv.entry_label(tax_entries[0]) == ("Steuerkorrektur (AgE: TESTETF, 17.12.)")


def test_shared_tax_attribution_keeps_display_and_estimate_consistent():
    buy, _ = make_loss_pair()
    sell_ev = make_event(
        "sell",
        isin="US0000000020",
        shares=10,
        price=90,
        fee=0,
        dt="2026-01-02T10:00:00.000+0000",
    )
    sell_ev["details"]["sections"][1]["data"].append(
        {"title": "Steuer", "detail": {"text": "100,00 €"}}
    )
    sell = parse_ok(sell_ev)
    div = parse_ok(make_dividend_event(dt="2026-02-01T10:00:00.000+0000"))
    correction = parse_ok(make_tax_correction_event(1.0, "2026-02-02T10:00:00.000+0000"))
    trades = [buy, sell, div, correction]

    refs = cv.tax_correction_references(trades, year=2026)
    assert refs[id(correction)] == "Dividende: TESTDIV, 01.02."
    estimated, entries = cv.estimate_pending_tax_corrections(trades, year=2026)
    assert estimated == 0.0
    assert entries == []


def test_tax_correction_references_sale_and_single_dividend():
    sell_ev = make_event(
        "sell",
        isin="US0000000020",
        shares=10,
        price=90,
        dt="2026-01-02T10:00:00.000+0000",
    )
    sell_ev["details"]["sections"][1]["data"].append(
        {"title": "Steuer", "detail": {"text": "20,00 €"}}
    )
    sell = parse_ok(sell_ev)
    sale_correction = parse_ok(make_tax_correction_event(20.0, "2026-02-02T10:00:00.000+0000"))
    refs = cv.tax_correction_references([sell, sale_correction], year=2026)
    assert refs[id(sale_correction)] == "Verkauf: TEST, US0000000020, 02.01."

    div = parse_ok(
        make_dividend_event(
            dt="2026-02-01T10:00:00.000+0000",
            title="TESTDIV",
        )
    )
    div_correction = parse_ok(make_tax_correction_event(1.25, "2026-02-02T10:00:00.000+0000"))
    refs = cv.tax_correction_references([div, div_correction], year=2026)
    assert refs[id(div_correction)] == "Dividende: TESTDIV, 01.02."


def test_tax_reference_label_dedupes_same_day_month_across_years():
    sales = [
        parse_ok(
            make_event(
                "sell",
                isin="US0000000020",
                shares=10,
                price=90,
                dt=f"{year}-01-02T10:00:00.000+0000",
            )
        )
        for year in (2026, 2025)
    ]
    assert cv._tax_reference_label(sales) == "Verkäufe vom 02.01."


def test_tax_correction_references_bundled_dividends_and_sales():
    div1 = parse_ok(make_dividend_event(title="Apple", dt="2026-02-01T10:00:00.000+0000"))
    div2 = parse_ok(make_dividend_event(title="Microsoft", dt="2026-03-01T10:00:00.000+0000"))
    div_correction = parse_ok(make_tax_correction_event(2.50, "2026-03-02T10:00:00.000+0000"))
    refs = cv.tax_correction_references([div1, div2, div_correction], year=2026)
    assert refs[id(div_correction)] == "Dividenden: Apple, Microsoft"

    sell1_ev = make_event(
        "sell",
        isin="US0000000020",
        shares=10,
        price=90,
        dt="2026-01-02T10:00:00.000+0000",
    )
    sell1_ev["details"]["sections"][1]["data"].append(
        {"title": "Steuer", "detail": {"text": "20,00 €"}}
    )
    sell2_ev = make_event(
        "sell",
        isin="US0000000021",
        shares=10,
        price=90,
        dt="2026-02-02T10:00:00.000+0000",
    )
    sell2_ev["details"]["sections"][1]["data"].append(
        {"title": "Steuer", "detail": {"text": "30,00 €"}}
    )
    sale_correction = parse_ok(make_tax_correction_event(50.0, "2026-03-02T10:00:00.000+0000"))
    refs = cv.tax_correction_references(
        [parse_ok(sell1_ev), parse_ok(sell2_ev), sale_correction], year=2026
    )
    assert refs[id(sale_correction)] == "Verkäufe vom 02.01. und 02.02."


def test_tax_correction_reference_omitted_when_not_clear():
    div = parse_ok(make_dividend_event(net=7.25, tax=2.75, dt="2026-05-01T10:00:00.000+0000"))
    correction = parse_ok(make_tax_correction_event(149.56, "2026-06-01T10:00:00.000+0000"))
    refs = cv.tax_correction_references([div, correction], year=2026)
    assert id(correction) not in refs
    assert (
        cv.entry_label({"kind": "tax", "reference": refs.get(id(correction))}) == "Steuerkorrektur"
    )


def test_tax_correction_reference_omitted_for_equal_candidates():
    div1 = parse_ok(make_dividend_event(title="Apple", dt="2026-02-01T10:00:00.000+0000"))
    div2 = parse_ok(make_dividend_event(title="Microsoft", dt="2026-03-01T10:00:00.000+0000"))
    div_correction = parse_ok(make_tax_correction_event(1.25, "2026-03-02T10:00:00.000+0000"))
    refs = cv.tax_correction_references([div1, div2, div_correction], year=2026)
    assert id(div_correction) not in refs

    sales = []
    for index, dt in enumerate(("2026-01-02", "2026-02-02")):
        sale_ev = make_event(
            "sell",
            isin=f"US000000002{index}",
            shares=10,
            price=90,
            dt=f"{dt}T10:00:00.000+0000",
        )
        sale_ev["details"]["sections"][1]["data"].append(
            {"title": "Steuer", "detail": {"text": "20,00 €"}}
        )
        sales.append(parse_ok(sale_ev))
    sale_correction = parse_ok(make_tax_correction_event(20.0, "2026-03-02T10:00:00.000+0000"))
    refs = cv.tax_correction_references([*sales, sale_correction], year=2026)
    assert id(sale_correction) not in refs


def test_tax_correction_reference_crosses_year_boundary():
    buy = parse_ok(
        make_event(
            "buy",
            isin="IE000TEST001",
            shares=10,
            price=100,
            dt="2025-12-01T10:00:00.000+0000",
        )
    )
    age = parse_ok(
        make_dividend_event(
            isin="IE000TEST001",
            net=0.0,
            tax=27.5,
            dt="2025-12-30T10:00:00.000+0000",
            title="TESTETF",
            event_type="SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT",
            subtitle="Ausschüttung / Ausschüttungsgleicher Ertrag",
        )
    )
    correction = parse_ok(make_tax_correction_event(27.5, "2026-01-02T10:00:00.000+0000"))
    refs = cv.tax_correction_references([buy, age, correction], year=2026)
    assert refs[id(correction)] == "AgE: TESTETF, 30.12."


def test_cli_list_shows_tax_correction_reference(tmp_path):
    buy = make_event(
        "buy",
        isin="IE000TEST001",
        shares=10,
        price=100,
        dt="2026-01-01T10:00:00.000+0000",
    )
    age = make_dividend_event(
        isin="IE000TEST001",
        net=0.0,
        tax=218.85,
        dt="2026-12-17T10:00:00.000+0000",
        title="TESTETF",
        event_type="SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT",
        subtitle="Ausschüttung / Ausschüttungsgleicher Ertrag",
    )
    correction = make_tax_correction_event(198.60, "2026-12-18T10:00:00.000+0000")
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([buy, age, correction]), encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--list",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=tmp_path,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    correction_line = next(
        line for line in strip_ansi(result.stdout).splitlines() if line.startswith("2026-12-18")
    )
    correction_cells = [cell.strip() for cell in correction_line.split("|")]
    assert correction_cells[1] == "Tax Corr"
    assert correction_cells[2] == "AgE: TESTETF, 17.12."
    assert correction_cells[4] == "-198,60"


def test_cli_attributes_tax_corrections_once(tmp_path, monkeypatch):
    buy = make_event(
        "buy",
        isin="US0000000014",
        shares=10,
        price=10,
        fee=0,
        dt="2026-01-01T00:00:00.000+0000",
    )
    sell = make_event(
        "sell",
        isin="US0000000014",
        shares=10,
        price=12,
        fee=0,
        dt="2026-02-01T00:00:00.000+0000",
    )
    tax = make_tax_correction_event(5.5, "2026-03-01T10:00:00.000+0000")
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([buy, sell, tax]), encoding="utf-8")
    calls = []
    original = cv._attribute_tax_corrections

    def counting(trades, year):
        calls.append(year)
        return original(trades, year)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cv, "_attribute_tax_corrections", counting)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--list",
        ],
    )
    cv.main()
    assert calls == [2026]


def test_cli_uses_patched_wrapper_dependencies(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    trade = parse_ok(
        make_event(
            "buy",
            isin="US0000000014",
            shares=10,
            price=10,
            fee=0,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    monkeypatch.setattr(cv, "load_trades", lambda path: [trade])
    monkeypatch.setattr(cv, "CSV_DIR", tmp_path / "CSV")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            "missing.json",
            "--year",
            "2026",
            "--csv",
        ],
    )
    cv.main()
    out = strip_ansi(capsys.readouterr().out)
    assert "Topfrelevante Buchungen" in out
    assert "VT-Reset" in out
    assert "Details pro Verkauf/Tilgung:" not in out
    assert "Gesamt (Verlustausgleich)" not in out
    assert "0,00 | Verlustausgleichstopf" in out
    assert "Gezahlte Gesamtsteuer auf Wertpapiere" not in out
    csv_path = tmp_path / "CSV" / "verlusttopf_2026.csv"
    assert csv_path.exists()
    assert "2026-01-01;VT-Reset;Jahresstart: V-Topf auf 0 gesetzt" in csv_path.read_text(
        encoding="utf-8-sig"
    )


def test_cli_list_excludes_savings_plan_and_saveback(
    tmp_path, monkeypatch, capsys, anonymized_test_data
):
    events = [
        anonymized_test_data["events"]["savings_plan"],
        anonymized_test_data["events"]["saveback"],
    ]
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps(events), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--list",
        ],
    )
    cv.main()
    out = strip_ansi(capsys.readouterr().out)
    assert out.startswith("\nTopfrelevante Buchungen 2026:\n")
    assert "(ohne Käufe, inkl. Steuerkorrekturen)" not in out
    assert "(keine Einträge)" not in out
    init_line = next(line for line in out.splitlines() if line.startswith("2026-01-01"))
    init_cells = [cell.strip() for cell in init_line.split("|")]
    assert init_cells == [
        "2026-01-01",
        "VT-Reset",
        "Jahresstart: V-Topf auf 0 gesetzt",
        "-",
        "-",
        "-",
        "0,00",
        "0,00",
        "0,00",
    ]
    assert "Kauf" not in out


def test_cli_list_empty_year_initialization_not_bold(tmp_path, monkeypatch, capsys):
    events_path = tmp_path / "events.json"
    events_path.write_text("[]", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
        ],
    )
    cv.main()
    out = capsys.readouterr().out
    lines = out.splitlines()
    init_line = next(line for line in lines if line.startswith("2026-01-01"))
    assert [cell.strip() for cell in init_line.split("|")] == [
        "2026-01-01",
        "VT-Reset",
        "Jahresstart: V-Topf auf 0 gesetzt",
        "-",
        "-",
        "-",
        "0,00",
        "0,00",
        "0,00",
    ]
    assert "\x1b[" not in init_line
    total_line = next(line for line in lines if "| Gesamt" in line and line.count("|") == 8)
    total_cells = [cell.strip() for cell in total_line.split("|")]
    assert total_cells[3] == f"{cv.ANSI_BOLD}0,00{cv.ANSI_RESET}"
    assert total_cells[5] == "-"
    assert total_cells[6] == f"{cv.ANSI_BOLD}0,00{cv.ANSI_RESET}"
    assert total_cells[7] == f"{cv.ANSI_BOLD}0,00{cv.ANSI_RESET}"
    assert total_cells[8] == f"{cv.ANSI_BOLD}0,00{cv.ANSI_RESET}"


def test_cli_wraps_long_tax_correction_reference_into_continuation_row(
    tmp_path, monkeypatch, capsys
):
    buy = make_event(
        "buy",
        isin="US0000000090",
        shares=10,
        price=100,
        dt="2026-01-01T10:00:00.000+0000",
    )
    age = make_dividend_event(
        isin="IE000TEST090",
        net=0.0,
        tax=100.0,
        dt="2026-02-01T10:00:00.000+0000",
        title="LANGER TESTETF FONDS",
        event_type="SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT",
        subtitle="Ausschüttung / Ausschüttungsgleicher Ertrag",
    )
    partial = make_tax_correction_event(60.0, "2026-02-02T10:00:00.000+0000")
    sell1 = make_event(
        "sell",
        isin="US0000000090",
        shares=4,
        price=110,
        dt="2026-03-01T10:00:00.000+0000",
    )
    sell1["details"]["sections"][1]["data"].append(
        {"title": "Steuer", "detail": {"text": "11,00 €"}}
    )
    sell2 = make_event(
        "sell",
        isin="US0000000090",
        shares=6,
        price=110,
        dt="2026-03-02T10:00:00.000+0000",
    )
    sell2["details"]["sections"][1]["data"].append(
        {"title": "Steuer", "detail": {"text": "16,50 €"}}
    )
    mixed = make_tax_correction_event(67.5, "2026-03-03T10:00:00.000+0000")
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([buy, age, partial, sell1, sell2, mixed]), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--list",
        ],
    )
    cv.main()
    lines = strip_ansi(capsys.readouterr().out).splitlines()
    correction_index = next(
        index for index, line in enumerate(lines) if line.startswith("2026-03-03")
    )
    correction_cells = [cell.strip() for cell in lines[correction_index].split("|")]
    assert correction_cells[1] == "Tax Corr"
    assert correction_cells[2] == "Verkäufe vom 01.03. und 02.03.;"
    assert correction_cells[3] == "+67,50"
    continuation = [cell.strip() for cell in lines[correction_index + 1].split("|")]
    assert continuation[0] == ""
    assert continuation[1] == ""
    assert continuation[2] == "AgE: LANGER TESTETF FONDS, 01.02."
    raw_continuation = lines[correction_index + 1].split("|")[2]
    assert raw_continuation.startswith(" " * (1 + cv.WRAP_CONTINUATION_INDENT) + continuation[2])
    assert continuation[3:] == [""] * 6
    table_border = next(line for line in lines if line.startswith("---"))
    assert len(lines[correction_index]) == len(table_border)
    assert len(lines[correction_index + 1]) == len(table_border)


def test_partial_age_correction_keeps_remainder_and_matches_mixed_sources():
    buy = parse_ok(
        make_event(
            "buy",
            isin="US0000000090",
            shares=10,
            price=100,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    age = parse_ok(
        make_dividend_event(
            isin="IE000TEST090",
            net=0.0,
            tax=100.0,
            dt="2026-02-01T10:00:00.000+0000",
            title="TESTETF",
            event_type="SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT",
            subtitle="Ausschüttung / Ausschüttungsgleicher Ertrag",
        )
    )
    partial = parse_ok(make_tax_correction_event(60.0, "2026-02-02T10:00:00.000+0000"))
    sell1 = parse_ok(
        make_event(
            "sell",
            isin="US0000000090",
            shares=4,
            price=110,
            dt="2026-03-01T10:00:00.000+0000",
        )
    )
    sell1["tax"] = 11.0
    sell2 = parse_ok(
        make_event(
            "sell",
            isin="US0000000090",
            shares=6,
            price=110,
            dt="2026-03-02T10:00:00.000+0000",
        )
    )
    sell2["tax"] = 16.5
    mixed = parse_ok(make_tax_correction_event(67.5, "2026-03-03T10:00:00.000+0000"))
    trades = [buy, age, partial, sell1, sell2, mixed]

    attribution = cv._attribute_tax_corrections(trades, 2026)
    refs, latest, sources = attribution
    assert refs[id(partial)] == "AgE: TESTETF, 01.02."
    assert refs[id(mixed)] == "Verkäufe vom 01.03. und 02.03.; AgE: TESTETF, 01.02."
    assert sources[id(partial)] == [{"trade": age, "tax": 60.0}]
    mixed_sources = sources[id(mixed)]
    assert {id(item["trade"]): item["tax"] for item in mixed_sources} == {
        id(age): 40.0,
        id(sell1): 11.0,
        id(sell2): 16.5,
    }
    assert latest == mixed["timestamp"]
    breakdown = cv._tax_correction_breakdown(trades, 2026, attribution)
    assert breakdown["aus AgE"] == 60.0
    assert breakdown["gemischt"] == 67.5

    history = cv.build_loss_pot_history(trades, 2026, attribution=attribution)
    partial_row = next(row for row in history if row["trade"] is partial)
    assert abs(partial_row["positive_balance"] - 145.4545) < 1e-3
    assert abs(partial_row["gross_consumed"] - 218.1818) < 1e-3
    mixed_row = next(row for row in history if row["trade"] is mixed)
    assert mixed_row["description"] == refs[id(mixed)]
    assert abs(mixed_row["gross_consumed"] - 245.4545) < 1e-3
    assert abs(mixed_row["positive_balance"]) < 1e-6
    assert abs(mixed_row["display_signed"]) < 1e-6


def test_us_dividend_correction_uses_austrian_rate():
    div = parse_ok(
        make_dividend_event(
            isin="US0000000061",
            net=5.80,
            tax=2.20,
            dt="2026-12-23T10:00:00.000+0000",
            title="US TESTDIV",
        )
    )
    correction = parse_ok(make_tax_correction_event(1.0, "2026-12-30T10:00:00.000+0000"))
    trades = [div, correction]

    attribution = cv._attribute_tax_corrections(trades, 2026)
    refs, _, sources = attribution
    assert refs[id(correction)] == "Dividende: US TESTDIV, 23.12."
    assert sources[id(correction)] == [{"trade": div, "tax": 1.0}]
    assert cv._tax_correction_breakdown(trades, 2026, attribution) == {"aus Dividenden": 1.0}

    history = cv.build_loss_pot_history(trades, 2026, attribution=attribution)
    correction_row = next(row for row in history if row["trade"] is correction)
    assert abs(correction_row["gross_consumed"] - 8.0) < 1e-6
    assert abs(correction_row["positive_balance"]) < 1e-6
    assert abs(correction_row["display_signed"]) < 1e-6
    assert abs(correction_row["display_change"] + 8.0) < 1e-6


def test_exact_subset_attribution_prefers_unique_combination():
    div1 = parse_ok(
        make_dividend_event(
            isin="IE000TEST091",
            net=1.32,
            tax=0.50,
            dt="2026-01-01T10:00:00.000+0000",
            title="First",
        )
    )
    div2 = parse_ok(
        make_dividend_event(
            isin="IE000TEST091",
            net=1.05,
            tax=0.40,
            dt="2026-01-02T10:00:00.000+0000",
            title="Second",
        )
    )
    div3 = parse_ok(
        make_dividend_event(
            isin="IE000TEST091",
            net=0.79,
            tax=0.30,
            dt="2026-01-03T10:00:00.000+0000",
            title="Third",
        )
    )
    correction = parse_ok(make_tax_correction_event(0.90, "2026-01-04T10:00:00.000+0000"))
    trades = [div1, div2, div3, correction]

    attribution = cv._attribute_tax_corrections(trades, 2026)
    refs, _, sources = attribution
    assert refs[id(correction)] == "Dividenden: First, Second"
    assert {id(item["trade"]): item["tax"] for item in sources[id(correction)]} == {
        id(div1): 0.50,
        id(div2): 0.40,
    }
    assert cv._tax_correction_breakdown(trades, 2026, attribution) == {"aus Dividenden": 0.90}

    history = cv.build_loss_pot_history(trades, 2026, attribution=attribution)
    correction_row = next(row for row in history if row["trade"] is correction)
    assert abs(correction_row["gross_consumed"] - 3.27) < 1e-6
    assert abs(correction_row["positive_balance"] - 1.09) < 1e-6


def test_unmatched_correction_uses_offset_first_and_keeps_net():
    buy, sell = make_loss_pair()
    div = parse_ok(
        make_dividend_event(
            isin="IE000TEST092",
            net=36.25,
            tax=13.75,
            dt="2026-02-01T10:00:00.000+0000",
            title="TESTDIV",
        )
    )
    correction = parse_ok(make_tax_correction_event(8.0, "2026-03-20T10:00:00.000+0000"))
    trades = [buy, sell, div, correction]

    attribution = cv._attribute_tax_corrections(trades, 2026)
    refs, _, sources = attribution
    assert id(correction) not in refs
    assert id(correction) not in sources
    assert cv._tax_correction_breakdown(trades, 2026, attribution) == {
        "keine genaue Zuordnung möglich": 8.0
    }

    history = cv.build_loss_pot_history(trades, 2026, attribution=attribution)
    before = next(row for row in history if row["trade"] is div)
    correction_row = next(row for row in history if row["trade"] is correction)
    assert correction_row["description"] == "keine genaue Zuordnung möglich"
    assert abs(correction_row["gross_consumed"]) < 1e-9
    assert abs(correction_row["pot_consumed"]) < 1e-9
    assert abs(correction_row["loss_pot"] - 50.0) < 1e-9
    assert abs(correction_row["positive_balance"]) < 1e-9
    assert abs(correction_row["display_signed"] + 50.0) < 1e-9
    assert abs(correction_row["display_change"]) < 1e-9
    assert abs(correction_row["display_signed"] - before["display_signed"]) < 1e-9


def test_unmatched_correction_uses_lot_tax_proportionally_by_rate():
    us_div = parse_ok(
        make_dividend_event(
            isin="US0000000061",
            net=5.80,
            tax=2.20,
            dt="2026-01-01T10:00:00.000+0000",
            title="US TESTDIV",
        )
    )
    eu_div = parse_ok(
        make_dividend_event(
            isin="IE000TEST093",
            net=72.50,
            tax=27.50,
            dt="2026-01-02T10:00:00.000+0000",
            title="EU TESTDIV",
        )
    )
    correction = parse_ok(make_tax_correction_event(11.0, "2026-03-01T10:00:00.000+0000"))
    trades = [us_div, eu_div, correction]

    attribution = cv._attribute_tax_corrections(trades, 2026)
    refs, _, sources = attribution
    assert id(correction) not in refs
    assert id(correction) not in sources
    assert cv._tax_correction_breakdown(trades, 2026, attribution) == {
        "keine genaue Zuordnung möglich": 11.0
    }

    history = cv.build_loss_pot_history(trades, 2026, attribution=attribution)
    correction_row = next(row for row in history if row["trade"] is correction)
    expected_gross = 11.0 / 28.5 * (1.0 / 0.125 + 27.5 / 0.275)
    assert abs(correction_row["gross_consumed"] - expected_gross) < 1e-3
    assert abs(correction_row["positive_balance"] - (108.0 - expected_gross)) < 1e-3
    assert abs(correction_row["loss_pot"]) < 1e-9


def test_consume_aggregate_ignores_amount_above_open_tax_tolerance():
    state = cv.TaxState()
    trade = {"id": "aggregate-tolerance"}
    state.add_refund_token(trade, 10.0)

    ignored = state.consume_aggregate(10.10)
    assert ignored["tax"] == 0.0
    assert abs(state.tokens[id(trade)]["total"] - 10.0) < 1e-9

    consumed = state.consume_aggregate(10.04)
    assert abs(consumed["tax"] - 10.0) < 1e-9
    assert abs(consumed["offset"] - 10.0) < 1e-9
    assert abs(consumed["lot_tax"]) < 1e-9
    assert abs(state.tokens[id(trade)]["total"]) < 1e-9


def test_unmatched_correction_consumes_offset_then_lot_tax_across_ledger():
    buy, sell = make_loss_pair()
    div1 = parse_ok(
        make_dividend_event(
            isin="IE000TEST094",
            net=29.0,
            tax=11.0,
            dt="2026-02-01T10:00:00.000+0000",
            title="FIRST",
        )
    )
    div2 = parse_ok(
        make_dividend_event(
            isin="IE000TEST095",
            net=72.50,
            tax=27.50,
            dt="2026-02-02T10:00:00.000+0000",
            title="SECOND",
        )
    )
    first_correction = parse_ok(make_tax_correction_event(33.0, "2026-03-20T10:00:00.000+0000"))
    second_correction = parse_ok(make_tax_correction_event(5.50, "2026-04-01T10:00:00.000+0000"))
    trades = [buy, sell, div1, div2, first_correction, second_correction]

    attribution = cv._attribute_tax_corrections(trades, 2026)
    refs, _, sources = attribution
    assert id(first_correction) not in refs
    assert id(first_correction) not in sources
    assert refs[id(second_correction)] == "Dividende: SECOND, 02.02."
    assert sources[id(second_correction)] == [{"trade": div2, "tax": 5.50}]
    breakdown = cv._tax_correction_breakdown(trades, 2026, attribution)
    assert breakdown["keine genaue Zuordnung möglich"] == 33.0
    assert breakdown["aus Dividenden"] == 5.50

    history = cv.build_loss_pot_history(trades, 2026, attribution=attribution)
    first_row = next(row for row in history if row["trade"] is first_correction)
    second_row = next(row for row in history if row["trade"] is second_correction)
    assert first_row["description"] == "keine genaue Zuordnung möglich"
    assert abs(first_row["gross_consumed"] - 20.0) < 1e-6
    assert abs(first_row["positive_balance"] - 20.0) < 1e-6
    assert abs(first_row["pot_consumed"]) < 1e-9
    assert second_row["description"] == "Dividende: SECOND, 02.02."
    assert abs(second_row["gross_consumed"] - 20.0) < 1e-6
    assert abs(second_row["positive_balance"]) < 1e-6
    assert abs(second_row["display_signed"]) < 1e-6


def test_full_sale_correction_does_not_overconsume_rounded_tax_base():
    buy = parse_ok(
        make_event(
            "buy",
            isin="US0000000096",
            shares=10,
            price=100,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    sell = parse_ok(
        make_event(
            "sell",
            isin="US0000000096",
            shares=10,
            price=110,
            dt="2026-01-02T10:00:00.000+0000",
        )
    )
    sell["tax"] = 27.45
    correction = parse_ok(make_tax_correction_event(27.45, "2026-01-03T10:00:00.000+0000"))
    trades = [buy, sell, correction]

    history = cv.build_loss_pot_history(trades, 2026)
    correction_row = next(row for row in history if row["trade"] is correction)
    expected_gross = 27.45 / 0.275
    assert abs(correction_row["gross_consumed"] - expected_gross) < 1e-3
    assert abs(correction_row["positive_balance"] - (100.0 - expected_gross)) < 1e-3
    assert abs(correction_row["display_signed"] - (100.0 - expected_gross)) < 1e-3


def test_rounded_multi_token_us_dividends_consume_actual_gross():
    divs = []
    for index, (net, tax, dt) in enumerate(
        (
            (5.81, 2.21, "2026-01-01"),
            (2.91, 1.11, "2026-01-02"),
            (1.46, 0.56, "2026-01-03"),
        )
    ):
        divs.append(
            parse_ok(
                make_dividend_event(
                    isin="US0000000097",
                    net=net,
                    tax=tax,
                    dt=f"{dt}T10:00:00.000+0000",
                    title=f"US {index}",
                )
            )
        )
    correction = parse_ok(make_tax_correction_event(1.75, "2026-01-04T10:00:00.000+0000"))
    trades = [*divs, correction]

    attribution = cv._attribute_tax_corrections(trades, 2026)
    refs, _, sources = attribution
    assert refs[id(correction)] == "Dividenden: US 0, US 1, US 2"
    assert {id(item["trade"]): item["tax"] for item in sources[id(correction)]} == {
        id(divs[0]): 1.0,
        id(divs[1]): 0.5,
        id(divs[2]): 0.25,
    }

    history = cv.build_loss_pot_history(trades, 2026, attribution=attribution)
    correction_row = next(row for row in history if row["trade"] is correction)
    assert abs(correction_row["gross_consumed"] - 14.06) < 1e-6
    assert abs(correction_row["positive_balance"]) < 1e-6
    assert abs(correction_row["display_signed"]) < 1e-6


def test_tax_correction_breakdown_classifies_redemption_source():
    buy = parse_ok(
        make_event(
            "buy",
            isin="US0000000070",
            shares=1,
            price=100,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    sell = parse_ok(
        make_event(
            "sell",
            isin="US0000000070",
            shares=1,
            price=120,
            dt="2026-01-02T10:00:00.000+0000",
        )
    )
    sell["redemption"] = True
    sell["tax"] = 5.5
    correction = parse_ok(make_tax_correction_event(5.5, "2026-01-03T10:00:00.000+0000"))
    trades = [buy, sell, correction]
    attribution = cv._attribute_tax_corrections(trades, 2026)
    references = cv.tax_correction_references(trades, 2026)
    assert references[id(correction)] == "Tilgung: TEST, US0000000070, 02.01."
    breakdown = cv._tax_correction_breakdown(trades, 2026, attribution)
    assert breakdown == {"aus Tilgungen": 5.5}


def test_display_sign_matches_formatted_zero_threshold():
    assert cv.format_signed_cell(0.004) == "0,00"
    assert cv.format_signed_cell(-0.004) == "0,00"
    assert cv.format_tax_cell(0.004) == "0"
    assert cv.format_tax_cell(-0.004) == "0"
    assert cv.display_sign(0.004) == 0
    assert cv.display_sign(-0.004) == 0
    assert cv.display_sign(0.005) == 1
    assert cv.display_sign(-0.005) == -1
    assert cv.sign_color(1) == cv.COLOR_GREEN
    assert cv.sign_color(-1) == cv.COLOR_RED
    assert cv.sign_color(0.004) is None
    assert cv.sign_color(1, cv.COLOR_MUTED_GREEN, cv.COLOR_MUTED_RED) == cv.COLOR_MUTED_GREEN
    assert (
        cv.security_category({"kind": "sale", "title": "Unbekannt", "instrument_type": "unbekannt"})
        == "Sonstige"
    )
    assert (
        cv.security_category({"kind": "sale", "title": "Long 10 $", "instrument_type": None})
        == "Derivate/Zertifikate"
    )


def test_details_calc_redemption_and_negative_pot(tmp_path, monkeypatch, capsys):
    buy = make_event(
        "buy",
        isin="DE000TEST070",
        shares=1,
        price=120,
        fee=0,
        dt="2026-01-01T10:00:00.000+0000",
    )
    redemption = make_event(
        "sell",
        isin="DE000TEST070",
        shares=1,
        price=100,
        fee=0,
        dt="2026-02-01T10:00:00.000+0000",
    )
    redemption["eventType"] = "SSP_CORPORATE_ACTION_CASH_NON_DIVIDEND"
    redemption["subtitle"] = "Tilgung"
    redemption["amount"] = {"currency": "EUR", "value": 100.0, "fractionDigits": 2}
    redemption["details"]["sections"][1]["data"] = [
        {"title": "Aktien entfernt", "detail": {"text": "1"}},
        {"title": "Bruttoertrag", "detail": {"text": "100,00"}},
        {"title": "Steuer", "detail": {"text": "0,00"}},
        {"title": "Gesamt", "detail": {"text": "100,00"}},
    ]
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([buy, redemption]), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--securities",
        ],
    )
    cv.main()
    out = strip_ansi(capsys.readouterr().out)
    assert "Details pro Verkauf/Tilgung:" in out
    lines = out.splitlines()
    detail_line = next(line for line in lines if line.startswith("2026-02-01"))
    assert lines[lines.index(detail_line) + 1].startswith("---")
    detail_cells = [cell.strip() for cell in detail_line.split("|")]
    assert detail_cells[1] == "Tilgung"
    assert detail_cells[2] == "TEST (DE000TEST070)"
    assert detail_cells[5] == "120,00"
    assert detail_cells[6] == "-20,00"
    assert detail_cells[7] == "0"
    assert "-20,00 | Verlustausgleichstopf" in out
    assert "Negativ => nachfolgende Gewinne sind bis zu diesem Betrag steuerfrei." in out


def test_cli_colors_tilgung_tax_estimate_and_age_warning_euro(tmp_path, monkeypatch, capsys):
    stock_buy = make_event(
        "buy",
        isin="US0000000080",
        shares=10,
        price=100,
        fee=0,
        dt="2026-01-01T10:00:00.000+0000",
    )
    loss_sell = make_event(
        "sell",
        isin="US0000000080",
        shares=10,
        price=90,
        fee=0,
        dt="2026-02-01T10:00:00.000+0000",
    )
    redemption_buy = make_event(
        "buy",
        isin="DE000TEST080",
        shares=1,
        price=120,
        fee=0,
        dt="2026-01-02T10:00:00.000+0000",
    )
    redemption = make_event(
        "sell",
        isin="DE000TEST080",
        shares=1,
        price=100,
        fee=0,
        dt="2026-02-15T10:00:00.000+0000",
    )
    redemption["eventType"] = "SSP_CORPORATE_ACTION_CASH_NON_DIVIDEND"
    redemption["subtitle"] = "Tilgung"
    redemption["amount"] = {"currency": "EUR", "value": 100.0, "fractionDigits": 2}
    redemption["details"]["sections"][1]["data"] = [
        {"title": "Aktien entfernt", "detail": {"text": "1"}},
        {"title": "Bruttoertrag", "detail": {"text": "100,00"}},
        {"title": "Steuer", "detail": {"text": "0,00"}},
        {"title": "Gesamt", "detail": {"text": "100,00"}},
    ]
    dividend = make_dividend_event(
        isin="US0000000081",
        net=7.25,
        tax=2.75,
        dt="2026-03-01T10:00:00.000+0000",
        title="TESTDIV",
    )
    events_path = tmp_path / "events.json"
    events_path.write_text(
        json.dumps([stock_buy, redemption_buy, loss_sell, redemption, dividend]),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--list",
        ],
    )
    cv.main()
    out = capsys.readouterr().out
    lines = out.splitlines()
    tilgung_line = next(line for line in lines if line.startswith("2026-02-15"))
    tilgung_cells = [cell.strip() for cell in tilgung_line.split("|")]
    assert tilgung_cells[1] == f"{cv.COLOR_EVENT_REDEMPTION}Tilgung{cv.ANSI_RESET}"
    estimate_line = next(
        line for line in lines if line.startswith("2026-03-01") and "Tax Corr est." in line
    )
    estimate_cells = [cell.strip() for cell in estimate_line.split("|")]
    assert estimate_cells[1] == f"{cv.COLOR_EVENT_TAX_ESTIMATE}Tax Corr est.{cv.ANSI_RESET}"
    assert estimate_cells[4] == "-"
    assert (
        f"{cv.COLOR_GREEN}    1,25{cv.ANSI_RESET} | "
        f"{cv.COLOR_EVENT_TAX_ESTIMATE}Steuerkorrektur (geschätzt, noch nicht gebucht)"
        f"{cv.ANSI_RESET}" in out
    )

    age = parse_ok(
        make_dividend_event(
            isin="IE000TEST080",
            net=0.0,
            tax=11.0,
            dt="2026-04-01T10:00:00.000+0000",
            title="TESTETF",
            event_type="SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT",
            subtitle="Ausschüttung / Ausschüttungsgleicher Ertrag",
        )
    )
    _, _, warnings = cv.avg_realized([age], year=2026)
    assert warnings == [
        "Kein Bestand für TESTETF (IE000TEST080) – AgE 40,00 € konnte "
        "nicht den Anschaffungskosten hinzugerechnet werden."
    ]


def test_summary_negative_block_is_bold_red_and_cyan(tmp_path, monkeypatch, capsys):
    buy = make_event(
        "buy",
        isin="US0000000090",
        shares=1,
        price=100,
        dt="2026-01-01T10:00:00.000+0000",
    )
    sell = make_event(
        "sell",
        isin="US0000000090",
        shares=1,
        price=80,
        dt="2026-02-01T10:00:00.000+0000",
    )
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([buy, sell]), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--list",
        ],
    )
    cv.main()
    out = capsys.readouterr().out
    assert (
        f"{cv.ANSI_BOLD}{cv.COLOR_RED}    -20,00{cv.ANSI_RESET} | "
        f"{cv.ANSI_BOLD}{cv.COLOR_SUMMARY_POT}Verlustausgleichstopf (vgl. Saldozeile Steuerreport)"
        f"{cv.ANSI_RESET}" in out
    )
    assert (
        f"| - {cv.ANSI_BOLD}{cv.COLOR_SUMMARY_POT}"
        "Negativ => nachfolgende Gewinne sind bis zu diesem Betrag steuerfrei."
        f"{cv.ANSI_RESET}" in out
    )
    assert "Gezahlte Gesamtsteuer auf Wertpapiere" not in out
    lines = out.splitlines()
    total_line = next(line for line in lines if "| Gesamt" in line and line.count("|") == 8)
    total_cells = [cell.strip() for cell in total_line.split("|")]
    assert total_cells == [
        "",
        "Gesamt",
        "Wertpapiere",
        f"{cv.ANSI_BOLD}{cv.COLOR_RED}-20,00{cv.ANSI_RESET}",
        f"{cv.ANSI_BOLD}{cv.COLOR_SUMMARY_TAX}0{cv.ANSI_RESET}",
        "-",
        f"{cv.ANSI_BOLD}0,00{cv.ANSI_RESET}",
        f"{cv.ANSI_BOLD}{cv.COLOR_RED}20,00{cv.ANSI_RESET}",
        f"{cv.ANSI_BOLD}{cv.COLOR_RED}-20,00{cv.ANSI_RESET}",
    ]
    total_index = lines.index(total_line)
    assert lines[total_index - 1].startswith("---")
    assert lines[total_index + 1].startswith("---")
    last_event_cells = [cell.strip() for cell in lines[total_index - 2].split("|")]
    assert last_event_cells[8] == f"{cv.ANSI_BOLD}{cv.COLOR_RED}-20,00{cv.ANSI_RESET}"


def test_details_and_list_flags_are_mutually_exclusive(monkeypatch, capsys):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            "missing.json",
            "--list",
            "--securities",
        ],
    )
    try:
        cv.main()
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("expected argparse conflict")
    assert "not allowed with argument" in capsys.readouterr().err


def test_securities_alias_sec_and_removed_details_flag(tmp_path, monkeypatch, capsys):
    events_path = tmp_path / "events.json"
    events_path.write_text("[]", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--sec",
        ],
    )
    cv.main()
    out = capsys.readouterr().out
    assert "Realisierte Gewinne/Verluste 2026" in out
    assert "Details pro Verkauf/Tilgung:" in out
    assert "Topfrelevante Buchungen" not in out

    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--details",
        ],
    )
    try:
        cv.main()
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("expected argparse error for --details")
    assert "unrecognized arguments: --details" in capsys.readouterr().err


def test_year_alias_y(tmp_path, monkeypatch, capsys):
    events_path = tmp_path / "events.json"
    events_path.write_text("[]", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "-y",
            "2025",
        ],
    )
    cv.main()
    out = capsys.readouterr().out
    assert "Topfrelevante Buchungen 2025:" in out
    assert "Topfrelevante Buchungen 2026:" not in out

    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--help",
        ],
    )
    try:
        cv.main()
    except SystemExit as exc:
        assert exc.code == 0
    else:
        raise AssertionError("expected argparse help")
    help_text = capsys.readouterr().out
    assert "-y, --year YEAR" in help_text


def test_year_accepts_short_forms(tmp_path, monkeypatch, capsys):
    events = [
        make_event(
            "buy",
            isin="US0000000014",
            shares=10,
            price=10,
            fee=0,
            dt=f"{year}-01-15T10:00:00.000+0000",
        )
        for year in (2025, 2005, 2026)
    ]
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps(events), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    for value, expected in (("25", 2025), ("5", 2005), ("2026", 2026)):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                str(ROOT / "compute_avg_cost.py"),
                "--events",
                str(events_path),
                "-y",
                value,
                "--csv",
            ],
        )
        cv.main()
        out = capsys.readouterr().out
        assert f"Topfrelevante Buchungen {expected}:" in out
        assert (tmp_path / "CSV" / f"verlusttopf_{expected}.csv").is_file()

    for invalid in ("125", "0000", "0005", "abc"):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                str(ROOT / "compute_avg_cost.py"),
                "--events",
                str(events_path),
                "-y",
                invalid,
            ],
        )
        try:
            cv.main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("expected argparse error for invalid year")
        assert "Ungültiges Jahr" in capsys.readouterr().err


def test_cli_main_direct_with_three_columns(tmp_path, monkeypatch, capsys):
    from verlusttopf import cli as cli_module

    events = [
        make_event(
            "buy",
            isin="US0000000098",
            shares=1,
            price=100,
            dt="2026-01-01T10:00:00.000+0000",
        ),
        make_event(
            "sell",
            isin="US0000000098",
            shares=1,
            price=120,
            dt="2026-02-01T10:00:00.000+0000",
        ),
        make_event(
            "buy",
            isin="US0000000099",
            shares=1,
            price=100,
            dt="2026-03-01T10:00:00.000+0000",
        ),
        make_event(
            "sell",
            isin="US0000000099",
            shares=1,
            price=90,
            dt="2026-04-01T10:00:00.000+0000",
        ),
    ]
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps(events), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "-y",
            "2026",
        ],
    )
    cli_module.main()
    out = strip_ansi(capsys.readouterr().out)
    assert "Guthaben" in out
    assert "V-Topf" in out
    assert "Saldo" in out
    last_line = next(line for line in out.splitlines() if line.startswith("2026-04-01"))
    last_cells = [cell.strip() for cell in last_line.split("|")]
    assert last_cells[6:9] == ["20,00", "10,00", "+10,00"]


def test_details_calc_empty_table(tmp_path, monkeypatch, capsys):
    events_path = tmp_path / "events.json"
    events_path.write_text("[]", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(ROOT / "compute_avg_cost.py"),
            "--events",
            str(events_path),
            "--year",
            "2026",
            "--securities",
        ],
    )
    cv.main()
    out = strip_ansi(capsys.readouterr().out)
    assert "Details pro Verkauf/Tilgung:" in out
    assert "(keine Einträge)" in out
    assert "Gesamt (Verlustausgleich)" not in out
    assert "0,00 | Verlustausgleichstopf" in out
    assert "| - (keine Wertpapiere)" in out
    assert "| - Ausgeglichen" in out
    assert "Gezahlte Gesamtsteuer auf Wertpapiere" not in out


def test_pytr_spec_uses_pr_392_merge_ref():
    import tr

    assert tr.PYTR_SPEC == "git+https://github.com/pytr-org/pytr.git@refs/pull/392/merge"


def test_taxed_redemption_uses_gross_proceeds_without_double_counting_tax():
    buy = parse_ok(
        make_event(
            "buy",
            isin="DE000TEST095",
            shares=1,
            price=100,
            fee=0,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    redemption_ev = make_event(
        "sell",
        isin="DE000TEST095",
        shares=1,
        price=127.5,
        fee=0,
        dt="2026-02-01T10:00:00.000+0000",
    )
    redemption_ev["eventType"] = "SSP_CORPORATE_ACTION_CASH_NON_DIVIDEND"
    redemption_ev["subtitle"] = "Tilgung"
    redemption_ev["amount"] = {"currency": "EUR", "value": 119.94, "fractionDigits": 2}
    redemption_ev["details"]["sections"][1]["data"] = [
        {"title": "Aktien entfernt", "detail": {"text": "1"}},
        {"title": "Bruttoertrag", "detail": {"text": "127,50 €"}},
        {"title": "Steuer", "detail": {"text": "7,56 €"}},
        {"title": "Gesamt", "detail": {"text": "119,94 €"}},
    ]
    redemption = parse_ok(redemption_ev)
    assert abs(redemption["gross_total"] - 127.50) < 1e-6
    _, entries, warnings, _ = cv.avg_realized_detailed([buy, redemption], year=2026)
    assert not warnings
    assert len(entries) == 1
    assert abs(entries[0]["proceeds"] - 127.50) < 1e-6
    assert abs(entries[0]["profit"] - 27.50) < 1e-6


def test_redemption_net_fallback_adds_tax_back():
    buy = parse_ok(
        make_event(
            "buy",
            isin="DE000TEST096",
            shares=1,
            price=100,
            fee=0,
            dt="2026-01-01T10:00:00.000+0000",
        )
    )
    redemption_ev = make_event(
        "sell",
        isin="DE000TEST096",
        shares=1,
        price=119.94,
        fee=0,
        dt="2026-02-01T10:00:00.000+0000",
    )
    redemption_ev["eventType"] = "SSP_CORPORATE_ACTION_CASH_NON_DIVIDEND"
    redemption_ev["subtitle"] = "Tilgung"
    redemption_ev["amount"] = {"currency": "EUR", "value": 119.94, "fractionDigits": 2}
    redemption_ev["details"]["sections"][1]["data"] = [
        {"title": "Aktien entfernt", "detail": {"text": "1"}},
        {"title": "Steuer", "detail": {"text": "7,56 €"}},
        {"title": "Gesamt", "detail": {"text": "119,94 €"}},
    ]
    redemption = parse_ok(redemption_ev)
    assert redemption["gross_total"] is None
    _, entries, warnings, _ = cv.avg_realized_detailed([buy, redemption], year=2026)
    assert not warnings
    assert len(entries) == 1
    assert abs(entries[0]["proceeds"] - 127.50) < 1e-6
    assert abs(entries[0]["profit"] - 27.50) < 1e-6


def test_subset_sum_matches_detects_ambiguity_after_single_hit():
    from verlusttopf.corrections import _subset_sum_matches

    tokens = [{"total": v / 100} for v in (10, 6, 4, 2, 1)]
    matches = _subset_sum_matches(tokens, 0.13)
    assert len(matches) == 2


def test_load_trades_handles_iso_offsets_z_and_missing_timestamp(tmp_path):
    ev_z = make_event(
        "buy",
        isin="DE000TEST097",
        shares=1,
        price=10,
        dt="2026-01-01T10:00:00.000Z",
    )
    ev_offset = make_event(
        "buy",
        isin="DE000TEST098",
        shares=1,
        price=10,
        dt="2026-01-01T11:30:00.000+0200",
    )
    ev_no_ts = make_event(
        "buy",
        isin="DE000TEST099",
        shares=1,
        price=10,
        dt="2026-01-02T10:00:00.000+0000",
    )
    del ev_no_ts["timestamp"]
    events_path = tmp_path / "events.json"
    events_path.write_text(json.dumps([ev_no_ts, ev_z, ev_offset]), encoding="utf-8")
    trades = cv.load_trades(events_path)
    assert [t["isin"] for t in trades] == ["DE000TEST098", "DE000TEST097", "DE000TEST099"]
    assert trades[2]["timestamp"] is None


def test_build_loss_pot_history_fails_on_mismatched_sales_entries():
    buy, sell = make_loss_pair()
    with pytest.raises(ValueError):
        cv.build_loss_pot_history([buy, sell], 2026, sales_entries=[])


def test_crypto_trades_excluded_from_securities_loss_pot_with_warning():
    buy = parse_ok(
        make_event(
            "buy",
            isin="XF000BTC0011",
            shares=1,
            price=100,
            dt="2026-01-01T10:00:00.000+0000",
            instrument_type="crypto",
        )
    )
    sell = parse_ok(
        make_event(
            "sell",
            isin="XF000BTC0011",
            shares=1,
            price=80,
            dt="2026-02-01T10:00:00.000+0000",
            instrument_type="crypto",
        )
    )
    realized, entries, warnings, _ = cv.avg_realized_detailed([buy, sell], year=2026)
    assert realized == 0.0
    assert entries == []
    assert any("§ 93 Abs. 7 EStG" in w for w in warnings)
    history = cv.build_loss_pot_history([buy, sell], 2026)
    assert history == []


def test_non_us_dividend_with_excess_foreign_withholding_uses_austrian_rate():
    de_div = parse_ok(
        make_dividend_event(
            isin="DE000TEST001",
            net=61.12,
            tax=38.88,
            dt="2026-03-10T10:00:00.000+0000",
            title="DE TEST",
        )
    )
    no_div = parse_ok(
        make_dividend_event(
            isin="NO000TEST001",
            net=62.50,
            tax=37.50,
            dt="2026-03-15T10:00:00.000+0000",
            title="NO TEST",
        )
    )
    tiny_eu_div = parse_ok(
        make_dividend_event(
            isin="IE000TEST099",
            net=0.12,
            tax=0.05,
            dt="2026-03-20T10:00:00.000+0000",
            title="IE TINY",
        )
    )
    assert abs(cv.estimate_dividend_tax_refund(de_div) - 12.50) < 1e-6
    assert abs(cv.estimate_dividend_tax_refund(no_div) - 12.50) < 1e-6
    # Cent rounding on a tiny 27.5 % dividend must not trigger the 12.5 % branch.
    assert cv._dividend_tax_base(tiny_eu_div)[1] == cv.KEST_RATE
    assert abs(cv.estimate_dividend_tax_refund(tiny_eu_div) - 0.05) < 1e-6


def test_tax_free_dividend_excluded_from_loss_pot_with_warning():
    buy, sell = make_loss_pair()
    tax_free = parse_ok(
        make_dividend_event(
            isin="DE000TEST002",
            net=10.0,
            tax=0.0,
            dt="2026-04-05T10:00:00.000+0000",
            title="DE TAXFREE",
        )
    )
    _, _, warnings, _ = cv.avg_realized_detailed([buy, sell, tax_free], year=2026)
    assert any("Einlagenrückgewähr" in w for w in warnings)
    history = cv.build_loss_pot_history([buy, sell, tax_free], 2026)
    assert not any(row["kind"] == "dividend" for row in history)
    assert abs(history[-1]["loss_pot"] - 100.0) < 1e-6
