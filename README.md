# TR KESt-Rechner

CLI zur Berechnung realisierter Gewinne und Verluste aus einem Trade-Republic-Timeline-Export (`all_events.json`) für ein Steuerjahr nach österreichischer Logik: gleitende Durchschnittskosten pro ISIN, gemeinsamer 27,5-%-Wertpapier-Topf (§ 93 Abs. 6 EStG, ohne Krypto), keine Gebühren im Privatvermögen, Schätzung von AgE-Anschaffungskosten-Erhöhungen sowie Zuordnung gebuchter und Schätzung ausstehender Steuerkorrekturen.

Dieses Projekt basiert auf [technischer-walzer/tr_verlustausgleichsstopf](https://github.com/technischer-walzer/tr_verlustausgleichsstopf) mit Fehlerbehebungen und Ergänzungen.

## Beispiel

![Beispielausgabe mit Farben](docs/beispiel.svg)

Käufe sind im Export vorhanden, werden in der Tabelle aber nicht angezeigt.

## Schnellstart & Befehle

Voraussetzungen: Python 3.10+, [uv](https://github.com/astral-sh/uv) für `login`/`export` und ein Trade-Republic-Konto. `calc` benötigt nur die Python-Standardbibliothek.

```bash
python tr.py login                        # einmalig: Login in TR-App bestätigen (speichert in .pytr/)
python tr.py export                       # Timeline/Events & PDFs nach tr_export/ laden
python tr.py calc                         # aktuelles Jahr: Ereignistabelle + Gesamtrechnung
python tr.py calc --year 2025             # bestimmtes Steuerjahr (Kurzform: -y 2025)
python tr.py calc --securities            # Details pro Verkauf/Tilgung (Kurzform: --sec)
```

`--list` und `--all` zeigen ebenfalls die Standardansicht. `CSV/verlusttopf_<jahr>_sales.csv` (nur Verkäufe und Tilgungen) wird automatisch geschrieben. `NO_COLOR=1` deaktiviert die Farben.

## Die 3 Topf-Spalten kurz erklärt

Die Ereignistabelle führt `Guthaben`, `Verlusttopf` und `Saldo` bewusst getrennt:

- **`Guthaben`**: Bereits versteuerte positive Erträge, die bei weiteren Verlusten noch erstattungsfähig sind (immer `>= 0`).
- **`Verlusttopf`**: Offener, noch nicht per `Steuerkorrektur` verrechneter Verlust (immer `>= 0`). **Das entspricht der Anzeige in der TR-App**, die bei `0` stoppt.
- **`Saldo`**: `Guthaben − Verlusttopf` — der echte wirtschaftliche Netto-Stand fürs Steuerjahr (`+` Guthaben, `−` Verlusttopf).

Weil Trade Republic Gewinne und Verluste oft erst zeitversetzt über `Steuerkorrekturen` verrechnet, können `Guthaben` und `Verlusttopf` gleichzeitig `> 0` sein. Nur mit allen drei Spalten sind sowohl die TR-App-Anzeige als auch der echte Jahresstand sichtbar.

Die `Gesamtrechnung` darunter zeigt: **Wertpapiere (realisiert)** und **Steuerkorrekturen** oben, **Dividenden & AgE (brutto)** darunter sowie den **Jahresendstand** (bei gleichzeitig offenem Guthaben und Verlusttopf mit Aufschlüsselung) und die **gezahlte Gesamtsteuer auf Wertpapiere** (mindestens `0`).

## Steuerlich wichtige Hinweise & Grenzen

- **Keine Steuerberatung** – reine Näherung auf Basis des Timeline-Exports.
- **Jahresbezogenheit:** Jeder 1. Jänner startet bei `0`; nicht ausgeglichene Verluste verfallen am Jahresende (kein Verlustvortrag im Privatvermögen).
- **Krypto getrennt (§ 93 Abs. 7 EStG):** Kryptowährungen dürfen nicht im automatischen Wertpapier-Topf verrechnet werden und werden daher mit einer Warnung ausgeschlossen.
- **Zinsen (25 % KESt):** Bankzinsen (KZ 860) und andere Einkünfte außerhalb des automatischen Verlustausgleichs gehören nicht in den Verlusttopf und werden ignoriert.
- **AgE (`§ 186 Abs. 3 InvFG`):** Trade-Republic-Exports und AgE-PDFs enthalten nur die abgeführte Steuer, nicht die OeKB-Bemessungsgrundlage oder anrechenbare Quellensteuer. Der Bruttobetrag wird daher als `Steuer / 27,5 %` geschätzt (bei Fonds mit Quellensteuer-Anrechnung kann der echte Wert höher liegen).
- **Ausländische Quellensteuer:** Bei US-Dividenden und Nicht-AT-Dividenden mit offensichtlicher Quellensteuer über 15 % werden für Erstattungsschätzungen nur **12,5 % AT-KESt** angesetzt (anrechenbare Quellensteuer geht im Verlustausgleich verloren). Die ausgewiesene Gesamtsteuer aus dem Export enthält bei Auslandsdividenden auch einbehaltene Quellensteuer und kann daher leicht über dem Steuerreport liegen.
- **Steuerfreie Ausschüttungen (`§ 4 Abs. 12 EStG`):** Bardividenden mit `0,00 €` Steuerabzug werden mit einer Warnung vom Verlusttopf ausgeschlossen (Hinweis auf mögliche Einlagenrückgewähr; Anschaffungskosten ggf. manuell prüfen).
- **Genauigkeit:** Durch Cent-Rundungen im Report vs. ungerundeten Durchschnittskosten sind kleine Abweichungen (typischerweise `< 0,50 €`) normal. Maßgeblich bleibt immer der offizielle Jahres-Steuerbericht.

## Weiterführende Details

Technische Details zur Verlusttopf- und Lot-Logik, zur Zuordnung und Schätzung von Steuerkorrekturen, zur Abgrenzung gegenüber dem TR-Steuerreport, zum CSV-Format sowie zu Entwicklung und Tests findest du in **[docs/DETAILS.md](docs/DETAILS.md)**.

## Lizenz

MIT, siehe [LICENSE](LICENSE).
