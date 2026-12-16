#!/usr/bin/env python3
"""Laedt Tageskurse (5 Jahre, split- und dividendenbereinigt) fuer alle Ticker aus tickers.txt
nach data/<TICKER>.csv, dazu Kennzahlen und Quartalszahlen-Termine der Gruppe [aktien] nach
data/fundamentals.csv, und prueft die Datenqualitaet (data/_status.json).

Reine Datenbeschaffung, keine Anlageberatung.
Test ohne Internet: KURS_FAKE=1 (liest vorhandene Dateien statt Yahoo).
"""
from __future__ import annotations
import csv, json, os, sys, time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import DATA, read_groups, all_tickers, file_name, write_csv, load_rows, last_us_trading_day  # noqa: E402

PERIOD = os.environ.get("KURS_PERIOD", "5y")
BIG_MOVE = 0.15  # Tagesbewegung, die als Auffaelligkeit gemeldet wird

FUND_FIELDS = ["shortName", "sector", "currency", "marketCap", "trailingPE", "forwardPE",
               "priceToSalesTrailing12Months", "profitMargins", "revenueGrowth", "earningsGrowth",
               "returnOnEquity", "debtToEquity", "freeCashflow", "dividendYield", "beta",
               "targetMeanPrice", "targetLowPrice", "targetHighPrice", "recommendationMean",
               "numberOfAnalystOpinions"]


# ---------- Abruf ----------

def _rows_from_df(df) -> list[tuple]:
    rows = []
    for ts, r in df.iterrows():
        c = r.get("Close")
        if c is None or c != c or c <= 0:
            continue
        o, h, l = r.get("Open"), r.get("High"), r.get("Low")
        o = c if o is None or o != o else o
        h = c if h is None or h != h else h
        l = c if l is None or l != l else l
        v = r.get("Volume", 0)
        v = 0 if v is None or v != v else v
        rows.append((ts.strftime("%Y-%m-%d"), float(o), float(h), float(l), float(c), v))
    return rows


def fetch_batch(tickers: list[str]) -> dict[str, list[tuple]]:
    """Ein Sammelabruf fuer alle Ticker, danach Einzelabruf mit Wiederholung fuer die Luecken."""
    import yfinance as yf
    out: dict[str, list[tuple]] = {}
    for attempt in range(3):
        try:
            df = yf.download(tickers, period=PERIOD, interval="1d", auto_adjust=True,
                             group_by="ticker", progress=False, threads=True)
            for t in tickers:
                try:
                    sub = df[t] if len(tickers) > 1 else df
                    rows = _rows_from_df(sub.dropna(how="all"))
                    if len(rows) >= 5:
                        out[t] = rows
                except Exception:  # noqa: BLE001
                    pass
            break
        except Exception as e:  # noqa: BLE001
            print(f"Sammelabruf Versuch {attempt + 1} fehlgeschlagen: {e}", file=sys.stderr)
            time.sleep(10 * (attempt + 1))
    for t in [t for t in tickers if t not in out]:
        for attempt in range(3):
            try:
                rows = _rows_from_df(yf.Ticker(t).history(period=PERIOD, interval="1d", auto_adjust=True))
                if len(rows) >= 5:
                    out[t] = rows
                    break
            except Exception as e:  # noqa: BLE001
                print(f"{t}: Versuch {attempt + 1}: {e}", file=sys.stderr)
            time.sleep(5 * (attempt + 1))
    return out


def fetch_fake(tickers: list[str]) -> dict[str, list[tuple]]:
    out = {}
    for t in tickers:
        path = os.path.join(DATA, file_name(t))
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as f:
            out[t] = [(r["Date"], float(r["Open"]), float(r["High"]), float(r["Low"]), float(r["Close"]),
                       float(r["Volume"] or 0)) for r in csv.DictReader(f)]
    return out


def fetch_fundamentals(tickers: list[str]) -> list[dict]:
    import yfinance as yf
    rows = []
    for t in tickers:
        row = {"ticker": t}
        for attempt in range(2):
            try:
                tk = yf.Ticker(t)
                info = tk.info or {}
                for k in FUND_FIELDS:
                    row[k] = info.get(k, "")
                ts = info.get("earningsTimestamp") or info.get("earningsTimestampStart")
                nxt = ""
                try:
                    cal = tk.calendar or {}
                    eds = cal.get("Earnings Date") if isinstance(cal, dict) else None
                    if eds:
                        nxt = str(min(eds))[:10]
                except Exception:  # noqa: BLE001
                    pass
                if not nxt and ts:
                    nxt = datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")
                row["nextEarnings"] = nxt
                break
            except Exception as e:  # noqa: BLE001
                print(f"{t}: Kennzahlen Versuch {attempt + 1}: {e}", file=sys.stderr)
                time.sleep(3)
        rows.append(row)
        time.sleep(0.5)
    return rows


# ---------- Qualitaet ----------

def is_us(t: str) -> bool:
    return "." not in t and "-" not in t and "=" not in t and t not in ("^GDAXI", "^STOXX50E")


def quality(t: str, rows: list[tuple], expected_us: str) -> dict:
    st = {"status": "ok", "bars": len(rows), "first": rows[0][0], "last": rows[-1][0], "warnings": []}
    last = datetime.strptime(rows[-1][0], "%Y-%m-%d").date()
    exp = datetime.strptime(expected_us, "%Y-%m-%d").date()
    if t.endswith("-EUR") or t.endswith("-USD"):
        lag_ok = (exp - last).days <= 2
    elif is_us(t):
        lag_ok = last >= exp
    else:
        lag_ok = (exp - last).days <= 4
    if not lag_ok:
        st["warnings"].append(f"veraltet: letzter Kurs {rows[-1][0]}, erwartet {expected_us}")
        st["status"] = "stale"
    if len(rows) < 220:
        st["warnings"].append(f"nur {len(rows)} Tage (EMA200 unzuverlaessig)")
    for (d0, *_a, c0, _v0), (d1, *_b, c1, _v1) in zip(rows[-11:], rows[-10:]):
        move = c1 / c0 - 1
        if abs(move) >= BIG_MOVE and t not in ("^VIX", "^TNX"):
            st["warnings"].append(f"{d1}: Tagesbewegung {move:+.0%} (Ereignis oder Datenfehler pruefen)")
        gap = (datetime.strptime(d1, "%Y-%m-%d") - datetime.strptime(d0, "%Y-%m-%d")).days
        if gap > 6:
            st["warnings"].append(f"Luecke {d0} -> {d1}")
    return st


def main() -> int:
    groups = read_groups()
    tickers = all_tickers({g: v for g, v in groups.items() if g != "dividende"})  # Dividenden-Radar laedt selbst
    os.makedirs(DATA, exist_ok=True)
    now = datetime.now(timezone.utc)
    ref = now.date() if now.hour >= 21 else now.date() - timedelta(days=1)
    expected = last_us_trading_day(ref)

    fake = os.environ.get("KURS_FAKE") == "1"
    got = fetch_fake(tickers) if fake else fetch_batch(tickers)

    status, ok = {}, 0
    for t in tickers:
        rows = got.get(t)
        if not rows:
            old = load_rows(t)
            status[t] = {"status": "error", "warnings": ["kein Abruf moeglich, alte Datei bleibt"
                                                         + (f" (Stand {old[-1]['date']})" if old else "")]}
            print(f"{t}: FEHLER", file=sys.stderr)
            continue
        if not (t.endswith("-EUR") or t.endswith("-USD")):
            rows = [r for r in rows if r[0] <= expected] or rows  # laufenden, unfertigen Handelstag nicht speichern
        write_csv(os.path.join(DATA, file_name(t)), rows)
        status[t] = quality(t, rows, expected)
        ok += 1
        print(f"{t}: {len(rows)} Tage bis {rows[-1][0]}" + ("" if not status[t]["warnings"] else
                                                              "  ! " + "; ".join(status[t]["warnings"])))

    fund_list = groups.get("aktien", []) + [t for t in groups.get("chancen", []) if t not in groups.get("aktien", [])]
    if not fake and fund_list:
        fund = fetch_fundamentals(fund_list)
        cols = ["ticker"] + FUND_FIELDS + ["nextEarnings"]
        with open(os.path.join(DATA, "fundamentals.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(fund)

    with open(os.path.join(DATA, "_status.json"), "w", encoding="utf-8") as f:
        json.dump({"updated_utc": now.strftime("%Y-%m-%d %H:%M"), "expected_us_last_day": expected,
                   "ok": ok, "total": len(tickers), "symbols": status}, f, indent=1, ensure_ascii=False)
    print(f"{ok} von {len(tickers)} Tickern geladen, erwarteter letzter US-Handelstag {expected}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
