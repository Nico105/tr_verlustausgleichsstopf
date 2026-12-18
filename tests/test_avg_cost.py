import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import compute_avg_cost as cv  # noqa: E402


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


def test_parse_basic_buy_sell():
    buy = parse_ok(make_event("buy", isin="US0000000001", shares=10, price=100, fee=1))
    sell = parse_ok(
        make_event(
            "sell",
            isin="US0000000001",
            shares=4,
            price=150,
            fee=1,
            dt="2025-02-01T10:00:00.000+0000",
        )
    )
    assert buy["side"] == "buy"
    assert sell["side"] == "sell"
    assert abs(buy["total"] + 1001.0) < 1e-6  # buy totals stored negative
    assert abs(sell["total"] - 599.0) < 1e-6  # sell net after fee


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
        ("0.014888", 0.014888),
        ("306.000000", 306.0),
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


def test_savings_plan_and_saveback_buys():
    sp_ev = make_event(
        "buy",
        isin="IE000X59ZHE2",
        shares=5.527915,
        price=9.045,
        fee=0,
        dt="2026-08-03T08:30:00.000+0000",
    )
    sp_ev["eventType"] = "TRADING_SAVINGSPLAN_EXECUTED"
    sp_ev["subtitle"] = "Sparplan ausgeführt"
    sp = parse_ok(sp_ev)
    assert sp["side"] == "buy"
    assert sp["isin"] == "IE000X59ZHE2"
    assert abs(sp["shares"] - 5.527915) < 1e-6

    sb_ev = make_event(
        "buy",
        isin="IE000X59ZHE2",
        shares=0.12493,
        price=9.04,
        fee=0,
        dt="2026-08-03T14:24:00.000+0000",
    )
    sb_ev["eventType"] = "SAVEBACK_AGGREGATE"
    sb_ev["subtitle"] = "Saveback"
    for row in sb_ev["details"]["sections"][1]["data"]:
        if row["title"] == "Summe":
            row["title"] = "Gesamt"
    sb = parse_ok(sb_ev)
    assert sb["side"] == "buy"
    assert abs(sb["total"] + 1.13) < 1e-6


def test_tilgung_uses_certificate_isin_and_gross_proceeds():
    ev = {
        "timestamp": "2026-01-21T08:00:00.000+0000",
        "title": "Long 463,49 $",
        "subtitle": "Tilgung",
        "status": "EXECUTED",
        "eventType": "SSP_CORPORATE_ACTION_CASH_NON_DIVIDEND",
        "icon": "logos/US5949181045/v2",
        "avatar": {"asset": "logos/US5949181045/v2"},
        "amount": {"currency": "EUR", "value": 0.10, "fractionDigits": 2},
        "details": {
            "sections": [
                {
                    "type": "header",
                    "title": "Du hast 0,10 € erhalten",
                    "data": {"icon": {"asset": "logos/DE000VK2ZJ32/v2"}},
                },
                {
                    "type": "table",
                    "data": [
                        {"title": "Event", "detail": {"text": "Tilgung"}},
                        {"title": "Aktien entfernt", "detail": {"text": "100.000000"}},
                        {"title": "Bruttoertrag", "detail": {"text": "0,10 €"}},
                    ],
                },
            ]
        },
    }
    t = parse_ok(ev)
    assert t["side"] == "sell"
    assert t["redemption"] is True
    assert t["isin"] == "DE000VK2ZJ32"
    assert abs(t["shares"] - 100.0) < 1e-6
    assert abs(t["total"] - 0.10) < 1e-6


def test_tax_correction_included_in_total():
    ev = {
        "timestamp": "2026-12-18T10:00:00.000+0000",
        "title": "Steuerkorrektur",
        "eventType": "SSP_TAX_CORRECTION",
        "amount": {"currency": "EUR", "value": 288.43, "fractionDigits": 2},
    }
    t = parse_ok(ev)
    assert t["side"] == "tax"
    realized, per_sale, warnings = cv.avg_realized([t], year=2026)
    assert not warnings
    assert per_sale == []
    assert abs(realized - 288.43) < 1e-6
    realized, _, _, tax_corrections = cv.avg_realized_detailed([t], year=2026)
    assert abs(realized - 288.43) < 1e-6
    assert abs(tax_corrections - 288.43) < 1e-6
    realized, entries, _, tax_corrections = cv.avg_realized_detailed(
        [t], year=2026, include_tax_entries=True
    )
    assert abs(realized - 288.43) < 1e-6
    assert abs(tax_corrections - 288.43) < 1e-6
    assert len(entries) == 1
    assert entries[0]["kind"] == "tax"
    assert abs(entries[0]["profit"] - 288.43) < 1e-6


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
    sell["title"] = "Long 12,50 $"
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
    out = result.stdout
    table_lines = [line for line in out.splitlines() if line.count("|") == 2]
    assert len(table_lines) == 3  # header + sale + tax correction, no buy row
    pipe_positions = [{i for i, char in enumerate(line) if char == "|"} for line in table_lines]
    assert all(positions == pipe_positions[0] for positions in pipe_positions)
    assert "Steuerkorrektur" in out
    assert "Long 12,50 $ (US0000000014)" in out  # product label stays original
    assert "+20,00" in out
    assert "Gesamt (Verlustausgleich): 25,50 EUR" in out
    csv_text = (tmp_path / "verlusttopf_2026_sales.csv").read_text(encoding="utf-8")
    assert "2026-02-01;Long 12,50 $;US0000000014;10;120,00;100,00;20,00" in csv_text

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
    default_out = default_result.stdout
    assert "Long 12,50 $ (US0000000014)" in default_out
    assert "120,00" in default_out
    assert "100,00" in default_out
    assert "+20,00" in default_out
    assert "Gesamt (Verlustausgleich): 25,50 EUR" in default_out
