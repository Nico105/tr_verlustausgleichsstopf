# AGENTS.md

Hilfreiche Hinweise für Coding-Agents, die an diesem Projekt arbeiten.

## Worum geht es?

`compute_avg_cost.py` berechnet aus dem Trade-Republic-Timeline-Export
(`all_events.json`) den realisierten Gewinn/Verlust für ein Steuerjahr nach
österreichischer Logik mit gleitendem Durchschnitt pro ISIN.

Wichtig:

- Ein gemeinsamer Topf mit 27,5 % KESt (wie im Projekt und in den Tests beschrieben).
  Das ist gewollt; Nicht-Aktien-Typen erzeugen deshalb keine Warnung.
- Gebühren/Spesen werden für die steuerliche Bemessungsgrundlage ignoriert.
- Käufe: Kostenbasis = Bruttokaufwert ohne Gebühr.
- Verkäufe: Erlös = Bruttoerlös vor Gebühr und Steuer; `Summe` im Event ist netto.
- Tilgungen (`Tilgung`) zählen als Verkauf mit dem Bruttoertrag und der Kostenbasis
  des Zertifikats.
- Steuerkorrekturen (`SSP_TAX_CORRECTION`) werden separat gesammelt und in der
  Gesamtsumme berücksichtigt. Sie sind keine Wertpapier-Verkäufe.
- Stornierte, abgelaufene, abgelehnte oder nicht ausgeführte Orders werden ignoriert.

## Datenfallstricke aus dem echten Export

Trade Republic hat die Event-Strukturen mehrfach geändert:

- `TRADING_TRADE_EXECUTED`: normale Käufe/Verkäufe.
- `TRADING_SAVINGSPLAN_EXECUTED` (`Sparplan ausgeführt`) und `SAVEBACK_AGGREGATE`
  (`Saveback`) sind Käufe, auch wenn im Untertitel kein „Kauf“ steht.
- `SSP_CORPORATE_ACTION_CASH*` mit Untertitel `Tilgung`: Wert wird aus
  `Bruttoertrag` gelesen, Stückzahl aus `Aktien entfernt`.
- Bei Tilgungen ist die ISIN im Details-Header-Icon (`logos/<ISIN>/v2`) zu finden.
  Das Top-Level-Icon/Avatar zeigt oft die Underlying-Aktie und ist falsch.
- Zahlenformate sind gemischt: deutsche Transaktionen (z. B. `1.000 × 12,34 €`)
  und englische Werte (z. B. `0.123456 x 9,99 €`, `123.000000`).
- Der äußere `Summe`-Wert ist netto. Bei Mini-Verkäufen mit Gebühr größer als
  Erlös kann er irreführend sein; dann den Bruttowert aus der verschachtelten
  Transaktionstabelle (`shares × price`) verwenden.
- Steuerkorrektur-Events können positive Rückerstattungen sein und stehen
  zeitlich nach der zugehörigen Buchung.

## Befehle

```bash
# Standardausgabe: Summen + ausgerichtete Verkaufs-/Tilgungstabelle
python compute_avg_cost.py --events ./tr_export/all_events.json --year 2026

# Alle Buchungen inkl. Steuerkorrekturen + Gesamtrechnung
python compute_avg_cost.py --events ./tr_export/all_events.json --year 2026 --list
# Alias: --all

# Dev-Abhängigkeiten installieren (pytest, ruff, pyright, pdfplumber) in .venv
uv sync

# Tests, Linting, Formatprüfung und Typprüfung
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
uv run pyright
```

Der normale Lauf schreibt `verlusttopf_<year>_sales.csv` mit Verkäufen und
Tilgungen (ohne Steuerkorrekturen).

## Tests und Datenschutz

- Die Unit-Tests in `tests/test_avg_cost.py` verwenden **synthetische** Beispiel-Events
  und lesen nicht `tr_export/`. Dadurch bleiben echte private Daten aus dem Repo.
- `tr_export/` ist gitignored und enthält sensible Exporte/PDFs. Nichts daraus in
  Code, Tests oder Commits kopieren.
- Neue Event-Typen oder Parser-Änderungen mit synthetischen Events absichern.

## Validierung mit altem Steuerreport (wenn verfügbar)

Für eine Gegenprobe kann lokal ein alter Trade-Republic-Steuerreport genutzt
werden. Der Report liegt typischerweise unter
`tr_export/Misc/Steuerbericht/*Steuerbericht 2025*.pdf`. Das konkrete Datum im
Dateinamen kann je nach Export abweichen, daher das passende PDF per Glob wählen:

```bash
REPORT=$(ls tr_export/Misc/Steuerbericht/*Steuerbericht*2025*.pdf | head -n 1)
uv run python - "$REPORT" <<'PY'
import sys

import pdfplumber

with pdfplumber.open(sys.argv[1]) as pdf:
    for page in pdf.pages:
        print(page.extract_text() or "")
PY
```

So werden die Werte aus dem Report gelesen und geprüft:

- Kennzahlen 981/982: Gewinne aus Wertpapieren bzw. Derivaten.
- Kennzahlen 891/895: Verluste aus Wertpapieren bzw. Derivaten.
- Netto-Kapitalgewinne = KZ 981 + KZ 982 - KZ 891 - KZ 895
  (alternativ: Saldo minus Dividenden).
- Die konkreten Beträge stehen bewusst nicht in dieser Datei, weil sie vom
  persönlichen Export und Report abhängen.

Die Skript-Berechnung sollte nahe an den Netto-Kapitalgewinnen des Reports liegen;
kleine Rundungsdifferenzen sind normal. Steuerkorrekturen sind nicht Teil der
offiziellen Einkünfte und werden in der Wertpapier-Summe nicht enthalten; das ist
so gewollt. Andere Exporte oder Steuerreports können abweichende Werte haben.

Zusätzlich gibt es `tests/test_tax_report_validation.py`: Der Test läuft für
jeden lokal gefundenen Jahres-Steuerreport unter
`tr_export/Misc/Steuerbericht/*.pdf` (Jahr aus dem Dateinamen, z. B.
`Steuerbericht 2025`). Fehlen `tr_export/all_events.json` oder Reports, wird er übersprungen. Die PDFs
werden mit der Dev-Abhängigkeit `pdfplumber` gelesen; `pdftotext` wird nicht
benötigt. Er liest aus jedem Report den Saldo und die Dividenden, bildet daraus
die Netto-Kapitalgewinne und vergleicht sie mit der Berechnung des jeweiligen
Jahres (Toleranz 0,5 EUR). Der Test erkennt nur das
bekannte Report-Layout; fehlt das Layout in einem vorhandenen PDF, schlägt er mit
einer klaren Meldung fehl, statt still zu überspringen.

Die CLI-Ausgabe enthält export-spezifische Beträge. In dieser Datei werden keine
konkreten Ergebnisse genannt; die Werte stehen nur in der lokalen Ausgabe.

## Code-Konventionen

- Python 3.10+, Laufzeit nur Standardbibliothek; Tests brauchen `pytest` und
  `pdfplumber` (Dev-Abhängigkeiten).
- `avg_realized(trades, year)` bleibt als 3er-Wrapper
  `(realized_total, per_sale, warnings)` erhalten.
- `avg_realized_detailed(..., include_tax_entries=False)` liefert 4 Werte
  `(realized_total, entries, warnings, tax_corrections)`; mit `True` enthält
  `entries` zusätzlich Steuerkorrekturen (`kind='tax'`) chronologisch.
- Tabellen werden über `print_table()` mit festen Spaltenbreiten und
  ausgerichteten `|`-Trennzeichen ausgegeben.
- Zahlen in Konsole und CSV nutzen Dezimalkomma (`format_number`,
  `format_signed`, `format_shares`); Produkt-/Ereignisnamen bleiben original.
- `warnings` melden nur echte Datenprobleme (z. B. fehlenden Bestand), nicht den
  bewusst gemeinsamen Topf.
- Docstrings/Kommentare dort ergänzen, wo Verhalten oder Datenformat nicht
  selbsterklärend sind (besonders bei neuen Trade-Republic-Templates).
- Konfiguration für Ruff und Pyright steht in `pyproject.toml`; Dev-Pakete sind
  in der uv-Gruppe `dev`.
- Bei Änderungen: `uv run pytest -q`, `uv run ruff check .`,
  `uv run ruff format --check .`, `uv run pyright` und CLI-Läufe prüfen; falls
  alte Steuerreports lokal vorhanden sind, die Gegenprobe gegen alle vorhandenen
  Jahresreports mitlaufen lassen.
