#!/usr/bin/env python3
"""Berechnet aus data/ die Signale (Trend, Momentum, Makro = Drei-Saeulen-Score) und Kennzahlen
und schreibt:
  reports/signals.csv          eine Zeile je Ticker (fuer Auswertungen)
  reports/signal_history.csv   Verlauf je Handelstag (fuer Signalwechsel)
  reports/daily.md             Tagesbericht
  reports/weekly.md            Wochenbericht
Rechnet nur mit Schlusskursen. Signale sind Regeln, keine Prognose und keine Anlageberatung.
"""
from __future__ import annotations
import csv, json, math, os, sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "lib"))
from common import DATA, REPORTS, read_groups, load_rows  # noqa: E402
import score as S  # noqa: E402
import macro_pillar as M  # noqa: E402

MACRO = ["SPY", "RSP", "IWM", "HYG", "LQD", "TLT", "XLY", "XLP"]
SIGNAL_GROUPS = ["aktien", "chancen", "etf", "krypto"]

ACTION_DE = {
    "RE-ENTRY (new cycle)": "EINSTIEG (neuer Zyklus)",
    "TACTICAL REBOUND (counter-trend)": "TAKTISCHER REBOUND",
    "WAIT (do not chase)": "WARTEN (nicht hinterherlaufen)",
    "STAY OUT / AVOID": "MEIDEN",
    "OBSERVE": "BEOBACHTEN",
    "EXIT / TRIM": "GEWINNE SICHERN",
    "EXIT": "AUSSTIEG",
    "HOLD (ride the cycle)": "HALTEN (Zyklus laeuft)",
    "HOLD (under review)": "HALTEN (unter Beobachtung)",
    "HOLD / OBSERVE": "HALTEN / BEOBACHTEN",
}
BUY_SIGNALS = {"EINSTIEG (neuer Zyklus)", "TAKTISCHER REBOUND"}
SELL_SIGNALS = {"GEWINNE SICHERN", "AUSSTIEG"}

MARKET_NAMES = {"^GSPC": "S&P 500", "^NDX": "Nasdaq 100", "^GDAXI": "DAX", "^STOXX50E": "Euro Stoxx 50",
                "^VIX": "VIX (Angst)", "^TNX": "US-Rendite 10J", "GC=F": "Gold", "BTC-EUR": "Bitcoin (EUR)",
                "EURUSD=X": "EUR/USD"}

REGIME_DE = {"Inflationary": "inflationaer (Aktien und Anleihen fallen gemeinsam)",
             "Contraction": "Abschwung (defensiv)", "Broadening": "breiter Aufschwung",
             "Concentration": "von wenigen Grossen getragen", "Transitional": "Uebergangsphase"}
LABEL_DE = {2: "sehr freundlich", 1: "freundlich", 0: "neutral", -1: "belastend", -2: "stark belastend"}
COMP_DE = {"Concentration (equal vs cap-weight)": "Marktbreite (gleichgewichtet vs. Index)",
           "Yield Curve 10Y-2Y": "Zinskurve 10J-2J", "Credit (high-yield vs IG)": "Kredit (Hochzins vs. Investment Grade)",
           "Size factor (small vs large)": "Nebenwerte vs. Standardwerte",
           "Equity vs Bond (SPY/TLT)": "Aktien vs. Anleihen",
           "Sector rotation (cyclical vs defensive)": "Zyklisch vs. defensiv"}


def flag_de(s: str) -> str:
    m = [("RSI turning from oversold", "RSI dreht aus ueberverkauft"),
         ("MACD histogram crossing above zero", "MACD kreuzt Null nach oben"),
         ("price reclaims EMA20", "Kurs zurueck ueber EMA20"),
         ("fresh bullish TRIX cross", "TRIX-Kaufkreuz"),
         ("RSI turning from overbought", "RSI dreht aus ueberkauft"),
         ("MACD histogram shrinking", "MACD-Schwung laesst nach"),
         ("upper Bollinger", "am oberen Bollinger-Band"),
         ("stretched", "weit ueber EMA20"),
         ("price<EMA50<EMA200", "Abwaertstrend (Kurs<EMA50<EMA200)"),
         ("MACD histogram deepening", "MACD faellt weiter"),
         ("TRIX<signal", "TRIX negativ"),
         ("RSI weak and falling", "RSI schwach und fallend")]
    for k, v in m:
        if k in s:
            return v
    return s


# ---------- Hilfen ----------

def pct(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return a / b - 1


def ret(closes: list[float], n: int) -> float | None:
    return pct(closes[-1], closes[-1 - n]) if len(closes) > n else None


def ytd(rows: list[dict]) -> float | None:
    year = rows[-1]["date"][:4]
    prev = [r["close"] for r in rows if r["date"][:4] < year]
    return pct(rows[-1]["close"], prev[-1]) if prev else None


def f_pct(x: float | None, nd: int = 1) -> str:
    return "–" if x is None else f"{x * 100:+.{nd}f} %".replace(".", ",")


def f_num(x, nd: int = 2) -> str:
    try:
        return f"{float(x):,.{nd}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (TypeError, ValueError):
        return "–"


def fnum(x) -> float | None:
    try:
        v = float(x)
        return None if math.isnan(v) else v
    except (TypeError, ValueError):
        return None


# ---------- Makro ----------

def macro_at(series: dict[str, list[dict]], end: str | None = None):
    """Makro-Score auf gemeinsamen Datumswerten, optional nur bis 'end'."""
    if any(not series.get(s) for s in MACRO):
        return None
    common = set.intersection(*[{r["date"] for r in series[s]} for s in MACRO])
    dates = sorted(d for d in common if end is None or d <= end)
    if len(dates) < 220:
        return None
    lookup = {s: {r["date"]: r["close"] for r in series[s]} for s in MACRO}
    data = {"series": {s: [lookup[s][d] for d in dates] for s in MACRO}}
    try:
        r = M.score_macro(data)
    except Exception as e:  # noqa: BLE001
        print(f"Makro-Score fehlgeschlagen: {e}", file=sys.stderr)
        return None
    return {"date": dates[-1], "score": r.pillar_score, "label": r.pillar_label, "regime": r.regime,
            "composite": round(r.composite, 3), "components": r.components, "notes": r.notes}


# ---------- Signale ----------

def analyse(t: str, group: str, rows: list[dict], macro: int | None, fund: dict) -> dict:
    closes = [r["close"] for r in rows]
    use_macro = None if group == "krypto" else macro
    flat = S.score_symbol(closes, use_macro, t, False)
    held = S.score_symbol(closes, use_macro, t, True)
    ind = flat["indicators"]
    f = flat["decision"]["flags"]
    hi52 = max(closes[-252:])
    lo52 = min(closes[-252:])
    rets = [closes[i] / closes[i - 1] - 1 for i in range(max(1, len(closes) - 63), len(closes))]
    vol = (sum(x * x for x in rets) / len(rets)) ** 0.5 * math.sqrt(252) if rets else None
    tgt = fnum(fund.get("targetMeanPrice"))
    out = {
        "ticker": t, "gruppe": group, "name": fund.get("shortName") or MARKET_NAMES.get(t, ""),
        "datum": rows[-1]["date"], "kurs": closes[-1], "bars": len(closes),
        "r_1t": ret(closes, 1), "r_1w": ret(closes, 5), "r_1m": ret(closes, 21), "r_3m": ret(closes, 63),
        "r_ytd": ytd(rows), "r_1j": ret(closes, 252),
        "vom_hoch": pct(closes[-1], hi52), "vom_tief": pct(closes[-1], lo52),
        "zu_ema200": pct(closes[-1], ind.get("ema200")), "rsi": ind.get("rsi14"), "vol_3m": vol,
        "trend": flat["pillars"]["trend"]["score"], "momentum": flat["pillars"]["momentum"]["score"],
        "makro": use_macro, "gesamt": flat["pillar_total"],
        "signal_ohne_bestand": ACTION_DE.get(flat["decision"]["action"], flat["decision"]["action"]),
        "signal_im_bestand": ACTION_DE.get(held["decision"]["action"], held["decision"]["action"]),
        "rebound_flags": len(f["rebound"]), "rebound": "; ".join(flag_de(x) for x in f["rebound"]),
        "warnflags": "; ".join(flag_de(x) for x in f["bearish"] + f["exhaustion"]),
        "death_cross": f["death_cross"],
        "kgv_fwd": fnum(fund.get("forwardPE")), "analystenziel": tgt,
        "potenzial_ziel": pct(tgt, closes[-1]) if tgt and group in ("aktien", "chancen") else None,
        "empfehlung": fnum(fund.get("recommendationMean")), "quartalszahlen": fund.get("nextEarnings", ""),
        "warnung": flat["warning"] or "",
    }
    return out


def load_fund() -> dict[str, dict]:
    path = os.path.join(DATA, "fundamentals.csv")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return {r["ticker"]: r for r in csv.DictReader(f)}


def update_history(sig: list[dict], day: str) -> list[dict]:
    path = os.path.join(REPORTS, "signal_history.csv")
    cols = ["datum", "ticker", "kurs", "trend", "momentum", "makro", "gesamt",
            "signal_ohne_bestand", "signal_im_bestand", "rebound_flags"]
    hist = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            hist = [r for r in csv.DictReader(f) if r["datum"] != day]
    for s in sig:
        hist.append({c: ("" if s.get(c) is None else s.get(c)) for c in cols} | {"datum": day})
    cutoff = (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=400)).strftime("%Y-%m-%d")
    hist = [r for r in hist if r["datum"] >= cutoff]
    hist.sort(key=lambda r: (r["datum"], r["ticker"]))
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in hist:
            if isinstance(r.get("kurs"), float):
                r["kurs"] = f"{r['kurs']:.4f}"
            w.writerow(r)
    return hist


def changes(hist: list[dict], since: str, day: str) -> list[tuple]:
    """Signalwechsel (ohne Bestand) zwischen dem letzten Stand vor/an 'since' und 'day'."""
    by_t: dict[str, list[dict]] = {}
    for r in hist:
        by_t.setdefault(r["ticker"], []).append(r)
    out = []
    for t, rs in by_t.items():
        before = [r for r in rs if r["datum"] <= since]
        now = [r for r in rs if r["datum"] == day]
        if before and now and before[-1]["signal_ohne_bestand"] != now[0]["signal_ohne_bestand"]:
            out.append((t, before[-1]["signal_ohne_bestand"], now[0]["signal_ohne_bestand"], before[-1]["datum"]))
    return out


# ---------- Bericht ----------

def market_table(markets: list[tuple[str, list[dict]]], cols: list[tuple[str, int | str]]) -> list[str]:
    head = "| Markt | Stand | " + " | ".join(c for c, _ in cols) + " |"
    L = [head, "|" + "---|" * (2 + len(cols))]
    for t, rows in markets:
        if not rows:
            continue
        cl = [r["close"] for r in rows]
        cells = []
        for _, n in cols:
            if t == "^TNX":  # Rendite in Prozent -> Veraenderung in Basispunkten
                if n == "ytd":
                    y = rows[-1]["date"][:4]
                    prev = [r["close"] for r in rows if r["date"][:4] < y]
                    cells.append(f"{(cl[-1] - prev[-1]) * 100:+.0f} bp" if prev else "–")
                else:
                    cells.append(f"{(cl[-1] - cl[-1 - n]) * 100:+.0f} bp" if len(cl) > n else "–")
            else:
                cells.append(f_pct(ytd(rows) if n == "ytd" else ret(cl, n)))
        lvl = f"{cl[-1]:.2f} %" if t == "^TNX" else f_num(cl[-1])
        L.append(f"| {MARKET_NAMES.get(t, t)} | {lvl} | " + " | ".join(cells) + " |")
    return L


def interpretation(markets: dict[str, list[dict]], macro, macro_prev, sig: list[dict], n: int) -> list[str]:
    """Regelbasierte Einordnung in Klartext (keine Prognose)."""
    L = []
    vix = markets.get("^VIX")
    if vix:
        v = vix[-1]["close"]
        if v >= 30:
            L.append(f"VIX bei {v:.0f}: hohe Angst. Historisch eher Phase von Panikverkaeufen, Schwankungen stark erhoeht.")
        elif v >= 20:
            L.append(f"VIX bei {v:.0f}: erhoehte Nervositaet.")
        else:
            L.append(f"VIX bei {v:.0f}: ruhiger Markt.")
    tnx = markets.get("^TNX")
    if tnx and len(tnx) > n:
        d = (tnx[-1]["close"] - tnx[-1 - n]["close"]) * 100
        if abs(d) >= 10:
            L.append(f"US-Rendite 10J {'steigt' if d > 0 else 'faellt'} um {abs(d):.0f} bp: "
                     + ("Gegenwind fuer hoch bewertete Wachstumsaktien." if d > 0 else "Rueckenwind fuer Wachstumsaktien."))
    if macro:
        s = f"Makro-Score {macro['score']:+d} ({LABEL_DE.get(macro['score'], '')}, Phase: {REGIME_DE.get(macro['regime'], macro['regime'])})"
        if macro_prev and macro_prev["score"] != macro["score"]:
            s += f", vorher {macro_prev['score']:+d}: Stimmung hat sich {'verbessert' if macro['score'] > macro_prev['score'] else 'verschlechtert'}."
        else:
            s += ", unveraendert."
        L.append(s)
    ak = [x for x in sig if x["gruppe"] == "aktien"]
    if ak:
        up = sum(1 for x in ak if (x["zu_ema200"] or -1) > 0)
        L.append(f"Breite der Watchlist: {up} von {len(ak)} Aktien ueber ihrer 200-Tage-Linie.")
    return L


def stock_table(rows: list[dict]) -> list[str]:
    L = ["| Aktie | Kurs | 1W | YTD | vom 52W-Hoch | RSI | Score T/M/Mk = Σ | Signal (ohne Bestand) | Signal (im Bestand) | KGV fwd | Ziel-Potenzial |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for x in rows:
        mk = "–" if x["makro"] is None else f"{x['makro']:+d}"
        L.append(f"| {x['ticker']} | {f_num(x['kurs'])} | {f_pct(x['r_1w'])} | {f_pct(x['r_ytd'], 0)} | "
                 f"{f_pct(x['vom_hoch'], 0)} | {f_num(x['rsi'], 0)} | "
                 f"{x['trend']:+d}/{x['momentum']:+d}/{mk} = {x['gesamt']:+d} | {x['signal_ohne_bestand']} | "
                 f"{x['signal_im_bestand']} | {'–' if x['kgv_fwd'] is None else f_num(x['kgv_fwd'], 1)} | "
                 f"{f_pct(x['potenzial_ziel'], 0)} |")
    return L


def pullback_section(sig: list[dict]) -> list[str]:
    cand = [x for x in sig if x["gruppe"] in ("aktien", "chancen") and x["vom_hoch"] is not None and x["vom_hoch"] <= -0.15]
    cand.sort(key=lambda x: x["vom_hoch"])
    if not cand:
        return ["Keine Aktie der Watchlist liegt mehr als 15 % unter ihrem 52-Wochen-Hoch."]
    L = ["Aktien mit mehr als 15 % Abstand zum 52-Wochen-Hoch. Ein Kaufsignal braucht **2 Rebound-Zeichen** "
         "(RSI-Wende, MACD-Nulldurchgang, Rueckeroberung EMA20, TRIX-Kreuz).", "",
         "| Aktie | vom Hoch | Rebound-Zeichen | welche | Warnzeichen | KGV fwd | Ziel-Potenzial | Quartalszahlen |",
         "|---|---|---|---|---|---|---|---|"]
    for x in cand:
        L.append(f"| {x['ticker']} | {f_pct(x['vom_hoch'], 0)} | {x['rebound_flags']}/2 | {x['rebound'] or '–'} | "
                 f"{x['warnflags'] or '–'} | {'–' if x['kgv_fwd'] is None else f_num(x['kgv_fwd'], 1)} | "
                 f"{f_pct(x['potenzial_ziel'], 0)} | {x['quartalszahlen'] or '–'} |")
    return L


def earnings_section(sig: list[dict], day: str, days: int) -> list[str]:
    end = (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=days)).strftime("%Y-%m-%d")
    ev = sorted((x["quartalszahlen"], x["ticker"]) for x in sig if x["quartalszahlen"] and day < x["quartalszahlen"] <= end)
    if not ev:
        return [f"Keine Quartalszahlen der Watchlist in den naechsten {days} Tagen."]
    return [f"- {d}: {t}" for d, t in ev]


def quality_section() -> list[str]:
    path = os.path.join(DATA, "_status.json")
    if not os.path.exists(path):
        return []
    st = json.load(open(path, encoding="utf-8"))
    L = [f"- {t}: {'; '.join(s.get('warnings', []))}" for t, s in st["symbols"].items() if s.get("warnings")]
    head = f"Abruf {st['updated_utc']} UTC: {st['ok']} von {st['total']} Tickern geladen."
    return [head] + L


def backfill(groups, series, fund, day: str, n: int = 10) -> None:
    """Erster Lauf: Verlauf der letzten n Handelstage nachrechnen, damit Signalwechsel sofort sichtbar sind."""
    days = [r["date"] for r in series.get("SPY", []) if r["date"] < day][-n:]
    for d in days:
        m = macro_at(series, d)
        sig = []
        for g in SIGNAL_GROUPS:
            for t in groups.get(g, []):
                rows = [r for r in series.get(t) or [] if r["date"] <= d]
                if len(rows) >= 30:
                    sig.append(analyse(t, g, rows, m["score"] if m else None, fund.get(t, {})))
        update_history(sig, d)
    print(f"Verlauf fuer {len(days)} Tage nachgerechnet")


def main() -> int:
    groups = read_groups()
    fund = load_fund()
    os.makedirs(REPORTS, exist_ok=True)
    series = {t: load_rows(t) for g in groups.values() for t in g}
    macro = macro_at(series)
    day = macro["date"] if macro else max(r[-1]["date"] for r in series.values() if r)

    sig = []
    for g in SIGNAL_GROUPS:
        for t in groups.get(g, []):
            rows = series.get(t) or []
            if len(rows) < 30:
                print(f"{t}: zu wenig Daten, uebersprungen", file=sys.stderr)
                continue
            sig.append(analyse(t, g, rows, macro["score"] if macro else None, fund.get(t, {})))

    cols = list(sig[0].keys()) if sig else []
    with open(os.path.join(REPORTS, "signals.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for s in sig:
            w.writerow({k: (f"{v:.4f}" if isinstance(v, float) else v) for k, v in s.items()})
    if not os.path.exists(os.path.join(REPORTS, "signal_history.csv")):
        backfill(groups, series, fund, day)
    hist = update_history(sig, day)

    dates = sorted({r["datum"] for r in hist})
    prev_day = dates[-2] if len(dates) >= 2 else day
    week_ago = (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=7)).strftime("%Y-%m-%d")
    ch_day = changes(hist, prev_day, day) if prev_day != day else []
    ch_week = changes(hist, week_ago, day)

    spy_dates = [r["date"] for r in series.get("SPY", [])]
    macro_1d = macro_at(series, spy_dates[-2]) if len(spy_dates) > 2 else None
    macro_1w = macro_at(series, spy_dates[-6]) if len(spy_dates) > 6 else None

    mk_list = [(t, series.get(t)) for t in groups.get("maerkte", []) + ["BTC-EUR", "EURUSD=X"]]
    mk = {t: r for t, r in mk_list if r}
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    ak = sorted([x for x in sig if x["gruppe"] in ("aktien", "chancen")], key=lambda x: (-x["gesamt"], x["vom_hoch"] or 0))
    other = [x for x in sig if x["gruppe"] not in ("aktien", "chancen")]
    buys = [x for x in sig if x["signal_ohne_bestand"] in BUY_SIGNALS]
    sells = [x for x in sig if x["signal_im_bestand"] in SELL_SIGNALS]

    def macro_block(prev) -> list[str]:
        if not macro:
            return ["Makro-Score nicht berechenbar (Daten der 8 Makro-ETFs unvollstaendig)."]
        L = [f"**{macro['score']:+d} – {LABEL_DE.get(macro['score'], macro['label'])}** "
             f"(Phase: {REGIME_DE.get(macro['regime'], macro['regime'])})"
             + (f". Vergleichswert: {prev['score']:+d}" if prev else ""), "",
             "| Baustein | Verhaeltnis | Signal | vorher |", "|---|---|---|---|"]
        before = {c.get("name"): c.get("signal") for c in (prev or {}).get("components", [])}
        sym = {1: "▲ positiv", 0: "● neutral", -1: "▼ negativ"}
        for c in macro["components"]:
            if not c.get("available", True) or c.get("signal") is None:
                continue
            b = before.get(c.get("name"))
            L.append(f"| {COMP_DE.get(c.get('name'), c.get('name'))} | {c.get('ratio')} | "
                     f"{sym.get(round(c['signal']), c['signal'])} | {'–' if b is None else sym.get(round(b), b)} |")
        return L

    def signal_lines(ch) -> list[str]:
        if not ch:
            return ["Keine Signalwechsel."]
        return [f"- **{t}**: {a} → **{b}**" for t, a, b, _ in ch]

    disclaimer = "_Regelbasierte Auswertung von Schlusskursen. Keine Prognose, keine Anlageberatung._"

    # ----- Tagesbericht -----
    D = [f"# Tagesbericht {day}", f"Stand: {stamp} UTC, Schlusskurse vom {day}. {disclaimer}", "",
         "## Auf einen Blick"] + [f"- {s}" for s in interpretation(mk, macro, macro_1d, sig, 1)]
    D += ["", "## Kaufsignale heute (ohne Bestand)"]
    D += [f"- **{x['ticker']}**: {x['signal_ohne_bestand']} – {x['rebound']}" for x in buys] or ["Keine."]
    D += ["", "## Verkaufssignale (nur relevant, falls im Bestand)"]
    for lab in ("GEWINNE SICHERN", "AUSSTIEG"):
        ts = [x["ticker"] for x in sells if x["signal_im_bestand"] == lab]
        if ts:
            D.append(f"- **{lab}**: {', '.join(ts)}")
    if not sells:
        D.append("Keine.")
    D += ["", f"## Signalwechsel seit {prev_day}" if prev_day != day else "## Signalwechsel"]
    D += signal_lines(ch_day) if prev_day != day else ["Verlauf beginnt heute, Wechsel werden ab dem naechsten Handelstag angezeigt."]
    D += ["", "## Maerkte"] + market_table(mk_list, [("1T", 1), ("1W", 5), ("1M", 21), ("YTD", "ytd")])
    D += ["", "## Makro"] + macro_block(macro_1d)
    D += ["", "## Aktien (sortiert nach Gesamtscore)"] + stock_table(ak)
    if other:
        D += ["", "## ETFs & Krypto"] + stock_table(other)
    D += ["", "## Ruecksetzer-Kandidaten"] + pullback_section(sig)
    D += ["", "## Quartalszahlen naechste 14 Tage"] + earnings_section(sig, day, 14)
    D += ["", "## Datenqualitaet"] + quality_section()
    open(os.path.join(REPORTS, "daily.md"), "w", encoding="utf-8").write("\n".join(D) + "\n")

    # ----- Wochenbericht -----
    wk = sorted([x for x in ak if x["r_1w"] is not None], key=lambda x: -x["r_1w"])
    W = [f"# Wochenbericht bis {day}", f"Stand: {stamp} UTC. {disclaimer}", "",
         "## Die Woche in 5 Punkten"] + [f"- {s}" for s in interpretation(mk, macro, macro_1w, sig, 5)]
    if wk:
        W.append(f"- Bester Wert: {wk[0]['ticker']} {f_pct(wk[0]['r_1w'])}, schwaechster: {wk[-1]['ticker']} {f_pct(wk[-1]['r_1w'])}.")
    W.append(f"- Kaufsignale aktuell: {', '.join(x['ticker'] for x in buys) or 'keine'}; "
             f"Signalwechsel in der Woche: {len(ch_week)}.")
    W += ["", "## Maerkte"] + market_table(mk_list, [("Woche", 5), ("1M", 21), ("3M", 63), ("YTD", "ytd")])
    W += ["", "## Makro: jetzt vs. vor einer Woche"] + macro_block(macro_1w)
    W += ["", "## Signalwechsel der Woche"] + signal_lines(ch_week)
    W += ["", "## Gewinner & Verlierer der Woche", "| Aktie | Woche | 1M | Signal |", "|---|---|---|---|"]
    W += [f"| {x['ticker']} | {f_pct(x['r_1w'])} | {f_pct(x['r_1m'])} | {x['signal_ohne_bestand']} |" for x in wk]
    W += ["", "## Ruecksetzer-Kandidaten"] + pullback_section(sig)
    W += ["", "## Termine naechste 2 Wochen"] + earnings_section(sig, day, 14)
    W += ["", "## Gesamtuebersicht"] + stock_table(ak)
    open(os.path.join(REPORTS, "weekly.md"), "w", encoding="utf-8").write("\n".join(W) + "\n")

    print(f"Signale fuer {len(sig)} Ticker, Stichtag {day}, Makro {macro['score'] if macro else 'n/a'}, "
          f"Kaufsignale: {[x['ticker'] for x in buys]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
