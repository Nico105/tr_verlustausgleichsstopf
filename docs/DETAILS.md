# Details & Hintergrund (Nutzer & Contributors)

Diese Datei ergänzt die [README.md](../README.md) um genauere Erklärungen zur Berechnungslogik, zum Steuerreport-Abgleich, zur Projektstruktur und zur Entwicklung.

## Verlusttopf- und Lot-Logik

- Jedes Steuerjahr startet mit `Guthaben = 0`, `Verlusttopf = 0` und `Saldo = 0` (Zeile `VT-Reset` am `<Jahr>-01-01`).
- Verluste erhöhen den `Verlusttopf`. Positive Erträge (realisierte Gewinne, Dividenden brutto inkl. ausländischer Quellensteuer, geschätzte AgE brutto) verbrauchen zuerst den `Verlusttopf`; der Überschuss wird im `Guthaben` als separates Lot gespeichert.
- Jeder positive Ertrag teilt die erstattbare Steuer in zwei Anteile:
  - **`offset`**: Steuer auf den Anteil, der bereits beim Ereignis vom Verlusttopf gedeckt war. Eine Erstattung davon ändert weder `Guthaben` noch `Verlusttopf`.
  - **`tax`**: Steuer auf den versteuerten Überschuss im `Guthaben`. Eine Erstattung davon senkt `Guthaben` und `Verlusttopf` jeweils um `tax / Steuersatz` (soweit der Topf reicht). Der `Saldo` (`Guthaben − Verlusttopf`) bleibt dabei unverändert.
- Gebühren/Spesen werden im Privatvermögen ignoriert (`§ 20 Abs. 2` iVm `§ 27a Abs. 4 Z 2 EStG`).
  - Käufe: Kostenbasis = Bruttokaufwert ohne Gebühr.
  - Verkäufe: Erlös = Bruttoerlös vor Gebühr und Steuer (`gross_total` aus der inneren Transaktionstabelle; sonst Netto-`Summe` + Gebühr + Steuer).
  - Tilgungen (`Tilgung`): zählen als Verkauf mit `Bruttoertrag` (oder Netto-Fallback + Steuer) und gleitender Kostenbasis des Zertifikats.
- AgE (ausschüttungsgleiche Erträge) erhöhen die Anschaffungskosten des Fonds um den geschätzten Bruttoertrag (`Steuer / 27,5 %`).
- Bei Dividenden zeigt die Beschreibung zusätzlich `X Stk. * Dividende je Aktie = Gesamt` in der Währung aus dem Export (`€`, `$`, `NOK`, ...); der Tabellen-`Betrag` bleibt in Euro. Bei mehr als einem Währungszeichen entfällt eine auffüllende zweite Null (`10,00 NOK` → `10,0 NOK`).
- Bei Verkäufen zeigt die Beschreibung `Titel, X Stk. (ISIN)`, wenn der Titel nicht mit `Long` oder `Short` beginnt und die Beschreibung höchstens 60 Zeichen lang bleibt; sonst und bei Tilgungen bleibt es bei `Titel (ISIN)`.

## Zuordnung und Schätzung von Steuerkorrekturen

Gebuchte `SSP_TAX_CORRECTION`-Events werden chronologisch offenen erstattbaren Steuern zugeordnet (eigenes Jahr sowie Jänner des Folgejahres für Vorjahres-Dezember):

1. **Eindeutige exakte Teilsumme** über alle offenen Restbeträge (Cent-genau; mehrdeutige Teilsummen gelten als nicht eindeutig).
2. **Eindeutige Einzel- oder Suffix-Treffer** bei offenen Verkaufssteuern bzw. Dividenden-/AgE-Restbeträgen.
3. **Eindeutiger naher Teilabgleich** für gekürzte Dividenden-/AgE-Korrekturen (`<= 31 Tage`, `>= 50 %`).
4. **Teil-Erstattung gegen älteste offene Verkaufssteuern** (falls der Betrag die Summe offener Verkaufssteuern nicht übersteigt).
5. **Fallback ohne eindeutige Quelle:** verbraucht die offenen erstattbaren Steuern des Buchungsjahres (zuerst `offset`, dann `tax` anteilig nach Satz) und bleibt ohne Quellenreferenz; übersteigt der Betrag die offene Steuer um mehr als `0,05 €`, bleibt er wirkungslos.

Eine **`Tax Corr est.`** (geschätzte Steuerkorrektur) wird für versteuerte Dividenden/AgE nach der letzten dividendenbezogenen Steuerkorrektur angezeigt, begrenzt durch den zum jeweiligen Termin verfügbaren Verlusttopf:

- **US-Dividenden:** `12,5 %` des Bruttoertrags (15 % US-Quellensteuer ist nicht über den Verlustausgleich erstattbar).
- **Nicht-AT-Dividenden mit offensichtlicher Quellensteuer > 15 %** (`tax - gross * 27,5 % > 1,5 ct`, z. B. DE/NO): ebenfalls `12,5 %` AT-KESt.
- **AgE:** volle einbehaltene Steuer.
- **Sonstige:** volle einbehaltene Steuer, höchstens `27,5 %` des Bruttoertrags.

Geschätzte Korrekturen ändern weder den Topf noch die `Gezahlte Gesamtsteuer auf Wertpapiere`.

## Abgrenzung zum Trade-Republic-Steuerreport

- Maßgeblich für den Verlusttopf ist ausschließlich der Abschnitt **„automatischer Verlustausgleich gemäß § 93 Abs. 6 EStG“**.
- Nicht in den Verlusttopf gehören u. a. Bankzinsen (KZ 860, 25 % KESt), der Abschnitt zum nicht automatischen Verlustausgleich (inkl. dortiger KZ-862-Zeile) sowie Kryptowährungen (§ 93 Abs. 7 EStG).
- In der KZ-936-Detailtabelle (`Ausschüttungsgleiche Erträge`) enthält `Anzahl Anteile` eine Stückzahl; der Ertrag steht in `Höhe der Einkünfte`.
- Trade Republic unterscheidet im Report zwischen **KZ 981/891** (§ 27 Abs. 3) und **KZ 982/895** (§ 27 Abs. 4). Für den gemeinsamen 27,5-%-Topf ist die Summe `KZ 981 + KZ 982 − KZ 891 − KZ 895` relevant; einzelne Produktgruppen können leicht anders zugeordnet sein.
- Bei Auslandsdividenden weist TR die anrechenbare Quellensteuer getrennt von der AT-KESt aus. Im Timeline-Export (`all_events.json`) steht meist nur die Gesamtsteuer, weshalb `Gezahlte Gesamtsteuer auf Wertpapiere` um die einbehaltene Quellensteuer höher liegen kann.

## Direkte Aufrufe & CSV-Export

Ohne `tr.py`-Kurzbefehl:

```bash
python compute_avg_cost.py --events ./tr_export/all_events.json --year 2026
python compute_avg_cost.py --events ./tr_export/all_events.json --year 2026 --securities
python compute_avg_cost.py --events ./tr_export/all_events.json --year 2026 --csv
python compute_avg_cost.py csv --events ./tr_export/all_events.json --year 2026
```

- `--year` versteht volle Jahre (`2026`) und Kurzformen (`26` = 2026, `5` = 2005); Standard ist das aktuelle Jahr.
- `calc` zeigt standardmäßig nur die Auswertung; `-c`, `--csv`, `-e` und `--export` schreiben zusätzlich die CSV.
- `csv` schreibt nur die CSV und gibt nur die Erfolgsmeldung mit absolutem Pfad aus; im Terminal ist der Pfad ein OSC-8-Link mit `file:///`-Ziel (Strg+Klick in Windows Terminal, VS Code oder mintty; die klassische PowerShell-Konsole/conhost unterstützt keine klickbaren Links). Warnungen werden in diesem stillen Modus unterdrückt. `-d`, `-s`, `--display` und `--show` zeigen zusätzlich die Auswertung inklusive Warnungen (wie `calc -c`).
- Die CSV wird nach `CSV/verlusttopf_<jahr>.csv` geschrieben (relativ zum aktuellen Arbeitsordner; über `tr.py` immer im Projektordner). Der Ordner `CSV/` wird bei Bedarf erstellt. Gibt es für das gewählte Jahr keine geladenen TR-Buchungen (Käufe, Verkäufe, Dividenden oder Steuerkorrekturen mit Datum in diesem Jahr), wird keine CSV und kein `CSV/`-Ordner angelegt; stattdessen erscheint `Keine TR-Daten für <jahr>: keine CSV erstellt.` Auch bei `calc --securities -c` zeigt die Konsole die Wertpapier-Details, während die CSV die Tabelle der topfrelevanten Buchungen enthält.
- Inhalt ist die Tabelle der topfrelevanten Buchungen ohne Farben und ohne Zeilenumbruch: Spalten (`;`-getrennt, Dezimalkomma) `Datum;Ereignis;Produkt / Beschreibung;Betrag;Steuer;T-Änderung;Guthaben;V-Topf;Saldo`. In der CSV heißen die Ereignisse `TaxCorr` und `TaxCorrEst`. Die Datei wird als UTF-8 mit BOM (`utf-8-sig`) geschrieben, damit Excel `€`, `ä` und `Ä` korrekt anzeigt. Unicode-Leerzeichen in TR-Titeln (z. B. geschütztes Leerzeichen U+00A0, schmales geschütztes Leerzeichen U+202F, schmales Leerzeichen U+2009) werden beim Einlesen zu normalen Leerzeichen normalisiert; `€`, `ä` und `Ä` bleiben erhalten.

## Projektstruktur

- `compute_avg_cost.py`: dünner Kompatibilitäts-Einstieg und Re-Exports für Tests/Aufrufer.
- `tr.py`: Kurzbefehle `login`, `export`, `calc`, `csv` (speichert Zugangsdaten/Cookies lokal in `.pytr/`, gitignored).
- `verlusttopf/`:
  - `constants.py`: Konstanten, Regex, Farbdefinitionen, Kategorien.
  - `parsing.py`: Zahlen-/Timestamp-/Event-Parsing und `load_trades()`.
  - `realized.py`: gleitender Durchschnitt, AgE-AK-Erhöhung, Krypto-/Einlagenrückgewähr-Filter.
  - `taxstate.py`: Dividenden-/AgE-Schätzung, QSt-Erkennung und `TaxState`.
  - `corrections.py`: Zuordnung gebuchter Steuerkorrekturen und Referenztexte.
  - `ledger.py`: chronologischer Verlusttopf und Schätzung offener Korrekturen.
  - `formatting.py`: Zahlen-/Farbformatierung, Tabellen und `Gesamtrechnung`.
  - `cli.py`: Argumente, Ausgabesteuerung, CSV-Export.

## Typische Fehler

- `Credentials file not found`: `python tr.py login` erneut ausführen.
- `all_events.json not found`: zuerst `python tr.py export` im Projektordner ausführen.
- `uvx wurde nicht gefunden`: [uv](https://docs.astral.sh/uv/) installieren.
- Warnung zu fehlendem Bestand: ältere Käufe fehlen im Export; Kostenbasis wird für den ungedeckten Teil mit `0` angesetzt.
- Warnung zu Ausschüttung ohne Steuerabzug: vermutlich steuerfreie Einlagenrückgewähr (`§ 4 Abs. 12 EStG`); Anschaffungskosten ggf. manuell prüfen.
- Warnung zu Kryptowährung: wird nicht im § 93 Abs. 6 Wertpapier-Topf berücksichtigt (§ 93 Abs. 7 EStG).

## Entwicklung, Tests & Datenschutz

Dev-Abhängigkeiten (`pytest`, `ruff`, `pyright`, `pdfplumber`) per `uv sync` installieren:

```bash
uv sync
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
uv run pyright
```

- Alle Standardtests in `tests/` nutzen ausschließlich anonymisierte oder synthetische Daten (`tests/data/anonymized_test_data.json`).
- `tr_export/` und `.pytr/` sind gitignored. Ein optionaler lokaler Abgleich gegen echte Steuerreport-PDFs unter `tr_export/Misc/Steuerbericht/` ist in `tests/test_tax_report_validation.py` über `RUN_LOCAL_TAX_REPORT_CHECK = True` aktivierbar (danach wieder auf `False` stellen).
