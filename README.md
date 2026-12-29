# TR KESt-Rechner

CLI zur Berechnung realisierter Gewinne und Verluste aus einem Trade-Republic-Timeline-Export (`all_events.json`) für ein Steuerjahr nach österreichischer Logik: gleitende Durchschnittskosten pro ISIN, ein gemeinsamer Topf mit 27,5 % KESt, Vernachlässigung von Gebühren, Erhöhung der Anschaffungskosten bei AgE (ausschüttungsgleichen Erträgen, geschätzt aus der einbehaltenen Steuer) sowie Schätzung ausstehender Dividenden-Steuerkorrekturen.

Dieses Projekt basiert auf [technischer-walzer/tr_verlustausgleichsstopf](https://github.com/technischer-walzer/tr_verlustausgleichsstopf) mit Fehlerbehebungen und Ergänzungen.

## Schnellstart

Voraussetzungen: Python 3.10+, [uv](https://github.com/astral-sh/uv) für `login`/`export` und ein Trade-Republic-Konto.

```bash
python tr.py login   # einmalig: Telefonnummer & PIN eingeben, login mit TR-App bestätigen
python tr.py export  # Timeline/Events nach tr_export/ laden
python tr.py calc
```

`calc` benötigt nur die Python-Standardbibliothek. `login` und `export` nutzen `uvx`.

`calc` zeigt standardmäßig die topfrelevanten Buchungen (ohne Käufe) inklusive Steuerkorrekturen und die Zusammenfassung und schreibt die Detail-CSV in den Ordner `CSV/`. Ohne `--year` wird das aktuelle Jahr berechnet; mit `--year` ist ein bestimmtes oder älteres Jahr möglich, z. B. `python tr.py calc --year 2025`.

Die Wertpapieransicht mit realisierten Gewinnen/Verlusten und der Tabelle pro Verkauf/Tilgung gibt es über `--securities` (Kurzform `--sec`). Die Tabelle enthält nur Verkäufe und Tilgungen von Wertpapieren; die `Gesamtrechnung` darunter bleibt vollständig (inklusive Steuerkorrekturen und Dividenden & AgE).

```bash
python tr.py calc --securities
```

`--list` und `--all` bleiben als explizite Optionen möglich und zeigen ebenfalls die Standardansicht.

Befehlshinweise:

- `login`: speichert Zugangsdaten und Cookies nur lokal in `.pytr/` (gitignored).
- `export`: legt `all_events.json`, weitere Exporte und PDFs in `tr_export/` ab (gitignored).
- `calc`: startet `compute_avg_cost.py` mit `tr_export/all_events.json`; Standard ist die Topf-/Ereignisübersicht, `--securities` (Kurzform `--sec`) zeigt die Verkaufs-/Tilgungsdetails in der Tabelle nur für Wertpapiere; die `Gesamtrechnung` bleibt vollständig.

## Ausgabe verstehen

- **Wertpapiere (Verkäufe/Tilgungen):** realisierter Gewinn/Verlust nach gleitendem Durchschnitt. Gebühren werden steuerlich ignoriert.
- **Steuerkorrekturen:** bereits gebuchte Steuerrückerstattungen, getrennt ausgewiesen. In der Standardtabelle steht die Herkunft bei eindeutiger Zuordnung in `Produkt / Beschreibung` (z. B. `Verkauf: ...`, `Dividende: ...` oder `AgE: ...`).
- **Steuerkorrektur (geschätzt):** Schätzung für versteuerte Dividenden/AgE, für die noch keine Korrektur gebucht ist – nur mit dem Verlusttopf, der zum jeweiligen Dividendentermin verfügbar war. Wird als eigene Zeile in der Gesamtrechnung ausgewiesen.
- Die Standardtabelle (`calc`, ehemals `--list`) hat die Spalten `Datum`, `Ereignis`, `Produkt / Beschreibung`, `Betrag`, `Steuer`, `T-Änderung` und `Verlusttopf`. `Ereignis` zeigt `Verkauf`, `Tilgung`, `Dividende`, `AgE`, `Steuerkorrektur` oder `Steuerkorrektur (geschätzt)`; `Produkt / Beschreibung` zeigt das Produkt bzw. die Korrekturherkunft. Käufe (auch Sparplan/Saveback) werden nicht angezeigt. Vor der Überschrift `Topfrelevante Buchungen <Jahr>:` steht eine Leerzeile; die Überschrift ist fett in der Akzentfarbe und enthält keinen Klammerzusatz. Eine Trennlinie aus `-` und `+` steht vor und nach den Spaltenüberschriften; alle Spaltenüberschriften nutzen dieselbe Akzentfarbe. Die Überschriften der `--securities`-Ansicht sind ebenfalls fett in dieser Akzentfarbe.
- Die Spalte `Ereignis` nutzt Farben pro Gruppe: `Verkauf` blau, `Tilgung` violett, `Dividende` gold, `AgE` türkis, `Steuerkorrektur` orange und `Steuerkorrektur (geschätzt)` gedämpft orange. Bei `Dividende` und `AgE` ist auch `Produkt / Beschreibung` in der Gruppenfarbe markiert. Dieselben Farben nutzt die `Gesamtrechnung` für die zugehörigen Zeilen (Verkäufe/Tilgungen, Steuerkorrekturen nach Herkunft, Dividenden, AgE).
- `Betrag` ist die Gutschrift (grün) oder der Abzug (rot). `Steuer` zeigt einbehaltene Steuer positiv und bei 0 nur `0`; bei gebuchten `Steuerkorrektur`-Zeilen steht dort der negative Betrag (z. B. `-292,26`) im gedämpften Grün der `T-Änderung`, bei `Steuerkorrektur (geschätzt)` weiterhin `-`. Die Summe der `Steuer`-Spalte ergibt die gezahlte Gesamtsteuer (bei negativem Netto wird sie in der Summenzeile als `0` angezeigt). Farben werden nur im interaktiven Terminal gesetzt; `NO_COLOR` deaktiviert sie.
- In der Standardtabelle ist der Verlusttopf-Wert der letzten Ereigniszeile fett. Darunter folgt eine Trennlinie aus Bindestrichen und ein `+`, dann eine Summenzeile ohne Datum mit `Gesamt` / `Wertpapiere`: In `Betrag` steht der gesamte realisierte Gewinn/Verlust der Wertpapiere (nicht die Summe der `Betrag`-Spalte, weil dort auch Dividenden und Steuererstattungen stehen), in `Steuer` die gezahlte Gesamtsteuer, in `T-Änderung` ein Bindestrich und in `Verlusttopf` der Wert der letzten Ereigniszeile. Die Zellen `Betrag` und `Verlusttopf` der Summenzeile sind fett und grün bzw. rot; die `Steuer`-Zelle ist fett in Gold. Unter der Summenzeile folgt wieder eine Trennlinie; danach bleiben zwei Leerzeilen vor `Gesamtrechnung`.
- `T-Änderung` ist die Differenz des angezeigten Verlusttopf-Werts zur vorherigen Zeile: Guthabenaufbau bzw. weniger Verlust dezent grün, Abzug bzw. Verlust dezent rot. Bei `Steuerkorrektur`-Zeilen ohne Änderung und bei `Steuerkorrektur (geschätzt)` steht dort `-` statt `0,00`. Die Spalte `Verlusttopf` ist die rechteste Spalte und trägt ein Vorzeichen: negativ (rot) bedeutet Verlusttopf, positiv (grün) bedeutet positiver Verlustausgleichswert.
- In der Chronologie erhöhen Verluste den Topf, positive Erträge verbrauchen ihn; gebuchte Steuerkorrekturen verbrauchen nur den Topf für bereits versteuerte, nicht schon durch den Topf gedeckte Erträge.
- Wenn der Topf geleert wird, zeigt die Verlusttopf-Zelle nicht 0, sondern den positiven Verlustausgleichswert mit `+` (Überschuss, mit dem ein späterer Verlust noch steuerfrei ausgeglichen werden könnte).
- Nach der Ereignistabelle der Standardansicht (`calc`) und auch nach der Detailtabelle des `--securities`-Laufs zeigt `Gesamtrechnung` dieselbe Hierarchie als Tabelle mit Beträgen links und Beschriftungen rechts. Die Überschrift `Gesamtrechnung` ist fett in derselben Akzentfarbe wie die Ereignistabellenüberschrift und hat keinen Doppelpunkt; davor stehen zwei Leerzeilen. In der Tabelle stehen links die rechtsbündig ausgerichteten Beträge ohne `€` und rechts die Beschriftungen (Unterpunkte mit `- ` davor). Die Blöcke sind durch Trennlinien aus `-` abgesetzt, die mindestens bis zur rechten Kante der Tabelle davor reichen; vor dem letzten Block stehen zwei Trennlinien direkt untereinander. Der Block `Wertpapiere (Verkäufe/Tilgungen)` steht links, der Block `Steuerkorrekturen (Rückerstattungen)` rechts daneben; zwischen dem Ende des Wertpapier-Textblocks und dem trennenden `|` liegen zwei Tab-Breiten (16 Leerzeichen); der Block `Dividenden & AgE (brutto)` steht unter dem Wertpapier-Block, und sein Sigma-Zeichen ist vertikal mit dem der Wertpapiere ausgerichtet. Zwischen den Zeilen steht keine Leerzeile, und außen gibt es keine `|`-Seitenkanten. Die Gliederung: `Wertpapiere (Verkäufe/Tilgungen)` nach Produktgruppe (`ETF/Fonds`, `Aktien`, `Derivate/Zertifikate`, `Krypto`, `Sonstige`), `Steuerkorrekturen (Rückerstattungen)` (`aus Verkäufen`, `aus Tilgungen`, `aus Dividenden`, `aus AgE`, `gemischt`, `keine genaue Zuordnung möglich`, dazu eine geschätzte Korrektur falls vorhanden) und `Dividenden & AgE (brutto)` mit der Summe der Bruttosummen von `Dividenden` und `AgE`. Die Unterpunkte `Dividenden` und `AgE` nennen in Klammern rechts die einzelnen Produkte (Aktie/ETF) mit ihrem Bruttobetrag; mehrfache Zahlungen desselben Produkts sind summiert (bei gleichem Titel mit unterschiedlicher ISIN getrennt und mit ISIN ergänzt), sortiert absteigend nach Betrag, und zu lange Listen werden innerhalb der Breite der Gesamtrechnung umgebrochen. Die drei Summenzeilen `Wertpapiere (Verkäufe/Tilgungen)`, `Steuerkorrekturen (Rückerstattungen)` und `Dividenden & AgE (brutto)` tragen vor dem Betrag ein großes Sigma mit Gleichheitszeichen (`Σ = `); die Unterpunkte nicht. Die Wertpapier-Summe ist der realisierte Gewinn/Verlust, nicht der Erlös; der Erlös je Verkauf/Tilgung steht nur in der Detailtabelle. Hauptwerte sind grün bzw. rot, die Unterpunkte nutzen ein anderes, gedämpftes Grün bzw. Rot. Der letzte Block ist `Verlustausgleichstopf`: negativ = Verlusttopf, positiv = versteuertes Guthaben (positiver Verlustausgleichswert). Der Text nach dem Topf-Wert erscheint in einer prägnanten Farbe, der Text nach der Gesamtsteuer in einer anderen; der Gesamtsteuer-Wert hat dieselbe Farbe wie seine Beschriftung. Ist der Wert positiv, werden drei Zeilen fett ausgegeben; die dritte ist `Gezahlte Gesamtsteuer auf Wertpapiere`: Summe der einbehaltenen Steuern aus Verkäufen, Dividenden und AgE abzüglich gebuchter Steuerkorrekturen; negative Netto-Werte werden als `0,00` angezeigt. Geschätzte, noch nicht gebuchte Korrekturen werden nicht abgezogen. Der Wert stammt aus den Export-Events und kann deshalb leicht vom KESt-Wert im Steuerreport abweichen, etwa durch Quellensteuer-Anrechnung und Rundung. Eine Kontrollsumme über alle Bestandteile gibt es nicht.
- Die Detailtabelle des `--securities`-Laufs (`Details pro Verkauf/Tilgung`) hat die Spalten `Datum`, `Ereignis`, `Produkt / Beschreibung`, `Stück`, `Erlös`, `Einstandskosten`, `Gewinn / Verlust` und `Steuer`. `Einstandskosten` sind die Anschaffungskosten der verkauften bzw. getilgten Stücke (gleitender Durchschnitt, ohne Gebühren; AgE erhöhen die Kostenbasis). `Ereignis` ist `Verkauf` (blau) oder `Tilgung` (violett); `Gewinn / Verlust` ist grün bei Gewinn und rot bei Verlust und steht links neben `Steuer`. Die Tabelle hat wie die Standardtabelle je eine Trennlinie vor und nach den Spaltenüberschriften, nutzt dieselbe Akzentfarbe für Überschriften und Spaltenüberschriften und wird mit einer Trennlinie abgeschlossen. In der Ereignistabelle stehen Dividenden und Steuerkorrekturen nur in der Standardansicht; die `Gesamtrechnung` ist in beiden Ansichten gleich. Käufe werden nicht angezeigt.
- Die CSV enthält nur Verkäufe und Tilgungen mit den Spalten `date;title;isin;shares;proceeds_eur;cost_basis_eur;profit_eur` (Dezimalkomma, Produktnamen unverändert).

## Genauigkeit

Die Berechnung ist eine Näherung. Trade Republic rundet Beträge im Steuerreport auf Cent, während die Berechnung mit ungerundeten Durchschnittskosten weiterrechnet. Dadurch sind Rundungsdifferenzen möglich; eine Abweichung von weniger als 0,5 € zum Steuerreport ist normal. Größere Abweichungen sollten geprüft werden.

## Abgrenzung zum Steuerreport

- Maßgeblich für den Verlusttopf ist der Abschnitt zum automatischen Verlustausgleich im Steuerreport. Zinsen und Einkünfte im Abschnitt zum nicht automatischen Verlustausgleich (z. B. die KZ-862-Zeile dort) sind steuerlich relevant, gehören aber nicht in den Verlusttopf. Sie werden nicht als Dividenden oder Steuerkorrekturen gebucht.
- Die Tabellen des bekannten Reportlayouts nennen keine Währung. Für den Verlusttopf zählen die EUR-Beträge aus dem Export; Reportzeilen außerhalb des automatischen Verlustausgleichs werden nicht übernommen.
- In der KZ-936-Detailtabelle (`Ausschüttungsgleiche Erträge`) ist die Spalte `Anzahl Anteile` keine Einnahme. Maßgeblich ist `Höhe der Einkünfte`.

## Was das Skript berücksichtigt

- Ausgeführte Käufe, Verkäufe, Sparpläne, Saveback-Käufe, Tilgungen und Steuerkorrekturen.
- Produktgruppen für die Zusammenfassung kommen aus dem TR-Feld `instrumentType` (`stock`, `fund`, `derivative`, `crypto`) mit Titel-Fallback für Tilgungen und Altdaten.
- AgE erhöhen die Anschaffungskosten des Fonds um ihren Bruttoertrag; der Bruttoertrag wird aus der einbehaltenen Steuer geschätzt (Steuer / 27,5 %).
- Versteuerte Dividenden und AgE für die Steuerkorrektur-Schätzung.
- Stornierte, abgelaufene oder abgelehnte Orders werden ignoriert.
- Ein gemeinsamer Verlusttopf für alle Wertpapiere; ein gleitender Durchschnittspreis pro ISIN.
- Fehlende frühere Käufe führen zu einer Warnung und einem zu niedrigen Kostensatz.
- Keine steuerliche Beratung, keine Teilfreistellungen/Quellensteuer; rein gleitender Durchschnitt.

## Projektstruktur

Die Berechnung liegt im Paket `verlusttopf/` (`constants.py`, `parsing.py`, `realized.py`, `corrections.py`, `ledger.py`, `formatting.py`, `cli.py`). `compute_avg_cost.py` ist der Kompatibilitäts-Einstieg und leitet an `verlusttopf.cli` weiter; die Aufrufwege `python compute_avg_cost.py ...` und `tr.py calc` bleiben gleich. Die Standardansicht ist jetzt die Topf-/Ereignisübersicht; die Verkaufs-/Tilgungsdetails gibt es mit `--securities` (Kurzform `--sec`).

## Direkt ohne Kurzbefehl

```bash
python compute_avg_cost.py --events ./tr_export/all_events.json
```

Weitere Optionen zeigt `--help`. Die CSV landet im Ordner `CSV/` relativ zum aktuellen Arbeitsordner; mit `tr.py calc` immer im Projektordner.

## Steuerkorrektur-Schätzung im Detail

Wenn bei einer Dividende oder AgE Steuer gezahlt wurde, für die noch keine passende Steuerkorrektur gebucht ist, schätzt das Skript die ausstehende Korrektur aus der chronologischen Topf-Reihenfolge:

- Berücksichtigt werden versteuerte Dividenden/AgE nach der letzten dividendenbezogenen Steuerkorrektur; später hinzukommende Verluste verbrauchen nicht rückwirkend den Topf früherer Dividenden.
- Gebuchte Steuerkorrekturen verbrauchen den Topf nur, soweit sie bereits versteuerte, nicht schon durch den Topf gedeckte positive Erträge betreffen (auch bei teilweisen Verkaufs-Erstattungen). Mehrdeutige oder nicht zuordenbare Korrekturen verbrauchen keinen Topf.
- US-Dividenden: 12,5 % des Bruttoertrags (österreichische KESt; die 15 % US-Quellensteuer sind nicht erstattbar).
- AgE: volle einbehaltene Steuer.
- Andere Länder: volle einbehaltene Steuer als Näherung, maximal 27,5 % des Bruttoertrags.
- Die Schätzung ist durch den verfügbaren Verlusttopf begrenzt (höchstens 27,5 % des negativen Topfs).
- Die Schätzung ist keine gebuchte Steuerkorrektur und ersetzt keine steuerliche Beratung.

## Typische Fehler

- `Credentials file not found`: `python tr.py login` erneut ausführen.
- `all_events.json not found`: zuerst `python tr.py export` im Projektordner ausführen.
- `uvx wurde nicht gefunden`: [uv](https://github.com/astral-sh/uv) installieren.

## Entwicklung und Tests

`uv sync` ist nur für die Entwicklung nötig und installiert die Dev-Abhängigkeiten (`pytest`, `ruff`, `pyright`, `pdfplumber`) in `.venv`:

```bash
uv sync
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
uv run pyright
```

## Lizenz

MIT, siehe `LICENSE`.
