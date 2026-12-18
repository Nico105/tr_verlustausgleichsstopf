# TR KESt-Rechner (gleitender Durchschnitt, Österreich)

Kleines Script, das aus dem Trade-Republic-Timeline-Export (`all_events.json`) die realisierten Gewinne/Verluste nach österreichischer Logik (gleitender Durchschnittspreis, ein gemeinsamer Topf) berechnet.

## Was es tut

- Liest ausgeführte Käufe/Verkäufe, Sparpläne, Saveback-Käufe, Tilgungen und Steuerkorrekturen aus `all_events.json` (von `pytr dl_docs`).
- Durchschnittskosten pro ISIN (gleitender Durchschnitt), ein gemeinsamer Topf für alle Wertpapiere.
- Schreibt Detail-CSV `verlusttopf_<year>_sales.csv` mit Erlös, Kostenbasis, PnL (Dezimalkomma; Produktnamen bleiben unverändert).
- CLI-Option `--list` (oder `--all`): zeigt alle für den Topf gezählten Buchungen inkl. Steuerkorrekturen als Tabelle `Datum | Produkt/Ereignis | PnL` samt Gesamtrechnung.
- CLI-Option `--year` (Standard: aktuelles Jahr).

## Voraussetzungen

- Python 3.10+
- [uv](https://github.com/astral-sh/uv) empfohlen (schnelles `pip`/Runner).
- Trade-Republic-Zugang für den Export (Cookies werden lokal gespeichert).

## 1) Login bei TR (einmalig, speichert Cookies)

```bash
uvx --from git+https://github.com/pytr-org/pytr.git pytr login --store_credentials
```

- Phone/PIN eingeben, Code bestätigen. Cookies/credentials landen in `~/.pytr/`.

## 2) Timeline + Events exportieren

```bash
uvx --from git+https://github.com/pytr-org/pytr.git pytr dl_docs tr_export --export-transactions --export-format csv
```

Ergebnis im Ordner `tr_export/`: u.a. `all_events.json`, `account_transactions.csv` und die PDFs.

## 3) Verlusttopf berechnen

```bash
python compute_avg_cost.py --events ./tr_export/all_events.json --year 2026
```

Ausgabe auf der Konsole und CSV `verlusttopf_<year>_sales.csv`.

## Hinweise / Grenzen

- Nur ausgeführte Orders; stornierte/abgelaufene/abgelehnte Orders werden ignoriert.
- Steuerkorrekturen (Steuerrückerstattungen) werden separat ausgewiesen und in der Gesamtsumme berücksichtigt.
- Wenn frühere Käufe fehlen, wird der Kostensatz zu niedrig → Warnung im Output.
- Keine steuerliche Beratung, keine Teilfreistellungen/Quellensteuer; rein gleitender Durchschnitt.
- Instrument-Typ wird nicht für verschiedene Töpfe verwendet; alle Wertpapiere fließen bewusst in denselben Pool (27,5 % KESt). Dafür gibt es keine Warnung.
- Spesen/Gebühren werden für die steuerliche Bemessungsgrundlage ignoriert (nicht abzugsfähig bei privaten Kapitaleinkünften in AT).

## Dateien im Repo

- `compute_avg_cost.py` – das Script
- `.gitignore` – schließt sensible/irrelevante Dateien aus (.pytr, Exporte, Cache)

## Typische Fehler

- "Credentials file not found": `pytr login --store_credentials` erneut ausführen.
- "all_events.json not found": sicherstellen, dass `pytr dl_docs ...` im aktuellen Ordner gelaufen ist.

## Lizenz

MIT (wie das pytr-Projekt, auf dem der Export basiert).

## Tests und Linting

Die Dev-Abhängigkeiten (`pytest`, `ruff`, `pyright`, `pdfplumber`) stehen in `pyproject.toml`:

```bash
uv sync
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
uv run pyright
```

VS Code nutzt über `.vscode/settings.json` automatisch die `.venv`-Umgebung mit `pytest` und den Tests.

Tests prüfen das Parsing der Event-Struktur, die gleitende Durchschnittsberechnung sowie Warnungen (z. B. fehlender Bestand); ein gemeinsamer Topf für Derivate und andere Wertpapiere erzeugt bewusst keine Warnung. Zusätzlich prüft `tests/test_tax_report_validation.py` alle lokal verfügbaren Jahres-Steuerreports unter `tr_export/Misc/Steuerbericht/` gegen die Berechnung des jeweiligen Jahres, falls `tr_export/` vorhanden ist; sonst wird der Test übersprungen. Die PDFs werden mit der Python-Bibliothek `pdfplumber` gelesen; `pdftotext` wird nicht mehr benötigt. Hinweise für Coding-Agents stehen in `AGENTS.md`.

Der Steuerreport-Test erlaubt eine Abweichung von **weniger als 0,5 EUR** zwischen der Berechnung und den Netto-Kapitalgewinnen aus dem Report (`Saldo - Dividenden`). Die Toleranz ist nötig, weil Trade Republic die Beträge im Report auf Cent rundet, während die Berechnung mit ungerundeten Durchschnittskosten weiterrechnet. Die Rundungen summieren sich über mehrere Verkäufe und können deshalb eine kleine Differenz erzeugen; größere Abweichungen lassen den Test fehlschlagen.
