#!/usr/bin/env python3
"""Dividenden-Radar: Welche Unternehmen zahlen in den naechsten Wochen eine Dividende, wie hoch ist sie,
und wie schnell war der Kursabschlag am Ex-Tag frueher wieder aufgeholt?

Universum: Abschnitte [dividende] und [aktien] aus tickers.txt.
Ausgabe: reports/dividenden.md und reports/dividenden.csv.
Reine Auswertung oeffentlicher Daten (Yahoo Finance), keine Anlageberatung.
Test ohne Internet: KURS_FAKE=1 (synthetische Daten).
"""
from __future__ import annotations
import csv, math, os, sys, time
from datetime import date, datetime, timedelta, timezone
from statistics import median

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import REPORTS, read_groups  # noqa: E402

WINDOW_DAYS = int(os.environ.get("DIV_WINDOW_DAYS", "30"))
RECOVERY_MAX = 60  # Handelstage


# ---------- Abruf ----------

def fetch_one(t: str) -> dict:
    """Dividendenhistorie (Ex-Tage), unbereinigte Schlusskurse, Stammdaten."""
    import yfinance as yf
    tk = yf.Ticker(t)
    divs = tk.dividends
    div = [(ts.strftime("%Y-%m-%d"), float(v)) for ts, v in divs.items() if v and v == v] if divs is not None else []
    h = tk.history(period="3y", interval="1d", auto_adjust=False, actions=False)
    px = [(ts.strftime("%Y-%m-%d"), float(c)) for ts, c in h["Close"].items() if c == c and c > 0] if len(h) else []
    info, nxt = {}, None
    try:
        info = tk.info or {}
    except Exception:  # noqa: BLE001
        pass
    try:
        cal = tk.calendar or {}
        v = cal.get("Ex-Dividend Date") if isinstance(cal, dict) else None
        if v:
            nxt = str(v)[:10]
    except Exception:  # noqa: BLE001
        pass
    if not nxt and info.get("exDividendDate"):
        nxt = datetime.fromtimestamp(int(info["exDividendDate"]), tz=timezone.utc).strftime("%Y-%m-%d")
    name = " ".join(str(info.get("shortName") or info.get("longName") or t).split())
    return {"div": div, "px": px, "name": name,
            "currency": info.get("currency", ""), "payout": info.get("payoutRatio"),
            "next_ex": nxt, "sector": info.get("sector", "")}


def fetch_fake(t: str, today: date) -> dict:
    import random
    rnd = random.Random(t)
    freq = rnd.choice([1, 2, 4, 4, 12])
    step = 365 // freq
    price, px, d = 50 + rnd.random() * 100, [], today - timedelta(days=3 * 365)
    while d <= today:
        if d.weekday() < 5:
            price *= 1 + rnd.gauss(0.0003, 0.012)
            px.append((d.isoformat(), price))
        d += timedelta(days=1)
    amt = price * rnd.uniform(0.005, 0.06) / freq
    first = today - timedelta(days=rnd.randint(0, step - 1) + 3 * 365 - step)
    div, d = [], first
    while d <= today:
        div.append((d.isoformat(), round(amt, 4)))
        d += timedelta(days=step)
    return {"div": div, "px": px, "name": f"Fake {t}", "currency": "USD", "payout": rnd.uniform(0.3, 1.2),
            "next_ex": None, "sector": ""}


# ---------- Auswertung ----------

def prev_weekday(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def recovery_days(px: list[tuple[str, float]], ex: str) -> int | None:
    """Handelstage, bis der Schlusskurs wieder den Schluss vor dem Ex-Tag erreicht (None = nicht in 60 Tagen)."""
    dates = [d for d, _ in px]
    i = next((k for k, d in enumerate(dates) if d >= ex), None)
    if i is None or i == 0:
        return None
    pre = px[i - 1][1]
    for k in range(i, min(len(px), i + RECOVERY_MAX)):
        if px[k][1] >= pre:
            return k - i
    return None


def analyse(t: str, d: dict, today: date) -> dict | None:
    div, px = d["div"], d["px"]
    if not div or not px:
        return None
    last_close = px[-1][1]
    year_ago = (today - timedelta(days=365)).isoformat()
    last12 = [a for dt, a in div if dt > year_ago]
    if not last12:
        return None  # zahlt derzeit nicht
    freq = len([1 for dt, _ in div if dt > (today - timedelta(days=395)).isoformat()])
    freq = min((1, 2, 4, 12), key=lambda f: abs(f - freq))
    last_ex, last_amt = div[-1]
    # naechster Ex-Tag: bestaetigt (Yahoo) oder geschaetzt aus dem ueblichen Abstand
    nxt, source = d.get("next_ex"), "bestaetigt"
    if not nxt or nxt <= today.isoformat() or nxt == last_ex:
        gaps = [(datetime.strptime(b, "%Y-%m-%d") - datetime.strptime(a, "%Y-%m-%d")).days
                for (a, _), (b, _) in zip(div[-6:][:-1], div[-6:][1:])]
        gaps = [g for g in gaps if g >= 20]
        gap = int(median(gaps)) if gaps else 365 // freq
        est = datetime.strptime(last_ex, "%Y-%m-%d").date() + timedelta(days=gap)
        while est.isoformat() <= today.isoformat():
            est += timedelta(days=gap)
        while est.weekday() >= 5:
            est += timedelta(days=1)
        nxt, source = est.isoformat(), "geschaetzt"
    rec = [recovery_days(px, ex) for ex, _ in div[-4:] if ex >= px[0][0]]
    rec_ok = [r for r in rec if r is not None]
    payout = d.get("payout")
    return {
        "ticker": t, "name": d["name"], "waehrung": d["currency"], "kurs": round(last_close, 2),
        "naechster_ex_tag": nxt, "quelle_ex_tag": source,
        "kauf_spaetestens": prev_weekday(datetime.strptime(nxt, "%Y-%m-%d").date()).isoformat(),
        "dividende_je_zahlung": round(last_amt, 4), "rendite_je_zahlung": last_amt / last_close,
        "rendite_12m": sum(last12) / last_close, "zahlungen_pro_jahr": freq,
        "ausschuettungsquote": payout if isinstance(payout, (int, float)) and not math.isnan(payout) else None,
        "abschlag_aufgeholt": f"{len(rec_ok)}/{len(rec)}" if rec else "",
        "tage_bis_aufgeholt_median": int(median(rec_ok)) if rec_ok else None,
        "letzter_ex_tag": last_ex,
    }


# ---------- Bericht ----------

def p(x, nd=1):
    return "–" if x is None else f"{x * 100:.{nd}f} %".replace(".", ",")


def money(x, cur):
    return f"{x:.2f} {cur}".replace(".", ",")


def rec_txt(r):
    if not r["abschlag_aufgeholt"]:
        return "–"
    m = r["tage_bis_aufgeholt_median"]
    return f"{r['abschlag_aufgeholt']}" + (f", Median {m} T." if m is not None else "")


def write_report(rows: list[dict], today: date, n_universe: int, fails: list[str]) -> None:
    end = (today + timedelta(days=WINDOW_DAYS)).isoformat()
    soon = sorted([r for r in rows if r["naechster_ex_tag"] <= end], key=lambda r: -r["rendite_je_zahlung"])
    top = sorted(rows, key=lambda r: -r["rendite_12m"])[:15]
    L = [f"# Dividenden-Radar {today.isoformat()}",
         f"Ex-Tage bis {end}, {len(rows)} Dividendenzahler aus {n_universe} Werten. "
         "_Keine Anlageberatung. Ex-Tage und Betraege von Yahoo Finance, bitte vor dem Kauf beim Unternehmen pruefen._",
         "",
         "## Ex-Tag in den naechsten %d Tagen (sortiert nach Rendite je Zahlung)" % WINDOW_DAYS, ""]
    if soon:
        L += ["| Ex-Tag | Kauf spaetestens | Aktie | Dividende | Rendite je Zahlung | Rendite 12M | Zahlungen/Jahr | Ausschuettungsquote | Abschlag aufgeholt (letzte 4) |",
              "|---|---|---|---|---|---|---|---|---|"]
        for r in soon:
            flag = " ⚠" if r["ausschuettungsquote"] and r["ausschuettungsquote"] > 1 else ""
            L.append(f"| {r['naechster_ex_tag']}{' (geschaetzt)' if r['quelle_ex_tag'] == 'geschaetzt' else ''} | "
                     f"{r['kauf_spaetestens']} | **{r['ticker']}** {r['name']} | {money(r['dividende_je_zahlung'], r['waehrung'])} | "
                     f"**{p(r['rendite_je_zahlung'], 2)}** | {p(r['rendite_12m'])} | {r['zahlungen_pro_jahr']} | "
                     f"{p(r['ausschuettungsquote'], 0)}{flag} | {rec_txt(r)} |")
    else:
        L.append("Keine Ex-Tage im Zeitfenster.")
    L += ["", "## Hoechste Dividendenrendite (12 Monate)", "",
          "| Aktie | Rendite 12M | naechster Ex-Tag | Dividende je Zahlung | Zahlungen/Jahr | Ausschuettungsquote |",
          "|---|---|---|---|---|---|"]
    for r in top:
        L.append(f"| **{r['ticker']}** {r['name']} | {p(r['rendite_12m'])} | {r['naechster_ex_tag']}"
                 f"{' (geschaetzt)' if r['quelle_ex_tag'] == 'geschaetzt' else ''} | "
                 f"{money(r['dividende_je_zahlung'], r['waehrung'])} | {r['zahlungen_pro_jahr']} | {p(r['ausschuettungsquote'], 0)} |")
    L += ["", "## So liest du die Tabelle",
          "- **Kauf spaetestens**: Wer die Aktie am Handelstag vor dem Ex-Tag bis Boersenschluss besitzt, bekommt die Dividende.",
          "- **Dividendenabschlag**: Am Ex-Tag faellt der Kurs ungefaehr um die Dividende. Die Dividende ist also kein Geschenk, "
          "sondern wird aus dem Aktienwert ausgezahlt.",
          "- **Abschlag aufgeholt**: Bei wie vielen der letzten 4 Ex-Tage der Kurs innerhalb von 60 Handelstagen wieder auf "
          "dem Stand vom Vortag war, und nach wie vielen Tagen (Median). Nur wenn das schnell geht, lohnt kurzfristiges Mitnehmen.",
          "- **Steuern**: Dividenden sind steuerpflichtig (Abgeltungsteuer ca. 26,4 % ueber dem Sparerpauschbetrag von 1.000 €). "
          "Bei US-Aktien werden 15 % US-Quellensteuer einbehalten und angerechnet, bei anderen Laendern teils mehr.",
          "- **Ausschuettungsquote ueber 100 %** (⚠): Firma zahlt mehr aus, als sie verdient; Kuerzungsrisiko.",
          "- **(geschaetzt)**: Ex-Tag noch nicht angekuendigt, aus dem bisherigen Rhythmus hochgerechnet."]
    if fails:
        L += ["", f"Nicht abrufbar: {', '.join(fails)}"]
    os.makedirs(REPORTS, exist_ok=True)
    open(os.path.join(REPORTS, "dividenden.md"), "w", encoding="utf-8").write("\n".join(L) + "\n")
    cols = list(rows[0].keys()) if rows else ["ticker"]
    with open(os.path.join(REPORTS, "dividenden.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in sorted(rows, key=lambda r: r["naechster_ex_tag"]):
            w.writerow({k: (f"{v:.4f}" if isinstance(v, float) else v) for k, v in r.items()})


def main() -> int:
    groups = read_groups()
    universe = []
    for g in ("dividende", "aktien"):
        for t in groups.get(g, []):
            if t not in universe:
                universe.append(t)
    today = datetime.now(timezone.utc).date()
    fake = os.environ.get("KURS_FAKE") == "1"
    rows, fails = [], []
    for t in universe:
        d = None
        for attempt in range(2):
            try:
                d = fetch_fake(t, today) if fake else fetch_one(t)
                break
            except Exception as e:  # noqa: BLE001
                print(f"{t}: Versuch {attempt + 1}: {e}", file=sys.stderr)
                time.sleep(3)
        if d is None:
            fails.append(t)
            continue
        r = analyse(t, d, today)
        if r:
            rows.append(r)
        if not fake:
            time.sleep(0.4)
    write_report(rows, today, len(universe), fails)
    soon = [r for r in rows if r["naechster_ex_tag"] <= (today + timedelta(days=WINDOW_DAYS)).isoformat()]
    print(f"{len(rows)} Dividendenzahler, {len(soon)} mit Ex-Tag in {WINDOW_DAYS} Tagen, {len(fails)} nicht abrufbar")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
