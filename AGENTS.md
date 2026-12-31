# AGENTS.md

Hinweise für Coding-Agents, die an diesem Projekt arbeiten.
Die Nutzeranleitung steht in `README.md`, weiterführende Details in `docs/DETAILS.md`.

## Architektur & Überblick

`compute_avg_cost.py` berechnet aus dem Trade-Republic-Timeline-Export (`all_events.json`) den realisierten Gewinn/Verlust für ein Steuerjahr nach österreichischer Logik mit gleitendem Durchschnitt pro ISIN. Die Implementierung liegt im Paket `verlusttopf/`:

- `constants.py`: Konstanten für Parser, Steuerlogik, Farben und Ausgabe.
- `parsing.py`: Zahlen-/Timestamp-/Event-Parsing (`_parse_timestamp` Python-3.10-kompatibel inkl. `Z` und `±HHMM`) und `load_trades()` (`None`- und zeitzonensicheres Sortieren).
- `realized.py`: gleitender Durchschnitt, realisierte Gewinne/Verluste, AgE-AK-Erhöhung, Ausschluss von Krypto (`_is_crypto_trade`, § 93 Abs. 7 EStG) und steuerfreien Ausschüttungen (`_is_tax_free_distribution`, § 4 Abs. 12 EStG) jeweils mit Warnung.
- `taxstate.py`: Dividenden-/AgE-Erstattungsschätzung, Erkennung hoher ausländischer Quellensteuer (`_has_excess_foreign_withholding`: Nicht-`AT` mit `tax - gross * 27,5 % > 0,015`) und `TaxState`.
- `corrections.py`: Zuordnung gebuchter Steuerkorrekturen (inkl. Memoisierungs-Fix in `_subset_sum_matches`: `dead.add(key)` nur ohne neuen Treffer) und Referenztexte.
- `ledger.py`: chronologischer Verlusttopf (`zip(..., strict=True)`) und Schätzung offener Steuerkorrekturen.
- `formatting.py`: Zahlen-/Farbformatierung, Produktgruppen, Tabellen und `Gesamtrechnung`.
- `cli.py`: CLI-Ablauf, Jahres-Parsing (`25` → 2025, `5` → 2005), Ausgabe und CSV-Export.

`compute_avg_cost.py` bleibt als dünner Kompatibilitäts-Einstieg erhalten und übergibt seinen Modul-Namespace an `verlusttopf.cli.main()`, damit Monkeypatches (z. B. `load_trades`, `_attribute_tax_corrections`, `avg_realized_detailed`, `print_table`, `print_summary`, `CSV_DIR`) weiter wirken.

## Fachliche Kernregeln

- Gemeinsamer 27,5-%-Topf (§ 93 Abs. 6 EStG) für Aktien, ETFs/Fonds und verbriefte Derivate. **Krypto (`instrument_type == "crypto"`)** wird mit Warnung ausgeschlossen (eigener Topf nach § 93 Abs. 7 EStG).
- Gebühren/Spesen werden steuerlich ignoriert (`§ 20 Abs. 2` iVm `§ 27a Abs. 4 Z 2 EStG`).
  - Käufe: Kostenbasis = Bruttokaufwert ohne Gebühr.
  - Verkäufe: Erlös = Bruttoerlös (`gross_total` aus der inneren Transaktionstabelle; sonst Netto-`Summe` + Gebühr + Steuer).
  - Tilgungen (`Tilgung`): zählen als Verkauf; steht `Bruttoertrag` im Event, wird dieser auch in `gross_total` gespeichert (keine doppelte Steueraddition in `realized.py`). Nur beim Netto-Fallback (`Gesamt`/`Summe`/`amount_net`) bleibt `gross_total = None`.
- Dividenden (`SSP_CORPORATE_ACTION_CASH` mit Untertitel `Bardividende`/`Ausschüttung`) und AgE (`SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT`) werden als `side='dividend'` gelesen.
  - **Steuerfreie Ausschüttungen** (Nicht-AgE mit `tax == 0` und `net > 0`) werden nicht in den § 93 Abs. 6 Verlusttopf gebucht und erzeugen eine Warnung (Hinweis auf mögliche Einlagenrückgewähr, § 4 Abs. 12 EStG).
  - **AgE** erhöhen die Anschaffungskosten des Fonds um den geschätzten Bruttoertrag (`tax / 27,5 %`). TR-Exporte und AgE-PDFs enthalten keine OeKB-Daten oder QSt-Anrechnung; im Docstring von `_age_gross_income()` vermerkt.
  - **Ausländische Quellensteuer:** Für US-Dividenden und Nicht-`AT`-Dividenden mit `_has_excess_foreign_withholding()` wird sowohl in `_dividend_tax_base()` als auch in `_ledger_dividend_income()` mit `12,5 %` AT-KESt gerechnet.
- **Chronologischer Verlusttopf (`TaxState`):** Jedes Jahr startet bei `0`; Verluste erhöhen `loss_pot`, positive Erträge verbrauchen ihn und legen den Überschuss in `positive_balance` ab. Angezeigt werden `Guthaben` (`positive_balance`), `V-Topf` (`loss_pot`, entspricht der TR-App-Anzeige) und `Saldo` (`positive_balance - loss_pot`).
  - Jedes positive Einkommen speichert `offset` (topfgedeckter Steueranteil) und `tax` (Steuer auf Überschuss `remaining`). Korrekturen tilgen zuerst `offset` (keine Wirkung auf Topf/Guthaben), dann `tax` (`positive_balance` und `loss_pot` sinken um `tax / rate`, soweit der Topf reicht).
  - Ohne eindeutige Quelle nutzt das Ledger `consume_aggregate(amount)` (zuerst `offset`, dann `tax` anteilig je Satz; Beträge > offene Steuer + `0,05 €` bleiben wirkungslos).
- Stornierte, abgelaufene, abgelehnte oder nicht ausgeführte Orders und Steuerkorrekturen werden ignoriert.

## Datenfallstricke aus dem echten TR-Export

- `TRADING_SAVINGSPLAN_EXECUTED` (`Sparplan ausgeführt`) und `SAVEBACK_AGGREGATE` (`Saveback`) sind Käufe, auch ohne „Kauf“ im Untertitel; Sparpläne können ein verschachteltes `action.payload` enthalten.
- Bei `Tilgung` stehen `Aktien entfernt` (`Übersicht`) und `Bruttoertrag`/`Steuer`/`Gesamt` (`Geschäft`) in getrennten Tabellen; die ISIN liegt im Details-Header-Icon (`logos/<ISIN>/v2`), nicht im Top-Level-Avatar.
- Bardividenden existieren in zwei Layouts (`Übersicht`/`Geschäft` + `Steuer` + Icon-Dict vs. `Überblick`/`Transaktion` + `Steuern` + Icon-String). Die Stückzahl steht in `Aktien`, die Dividende je Aktie in `Dividende pro Aktie`/`Dividende je Aktie` (Originalwährung); der Event-Betrag ist EUR.
- Gemischte DE/EN-Zahlenformate (`1.000 × 12,34 €`, `0.123456 x 9,99 €`, `123.000000`).
- Äußeres `Summe` ist netto; bei Mini-Verkäufen mit Gebühr > Erlös den Bruttowert aus `Transaktion.action.payload` verwenden.
- Steuerkorrektur-Events folgen zeitlich der zugehörigen Buchung und zählen nach Buchungsjahr (`timestamp.year == year`).
- Im Steuerreport sind Zinsen (KZ 860, 25 % KESt) und der nicht-automatische Abschnitt (inkl. dortiger KZ-862-Zeile) nicht Teil des Verlusttopfs. In der KZ-936-Detailtabelle steht in `Anzahl Anteile` eine Stückzahl, der Ertrag unter `Höhe der Einkünfte`.
- `extract_instrument_type()` sucht `instrumentType` rekursiv im Event (neuere Templates verschachteln ihn im Support-Chat-Payload).

## Befehle & Tooling

```bash
python tr.py login                        # Login mit --v2, speichert in .pytr/
python tr.py export                       # Timeline/Events & PDFs nach tr_export/
python tr.py calc -y 26                   # Standardansicht (auch 2026; 5 = 2005)
python tr.py calc -y 26 -c                # Standardansicht + CSV-Export (Aliasse: --csv, -e, --export)
python tr.py calc -y 26 --securities       # Wertpapier-Details (Alias --sec)
python tr.py csv -y 26                    # nur CSV-Export, Konsole nur Erfolgsmeldung
python tr.py csv -y 26 -d                 # CSV-Export + Anzeige (Aliasse: -s, --display, --show)

# Direkt ohne tr.py
python compute_avg_cost.py --events ./tr_export/all_events.json --year 26
python compute_avg_cost.py csv --events ./tr_export/all_events.json --year 26 -d

# Entwicklung & Verifikation
uv sync
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
uv run pyright
```

- `pyproject.toml` enthält `[tool.pyright] include = ["compute_avg_cost.py", "tr.py", "verlusttopf", "tests"]`; die `uvx`-Laufzeitimporte in `tr.py` nutzen gezieltes `# pyright: ignore[reportMissingImports]`.
- `tr.py` nutzt `git+https://github.com/pytr-org/pytr.git@refs/pull/392/merge` (Fix für `SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT`). Sobald PR #392 gemergt oder geschlossen ist, auf `git+https://github.com/pytr-org/pytr.git` umstellen.
- CSV-Export: `CSV/verlusttopf_<year>.csv` (Ordner wird bei Bedarf erstellt; topfrelevante Buchungen mit Kopfzeile, Semikolon, Dezimalkomma, ohne Farben/Zeilenumbruch, UTF-8 mit BOM via `utf-8-sig`, damit Excel `€`, `ä` und `Ä` korrekt anzeigt); nur für Jahre mit mindestens einem geladenen TR-Trade (`timestamp.year == year`), sonst Meldung `Keine TR-Daten für <year>: keine CSV erstellt.` ohne Ordner/Datei; die Erfolgsmeldung zeigt den aufgelösten absoluten Pfad, im TTY als OSC-8-Hyperlink mit `file:///`-Ziel (`_format_csv_link`), sonst als einfachen absoluten Pfad. `calc` schreibt nur mit `-c`/`--csv`/`-e`/`--export`; `csv` schreibt immer und zeigt mit `-d`/`-s`/`--display`/`--show` zusätzlich die Auswertung. In der CSV heißen die Ereignisse `TaxCorr` und `TaxCorrEst`.

## Tests & Datenschutz

- Standardtests in `tests/` nutzen ausschließlich anonymisierte/synthetische Daten (`tests/data/anonymized_test_data.json` via `tests/conftest.py`). **Keine echten Werte** aus `tr_export/` in Code, Fixtures, Tests, Kommentare oder Doku übernehmen.
- `tr_export/` und `.pytr/` sind gitignored.
- Der lokale Steuerreport-Abgleich in `tests/test_tax_report_validation.py` ist opt-in über `RUN_LOCAL_TAX_REPORT_CHECK = True` (nutzt `pdfplumber`, prüft `Saldo - Dividenden` gegen die Wertpapier-Summe mit Toleranz `0,50 €`; nach dem Prüfen wieder auf `False` setzen).
- History-Rewrite/Force-Push nur nach ausdrücklicher Zustimmung des Nutzers.

## Ausgabe- und Code-Konventionen

- Python 3.10+, Laufzeit nur Standardbibliothek.
- `avg_realized(trades, year)` bleibt als 3er-Wrapper; `avg_realized_detailed(..., include_tax_entries=False)` liefert 4 Werte `(realized_total, entries, warnings, tax_corrections)`.
- `build_loss_pot_history(trades, year, sales_entries=None, attribution=None)` nutzt `zip(..., strict=True)`, baut `description`/`label` direkt ohne `.removeprefix(...)` und liefert zusätzlich die Kompatibilitätsfelder `display_signed`, `display_change`, `display_pot`.
- `_attribute_tax_corrections(trades, year, sale_profits=None)` liefert `(references, latest_dividend_correction, sources)`. Priorität in `_match_correction`: eindeutige exakte Teilsumme → eindeutige Einzel-/Suffix-Treffer → eindeutiger naher Teilabgleich (≤31 Tage, ≥50 %) → partielle Verkaufs-Erstattung (älteste zuerst).
- `estimate_pending_tax_corrections(trades, year, history=None, attribution=None)` nutzt `offset_amount` aus dem chronologischen Ledger und die Grenze `latest_dividend_correction`.
- Tabellen über `print_table()` mit festen Breiten, `COLOR_TABLE_HEADER`, `display_sign()`-Schwelle (`0,005`), Farben sind in der Konsolenausgabe immer aktiv (keine Farbdeaktivierung); nur die CSV bleibt farbfrei. Lange Beschreibungen (`wrap_columns={2: MAX_DESCRIPTION_WIDTH}`, über 60 Zeichen) werden bevorzugt an `; `-Grenzen, sonst an Leerzeichen auf Fortsetzungszeilen umgebrochen; dort ist nur die Beschreibungsspalte gefüllt und um vier Leerzeichen eingerückt; eine Fortsetzungszeile, die mit `Dividenden:` beginnt, nutzt `Divs:`; weitere Zeilen nach einer `Divs:`- oder `AgE:`-Zeile sind zusätzlich um die Breite des Präfixes plus Leerzeichen (`len("Divs: ")` bzw. `len("AgE: ")`) eingerückt und beginnen unter dem ersten Titel der jeweiligen Zeile. Footer-Zeilen werden nie umgebrochen.
  - Standardansicht beginnt mit `VT-Reset` / `Jahresstart: V-Topf auf 0 gesetzt` (`<Jahr>-01-01`, `0,00`), zeigt `Datum | Ereignis | Produkt / Beschreibung | Betrag | Steuer | T-Änderung | Guthaben | V-Topf | Saldo` und endet mit `Gesamt | Wertpapiere`. Unter der Überschrift `Topfrelevante Buchungen <Jahr>:` stehen sechs Legendenzeilen (`Betrag - ...` bis `Saldo - ...`), gefolgt von einer Leerzeile vor der Tabelle.
  - `print_summary()` gibt `Gesamtrechnung` (fett, ohne Doppelpunkt) mit einer einzeiligen Block-Kurzbeschreibung darunter, den beiden oberen Blöcken (Wertpapiere links, Steuerkorrekturen rechts, `SUMMARY_BLOCK_GAP = 16`), dem Dividenden-&-AgE-Block darunter und dem Abschlussblock (`Verlustausgleichstopf`, optionaler Aufschlüsselungszeile `Guthaben − Verlusttopf (≈ TR-App)` wenn beide `> 0`, sowie bei positivem Saldo `Gezahlte Gesamtsteuer auf Wertpapiere` mit kompaktem Hinweis auf ausl. Quellensteuer und nicht abgezogene Schätzungen) aus.
  - `--securities` (`--sec`) zeigt `Details pro Verkauf/Tilgung` und darunter dieselbe `Gesamtrechnung`.
- Zahlen in Konsole und CSV mit Dezimalkomma (`format_number`, `format_signed`, `format_shares`); Produktnamen bleiben unverändert, außer dass Unicode-Leerzeichen in TR-Titeln beim Parsen zu normalen Leerzeichen werden (`_normalize_title`: z. B. U+00A0, U+202F, U+2009, Tabulatoren; `€`, `ä`, `Ä` bleiben erhalten); in der CSV werden nur `Tax Corr` → `TaxCorr` und `Tax Corr est.` → `TaxCorrEst` ersetzt.
- Datumsspalte `<Jahr>-MM-TT`; Datumsangaben in `Produkt / Beschreibung` nur in Steuerkorrektur-Verweisen als `TT.MM.` (ohne Jahr); Dividendenbeschreibungen enthalten `Titel, X Stk. * Dividende je Aktie = Gesamt` (Währung aus dem Export; bei mehr als einem Währungszeichen ohne auffüllende zweite Null, z. B. `10,00 NOK` → `10,0 NOK`, `7,60 NOK` → `7,6 NOK`); nur der Titel ist in der Dividendenfarbe, die Rechnung bleibt farblos (`cell_prefix_colors` in `print_table()`), AgE-Beschreibungen nur den Titel in AgE-Farbe. Verkaufsbeschreibungen (`kind == "sale"`, `format_sale_description`) ergänzen `Titel, X Stk. (ISIN)`, wenn der Titel nicht mit `Long`/`Short` beginnt und die Gesamtlänge `<= MAX_DESCRIPTION_WIDTH` (60) bleibt; sonst und bei Tilgungen bleibt es bei `Titel (ISIN)`.
- Ereignisspalte nutzt `Dividende`, `Tax Corr` bzw. `Tax Corr est.`; Summary-Texte bleiben ausgeschrieben (`Steuerkorrekturen (Rückerstattungen)`).
- `docs/beispiel.svg` lässt die Spaltenlegende und geschätzte Steuerkorrekturen (`Tax Corr est.`) samt Summenhinweis weg, damit das Beispielbild kompakt bleibt; die Ereignisspalte ist auf die dort vorkommenden Ereignisnamen ausgelegt. Die Konsole zeigt weiterhin die vollständige Legende und Schätzungen.
- AgE-Zeilen zeigen `Betrag` ohne `+` in `COLOR_EVENT_AGE` und `Steuer` in `COLOR_RED`; andere Zeilen bleiben vorzeichengefärbt bzw. neutral.
- Nach Änderungen immer `uv run pytest -q`, `uv run ruff check .`, `uv run ruff format --check .` und `uv run pyright` prüfen.
