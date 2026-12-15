#!/usr/bin/env python3
"""
prepare_csv.py
==============
Turns price-history CSV files (Yahoo Finance, Stooq, Alpha Vantage, or any CSV
with a date column and a close column) into the inputs of macro_pillar.py and
score.py, deterministically.

Usage:
  python3 prepare_csv.py NVDA.csv META.csv SPY.csv ... --out <workdir>

The ticker comes from the file name: NVDA.csv, nvda.us.csv or NVDA_history.csv
all become NVDA. Output in --out:
  ticker_<SYM>.json   {symbol, close:[oldest..newest]}   (for score.py)
  macro_input.json    {as_of, series}  if the macro ETFs are present
  closes.json         per-symbol report with warnings

Handles: comma / semicolon / tab separators, ISO / German / US dates,
"1,234.56" and "1.234,56" numbers, newest-first or oldest-first order.
stdlib only. Python 3.9+.
"""
from __future__ import annotations
import argparse, csv, io, json, os, re, sys
from datetime import date, datetime

MACRO_ETFS = ["SPY", "RSP", "IWM", "HYG", "LQD", "TLT", "XLY", "XLP"]
MIN_BARS = 220
DATE_COLS = ["date", "datum", "timestamp", "time", "day"]
CLOSE_COLS = ["close", "schluss", "schlusskurs", "last", "adj close", "adj_close", "adjclose"]
DATE_FORMATS = ["%Y-%m-%d", "%d.%m.%Y", "%Y/%m/%d", "%m/%d/%Y", "%d/%m/%Y", "%Y%m%d"]


def parse_number(s: str):
    s = s.strip().replace("\u00a0", "").replace(" ", "").strip('"\'')
    s = re.sub(r"[$€£]", "", s)
    if not s or s.lower() in ("null", "nan", "-", "n/a"):
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def parse_date(s: str):
    s = s.strip().strip('"\'')
    head = s[:10]
    for cand in (s, head):
        for fmt in DATE_FORMATS:
            try:
                return datetime.strptime(cand, fmt).date()
            except ValueError:
                pass
    return None


def ticker_from_name(path: str) -> str:
    stem = os.path.splitext(os.path.basename(path))[0]
    return re.split(r"[._\s]", stem)[0].upper()


def read_csv(path: str):
    with open(path, newline="", encoding="utf-8-sig") as f:
        text = f.read()
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    if len(rows) < 2:
        raise ValueError("file has no data rows")
    header = [h.strip().lower() for h in rows[0]]

    def find(cands):
        for c in cands:
            if c in header:
                return header.index(c)
        return None

    di, ci = find(DATE_COLS), find(CLOSE_COLS)
    if di is None or ci is None:
        raise ValueError(f"need a date and a close column, found: {rows[0]}")
    return rows[1:], di, ci


def load_series(path: str):
    rows, di, ci = read_csv(path)
    rep = {"file": os.path.basename(path), "warnings": []}
    seen, bars, bad = {}, 0, 0
    for r in rows:
        if len(r) <= max(di, ci):
            bad += 1
            continue
        d, v = parse_date(r[di]), parse_number(r[ci])
        if d is None or v is None or v <= 0:
            bad += 1
            continue
        if d in seen:
            rep["warnings"].append(f"duplicate date {d} (kept last)")
        seen[d] = v
        bars += 1
    if bad:
        rep["warnings"].append(f"skipped {bad} unusable rows")
    dates = sorted(seen)
    closes = [seen[d] for d in dates]
    rep.update({"bars": len(closes),
                "first": dates[0].isoformat() if dates else None,
                "last": dates[-1].isoformat() if dates else None})
    big = [(a, b) for a, b in zip(dates, dates[1:]) if (b - a).days > 7]
    if big:
        rep["warnings"].append(f"{len(big)} gap(s) > 7 days, first after {big[0][0]}")
    return closes, dates, rep


def main() -> int:
    ap = argparse.ArgumentParser(description="Price CSVs -> skill inputs.")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-age-days", type=int, default=5,
                    help="warn when the last bar is older than this (default 5)")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    today = date.today()
    report, series = {}, {}
    for p in args.files:
        sym = ticker_from_name(p)
        try:
            closes, dates, rep = load_series(p)
        except Exception as e:  # noqa: BLE001
            report[sym] = {"status": "excluded", "file": os.path.basename(p), "warnings": [str(e)]}
            continue
        rep["status"] = "ok"
        if not closes:
            rep["status"] = "excluded"
            rep["warnings"].append("no usable bars")
        else:
            age = (today - dates[-1]).days
            if age > args.max_age_days:
                rep["warnings"].append(f"STALE: last bar {rep['last']} is {age} days old")
            if len(closes) < MIN_BARS:
                rep["warnings"].append(f"only {len(closes)} bars (<{MIN_BARS}): EMA200 / long-term trend partial")
            with open(os.path.join(args.out, f"ticker_{sym}.json"), "w") as f:
                json.dump({"symbol": sym, "close": closes}, f)
            if sym in MACRO_ETFS:
                series[sym] = closes
        report[sym] = rep

    if series:
        with open(os.path.join(args.out, "macro_input.json"), "w") as f:
            json.dump({"as_of": today.isoformat(), "series": series}, f)
    with open(os.path.join(args.out, "closes.json"), "w") as f:
        json.dump({"as_of": today.isoformat(), "symbols": report}, f, indent=1)

    print(f"as_of {today.isoformat()}")
    for sym, rep in sorted(report.items()):
        tag = rep["status"].upper() if rep["status"] != "ok" else f"{rep['bars']} bars {rep['first']}..{rep['last']}"
        print(f"  {sym:6} {tag}" + (f"  · {'; '.join(rep['warnings'])}" if rep["warnings"] else ""))
    missing = [s for s in MACRO_ETFS if s not in series]
    if missing:
        print(f"  macro ETFs missing: {', '.join(missing)} -> macro pillar may fail; if so treat it as not computed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
