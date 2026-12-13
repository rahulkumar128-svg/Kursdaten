# Backtest: Auswahlverfahren ueber S&P 500 + DAX 40
Stand: 2026-12-13 07:45 UTC. Reine Simulation, keine Anlageberatung.

Zeitraum: 2022-12-02 bis 2026-11-30, 207 Wochen (nicht ueberlappend). Aktien geladen: 539 von 544. Je Regel 5 Aktien, Haltedauer 5 Handelstage.

## Rendite pro Woche vor Kosten (Brutto)

| Regel | Mittel | Median | Wochen im Plus | schlechteste | beste | Gesamt (aufgezinst) |
|---|---|---|---|---|---|---|
| vorsichtig | +0.23 % | +0.27 % | 57 % | -8.2 % | +5.6 % | +56 % |
| ausgewogen | +0.21 % | +0.27 % | 55 % | -9.4 % | +7.0 % | +45 % |
| riskant | +0.66 % | +0.48 % | 54 % | -16.2 % | +19.8 % | +180 % |
| zufall | +0.33 % | +0.44 % | 60 % | -11.8 % | +7.3 % | +90 % |
| alle_aktien | +0.34 % | +0.39 % | 61 % | -11.8 % | +7.3 % | +93 % |

## Besser als Zufall?

Unterschied pro Woche zur Zufallsauswahl (Mittel aus vielen Ziehungen). t-Wert ueber etwa 2 waere ein Hinweis, dass es nicht nur Glueck war.

| Regel | Mittel Unterschied | t-Wert | Wochen besser als Zufall |
|---|---|---|---|
| vorsichtig | -0.10 % | -0.71 | 47 % |
| ausgewogen | -0.13 % | -0.91 | 48 % |
| riskant | +0.33 % | +0.94 | 52 % |

## Kosten

Bei 100 EUR und 1.00 EUR je Order kosten 5 Aktien pro Woche (Kauf und Verkauf) etwa 10 % des Einsatzes. Netto waeren die Wochenmittel um diesen Wert niedriger. Mit 100 EUR ist Streuung ueber mehrere Einzelaktien nicht wirtschaftlich.

| Regel | Mittel nach Kosten |
|---|---|
| vorsichtig | -9.77 % |
| ausgewogen | -9.79 % |
| riskant | -9.34 % |

## Was die Zahlen nicht zeigen

- Ueberlebens-Verzerrung: Getestet wird mit den heutigen Mitgliedern von S&P 500 und DAX. Firmen, die in den letzten Jahren ausgeschieden oder gescheitert sind, fehlen. Das macht die Ergebnisse tendenziell zu gut.
- Die Regeln wurden vor dem Test festgelegt, aber es sind drei Regeln auf einem Zeitraum. Ein gutes Ergebnis kann Zufall sein.
- Dollar-Aktien sind in Dollar gerechnet, DAX-Aktien in Euro. Wechselkurseffekte fehlen.
- Vergangene Wochen sagen nichts sicher ueber kommende Wochen.
