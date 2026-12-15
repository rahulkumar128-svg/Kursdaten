#!/usr/bin/env python3
"""Chancen-Radar: Aktien mit kurzfristig hohem Kurspotenzial UND ihr Risiko, ueber alle Szenarien gerechnet.

Je Aktie (Abschnitte [aktien] und [chancen] in tickers.txt) eine Monte-Carlo-Simulation mit 5000 Pfaden
(scripts/lib/forecast.py: Student-t-Schocks, Volatilitaetsregime, Trend/Momentum/Makro-Faktoren,
Quartalszahlen als Kurssprung am bekannten Termin) fuer 1 Woche, 1 Monat und 3 Monate, dazu historische
Stresstests (Beta zum S&P 500).

Ausgabe: reports/chancen.md und reports/chancen.csv. Modellrechnung, keine Prognose, keine Anlageberatung.
Nachrichten und Politik sind NICHT eingerechnet (nur Kursdaten, Makro und Quartalstermine).
"""
from __future__ import annotations
import csv, math, os, sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "lib"))
from common import DATA, REPORTS, read_groups, load_rows  # noqa: E402
import forecast as F  # noqa: E402
from signals import macro_at, MACRO, load_fund, f_pct, f_num  # noqa: E402

HORIZONS = [5, 21, 63]
LABEL = {5: "1 Woche", 21: "1 Monat", 63: "3 Monate"}
PATHS = int(os.environ.get("CHANCEN_PATHS", "5000"))


def pr(x: float | None, nd: int = 0) -> str:
    """Wahrscheinlichkeit ohne Vorzeichen."""
    return "–" if x is None else f"{x * 100:.{nd}f} %".replace(".", ",")


def bdays_until(start: str, end: str) -> int:
    d0 = datetime.strptime(start, "%Y-%m-%d").date()
    d1 = datetime.strptime(end, "%Y-%m-%d").date()
    n, d = 0, d0
    from datetime import timedelta
    while d < d1:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def earnings_event(closes: list[float], last_date: str, next_earn: str) -> dict | None:
    """Quartalszahlen als Kurssprung mit Mittelwert 0 und geschaetzter Streuung am bekannten Termin."""
    if not next_earn or next_earn <= last_date:
        return None
    day = bdays_until(last_date, next_earn)
    if day < 1 or day > max(HORIZONS):
        return None
    rets = sorted(abs(math.log(b / a)) for a, b in zip(closes[-505:-1], closes[-504:]))
    p97 = rets[int(0.97 * (len(rets) - 1))] if rets else 0.05
    sd = max(4.0, min(25.0, p97 * 100 * 1.25))  # typische Bewegung am Zahlentag
    return {"name": f"Quartalszahlen {next_earn}", "probability": 1.0, "impact_pct": 0.0,
            "impact_sd_pct": round(sd, 1), "window_days": day, "day": day,
            "source": "Termin Yahoo Finance; Streuung geschaetzt aus den groessten Tagesbewegungen der letzten 2 Jahre"}


def classify(h3: dict) -> str:
    up, dn = h3["p_plus20"], h3["p_minus20"]
    if up >= 0.25 and dn >= 0.20:
        return "hohe Chance · hohes Risiko"
    if up >= 0.25:
        return "hohe Chance · moderates Risiko"
    if dn >= 0.20:
        return "geringe Chance · hohes Risiko"
    if up >= 0.12:
        return "mittlere Chance"
    return "ruhig"


def main() -> int:
    groups = read_groups()
    universe = []
    for g in ("aktien", "chancen"):
        for t in groups.get(g, []):
            if t not in universe:
                universe.append(t)
    series = {t: load_rows(t) for t in set(universe) | set(MACRO)}
    macro = macro_at(series)
    spy = [r["close"] for r in series.get("SPY", [])]
    fund = load_fund()
    rows, details, skipped = [], {}, []
    for t in universe:
        rs = series.get(t) or []
        if len(rs) < 260:
            skipped.append(t)
            continue
        closes = [r["close"] for r in rs]
        S0 = closes[-1]
        ev = earnings_event(closes, rs[-1]["date"], (fund.get(t) or {}).get("nextEarnings", ""))
        factors = {"macro_score": macro["score"] if macro else None, "events": [ev] if ev else [],
                   "politics_checked": True}
        try:
            res = F.run(closes, t, "stock", factors, horizons=HORIZONS, targets=[S0 * 1.2, S0 * 0.8, S0 * 1.1],
                        n_paths=PATHS, seed=7, bench=spy[-len(closes):] if len(spy) >= len(closes) else spy)
        except Exception as e:  # noqa: BLE001
            print(f"{t}: Simulation fehlgeschlagen: {e}", file=sys.stderr)
            skipped.append(t)
            continue
        hs = {h["days"]: h for h in res["horizons"]}
        row = {"ticker": t, "name": (fund.get(t) or {}).get("shortName", ""), "datum": rs[-1]["date"], "kurs": S0,
               "vol_jetzt": res["model"]["vol_now"], "vol_lang": res["model"]["vol_longrun"],
               "trend": res["factors"]["trend_score"], "momentum": res["factors"]["momentum_score"],
               "quartalszahlen": ev["name"].split()[-1] if ev else "", "beta": res["stress"]["beta"]}
        for h in HORIZONS:
            x = hs[h]
            tg = {round(tt["target"] / S0, 2): tt for tt in x["targets"]}
            row[f"p_up_{h}"] = x["prob_up"]
            row[f"median_{h}"] = x["median_return"]
            row[f"p05_{h}"] = x["p05"] / S0 - 1
            row[f"p95_{h}"] = x["p95"] / S0 - 1
            row[f"p_plus10_{h}"] = tg[1.1]["prob_end_beyond"]
            row[f"p_plus20_{h}"] = tg[1.2]["prob_end_beyond"]
            row[f"p_minus20_{h}"] = tg[0.8]["prob_end_beyond"]
            row[f"touch_plus20_{h}"] = tg[1.2]["prob_touch"]
            row[f"touch_minus20_{h}"] = tg[0.8]["prob_touch"]
            row[f"var95_{h}"] = x["var95"]
            row[f"es95_{h}"] = x["es95"]
            row[f"maxdd95_{h}"] = x["maxdd_p95"]
        row["chance_risiko"] = row["p_plus20_63"] / max(row["p_minus20_63"], 0.005)
        row["einstufung"] = classify({"p_plus20": row["p_plus20_63"], "p_minus20": row["p_minus20_63"]})
        rows.append(row)
        details[t] = res
        print(f"{t}: P(+20% in 3M) {row['p_plus20_63']:.0%}, P(-20%) {row['p_minus20_63']:.0%}")

    os.makedirs(REPORTS, exist_ok=True)
    if rows:
        with open(os.path.join(REPORTS, "chancen.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            for r in rows:
                w.writerow({k: (f"{v:.4f}" if isinstance(v, float) else v) for k, v in r.items()})

    rank = sorted(rows, key=lambda r: -r["p_plus20_63"])
    day = max((r["datum"] for r in rows), default="")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    mtxt = f"{macro['score']:+d}" if macro else "nicht berechnet"
    L = [f"# Chancen-Radar {day}",
         f"Stand {stamp} UTC. Monte-Carlo-Simulation mit {PATHS} Pfaden je Aktie, Makro-Score {mtxt}, "
         "Quartalszahlen als Kurssprung am Termin. _Modellrechnung auf Basis vergangener Schwankungen, keine Prognose, "
         "keine Anlageberatung. Nachrichten und Politik sind nicht eingerechnet._", "",
         "## Rangliste: Wahrscheinlichkeit fuer +20 % in 3 Monaten", "",
         "| Aktie | Kurs | P(+20 %) 3M | P(−20 %) 3M | Chance/Risiko | Median 3M | schlechte 5 % / gute 5 % (3M) | P(+10 %) 1M | Zahlen | Einstufung |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rank:
        cr = f"{r['chance_risiko']:.1f}".replace(".", ",")
        L.append(f"| **{r['ticker']}** | {f_num(r['kurs'])} | **{pr(r['p_plus20_63'])}** | {pr(r['p_minus20_63'])} | "
                 f"{cr} | {f_pct(r['median_63'])} | "
                 f"{f_pct(r['p05_63'], 0)} / {f_pct(r['p95_63'], 0)} | {pr(r['p_plus10_21'])} | "
                 f"{r['quartalszahlen'] or '–'} | {r['einstufung']} |")
    L += ["", "**Chance/Risiko** = P(+20 %) geteilt durch P(−20 %) nach 3 Monaten. Ueber 1 heisst: ein Plus von 20 % "
          "ist im Modell wahrscheinlicher als ein Minus von 20 %."]

    top = [r for r in rank if r["p_plus20_63"] >= 0.15][:6] or rank[:3]
    L += ["", "## Szenarien fuer die Top-Werte"]
    for r in top:
        res = details[r["ticker"]]
        S0 = r["kurs"]
        L += ["", f"### {r['ticker']} {r['name']} – {f_num(S0)} (Schwankung jetzt {pr(r['vol_jetzt'])} p.a., "
                  f"Trend {r['trend']:+d}, Momentum {r['momentum']:+d})",
              "", "| Szenario | " + " | ".join(LABEL[h] for h in HORIZONS) + " |",
              "|---|" + "---|" * len(HORIZONS)]
        hs = {h["days"]: h for h in res["horizons"]}
        for name, key in (("Crash (schlechteste 5 %)", "p05"), ("Schwach (25 %)", "p25"), ("Basis (Median)", "p50"),
                          ("Gut (75 %)", "p75"), ("Sehr gut (beste 5 %)", "p95")):
            L.append(f"| {name} | " + " | ".join(f"{f_num(hs[h][key])} ({f_pct(hs[h][key] / S0 - 1, 0)})" for h in HORIZONS) + " |")
        L.append("| Wahrscheinlichkeit Plus | " + " | ".join(pr(hs[h]["prob_up"]) for h in HORIZONS) + " |")
        L.append("| Zwischendurch −20 % beruehrt | " + " | ".join(pr(r[f"touch_minus20_{h}"]) for h in HORIZONS) + " |")
        L.append("| Zwischendurch +20 % beruehrt | " + " | ".join(pr(r[f"touch_plus20_{h}"]) for h in HORIZONS) + " |")
        L.append("| Verlust im Ø der schlechtesten 5 % | " + " | ".join(f_pct(-r[f"es95_{h}"], 0) for h in HORIZONS) + " |")
        st = res["stress"]
        beta_txt = f"{st['beta']:.2f}".replace(".", ",")
        L += ["", f"Stresstests (historische Marktschocks, uebertragen mit Beta {beta_txt}):",
              ", ".join(f"{s['scenario'].split(' (')[0]} {f_pct(s['asset_shock'], 0)}" for s in st["rows"][:5])]
        evs = res["factors"]["events"]
        if evs:
            L.append(f"Quartalszahlen am {evs[0]['name'].split()[-1]} eingerechnet als Sprung mit ±{evs[0]['impact_sd_pct']:.0f} % "
                     "typischer Bewegung (geschaetzt).")
        warn = [w for w in res["warnings"] if "News" not in w and "Politik" not in w]
        if warn:
            L.append("⚠ " + "; ".join(warn))

    L += ["", "## So liest du das",
          "- Jede Zeile ist eine Verteilung moeglicher Kurse, kein Kursziel. Die Simulation nutzt die bisherige Schwankung "
          "(inkl. seltener grosser Tagesbewegungen), den Trend, das Marktumfeld und bekannte Zahlentermine.",
          "- **Hohe Chance heisst fast immer hohes Risiko**: Werte mit grosser Chance auf +20 % haben meist auch eine "
          "grosse Chance auf −20 %. Entscheidend ist das Verhaeltnis und ob du den Crash-Fall aushalten kannst.",
          "- **Zwischendurch beruehrt**: Wahrscheinlichkeit, dass der Kurs irgendwann im Zeitraum so tief/hoch steht, "
          "auch wenn er am Ende woanders landet (wichtig fuer Stop-Kurse).",
          "- Kaufzeitpunkt: siehe Signale in `daily.md`. Der Chancen-Radar sagt nur, wie gross Chance und Risiko sind, "
          "nicht wann man einsteigt."]
    if skipped:
        L += ["", f"Nicht berechnet (zu wenig Daten): {', '.join(skipped)}"]
    open(os.path.join(REPORTS, "chancen.md"), "w", encoding="utf-8").write("\n".join(L) + "\n")
    print(f"Chancen-Radar: {len(rows)} Aktien berechnet, {len(skipped)} uebersprungen")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
