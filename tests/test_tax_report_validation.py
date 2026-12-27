"""Tests for tax report parsing and an optional local integration check.

The default tests use only the anonymized report excerpt in
``tests/data/anonymized_test_data.json`` and synthetic failure cases, so the
normal unit test suite stays fully synthetic and portable.

The integration check against real local yearly TR tax reports is opt-in and
is enabled in the test code by setting ``RUN_LOCAL_TAX_REPORT_CHECK = True``
under the comment. It then reads
tr_export/all_events.json and every yearly report under
tr_export/Misc/Steuerbericht/*.pdf (all gitignored) and checks each report
against the calculation for its year. Missing files skip the local check. PDFs
are read with the Python library ``pdfplumber`` (a dev dependency).

Report values are read by labels/layout; no real report amounts are hardcoded
here. If a PDF has an unknown layout, the local check fails with a clear message
instead of silently skipping.
"""

# Die Konstante steht bewusst vor den Imports (daher E402 für diese Datei deaktiviert).
# ruff: noqa: E402

# Optionalen Abgleich mit echten lokalen Steuerreports hier aktivieren:
# True setzen, um alle lokal gefundenen Jahresreports zu prüfen.
RUN_LOCAL_TAX_REPORT_CHECK = False

import re
import sys
from pathlib import Path

import pdfplumber
import pytest
from pdfminer.pdfexceptions import PDFException
from pdfplumber.utils.exceptions import PdfminerException

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import compute_avg_cost as cv

GERMAN_AMOUNT_RE = re.compile(r"-?\d[\d.]*,\d{2}")


def _report_year_from_name(path: Path) -> int | None:
    """Extract the report year (not the export date at the start of the filename)."""
    match = re.search(r"(?:Steuerbericht|Steuerreport)\D{0,20}(\d{4})", path.stem, re.IGNORECASE)
    if match:
        return int(match.group(1))
    years = re.findall(r"\b(20\d{2})\b", path.stem)
    return int(years[-1]) if years else None


def _find_tax_reports(report_dir: Path | None = None) -> list[tuple[int, Path]]:
    """Return all local yearly tax report PDFs as (year, path), sorted.

    Fail loudly if a PDF exists in the report folder but its year cannot be
    determined, so no available report is silently skipped.
    """
    if report_dir is None:
        report_dir = ROOT / "tr_export" / "Misc" / "Steuerbericht"
    if not report_dir.exists():
        return []
    reports = []
    unknown = []
    for report in sorted(report_dir.rglob("*.pdf")):
        year = _report_year_from_name(report)
        if year is None:
            unknown.append(report)
        else:
            reports.append((year, report))
    if unknown:
        names = ", ".join(report.name for report in unknown)
        raise ValueError(f"Steuerreport-Jahr nicht erkannt für: {names}")
    return sorted(reports, key=lambda item: (item[0], item[1].name))


def _pdf_to_text(report_path: Path) -> str:
    """Extract all pages of a tax report PDF as text with pdfplumber."""
    try:
        with pdfplumber.open(report_path) as pdf:
            pages = [page.extract_text() or "" for page in pdf.pages]
    except (OSError, PDFException, PdfminerException) as exc:
        raise ValueError(f"pdfplumber konnte {report_path.name} nicht lesen: {exc}") from exc
    return "\n".join(pages)


def _extract_main_section_saldo(report_text: str) -> float:
    """Read the main section's Saldo from the extracted report text.

    The first Saldo after the automatic loss-offset heading belongs to the
    capital-income section; later Saldo lines belong to crypto/other sections.
    """
    marker = "automatischer Verlustausgleich"
    marker_index = report_text.find(marker)
    if marker_index == -1:
        raise ValueError(
            "Steuerreport-Format unbekannt: Abschnitt 'automatischer Verlustausgleich' fehlt."
        )
    match = re.search(r"(?m)^\s*Saldo\s+(-?\d[\d.]*,\d{2})\b", report_text[marker_index:])
    if not match:
        raise ValueError("Steuerreport-Format unbekannt: Saldo im Hauptabschnitt nicht gefunden.")
    saldo = cv.parse_money(match.group(1))
    if saldo is None:
        raise ValueError("Steuerreport-Format unbekannt: Saldo ist kein gültiger Betrag.")
    return saldo


def _extract_main_section_dividends(report_text: str) -> float:
    """Read all KZ 862 dividend rows from the extracted report text.

    The report has two KZ 862 rows (with/without foreign withholding tax). For
    each row, locate its ``(Kennzahl 862)`` delimiter, find the corresponding
    ``Einkünfte aus der Überlassung von`` label above it, and take the first
    German amount in that block (the "Höhe der Einkünfte" column).
    """
    lines = report_text.splitlines()
    start_index = next(
        (
            i
            for i, line in enumerate(lines)
            if "automatischer verlustausgleich" in line.lower() and "93 abs. 6" in line.lower()
        ),
        None,
    )
    if start_index is None:
        raise ValueError(
            "Steuerreport-Format unbekannt: Hauptabschnitt (automatischer Verlustausgleich) fehlt."
        )
    saldo_index = next(
        (
            i
            for i in range(start_index + 1, len(lines))
            if lines[i].strip().lower().startswith("saldo")
        ),
        None,
    )
    if saldo_index is None:
        raise ValueError(
            "Steuerreport-Format unbekannt: Saldo-Grenze im Hauptabschnitt nicht gefunden."
        )
    main_lines = lines[start_index:saldo_index]

    kz862_ends = [i for i, line in enumerate(main_lines) if "kennzahl 862" in line.lower()]
    if not kz862_ends:
        raise ValueError("Steuerreport-Format unbekannt: Kennzahl 862 (Dividenden) nicht gefunden.")

    total = 0.0
    dividend_types = set()
    for end in kz862_ends:
        block_start = None
        for j in range(end - 1, -1, -1):
            if "kennzahl " in main_lines[j].lower():
                break
            if "einkünfte aus der überlassung von" in main_lines[j].lower():
                block_start = j
                break
        if block_start is None:
            raise ValueError(
                "Steuerreport-Format unbekannt: Dividendenzuordnung zu Kennzahl 862 nicht gefunden."
            )
        block = main_lines[block_start : end + 1]
        block_text = "\n".join(block).lower()
        if "keine ausländische quellensteuer" in block_text:
            dividend_types.add("ohne_auslaendische_quellensteuer")
        elif "auf die ausländische quellensteuer" in block_text:
            dividend_types.add("mit_auslaendischer_quellensteuer")
        else:
            raise ValueError(
                "Steuerreport-Format unbekannt: KZ-862-Block enthält kein bekanntes Dividenden-Label."
            )
        amounts = []
        for line in block:
            amounts.extend(GERMAN_AMOUNT_RE.findall(line))
        if not amounts:
            raise ValueError(
                "Steuerreport-Format unbekannt: kein Betrag im Dividendenblock gefunden."
            )
        amount = cv.parse_money(amounts[0])
        if amount is None:
            raise ValueError(
                "Steuerreport-Format unbekannt: Betrag im Dividendenblock nicht lesbar."
            )
        total += amount
    if dividend_types != {"ohne_auslaendische_quellensteuer", "mit_auslaendischer_quellensteuer"}:
        raise ValueError(
            "Steuerreport-Format unbekannt: KZ-862-Zeilen mit/ohne ausländische Quellensteuer nicht vollständig gefunden."
        )
    return total


def test_find_tax_reports_discovers_all_years(tmp_path):
    (tmp_path / "2026-01-01 Steuerbericht 2025 - Jährlicher Steuerbericht 2025.pdf").write_bytes(
        b""
    )
    nested = tmp_path / "archiv"
    nested.mkdir()
    (nested / "2025-01-01 Steuerbericht 2024 - Jährlicher Steuerbericht 2024.pdf").write_bytes(b"")
    reports = _find_tax_reports(tmp_path)
    assert [year for year, _ in reports] == [2024, 2025]


def test_find_tax_reports_fails_on_pdf_without_year(tmp_path):
    (tmp_path / "not-a-report.pdf").write_bytes(b"")
    with pytest.raises(ValueError, match="Steuerreport-Jahr nicht erkannt"):
        _find_tax_reports(tmp_path)


def test_report_parser_fails_clearly_on_unknown_layout():
    with pytest.raises(ValueError, match="Steuerreport-Format unbekannt"):
        _extract_main_section_saldo("kein Steuerreport")
    with pytest.raises(ValueError, match="Saldo im Hauptabschnitt"):
        _extract_main_section_saldo("automatischer Verlustausgleich\nSaldo ohne Betrag")
    with pytest.raises(ValueError, match="Steuerreport-Format unbekannt"):
        _extract_main_section_dividends("kein Steuerreport")
    with pytest.raises(ValueError, match="Saldo-Grenze"):
        _extract_main_section_dividends(
            "automatischer Verlustausgleich gemäß § 93 Abs. 6 EStG 1988\nohne Saldo-Grenze"
        )


def test_pdf_to_text_fails_clearly_on_unreadable_pdf(tmp_path):
    broken_pdf = tmp_path / "kaputt.pdf"
    broken_pdf.write_bytes(b"kein PDF")
    with pytest.raises(ValueError, match=r"pdfplumber konnte kaputt\.pdf nicht lesen"):
        _pdf_to_text(broken_pdf)


def test_report_parser_reads_anonymized_layout(anonymized_test_data):
    report_text = anonymized_test_data["tax_report_text"]
    assert abs(_extract_main_section_saldo(report_text) - 1234.56) < 1e-6
    assert abs(_extract_main_section_dividends(report_text) - 75.00) < 1e-6


@pytest.mark.skipif(
    not RUN_LOCAL_TAX_REPORT_CHECK,
    reason="Lokaler Steuerreport-Check ist deaktiviert (RUN_LOCAL_TAX_REPORT_CHECK im Testcode aktivieren)",
)
def test_available_tax_reports_match():
    reports = _find_tax_reports()
    if not reports:
        pytest.skip("Keine lokalen Steuerreports gefunden")
    events_path = ROOT / "tr_export" / "all_events.json"
    if not events_path.exists():
        pytest.skip("Lokaler Export all_events.json nicht vorhanden")

    trades = cv.load_trades(events_path)
    for report_year, report_path in reports:
        try:
            report_text = _pdf_to_text(report_path)
        except ValueError as exc:
            raise AssertionError(str(exc)) from exc
        try:
            saldo = _extract_main_section_saldo(report_text)
            dividends = _extract_main_section_dividends(report_text)
        except ValueError as exc:
            raise AssertionError(f"{exc} (Datei: {report_path.name})") from exc

        # The report Saldo includes dividends; subtract them to get net capital gains.
        report_net_gains = saldo - dividends

        _, sales_entries, warnings = cv.avg_realized(trades, year=report_year)
        computed = sum(entry["profit"] for entry in sales_entries)
        assert not [w for w in warnings if "Bestand" in w], f"Bestandslücke im {report_year}-Export"
        # Allow small rounding differences between TR's report and our calculation.
        assert abs(computed - report_net_gains) < 0.5, (
            f"{report_year} berechnet {computed:.2f} EUR, Steuerreport {report_net_gains:.2f} EUR"
        )
