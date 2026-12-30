# AGENTS.md

Hilfreiche Hinweise für Coding-Agents, die an diesem Projekt arbeiten.
Die Nutzeranleitung steht in `README.md`; diese Datei enthält Regeln, Tests und
Entwicklungsdetails für Coding-Agents.

## Worum geht es?

`compute_avg_cost.py` berechnet aus dem Trade-Republic-Timeline-Export
(`all_events.json`) den realisierten Gewinn/Verlust für ein Steuerjahr nach
österreichischer Logik mit gleitendem Durchschnitt pro ISIN. Die Implementierung
liegt im Paket `verlusttopf/`:

- `constants.py`: Konstanten für Parser, Steuerlogik, Farben und Ausgabe.
- `parsing.py`: Zahlen-/Event-Parsing und `load_trades()`.
- `realized.py`: gleitender Durchschnitt und realisierte Gewinne/Verluste.
- `taxstate.py`: Dividenden-/AgE-Erstattungsschätzung und `TaxState` (Verlusttopf,
  versteuerte Lots und erstattbare Steueranteile je Ertrag).
- `corrections.py`: Zuordnung der Steuerkorrekturen und Quelltexte (Labels).
- `ledger.py`: chronologischer Verlusttopf und ausstehende Steuerkorrekturen.
- `formatting.py`: Zahlen-/Farbformatierung, Produktgruppen, Tabellen und Summary.
- `cli.py`: CLI-Ablauf, Ausgabe und CSV-Export.

`compute_avg_cost.py` bleibt als dünner Kompatibilitäts-Einstieg erhalten und
re-exportiert die bisherigen Namen für `import compute_avg_cost as cv`, Tests und
`python compute_avg_cost.py`. `main()` übergibt den Namespace dieses Moduls an
die CLI, damit Monkeypatches auf Namen, die die CLI direkt verwendet (z. B.
`load_trades`, `_attribute_tax_corrections`, `_colors_enabled`,
`avg_realized_detailed`, `print_table`, `print_summary`, `CSV_DIR`), weiter
wirken.

Wichtig:

- Ein gemeinsamer Topf mit 27,5 % KESt (wie im Projekt und in den Tests beschrieben).
  Das ist gewollt; Nicht-Aktien-Typen erzeugen deshalb keine Warnung.
- Gebühren/Spesen werden für die steuerliche Bemessungsgrundlage ignoriert.
- Käufe: Kostenbasis = Bruttokaufwert ohne Gebühr.
- Verkäufe: Erlös = Bruttoerlös vor Gebühr und Steuer; `Summe` im Event ist netto.
- Tilgungen (`Tilgung`) zählen als Verkauf mit dem Bruttoertrag und der Kostenbasis
  des Zertifikats.
- Steuerkorrekturen (`SSP_TAX_CORRECTION`) werden separat gesammelt und in der
  Gesamtrechnung nach Herkunft ausgewiesen. Sie sind keine Wertpapier-Verkäufe,
  reduzieren aber die `Gezahlte Gesamtsteuer auf Wertpapiere` und können den Topf verbrauchen.
- Dividenden (`SSP_CORPORATE_ACTION_CASH` mit Untertitel `Bardividende`) und
  AgE (ausschüttungsgleiche Erträge; `SSP_CORPORATE_ACTION_DIVIDEND_EQUIVALENT`)
  werden als `side='dividend'` gelesen. AgE erhöhen die Anschaffungskosten des
  Fonds um den Bruttoertrag (geschätzt als einbehaltene Steuer / 27,5 %).
  Der Verlusttopf wird chronologisch geführt: Jeder Jahresanfang startet bei 0,
  Verluste erhöhen den Topf, positive Erträge (Verkäufe, Dividenden brutto
  inkl. ausländischer Quellensteuer, AgE brutto) verbrauchen ihn; der Überschuss
  wird in `positive_balance` geführt. Angezeigt wird der Saldo
  `positive_balance - loss_pot` (positiv Guthaben, negativ Verlusttopf); die
  Tabelle zeigt Guthaben und Verlusttopf zusätzlich getrennt. Jeder positive
  Ertrag teilt die erstattbare Steuer in einen Anteil für den bei Buchung vom
  Topf gedeckten Bruttoteil (`offset`) und einen Anteil für den versteuerten
  Überschuss (`tax` auf `remaining`). Gebuchte Steuerkorrekturen tilgen zuerst
  `offset` (ohne Wirkung auf Topf oder Guthaben), dann `tax`: dabei sinken
  `positive_balance` um `tax / rate` (maximal `remaining`) und `loss_pot` um
  denselben Bruttobetrag, soweit der Topf reicht. Teil-Erstattungen lassen die
  Reststeuer offen; eindeutige Teilsummen mehrerer offener Restbeträge werden
  erkannt. Ohne eindeutige Quelle verbraucht eine Korrektur die offenen
  erstattbaren Steuern des Buchungsjahres (topfgedeckte Steuer zuerst, dann
  Lot-Steuer anteilig je Satz); übersteigt der Betrag die offene Steuer um mehr
  als 0,05 €, bleibt sie wirkungslos. Ausstehende Steuerkorrekturen werden mit
  dem zum jeweiligen Dividendentermin verfügbaren Topf geschätzt, wenn noch keine
  passende dividendenbezogene Steuerkorrektur gebucht wurde. Gebuchte
  Steuerkorrekturen werden in der Standardausgabe bei eindeutiger Zuordnung mit
  ihrer Herkunft in Klammern ergänzt (z. B. Verkauf, Dividende oder AgE);
  gemischte Quellen werden mit `; ` verbunden, nicht zuordenbare Korrekturen
  bleiben ohne Referenz.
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
- Der Steuerreport enthält neben dem automatischen Verlustausgleich einen
  Abschnitt für Einkünfte, die nicht im automatischen Verlustausgleich
  berücksichtigt werden (z. B. Zinsen und die KZ-862-Zeile in diesem
  Abschnitt). Diese Beträge gehören nicht in den Verlusttopf und dürfen nicht
  als Dividenden- oder Steuerkorrektur-Event gebucht werden. Der lokale
  Report-Abgleich prüft nur den automatischen Abschnitt. Die Tabellen des
  bekannten Reportlayouts nennen keine Währung; maßgeblich sind die EUR-Beträge
  aus dem Export.
- In der KZ-936-Detailtabelle (`Ausschüttungsgleiche Erträge`) steht in der
  Spalte `Anzahl Anteile` eine Stückzahl. Die Einkünfte stehen unter
  `Höhe der Einkünfte`; die Stückzahl darf nicht als Bruttoertrag geparst
  werden.

## Befehle

Die langen Befehle sind in `tr.py` hinterlegt; die Kurzbefehle sind:

```bash
python tr.py login          # Login mit --v2, speichert in .pytr/ im Projekt
python tr.py export         # Timeline/Events nach tr_export/ exportieren
python tr.py calc --year 2026            # Standard: Topfrelevante Buchungen + Gesamtrechnung (Kurzform -y)
python tr.py calc --year 2026 --securities  # Wertpapier-Tabelle: Verkäufe/Tilgungen (Alias --sec)
```

Direkt ohne Kurzbefehl:

```bash
# Standardausgabe: Topfrelevante Buchungen (ohne Käufe) inkl. Steuerkorrekturen + Gesamtrechnung
python compute_avg_cost.py --events ./tr_export/all_events.json --year 2026
# --list und --all sind weiterhin explizit möglich und entsprechen der Standardausgabe

# Wertpapier-Tabelle (Alias: --sec): Verkaufs-/Tilgungstabelle + vollständige Gesamtrechnung
python compute_avg_cost.py --events ./tr_export/all_events.json --year 2026 --securities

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
Tilgungen (ohne Steuerkorrekturen); die Spalten sind
`date;title;isin;shares;proceeds_eur;cost_basis_eur;profit_eur` (Dezimalkomma,
Produktnamen unverändert); der Ordner `CSV/` wird automatisch erstellt.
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
vergleicht sie mit der Berechnung des jeweiligen Jahres (Toleranz 0,5 €). Die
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
  `entries` zusätzlich Steuerkorrekturen (`kind='tax'`) chronologisch, am selben
  Tag nach Verkäufen/Dividenden einsortiert. Steuerkorrekturen zählen nach
  Buchungsjahr (`timestamp.year == year`). Jeder Verkaufs-/Tilgungseintrag
  enthält `tax` (einbehaltene Steuer) und `instrument_type` für die Detailtabelle
  und die Produktgruppen. `_scan_sales(trades, year)` liefert Verkaufseinträge
  und `{id(trade): profit}` für alle Verkäufe; `_all_sale_profits(trades)` wird
  von der Attributierung genutzt, wenn keine `sale_profits` übergeben werden.
- `build_loss_pot_history(trades, year, sales_entries=None, attribution=None)`
  baut das chronologische Verlusttopf-Ledger mit einem `TaxState`:
  `loss_pot` (Verlusttopf), `positive_balance` (positiver
  Verlustausgleichswert) und `tokens` je positivem Ertrag (`offset`, `tax`,
  `remaining`, `rate`, `total`, `trade`). Verluste erhöhen `loss_pot`, positive
  Erträge verbrauchen ihn und legen den Überschuss in `positive_balance` ab.
  Verkäufe zählen ihre einbehaltene Steuer als `tax` (gedeckelt durch Überschuss
  × Satz, Rest als `offset`; Verluste mit einbehaltener Steuer erhalten nur
  `offset`). Dividenden/AgE teilen ihre erstattbare Steuer proportional auf den
  vom Topf gedeckten Teil (`offset`) und den Überschuss (`tax`) auf. Korrekturen
  verbrauchen die Quellenanteile aus `attribution[2]` über
  `TaxState.consume_sources(source_items, year=year)` (zuerst `offset`, dann
  `tax`; Quellen aus Vorjahren werden im Buchungsjahr nicht konsumiert).
  Ohne Quelle nutzt das Ledger `TaxState.consume_aggregate(amount)`: erst
  topfgedeckte Steuer, dann Lot-Steuer anteilig je Token-Satz; Beträge über der
  offenen Steuer plus 0,05 € bleiben wirkungslos. Jede Korrekturzeile trägt
  `pot_consumed` (Topfminderung), `gross_consumed` (Minderung von
  `positive_balance` und Lots) und `offset_amount` (bei Erträgen der vom Topf
  gedeckte Bruttoteil). Beim Übergang von positivem Topf auf 0 wird
  `pot_emptied=True` gesetzt. Jede Zeile enthält zusätzlich `event`,
  `description`, `tax` (einbehaltene Steuer positiv, Korrekturen negativ),
  `saldo` (`positive_balance - loss_pot`) und `saldo_change` (Differenz zur
  Vorzeile); Tabelle und Summary nutzen den Saldo als angezeigten Wert. Die
  bisherigen Bucket-Felder bleiben als Kompatibilitätsfelder erhalten:
  `display_signed` (zeigt `loss_pot` negativ, solange er positiv ist, sonst
  `positive_balance`), `display_change` (Differenz von `display_signed` zur
  Vorzeile) und `display_pot` (bisheriger positiver Betrag).
- `estimate_pending_tax_corrections(trades, year)` liefert
  `(estimated_total, entries)` für noch nicht gebuchte Dividenden-Steuerkorrekturen
  (`kind='tax_estimate'`). Die Schätzung nutzt den chronologischen Topf und den
  zum Dividendentermin tatsächlich verfügbaren Anteil (`offset_amount`) sowie
  die Grenze durch die letzte dividendenbezogene Korrektur. Die Buchungsfunktionen
  bleiben unverändert. Die CLI übergibt `history` und die einmal berechnete
  Attribution, damit die Auswertung nicht doppelt läuft.
- `_attribute_tax_corrections(trades, year, sale_profits=None)` ordnet positive
  Steuerkorrekturen einmalig für Ausgabe und Schätzung zu. Die Attributierung
  spielt alle Trades chronologisch mit einem `TaxState` pro Jahr nach; offene
  Quellen bleiben im eigenen Jahr und im Januar des Folgejahres verfügbar.
  `_match_correction` prüft zuerst eine eindeutige exakte Teilsumme über alle
  offenen Restbeträge (Cent-genau; mehrdeutige Teilsummen gelten als unmatched),
  dann eindeutige Einzel-/Suffix-Treffer bei Verkaufsteuern bzw.
  Dividenden-/AgE-Erstattungen, danach einen eindeutigen nahen Teilabgleich für
  gekürzte Dividenden-/AgE-Korrekturen (≤31 Tage, ≥50 %) und zuletzt eine
  teilweise Verkaufs-Erstattung gegen die ältesten offenen Verkaufsteuern.
  Bleibt kein Treffer, bucht die Attribution `consume_aggregate(amount)` im
  Buchungsjahr. Rückgabe ist `(references, latest_dividend_correction, sources)`;
  `sources` enthält pro Korrektur die zugeordneten Quellen mit dem jeweils
  verbrauchten Steueranteil (`{"trade": ..., "tax": ...}`) für den
  Topfverbrauch, auch bei Teil-Erstattungen. Zugeordnete Korrekturen bekommen
  eine Referenz (`Verkauf: ...`/`Verkäufe vom ...`/`Dividende: ...`/`AgE: ...`;
  gemischte Quellen mit `; ` verbunden), damit Tabelle und Korrekturherkunft
  konsistent bleiben. Nicht zuordenbare Korrekturen bekommen keine Referenz und
  gelten für die Schätzung als dividendenbezogen.
- `parse_trade_event` liefert für versteuerte Dividenden/Ausschüttungen
  `side='dividend'` mit `net`, `tax`, `isin` und `event_type`; `load_trades` nimmt
  diese Records auf. US-Dividenden werden mit 12,5 % des Bruttoertrags
  (österreichische KESt nach 15 % US-Quellensteuer) geschätzt, Ausschüttungen mit
  der vollen einbehaltenen Steuer. AgE verwenden für die Kostenbasis-Erhöhung
  die Schätzung Steuer / 27,5 %. Bei Tilgungen wird die Steuer aus der Zeile
  `Steuer`/`Steuern` gelesen (Fallback 0). `extract_instrument_type()` sucht den
  TR-`instrumentType` rekursiv im Event (neuere Templates verschachteln ihn im
  Support-Chat-Payload) und speichert ihn als `instrument_type` für die
  Produktgruppen der Zusammenfassung.
- `tax_correction_references(trades, year)` und `_latest_dividend_correction()`
  nutzen beide `_attribute_tax_corrections()`; `entry_label()` zeigt die
  Referenz bei `kind='tax'` in Klammern. Unklare Korrekturen bleiben ohne
  Referenz. `latest_dividend_correction` gilt nur für Korrekturen im Zieljahr;
  alles außer eindeutig reinen Verkäufen zählt als dividendenbezogen.
- In `avg_realized_detailed` erhöhen AgE die Kostenbasis des Fonds um den
  Bruttoertrag (`pos['cost'] += gross`), ohne den Gewinn im Buchungsjahr zu
  verändern; die Erhöhung wirkt bei späteren Verkäufen/Tilgungen. Fehlt der
  Bestand, wird eine Warnung ausgegeben.
- `tr.py` ist der Einstieg für die Kurzbefehle; er patcht `pytr` auf `.pytr/` im
  Projektordner, nutzt den Merge-Ref von PR #392 auf Basis des aktuellen
  pytr-`master` und nutzt `--v2` für Login und Export.
- Tabellen werden über `print_table()` mit festen Spaltenbreiten und
  ausgerichteten `|`-Trennzeichen ausgegeben. Je eine Trennlinie steht vor und
  nach den Spaltenüberschriften sowie am Tabellenende; die Spaltenüberschriften
  nutzen alle `COLOR_TABLE_HEADER`. Die Standardansicht (`calc`, weiterhin `--list`/`--all`)
  zeigt `Datum`, `Ereignis`, `Produkt / Beschreibung`, `Betrag`, `Steuer`,
  `T-Änderung`, `Guthaben`, `Verlusttopf` und `Saldo`; Käufe (side=buy, inkl.
  Sparplan/Saveback) werden nicht angezeigt. Die Standardtabelle beginnt immer
  mit einer reinen Anzeigezeile `Initialisierung` (Datum `<Jahr>-01-01`, Produkt
  `Verlustausgleichstopf`, `Betrag`/`Steuer`/`T-Änderung` `-`, `Guthaben`,
  `Verlusttopf` und `Saldo` jeweils `0,00`, ohne eigene Farbe); sie ist nicht
  Teil von `history`, Summary, CSV oder `--securities` und wird auch bei leerem
  Jahr mit Summenzeile gedruckt. `Guthaben` zeigt `positive_balance` und
  `Verlusttopf` zeigt `loss_pot` jeweils als positiven Betrag; `Saldo` zeigt
  `saldo = positive_balance - loss_pot` mit Vorzeichen (`+` Guthaben, `-`
  Verlusttopf). `T-Änderung` ist `saldo_change` (Differenz des Saldos zur
  Vorzeile). Bei gebuchten `Steuerkorrektur`-Zeilen steht in der Spalte `Steuer`
  der negative Betrag (`-amount`) in `COLOR_MUTED_GREEN` (wie positive
  `T-Änderung`), bei `Steuerkorrektur (geschätzt)` weiterhin `-`; die Summe der
  Spalte entspricht `total_paid_tax(history)` (negative Netto-Werte werden als 0
  angezeigt). Bei numerischer Steuer 0 steht dort `0` statt `0,00`. In der
  Spalte `T-Änderung` steht bei `Steuerkorrektur` ohne Saldoänderung und bei
  `Steuerkorrektur (geschätzt)` `-` statt `0,00`; der Erstattungs- oder
  Schätzbetrag steht in `Betrag`. Geschätzte Korrekturen zeigen die
  Guthaben-/Verlusttopf-/Saldo-Werte des jeweiligen Tages.
  `print_table(..., cell_colors=..., bold_cells=..., footer_rows=...,
  use_color=...)` färbt und fettet Zellen erst nach dem Auffüllen (Breiten
  bleiben korrekt). `bold_cells` ist ein Set von `(row_index, column_index)`;
  die letzten `footer_rows` Zeilen werden mit Trennlinien davor und danach
  abgesetzt. In der Standardansicht ist die Saldo-Zelle der letzten
  Ereigniszeile fett. Die Summenzeile (ohne Datum, `Gesamt` / `Wertpapiere`) nutzt
  `securities_total` für `Betrag`, `total_paid_tax(history)` für `Steuer` (wie
  `Gezahlte Gesamtsteuer auf Wertpapiere` in der Summary), `-` für `T-Änderung`
  und kopiert Guthaben, Verlusttopf und Saldo der letzten Ereigniszeile;
  `Betrag`, Guthaben, Verlusttopf und Saldo sind fett; die `Steuer`-Zelle ist
  fett in `COLOR_SUMMARY_TAX`.
  Nach der Summenzeile folgt eine Trennlinie und vor `Gesamtrechnung` bleiben
  zwei Leerzeilen. Die Ausgabe beginnt mit einer Leerzeile und der Überschrift
  `Topfrelevante Buchungen <Jahr>:` (fett in `COLOR_TABLE_HEADER`, ohne
  Klammerzusatz); die Überschrift der `--securities`-Ansicht ist ebenfalls fett in
  `COLOR_TABLE_HEADER`. Farben sind standardmäßig nur bei
  `sys.stdout.isatty()` und ohne `NO_COLOR` aktiv: Betrag grün/rot,
  T-Änderung dezent grün/rot, Guthaben grün, Verlusttopf rot, Saldo grün/rot nach
  Vorzeichen. Die Spalte `Ereignis` färbt Gruppen über
  `EVENT_COLORS` (Verkauf, Tilgung, Dividende, AgE, Steuerkorrektur,
  Steuerkorrektur geschätzt); bei Dividende und AgE nutzt auch
  `Produkt / Beschreibung` die Gruppenfarbe. `print_summary(..., use_color=...)`
  verwendet dieselben Farben für die zugehörigen Zeilen der Gesamtrechnung.
  Farbentscheidungen nutzen `display_sign()`, das
  dieselbe 0,005-Schwelle wie die Formatierung hat (keine farbige 0,00-Zelle).
  `display_change` ist die Differenz von `display_signed` zur Vorzeile;
  `saldo_change` ist die Differenz des angezeigten Saldos zur Vorzeile (bei
  Steuerkorrekturen, die nur topfgedeckte Steuer erstatten, 0).
- Nach der Ereignistabelle der Standardansicht (`calc`) und nach der
  Detailtabelle des `--securities`-Laufs gibt `print_summary()` dieselbe
  `Gesamtrechnung`-Hierarchie als Tabelle mit Beträgen links und Beschriftungen
  rechts aus. Davor stehen zwei
  Leerzeilen; die Überschrift `Gesamtrechnung` ist fett in `COLOR_TABLE_HEADER`
  und hat keinen Doppelpunkt: links rechtsbündig ausgerichtete Beträge ohne `€`, rechts die
  Beschriftungen; Unterpunkte (und Hinweiszeilen) beginnen mit dem Präfix
  `- ` statt mit Leerzeichen-Einzug. Der Wertpapier-Block steht links, der
  Steuerkorrekturen-Block rechts daneben; zwischen dem Ende des
  Wertpapier-Textblocks und dem trennenden `|` liegen `SUMMARY_BLOCK_GAP` = 16
  Leerzeichen (zwei Tab-Breiten). Der Dividenden-&-AgE-Block steht unter dem
  Wertpapier-Block, sein Sigma-Zeichen ist vertikal mit dem der Wertpapiere
  ausgerichtet. Die Blöcke sind durch Trennlinien aus `-` abgesetzt, die
  mindestens bis zur rechten Kante der davor gedruckten Tabelle reichen
  (`print_table()` gibt seine sichtbare Breite zurück, `print_summary(...,
  table_width=...)` nutzt sie als Mindestbreite); vor dem letzten Block stehen
  zwei Trennlinien direkt untereinander. Es gibt keine Leerzeilen zwischen den Zeilen und außen
  keine `|`-Seitenkanten. Hauptwerte
  färbt `sign_color()` grün/rot, Unterpunkte
  (`style="sub"`) nutzen `COLOR_MUTED_GREEN`/`COLOR_MUTED_RED`. Gliederung:
  Wertpapiere nach Produktgruppe (`security_category()`: `instrumentType`
  stock/fund/derivative/crypto mit Titel-Fallback), gebuchte Steuerkorrekturen
  nach Herkunft (`_tax_correction_breakdown()` aus den Attributionsquellen,
  Quellen mehrerer Familien unter `gemischt`, nicht zuordenbare Korrekturen
  unter `keine genaue Zuordnung möglich`, dazu
  eine geschätzte Korrektur falls vorhanden, in der Summary beschriftet als
  `Steuerkorrektur (geschätzt, noch nicht gebucht)`) und
  `_dividend_breakdown(history)` mit der Summe der Bruttosummen `Dividenden` und
  `AgE`; `_dividend_product_totals(history)` summiert die Bruttobeträge je
  Produkt (Titel und ISIN; bei mehreren ISINs je Titel wird die ISIN zur
  Unterscheidung angehängt), die Unterpunkte `Dividenden` und `AgE` listen sie
  in Klammern rechts (absteigend nach Betrag) und brechen lange Listen innerhalb
  der Summary-Breite um (`wrap_product_items`); die drei obersten Summenwerte
  (`Wertpapiere (Verkäufe/Tilgungen)`,
  `Steuerkorrekturen (Rückerstattungen)` und `Dividenden & AgE (brutto)`)
  stehen mit vorangestelltem `Σ = ` vor dem Betrag, die Unterpunkte nicht.
  Die Wertpapier-Summe ist der realisierte Gewinn/Verlust, nicht der Erlös
  (der Erlös steht nur in der Detailtabelle).
  Es gibt keine summierte Kontrollzeile über alle Bestandteile. Der letzte
  Block enthält die fett dargestellte Zeile `Verlustausgleichstopf` mit dem
  Saldo (`positive_balance - loss_pot`) und der Beschreibung, was positiv/negativ
  bedeutet; bei positivem Wert zeigt die
  Summary zusätzlich `Gezahlte Gesamtsteuer auf Wertpapiere` (Summe der `tax`-Werte aus der
  History: einbehaltene Steuern minus gebuchter Steuerkorrekturen, mindestens
  0). Geschätzte, noch nicht gebuchte Korrekturen werden nicht abgezogen. Der
  Wert kommt aus den Export-Events und kann leicht vom KESt-Wert des
  Steuerreports abweichen (Quellensteuer-Anrechnung, Rundung). Die drei Zeilen
  des positiven Abschlussblocks sind fett; der Text nach dem Topf-Wert nutzt
  `COLOR_SUMMARY_POT`, der Text nach der Gesamtsteuer `COLOR_SUMMARY_TAX` und
  der Gesamtsteuer-Wert nutzt dieselbe Farbe `COLOR_SUMMARY_TAX`.
  Beide Ausgaben zeigen dieselbe Summary; die Breite der Trennlinien folgt der
  jeweils davor gedruckten Tabelle.
- Die Detailtabelle des `--securities`-Laufs (`Details pro Verkauf/Tilgung`) nutzt `Ereignis`
  (`Verkauf`/`Tilgung`), `Produkt / Beschreibung` (Titel + ISIN, ohne Präfix),
  `Stück`, `Erlös`, `Einstandskosten` (`cost_basis`: gleitender
  Durchschnitt ohne Gebühren, inkl. AgE-Erhöhungen), `Gewinn / Verlust` und
  `Steuer` (rechts neben `Gewinn / Verlust`); `Ereignis` nutzt die
  Gruppenfarben für Verkauf/Tilgung; `Gewinn / Verlust` wird über
  `cell_colors` und `display_sign()` grün/rot gefärbt.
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
