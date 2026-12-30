# TR KESt-Rechner

CLI zur Berechnung realisierter Gewinne und Verluste aus einem Trade-Republic-Timeline-Export (`all_events.json`) für ein Steuerjahr nach österreichischer Logik: gleitende Durchschnittskosten pro ISIN, ein gemeinsamer Topf mit 27,5 % KESt, Vernachlässigung von Gebühren, Erhöhung der Anschaffungskosten bei AgE (ausschüttungsgleichen Erträgen, geschätzt aus der einbehaltenen Steuer) sowie Zuordnung gebuchter Steuerkorrekturen und Schätzung ausstehender Dividenden-/AgE-Steuerkorrekturen.

Dieses Projekt basiert auf [technischer-walzer/tr_verlustausgleichsstopf](https://github.com/technischer-walzer/tr_verlustausgleichsstopf) mit Fehlerbehebungen und Ergänzungen.

## Beispiel

![Beispielausgabe mit Farben](docs/beispiel.svg)

Käufe sind im Export vorhanden, werden in der Tabelle aber nicht angezeigt. Die CSV-Zeile und eventuelle Warnungen am Ende der Ausgabe sind hier weggelassen. Die Spalten und Blöcke werden unter [Ausgabe verstehen](#ausgabe-verstehen) erklärt.

## Schnellstart

Voraussetzungen: Python 3.10+, [uv](https://github.com/astral-sh/uv) für `login`/`export` und ein Trade-Republic-Konto.

```bash
python tr.py login   # einmalig: Telefonnummer & PIN eingeben, login mit TR-App bestätigen
python tr.py export  # Timeline/Events nach tr_export/ laden
python tr.py calc
```

`calc` benötigt nur die Python-Standardbibliothek. `login` und `export` nutzen `uvx`.

`calc` zeigt standardmäßig die topfrelevanten Buchungen (ohne Käufe) inklusive Steuerkorrekturen und die Zusammenfassung und schreibt die Detail-CSV in den Ordner `CSV/`. Ohne `--year` wird das aktuelle Jahr berechnet; mit `--year` (Kurzform `-y`) ist ein bestimmtes oder älteres Jahr möglich, z. B. `python tr.py calc --year 2025` oder `python tr.py calc -y 2025`.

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

`calc` zeigt zuerst die topfrelevanten Buchungen, danach die `Gesamtrechnung`. Käufe (auch Sparplan und Saveback) werden nicht angezeigt. Die Tabelle beginnt immer mit einer Zeile `Initialisierung` am 1.1. (Guthaben, Verlusttopf und Saldo jeweils `0,00`); sie zeigt nur den Startwert und ist keine Buchung.

Die wichtigsten Spalten der Ereignistabelle:

- `Ereignis`: `Initialisierung`, `Verkauf`, `Tilgung`, `Dividende`, `AgE`, `Steuerkorrektur` (bereits gebucht) oder `Steuerkorrektur (geschätzt)`.
- `Betrag`: realisierter Gewinn/Verlust, Ertrag oder Korrektur. Bei Verkäufen und Tilgungen steht dort der Gewinn/Verlust, nicht der Erlös.
- `Steuer`: einbehaltene Steuer positiv, bei gebuchten Steuerkorrekturen negativ, bei geschätzten Korrekturen `-`. Die Summe ist die gezahlte Gesamtsteuer (mindestens 0).
- `T-Änderung`: Änderung des Saldos gegenüber der Zeile davor. Bei Steuerkorrekturen ohne Saldoänderung und bei geschätzten Korrekturen steht dort `-`.
- `Guthaben`: versteuertes Guthaben, das mit späteren Verlusten verrechnet werden kann (immer positiv oder `0,00`).
- `Verlusttopf`: offener Verlusttopf (immer positiv oder `0,00`).
- `Saldo`: `Guthaben − Verlusttopf`. Negativ bedeutet Verlusttopf, positiv bedeutet versteuertes Guthaben.
- `Produkt / Beschreibung`: Produkt bzw. Herkunft einer Steuerkorrektur (z. B. `Verkauf: ...`), bei mehreren Quellen mit `; ` getrennt (z. B. `Verkäufe vom ...; AgE: ...`), sonst `keine genaue Zuordnung möglich`.

So funktioniert der Verlusttopf:

- Jedes Jahr startet bei 0. Verluste erhöhen den Topf; Gewinne, Dividenden und AgE (jeweils brutto) verbrauchen ihn zuerst.
- Ist der Topf leer, wird der Überschuss als positives Guthaben weitergeführt.
- Die Anzeige zeigt den Saldo aus Guthaben minus Verlusttopf. Intern bleiben beide Werte getrennt, damit Steuerkorrekturen der richtigen Quelle zugeordnet werden können.
- Gebuchte Steuerkorrekturen werden nach Möglichkeit eindeutig einer Quelle zugeordnet, auch als exakte Teilsumme mehrerer offener Restbeträge (z. B. Verkauf plus Rest einer AgE). Betrifft die Erstattung den bereits durch den Topf gedeckten Teil eines Ertrags, ändert sich am Topf nichts. Betrifft sie versteuertes Guthaben, sinkt dieses um den Bruttobetrag; der Topf sinkt im selben Ausmaß, soweit er reicht. Bleibt nach einer Teil-Erstattung ein Rest offen, steht er für spätere Korrekturen weiter zur Verfügung. Ist keine Quelle eindeutig zuordenbar, verbraucht die Korrektur die offenen erstattbaren Steuern des Buchungsjahres (zuerst topfgedeckte Steuer, dann versteuerte Anteile anteilig nach Satz) und bleibt ohne Quellenangabe; übersteigt der Betrag die offene Steuer um mehr als 0,05 €, bleibt sie wirkungslos. In der Gesamtrechnung stehen Erstattungen aus mehreren Arten unter `gemischt`.
- Eine `Steuerkorrektur (geschätzt)` ist eine Prognose für versteuerte Dividenden/AgE ohne passende Buchung. Sie ändert den Topf nicht und wird nicht von der gezahlten Gesamtsteuer abgezogen.

Die `Gesamtrechnung` fasst zusammen:

- **Wertpapiere (Verkäufe/Tilgungen):** realisierter Gewinn/Verlust nach gleitendem Durchschnitt, nach Produktgruppe. Gebühren werden steuerlich ignoriert.
- **Steuerkorrekturen (Rückerstattungen):** gebuchte Erstattungen nach Herkunft; offene Schätzungen stehen als eigene Zeile darunter.
- **Dividenden & AgE (brutto):** Bruttobeträge inklusive einbehaltener Steuer; die Produkte stehen mit ihren Beträgen dabei.
- **Verlustausgleichstopf:** der Saldo aus Guthaben minus Verlusttopf am Jahresende. Die Blöcke werden nicht zu einer Gesamtsumme addiert; der Topf wird chronologisch berechnet.
- **Gezahlte Gesamtsteuer auf Wertpapiere:** einbehaltene Steuern abzüglich gebuchter Steuerkorrekturen (mindestens 0). Geschätzte Korrekturen sind nicht abgezogen. Der Wert kann leicht vom Steuerreport abweichen (z. B. Quellensteuer, Rundung).

`--securities` zeigt statt der Ereignistabelle die Details pro Verkauf/Tilgung: `Erlös` (brutto vor Gebühr und Steuer), `Einstandskosten` (gleitender Durchschnitt ohne Gebühren, inkl. AgE-Erhöhungen), `Gewinn / Verlust` und `Steuer`. Die `Gesamtrechnung` bleibt gleich.

Farben heben Ereignisgruppen und Gewinn/Verlust hervor; `NO_COLOR` deaktiviert sie. Die CSV enthält nur Verkäufe und Tilgungen.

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

Die Berechnung liegt im Paket `verlusttopf/` (`constants.py`, `parsing.py`, `realized.py`, `taxstate.py`, `corrections.py`, `ledger.py`, `formatting.py`, `cli.py`). `compute_avg_cost.py` ist der Kompatibilitäts-Einstieg und leitet an `verlusttopf.cli` weiter; die Aufrufwege `python compute_avg_cost.py ...` und `tr.py calc` bleiben gleich. Die Standardansicht ist jetzt die Topf-/Ereignisübersicht; die Verkaufs-/Tilgungsdetails gibt es mit `--securities` (Kurzform `--sec`).

## Direkt ohne Kurzbefehl

```bash
python compute_avg_cost.py --events ./tr_export/all_events.json
```

Weitere Optionen zeigt `--help`. Die CSV landet im Ordner `CSV/` relativ zum aktuellen Arbeitsordner; mit `tr.py calc` immer im Projektordner.

## Steuerkorrektur-Schätzung im Detail

Wenn bei einer Dividende oder AgE Steuer gezahlt wurde, für die noch keine passende Steuerkorrektur gebucht ist, schätzt das Skript die ausstehende Korrektur aus der chronologischen Topf-Reihenfolge:

- Berücksichtigt werden versteuerte Dividenden/AgE nach der letzten dividendenbezogenen Steuerkorrektur; später hinzukommende Verluste verbrauchen nicht rückwirkend den Topf früherer Dividenden.
- Gebuchte Steuerkorrekturen sind bereits erstattet und verringern die verbleibende erstattbare Steuer, auch wenn noch kein Verlusttopf vorhanden ist (z. B. bei einer gekürzten AgE-Korrektur). Eindeutig zugeordnete Korrekturen verbrauchen nur den bereits versteuerten Teil (auch bei Teil-Erstattungen); Erstattungen der topfgedeckten Steuer ändern das Guthaben nicht. Nicht zuordenbare Korrekturen verbrauchen die offenen erstattbaren Steuern des Buchungsjahres (topfgedeckte Steuer zuerst, dann versteuerte Anteile anteilig nach Satz) und gelten für die Schätzung als dividendenbezogen.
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
