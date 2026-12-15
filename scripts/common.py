"""Gemeinsame Helfer: Tickerliste, CSV lesen/schreiben, Handelstage."""
from __future__ import annotations
import csv, os
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("KURS_DATA_DIR", os.path.join(ROOT, "data"))
REPORTS = os.environ.get("KURS_REPORT_DIR", os.path.join(ROOT, "reports"))

# NYSE-Feiertage (geschlossen). Bei Bedarf jaehrlich ergaenzen.
NYSE_HOLIDAYS = {
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19",
    "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
    "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
}


def read_groups(path: str | None = None) -> dict[str, list[str]]:
    """tickers.txt -> {gruppe: [ticker,...]} in Dateireihenfolge, ohne Duplikate je Gruppe."""
    path = path or os.path.join(ROOT, "tickers.txt")
    groups: dict[str, list[str]] = {}
    cur = "sonstige"
    with open(path, encoding="utf-8") as f:
        for line in f:
            s = line.split("#", 1)[0].strip()
            if not s:
                continue
            if s.startswith("[") and s.endswith("]"):
                cur = s[1:-1].strip().lower()
                groups.setdefault(cur, [])
                continue
            t = s.split()[0].upper()
            if t not in groups.setdefault(cur, []):
                groups[cur].append(t)
    return groups


def all_tickers(groups: dict[str, list[str]]) -> list[str]:
    out: list[str] = []
    for lst in groups.values():
        for t in lst:
            if t not in out:
                out.append(t)
    return out


def file_name(ticker: str) -> str:
    return ticker.replace("/", "_") + ".csv"


def write_csv(path: str, rows: list[tuple]) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write("Date,Open,High,Low,Close,Volume\n")
        for d, o, h, l, c, v in rows:
            f.write(f"{d},{o:.4f},{h:.4f},{l:.4f},{c:.4f},{int(v)}\n")
    os.replace(tmp, path)


def load_rows(ticker: str, data_dir: str | None = None) -> list[dict]:
    path = os.path.join(data_dir or DATA, file_name(ticker))
    if not os.path.exists(path):
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                out.append({"date": r["Date"], "close": float(r["Close"]),
                            "high": float(r["High"]), "low": float(r["Low"])})
            except (KeyError, ValueError):
                continue
    return out


def last_us_trading_day(today: date) -> str:
    """Letzter abgeschlossener US-Handelstag, gesehen von 'today' (UTC-Datum, Lauf nach US-Schluss oder morgens)."""
    d = today
    # Laeuft der Job vor 21 Uhr UTC, ist heute noch nicht abgeschlossen -> beim Aufrufer entschieden.
    while d.weekday() >= 5 or d.isoformat() in NYSE_HOLIDAYS:
        d -= timedelta(days=1)
    return d.isoformat()
