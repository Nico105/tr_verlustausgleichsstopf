# AGENTS.md

Hilfreiche Hinweise für Coding-Agents, die an diesem Projekt arbeiten.
Die Nutzeranleitung steht in `README.md`; diese Datei enthält Regeln, Tests und
Entwicklungsdetails für Coding-Agents.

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
- Dividenden (`SSP_CORPORATE_ACTION_CASH` mit Untertitel `Bardividende`) und
  ausschüttungsgleiche Erträge (`SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT`, AGE)
  werden als `side='dividend'` gelesen. AGE erhöhen die Anschaffungskosten des
  Fonds um den Bruttoertrag (geschätzt als einbehaltene Steuer / 27,5 %).
  Der Verlusttopf wird chronologisch geführt: Jeder Jahresanfang startet bei 0,
  Verluste erhöhen den Topf, positive Erträge (Verkäufe, Dividenden brutto
  inkl. ausländischer Quellensteuer, AGE brutto) verbrauchen ihn. Gebuchte
  Steuerkorrekturen verbrauchen den Topf nur für bereits versteuerte, nicht
  schon durch den Topf gedeckte positive Erträge (Bruttoverbrauch aus
  Korrekturbetrag, anteiligem Steueranteil der Quelle und Steuersatz der
  zugeordneten Quelle). Ist der Topf geleert, wird der positive Überschuss als
  positiver Verlustausgleichswert angezeigt und weitergeführt. Ausstehende
  Steuerkorrekturen werden mit dem zum jeweiligen Dividendentermin verfügbaren
  Topf geschätzt, wenn noch keine passende dividendenbezogene Steuerkorrektur
  gebucht wurde. Mehrdeutige oder nicht zuordenbare Steuerkorrekturen haben
  keine sichere Quelle und verbrauchen keinen Topf. Gebuchte Steuerkorrekturen werden in der `--list`-Ausgabe bei
  eindeutiger Zuordnung mit ihrer Herkunft in Klammern ergänzt (z. B. Verkauf,
  Dividende oder ausschüttungsgleiche Erträge).
- Stornierte, abgelaufene, abgelehnte oder nicht ausgeführte Orders und Steuerkorrekturen werden ignoriert.

## Datenfallstricke aus dem echten Export

Trade Republic hat die Event-Strukturen mehrfach geändert:

- `TRADING_TRADE_EXECUTED`: normale Käufe/Verkäufe.
- `TRADING_SAVINGSPLAN_EXECUTED` (`Sparplan ausgeführt`) und `SAVEBACK_AGGREGATE`
  (`Saveback`) sind Käufe, auch wenn im Untertitel kein „Kauf“ steht.
- `TRADING_SAVINGSPLAN_EXECUTED` kann in `Transaktion` zusätzlich ein
  verschachteltes `action.payload` mit `Aktienkurs`, `Aktien` und `Summe`
  enthalten.
- `SSP_CORPORATE_ACTION_CASH*` mit Untertitel `Tilgung`: Wert wird aus
  `Bruttoertrag` gelesen, Stückzahl aus `Aktien entfernt`. Die Daten stehen in
  getrennten Tabellen `Übersicht` (`Aktien entfernt`) und `Geschäft`
  (`Bruttoertrag`, `Steuer`, `Gesamt`).
- Bei Tilgungen ist die ISIN im Details-Header-Icon (`logos/<ISIN>/v2`) zu finden.
  Das Top-Level-Icon/Avatar zeigt oft die Underlying-Aktie und ist falsch.
- Bardividenden gibt es in zwei Layouts: älter mit Tabellen `Übersicht`/`Geschäft`,
  Zeile `Steuer` und Header-Icon als Dict (`{"asset": "logos/<ISIN>/v2"}`) sowie
  neuer mit `Überblick`/`Transaktion`, Zeile `Steuern` und Header-Icon als String
  (`logos/<ISIN>/v2`). Beide Varianten werden geparst.
- Zahlenformate sind gemischt: deutsche Transaktionen (z. B. `1.000 × 12,34 €`)
  und englische Werte (z. B. `0.123456 x 9,99 €`, `123.000000`).
- Der äußere `Summe`-Wert ist netto. Bei Mini-Verkäufen mit Gebühr größer als
  Erlös kann er irreführend sein; dann den Bruttowert aus der verschachtelten
  `Summe` in `Transaktion.action.payload` verwenden. Der Parser liest dort den
  hinterlegten Betrag und berechnet ihn nicht selbst aus `shares × price`.
- Steuerkorrektur-Events können positive Rückerstattungen sein und stehen
  zeitlich nach der zugehörigen Buchung.

## Befehle

Die langen Befehle sind in `tr.py` hinterlegt; die Kurzbefehle sind:

```bash
python tr.py login          # Login mit --v2, speichert in .pytr/ im Projekt
python tr.py export         # Timeline/Events nach tr_export/ exportieren
python tr.py calc --year 2026
python tr.py calc --year 2026 --list
```

Direkt ohne Kurzbefehl:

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

Die langen pytr-Befehle in `tr.py` sind:

```bash
uvx --from git+https://github.com/pytr-org/pytr.git@refs/pull/392/merge pytr login --store_credentials --v2
uvx --from git+https://github.com/pytr-org/pytr.git@refs/pull/392/merge pytr dl_docs tr_export --export-transactions --export-format csv --v2
```

`tr.py` nutzt bewusst GitHubs Merge-Ref `refs/pull/392/merge`. Dieser Ref ist
immer der aktuelle pytr-`master`, in den der Fix aus PR #392 gemergt ist
(`SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT` wird als `TAXES` erkannt und nicht
mehr als unbekannt geloggt). Sobald PR #392 gemergt oder geschlossen ist, in
`tr.py` wieder auf `git+https://github.com/pytr-org/pytr.git` umstellen.

`--v2` bestätigt den Login in der Trade-Republic-App; Playwright bzw. ein
WAF-Token sind nicht nötig. VS Code nutzt über `.vscode/settings.json`
automatisch die `.venv`-Umgebung mit `pytest` und den Tests.

Der normale Lauf schreibt `CSV/verlusttopf_<year>_sales.csv` mit Verkäufen und
Tilgungen (ohne Steuerkorrekturen); der Ordner `CSV/` wird automatisch erstellt.
Zugangsdaten und Cookies von `tr.py` liegen in `.pytr/` im Projektordner
(gitignored), nicht in `~/.pytr/`.

## Tests und Datenschutz

- Standardmäßig verwenden alle Tests in `tests/` ausschließlich **anonymisierte oder
  synthetische** Daten. Die gemeinsame Fixture liegt in
  `tests/data/anonymized_test_data.json` und wird über `tests/conftest.py`
  (`anonymized_test_data`) geladen. Die Datei hat die Bereiche `events`
  (Event-Vorlagen) und `tax_report_text` (mehrzeiliger Report-Auszug). Sie enthält
  realistische Event-Strukturen (inkl. älterer/neuerer Dividenden-Vorlage,
  verschachteltem Sparplan-Payload und getrennten Tilgungs-Tabellen) sowie einen
  anonymisierten Steuerreport-Auszug, aber keine echten ISINs, Namen, Beträge,
  Daten, IDs oder URLs.
- Neue Event-Typen oder Parser-Änderungen mit anonymisierten Events in der Fixture
  oder mit synthetischen Events absichern. Keine echten Werte aus `tr_export/` in
  Fixture, Code, Tests, Kommentare oder Doku übernehmen.
- `tr_export/` ist gitignored und enthält sensible Exporte/PDFs. Reale Werte nur
  lokal zur Analyse nutzen. Der einzige Test, der lokal echte Dateien liest, ist
  der opt-in Steuerreport-Abgleich, der im Testcode über
  `RUN_LOCAL_TAX_REPORT_CHECK = True` (Kommentar darüber) aktiviert wird; er liest
  nur zur Laufzeit und schreibt keine Werte ins Repo.
- Alte Commits bzw. die Remote-Historie können noch echte Daten aus früheren
  Testversionen enthalten. History-Rewrite/Force-Push nur nach ausdrücklicher
  Zustimmung des Nutzers.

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

Zusätzlich gibt es `tests/test_tax_report_validation.py`: Standardmäßig testet er
den Parser gegen den anonymisierten Report-Auszug in
`tests/data/anonymized_test_data.json` (mit umgebrochenen Labels und mehreren
KZ-862-Abschnitten). Der Abgleich mit echten lokalen Reports ist opt-in und wird
im Testcode über die Konstante `RUN_LOCAL_TAX_REPORT_CHECK = True` (Kommentar
darüber) aktiviert. Dann wird jeder
lokal gefundene Jahres-Steuerreport unter `tr_export/Misc/Steuerbericht/*.pdf`
(Jahr aus dem Dateinamen, z. B. `Steuerbericht 2025`) gegen
`tr_export/all_events.json` geprüft. Fehlen Export oder Reports, wird der lokale
Check übersprungen. Die PDFs werden mit der Dev-Abhängigkeit `pdfplumber`
gelesen; `pdftotext` wird nicht benötigt. Der lokale Check liest aus jedem Report
den Saldo und die Dividenden, bildet daraus die Netto-Kapitalgewinne und
vergleicht sie mit der Berechnung des jeweiligen Jahres (Toleranz 0,5 EUR). Die
Toleranz ist nötig, weil Trade Republic die Beträge im Report auf Cent rundet,
während die Berechnung mit ungerundeten Durchschnittskosten weiterrechnet; die
Rundungen summieren sich über mehrere Verkäufe. Größere Abweichungen lassen den
Test fehlschlagen. Der Parser erkennt nur das bekannte Report-Layout; fehlt das
Layout in einem vorhandenen PDF, schlägt der lokale Check mit einer klaren
Meldung fehl, statt still zu überspringen.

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
- `build_loss_pot_history(trades, year, sales_entries=None, attribution=None)`
  baut das chronologische Verlusttopf-Ledger mit zwei Zuständen:
  `loss_pot` (Verlusttopf) und `positive_balance` (positiver
  Verlustausgleichswert). Verluste erhöhen `loss_pot`, positive Erträge
  verbrauchen ihn und legen den Überschuss in `positive_balance` ab. Gebuchte
  Korrekturen verbrauchen `loss_pot` (und den versteuerten Teil von
  `positive_balance`) nur, wenn die zugeordnete Quelle bei ihrer Buchung nicht
  vollständig vom Topf gedeckt war; der Bruttoverbrauch wird aus Korrekturbetrag,
  anteiligem Steueranteil der Quelle (auch bei Teil-Erstattungen) und Steuersatz
  berechnet. Mehrdeutige oder nicht zuordenbare Korrekturen verbrauchen keinen
  Topf. Die Anzeige zeigt `loss_pot`, solange er positiv ist, sonst
  `positive_balance`; beim Übergang von positivem Topf auf 0 wird
  `pot_emptied=True` gesetzt.
- `estimate_pending_tax_corrections(trades, year)` liefert
  `(estimated_total, entries)` für noch nicht gebuchte Dividenden-Steuerkorrekturen
  (`kind='tax_estimate'`). Die Schätzung nutzt den chronologischen Topf und den
  zum Dividendentermin tatsächlich verfügbaren Anteil (`offset_amount`) sowie
  die Grenze durch die letzte dividendenbezogene Korrektur. Die Buchungsfunktionen
  bleiben unverändert. Die CLI übergibt `history` und die einmal berechnete
  Attribution, damit die Auswertung nicht doppelt läuft.
- `_attribute_tax_corrections(trades, year)` ordnet positive Steuerkorrekturen
  einmalig für Ausgabe und Schätzung zu: eindeutige Verkaufsteuer- oder
  Dividenden-/AGE-Erstattungen (einzeln oder als Suffix), danach ein eindeutiger
  naher Teilabgleich für gekürzte Dividenden-/AGE-Korrekturen, danach ein
  teilweiser Verkaufs-Erstattungsfall. Rückgabe ist
  `(references, latest_dividend_correction, sources)`; `sources` enthält pro
  Korrektur die zugeordneten Quellen mit dem jeweils verbrauchten Steueranteil
  (`{"trade": ..., "tax": ...}`) für den Topfverbrauch, auch bei teilweisen
  Verkaufs-Erstattungen. Mehrdeutige Korrekturen bekommen keine Referenz und
  gelten für die Schätzung als dividendenbezogen; sie verbrauchen keinen Topf.
- `parse_trade_event` liefert für versteuerte Dividenden/Ausschüttungen
  `side='dividend'` mit `net`, `tax`, `isin` und `event_type`; `load_trades` nimmt
  diese Records auf. US-Dividenden werden mit 12,5 % des Bruttoertrags
  (österreichische KESt nach 15 % US-Quellensteuer) geschätzt, Ausschüttungen mit
  der vollen einbehaltenen Steuer. AGE verwenden für die Kostenbasis-Erhöhung
  die Schätzung Steuer / 27,5 %.
- `tax_correction_references(trades, year)` und `_latest_dividend_correction()`
  nutzen beide `_attribute_tax_corrections()`; `entry_label()` zeigt die
  Referenz bei `kind='tax'` in Klammern. Unklare Korrekturen bleiben ohne
  Referenz.
- In `avg_realized_detailed` erhöhen AGE die Kostenbasis des Fonds um den
  Bruttoertrag (`pos['cost'] += gross`), ohne den Gewinn im Buchungsjahr zu
  verändern; die Erhöhung wirkt bei späteren Verkäufen/Tilgungen. Fehlt der
  Bestand, wird eine Warnung ausgegeben.
- `tr.py` ist der Einstieg für die Kurzbefehle; er patcht `pytr` auf `.pytr/` im
  Projektordner, nutzt den Merge-Ref von PR #392 auf Basis des aktuellen
  pytr-`master` und nutzt `--v2` für Login und Export.
- Tabellen werden über `print_table()` mit festen Spaltenbreiten und
  ausgerichteten `|`-Trennzeichen ausgegeben. `--list` zeigt `Datum`,
  `Produkt/Ereignis`, `Betrag (EUR)`, `Topf-Wirkung (EUR)` und
  `Verlusttopf (EUR)`; vor einer Zeile, die den Topf leert, wird die Linie
  `Verlustausgleichstopf geleert, ab jetzt werden wieder Steuern gezahlt`
  ausgegeben. Die Verlusttopf-Zelle zeigt danach den positiven
  Verlustausgleichswert statt 0.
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
  alte Steuerreports lokal vorhanden sind, die Gegenprobe optional aktivieren
  (`RUN_LOCAL_TAX_REPORT_CHECK = True` im Testcode), `uv run pytest -q
  tests/test_tax_report_validation.py` ausführen und danach wieder auf `False`
  stellen.
