# Kursdaten

Taegliche Kurse, Kennzahlen und regelbasierte Signale fuer eine Watchlist. Laeuft automatisch per GitHub Actions.
Enthaelt nur oeffentliche Marktdaten, keine Depotdaten. Keine Anlageberatung, Daten ohne Gewaehr.

## Was taeglich passiert (Workflow „Kurse & Signale“)

1. `scripts/update.py` laedt fuer alle Ticker aus `tickers.txt` 5 Jahre Tageskurse (Yahoo Finance, split- und
   dividendenbereinigt) nach `data/<TICKER>.csv`, Kennzahlen und naechste Quartalszahlen der Aktien nach
   `data/fundamentals.csv` und prueft die Datenqualitaet (`data/_status.json`: veraltete Kurse, Luecken, Tagesbewegungen ueber 15 %).
2. `scripts/signals.py` rechnet je Ticker den Drei-Saeulen-Score (Trend, Momentum, Makro), das Signal mit und
   ohne Bestand, Abstand zum 52-Wochen-Hoch, Bewertung und Analystenziel und schreibt:
   - `reports/daily.md`: Tagesbericht (Kauf-/Verkaufssignale, Signalwechsel, Maerkte, Makro, Ruecksetzer-Kandidaten, Termine)
   - `reports/weekly.md`: Wochenbericht (Woche in Kuerze, Makro jetzt vs. Vorwoche, Signalwechsel, Gewinner/Verlierer)
   - `reports/dividenden.md`: Dividenden-Radar (Ex-Tage der naechsten 30 Tage, Hoehe je Zahlung, wie schnell der
     Kursabschlag frueher aufgeholt war; Universum: `[dividende]` und `[aktien]` in `tickers.txt`)
   - `reports/chancen.md`: Chancen-Radar (Monte-Carlo, 5000 Szenarien je Aktie fuer 1 Woche/1 Monat/3 Monate:
     Wahrscheinlichkeit fuer +20 % und −20 %, Crash- bis Bestfall, Stresstests, Quartalszahlen als Kurssprung;
     Universum: `[aktien]` und `[chancen]`)
   - `reports/signals.csv` und `reports/signal_history.csv` (Verlauf, ca. 1 Jahr)

Zeitplan: Mo-Fr 22:41 UTC, dazu ein Nachholtermin Di-Sa 05:41 UTC, falls GitHub den Abendlauf verschleppt.
Manuell: Reiter **Actions** → „Kurse & Signale“ → **Run workflow**.

## Ticker aendern

Nur `tickers.txt` bearbeiten. Abschnitte: `[aktien]`, `[maerkte]`, `[makro]` (alle acht noetig), `[etf]`, `[krypto]`, `[fx]`.

## Weiteres

- `backtest/`: woechentlicher Backtest des Auswahlverfahrens (sonntags, Workflow „Backtest Auswahlverfahren“).
- `paper/`: abgeschlossenes Paper-Trading vom 16.–23.11.2026, eingefroren (wird nicht mehr neu berechnet;
  bei Bedarf `python3 scripts/paper_trading.py`).
- `scripts/lib/`: Indikatoren, Drei-Saeulen-Score und Makro-Score (gleiche Logik wie der Analyse-Skill).
