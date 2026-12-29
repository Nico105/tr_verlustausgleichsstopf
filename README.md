# TR KESt-Rechner

CLI zur Berechnung realisierter Gewinne und Verluste aus einem Trade-Republic-Timeline-Export (`all_events.json`) für ein Steuerjahr nach österreichischer Logik: gleitende Durchschnittskosten pro ISIN, ein gemeinsamer Topf mit 27,5 % KESt, Vernachlässigung von Gebühren, Erhöhung der Anschaffungskosten bei ausschüttungsgleichen Erträgen (geschätzt aus der einbehaltenen Steuer) sowie Schätzung ausstehender Dividenden-Steuerkorrekturen.

Dieses Projekt basiert auf [technischer-walzer/tr_verlustausgleichsstopf](https://github.com/technischer-walzer/tr_verlustausgleichsstopf) mit Fehlerbehebungen und Ergänzungen.

## Schnellstart

Voraussetzungen: Python 3.10+, [uv](https://github.com/astral-sh/uv) und ein Trade-Republic-Konto.

```bash
uv sync                     # einmalig: .venv mit Dev-Abhängigkeiten installieren
uv run python tr.py login   # einmalig: Telefonnummer & PIN eingeben, login mit TR-App bestätigen
uv run python tr.py export  # Timeline/Events nach tr_export/ laden
uv run python tr.py calc
```

Mit aktivierter `.venv` funktionieren auch `python tr.py ...`-Befehle.

`calc` gibt die Zusammenfassung aus und schreibt die Detail-CSV in den Ordner `CSV/`. Ohne `--year` wird das aktuelle Jahr berechnet; mit `--year` ist ein bestimmtes oder älteres Jahr möglich, z. B. `python tr.py calc --year 2025`.

Alle Buchungen inklusive Steuerkorrekturen anzeigen:

```bash
python tr.py calc --list
```

Befehlshinweise:

- `login`: speichert Zugangsdaten und Cookies nur lokal in `.pytr/` (gitignored).
- `export`: legt `all_events.json`, weitere Exporte und PDFs in `tr_export/` ab (gitignored).
- `calc`: startet `compute_avg_cost.py` mit `tr_export/all_events.json`.

## Ausgabe verstehen

- **Wertpapiere (Verkäufe/Tilgungen):** realisierter Gewinn/Verlust nach gleitendem Durchschnitt. Gebühren werden steuerlich ignoriert.
- **Steuerkorrekturen:** bereits gebuchte Steuerrückerstattungen, getrennt ausgewiesen und in der Gesamtsumme enthalten. In der `--list`-Tabelle steht bei eindeutiger Zuordnung in Klammern, worauf sich die Korrektur bezieht (z. B. `Verkauf`, `Dividende` oder `Ausschüttungsgleiche Erträge`).
- **Steuerkorrektur (geschätzt):** Schätzung für versteuerte Dividenden/Ausschüttungen, für die noch keine Korrektur gebucht ist – nur wenn der Wertpapiertopf im Minus ist. Wird in `Gesamt (Verlustausgleich)` eingerechnet.
- **Gesamt (Verlustausgleich):** Wertpapiere plus Steuerkorrekturen plus Schätzung.
- Die CSV enthält nur Verkäufe und Tilgungen mit den Spalten `date;title;isin;shares;proceeds_eur;cost_basis_eur;profit_eur` (Dezimalkomma, Produktnamen unverändert).

## Genauigkeit

Die Berechnung ist eine Näherung. Trade Republic rundet Beträge im Steuerreport auf Cent, während die Berechnung mit ungerundeten Durchschnittskosten weiterrechnet. Dadurch sind Rundungsdifferenzen möglich; eine Abweichung von weniger als 0,5 EUR zum Steuerreport ist normal. Größere Abweichungen sollten geprüft werden.

## Was das Skript berücksichtigt

- Ausgeführte Käufe, Verkäufe, Sparpläne, Saveback-Käufe, Tilgungen und Steuerkorrekturen.
- Ausschüttungsgleiche Erträge (AGE) erhöhen die Anschaffungskosten des Fonds um ihren Bruttoertrag; der Bruttoertrag wird aus der einbehaltenen Steuer geschätzt (Steuer / 27,5 %).
- Versteuerte Dividenden und ausschüttungsgleiche Erträge für die Steuerkorrektur-Schätzung.
- Stornierte, abgelaufene oder abgelehnte Orders werden ignoriert.
- Ein gemeinsamer Verlusttopf für alle Wertpapiere; ein gleitender Durchschnittspreis pro ISIN.
- Fehlende frühere Käufe führen zu einer Warnung und einem zu niedrigen Kostensatz.
- Keine steuerliche Beratung, keine Teilfreistellungen/Quellensteuer; rein gleitender Durchschnitt.

## Direkt ohne Kurzbefehl

```bash
python compute_avg_cost.py --events ./tr_export/all_events.json
```

Weitere Optionen zeigt `--help`. Die CSV landet im Ordner `CSV/` relativ zum aktuellen Arbeitsordner; mit `tr.py calc` immer im Projektordner.

## Steuerkorrektur-Schätzung im Detail

Wenn der Verlusttopf im Minus ist und auf Dividenden/Ausschüttungen Steuer gezahlt wurde, für die noch keine passende Steuerkorrektur gebucht ist, schätzt das Skript die ausstehende Korrektur:

- Berücksichtigt werden versteuerte Dividenden/Ausschüttungen nach der letzten dividendenbezogenen Steuerkorrektur, solange der Wertpapiertopf im Minus ist.
- US-Dividenden: 12,5 % des Bruttoertrags (österreichische KESt; die 15 % US-Quellensteuer sind nicht erstattbar).
- Ausschüttungen (z. B. ausschüttungsgleiche Erträge): volle einbehaltene Steuer.
- Andere Länder: volle einbehaltene Steuer als Näherung, maximal 27,5 % des Bruttoertrags.
- Die Schätzung ist durch den verfügbaren Verlusttopf begrenzt (höchstens 27,5 % des negativen Topfs).
- Die Schätzung ist keine gebuchte Steuerkorrektur und ersetzt keine steuerliche Beratung.

## Typische Fehler

- `Credentials file not found`: `python tr.py login` erneut ausführen.
- `all_events.json not found`: zuerst `python tr.py export` im Projektordner ausführen.
- `uvx wurde nicht gefunden`: [uv](https://github.com/astral-sh/uv) installieren.

## Lizenz

MIT, siehe `LICENSE`.
