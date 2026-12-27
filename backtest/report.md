# Backtest: Auswahlverfahren ueber S&P 500 + DAX 40
Stand: 2026-12-27 12:37 UTC. Reine Simulation, keine Anlageberatung.

Zeitraum: 2022-12-14 bis 2026-12-17, 208 Wochen (nicht ueberlappend). Aktien geladen: 539 von 544. Je Regel 5 Aktien, Haltedauer 5 Handelstage.

## Rendite pro Woche vor Kosten (Brutto)

| Regel | Mittel | Median | Wochen im Plus | schlechteste | beste | Gesamt (aufgezinst) |
|---|---|---|---|---|---|---|
| vorsichtig | +0.24 % | +0.20 % | 55 % | -3.9 % | +4.4 % | +60 % |
| ausgewogen | +0.22 % | +0.25 % | 56 % | -6.4 % | +6.9 % | +50 % |
| riskant | +0.78 % | +0.75 % | 58 % | -19.6 % | +22.0 % | +260 % |
| zufall | +0.35 % | +0.38 % | 60 % | -8.7 % | +6.3 % | +101 % |
| alle_aktien | +0.35 % | +0.33 % | 61 % | -8.9 % | +6.3 % | +100 % |

## Besser als Zufall?

Unterschied pro Woche zur Zufallsauswahl (Mittel aus vielen Ziehungen). t-Wert ueber etwa 2 waere ein Hinweis, dass es nicht nur Glueck war.

| Regel | Mittel Unterschied | t-Wert | Wochen besser als Zufall |
|---|---|---|---|
| vorsichtig | -0.11 % | -0.80 | 49 % |
| ausgewogen | -0.14 % | -0.98 | 50 % |
| riskant | +0.43 % | +1.20 | 57 % |

## Kosten

Bei 100 EUR und 1.00 EUR je Order kosten 5 Aktien pro Woche (Kauf und Verkauf) etwa 10 % des Einsatzes. Netto waeren die Wochenmittel um diesen Wert niedriger. Mit 100 EUR ist Streuung ueber mehrere Einzelaktien nicht wirtschaftlich.

| Regel | Mittel nach Kosten |
|---|---|
| vorsichtig | -9.76 % |
| ausgewogen | -9.78 % |
| riskant | -9.22 % |

## Was die Zahlen nicht zeigen

- Ueberlebens-Verzerrung: Getestet wird mit den heutigen Mitgliedern von S&P 500 und DAX. Firmen, die in den letzten Jahren ausgeschieden oder gescheitert sind, fehlen. Das macht die Ergebnisse tendenziell zu gut.
- Die Regeln wurden vor dem Test festgelegt, aber es sind drei Regeln auf einem Zeitraum. Ein gutes Ergebnis kann Zufall sein.
- Dollar-Aktien sind in Dollar gerechnet, DAX-Aktien in Euro. Wechselkurseffekte fehlen.
- Vergangene Wochen sagen nichts sicher ueber kommende Wochen.
