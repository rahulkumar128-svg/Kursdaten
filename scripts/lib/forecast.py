#!/usr/bin/env python3
"""
forecast.py
===========
Probabilistic price outlook + risk engine for stocks, ETFs, funds and crypto.

It does NOT predict a price. It turns everything the desk knows about a
symbol into a *distribution* of possible future prices and reports
probabilities, ranges and risk figures for several horizons.

Inputs that move the distribution (all "fully priced in", each one visible
in the drift decomposition):
  1. Price history  -> volatility (EWMA now, long-run later), fat tails
                       (Student-t, df from kurtosis), historical drift
  2. Trend/Momentum -> pillars from score.py (computed here automatically)
  3. News           -> Alpha Vantage NEWS_SENTIMENT (raw JSON or a number)
  4. Macro          -> pillar_score from macro_pillar.py (-2..+2)
  5. Politics/events-> list of events with probability and impact (jumps),
                       mutually exclusive outcomes via "group",
                       plus an optional political volatility multiplier

Engine: Monte Carlo (default 5000 paths), daily steps for the first ~6
months, then weekly steps, volatility mean-reverting from today's EWMA level
to the long-run level, Student-t shocks, event jumps.

Outputs per horizon (1W, 1M, 3M, 6M, 1Y, 3Y, 5Y by default):
  price percentiles 5..95, P(up), P(>=+10%), P(<=-10/-20/-50%),
  expected return, VaR95, ES95 (CVaR), max drawdown (median / p95),
  P(touch -20% on the way), optional target probabilities;
  plus: drift decomposition, sensitivity grid (vol x drift),
  historical stress tests, calibration check (walk-forward band coverage),
  fan-chart data in --json.

Usage:
  python3 forecast.py <ticker_SYM.json> [--asset-class stock|etf|fund|crypto]
         [--factors factors.json] [--news-file av_news.json --news-ticker SYM]
         [--macro-score N] [--targets 120,150] [--position-value 2500]
         [--paths 5000] [--seed 7] [--horizons 5,20,63,126,252,756,1260]
         [--json]
  python3 forecast.py            # self-test

stdlib only. Python 3.9+.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import statistics as st
import sys
from datetime import datetime, timezone
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# --------------------------------------------------------------------------
# Constants / assumptions (all visible in the report)
# --------------------------------------------------------------------------

ASSET = {
    #           days/yr  prior drift  daily-step until  weekly step  drift cap
    "stock":  {"A": 252, "prior": 0.08, "daily_until": 126, "wk": 5, "cap": 0.60},
    "etf":    {"A": 252, "prior": 0.07, "daily_until": 126, "wk": 5, "cap": 0.50},
    "fund":   {"A": 252, "prior": 0.06, "daily_until": 126, "wk": 5, "cap": 0.40},
    "crypto": {"A": 365, "prior": 0.10, "daily_until": 182, "wk": 7, "cap": 1.00},
}
DEFAULT_HORIZONS = {
    252: [5, 21, 63, 126, 252, 756, 1260],
    365: [7, 30, 91, 182, 365, 1095, 1825],
}
HORIZON_LABEL = {5: "1W", 21: "1M", 63: "3M", 126: "6M", 252: "1J", 756: "3J", 1260: "5J",
                 7: "1W", 30: "1M", 91: "3M", 182: "6M", 365: "1J", 1095: "3J", 1825: "5J"}

# Factor tilts: annual drift per unit, decay constant tau (in trading/calendar days)
TILT = {
    "trend":    {"per_unit": 0.04, "tau": 126},   # per pillar point (-2..+2)
    "momentum": {"per_unit": 0.06, "tau": 21},    # per pillar point (-2..+2)
    "news":     {"per_unit": 0.20, "tau": 10},    # per unit of normalized sentiment (-1..+1)
    "macro":    {"per_unit": 0.03, "tau": 126},   # per pillar point (-2..+2)
}
VOL_TAU = 30          # days for vol to revert halfway-ish from EWMA to long-run
EWMA_LAMBDA = 0.94
EWMA_CAP = 2.5        # short-term vol at most 2.5x the historical long-run vol
POL_TAU = 252         # political regime vol multiplier fades over ~1 year
MAX_HIST_YEARS = 5
AV_SENT_SCALE = 0.35  # Alpha Vantage: |score| >= 0.35 means (Bull|Bear)ish

# Historical stress scenarios (approximate peak-to-trough of the reference market)
STRESS_EQUITY = [
    ("Finanzkrise 2007–09 (S&P 500)", -0.57, "17 Monate", "~4 J. bis Allzeithoch"),
    ("Dotcom-Crash 2000–02 (S&P 500)", -0.49, "31 Monate", "~7 J."),
    ("Corona-Crash 2020 (S&P 500)", -0.34, "23 Handelstage", "~5 Monate"),
    ("Zinsschock 2022 (S&P 500)", -0.25, "9 Monate", "~2 J."),
    ("Schwarzer Montag 1987 (1 Tag)", -0.205, "1 Tag", "~2 J."),
    ("Korrektur -10 % (typisch, ~1x/Jahr)", -0.10, "Wochen", "Monate"),
]
STRESS_CRYPTO = [
    ("Krypto-Winter 2018 (BTC)", -0.84, "12 Monate", "~3 J."),
    ("Krypto-Winter 2022 (BTC)", -0.77, "12 Monate", "~2,5 J."),
    ("Corona-Crash März 2020 (BTC)", -0.50, "2 Tage", "~2 Monate"),
    ("FTX-Kollaps Nov. 2022 (BTC)", -0.25, "1 Woche", "~4 Monate"),
]
REF_VOL = {"equity": 0.17, "crypto": 0.65}
# Long-run volatility anchors: with short histories the long-run vol is shrunk toward these
VOL_ANCHOR = {"stock": 0.35, "etf": 0.18, "fund": 0.15, "crypto": 0.55}
VOL_FULL_TRUST_YEARS = 5


# --------------------------------------------------------------------------
# Small math helpers
# --------------------------------------------------------------------------

def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def norm_cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def pct(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return float("nan")
    k = (len(sorted_vals) - 1) * q
    f, c = math.floor(k), math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def log_returns(close: list[float]) -> list[float]:
    return [math.log(b / a) for a, b in zip(close, close[1:]) if a > 0 and b > 0]


def ewma_vol(r: list[float], lam: float = EWMA_LAMBDA) -> float:
    if len(r) < 20:
        return st.pstdev(r) if len(r) > 1 else 0.0
    var = st.pvariance(r[:20])
    for x in r[20:]:
        var = lam * var + (1 - lam) * x * x
    return math.sqrt(var)


def excess_kurtosis(r: list[float]) -> float:
    n = len(r)
    if n < 30:
        return 0.0
    m = sum(r) / n
    v = sum((x - m) ** 2 for x in r) / n
    if v == 0:
        return 0.0
    k = sum((x - m) ** 4 for x in r) / n / (v * v)
    return k - 3.0


# --------------------------------------------------------------------------
# Factor inputs
# --------------------------------------------------------------------------

def news_from_alpha_vantage(raw: dict, ticker: str, now: Optional[datetime] = None) -> dict:
    """Relevance- and recency-weighted ticker sentiment from a raw NEWS_SENTIMENT response."""
    now = now or datetime.now(timezone.utc)
    ticker = ticker.upper()
    num = den = 0.0
    n = 0
    newest = None
    for art in raw.get("feed", []) or []:
        ts = art.get("time_published", "")
        try:
            t = datetime.strptime(ts[:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        age = max(0.0, (now - t).total_seconds() / 86400)
        for tsent in art.get("ticker_sentiment", []) or []:
            if str(tsent.get("ticker", "")).upper() != ticker:
                continue
            try:
                rel = float(tsent.get("relevance_score", 0))
                sc = float(tsent.get("ticker_sentiment_score", 0))
            except (TypeError, ValueError):
                continue
            w = rel * math.exp(-age / 7.0)
            if w <= 0:
                continue
            num += w * sc
            den += w
            n += 1
            newest = t if newest is None or t > newest else newest
    if n == 0 or den == 0:
        return {"sentiment": None, "articles": 0, "note": f"no articles for {ticker} in feed"}
    return {"sentiment": round(num / den, 4), "articles": n,
            "newest": newest.isoformat() if newest else None,
            "note": "relevance x recency(7d) weighted Alpha Vantage ticker_sentiment_score"}


def sentiment_label(s: Optional[float], normalized: bool = False) -> str:
    """Label on the normalized -1..+1 scale (Alpha Vantage scores are divided by 0.35 first)."""
    if s is None:
        return "n/a"
    if not normalized:
        s = clamp(s / AV_SENT_SCALE, -1, 1)
    if s <= -0.6: return "bearish"
    if s <= -0.2: return "eher bearish"
    if s < 0.2:   return "neutral"
    if s < 0.6:   return "eher bullish"
    return "bullish"


def validate_events(events: list) -> list[dict]:
    out = []
    groups: dict[str, float] = {}
    for e in events or []:
        p = float(e["probability"])
        imp = float(e["impact_pct"])
        if not 0 <= p <= 1:
            raise ValueError(f"event {e.get('name')}: probability must be 0..1")
        if imp <= -100:
            raise ValueError(f"event {e.get('name')}: impact_pct must be > -100")
        ev = {
            "name": str(e.get("name", "event")),
            "probability": p,
            "impact_pct": imp,
            "impact_sd_pct": float(e.get("impact_sd_pct", abs(imp) / 2)),
            "window_days": max(1, int(e.get("window_days", 63))),
            "day": int(e["day"]) if e.get("day") else None,  # fester Termin (Handelstag), sonst zufaellig im Fenster
            "group": e.get("group"),
            "source": e.get("source", ""),
        }
        if ev["group"]:
            groups[ev["group"]] = groups.get(ev["group"], 0) + p
        out.append(ev)
    for g, s in groups.items():
        if s > 1.0 + 1e-9:
            raise ValueError(f"event group '{g}': probabilities sum to {s:.2f} > 1")
    return out


# --------------------------------------------------------------------------
# Model calibration
# --------------------------------------------------------------------------

def calibrate(close: list[float], asset_class: str, prior: Optional[float]) -> dict:
    cfg = ASSET[asset_class]
    A = cfg["A"]
    r_all = log_returns(close)
    if len(r_all) < 60:
        raise ValueError(f"need >= 60 returns, got {len(r_all)}")
    r = r_all[-MAX_HIST_YEARS * A:]
    lr_sd_raw = st.pstdev(r)
    # Short-term vol on winsorized returns (single gap days would otherwise dominate the EWMA;
    # the tails are carried by the Student-t shocks), capped at EWMA_CAP x long-run.
    lim = 4 * lr_sd_raw
    ew_sd = min(ewma_vol([clamp(x, -lim, lim) for x in r]), EWMA_CAP * lr_sd_raw)
    ew_raw = ewma_vol(r)
    years0 = len(r) / A
    w_vol = clamp(years0 / VOL_FULL_TRUST_YEARS, 0.4, 1.0)
    anchor_d = VOL_ANCHOR[asset_class] / math.sqrt(A)
    lr_sd = math.sqrt(w_vol * lr_sd_raw ** 2 + (1 - w_vol) * anchor_d ** 2)
    k = excess_kurtosis(r[-3 * A:])
    df = clamp(4 + 6 / max(k, 0.2), 3.0, 30.0)
    years = len(r) / A
    mu_hist = clamp(st.fmean(r) * A + 0.5 * (lr_sd_raw ** 2) * A, -0.5, 0.8 if asset_class != "crypto" else 1.5)
    w_hist = min(0.5, years / 20)
    pr = cfg["prior"] if prior is None else prior
    mu_base = w_hist * mu_hist + (1 - w_hist) * pr
    big_moves = sum(1 for x in r if abs(x) > 4 * lr_sd)
    return {
        "A": A, "n_returns": len(r), "years": round(years, 2),
        "vol_now": ew_sd * math.sqrt(A), "vol_now_raw": ew_raw * math.sqrt(A), "vol_longrun": lr_sd * math.sqrt(A),
        "vol_hist": lr_sd_raw * math.sqrt(A), "w_vol": w_vol, "vol_anchor": VOL_ANCHOR[asset_class],
        "ew_var_d": ew_sd ** 2, "lr_var_d": lr_sd ** 2,
        "excess_kurtosis": k, "df": df,
        "mu_hist": mu_hist, "prior": pr, "w_hist": w_hist, "mu_base": mu_base,
        "moves_gt_4sd": big_moves,
        "max_1d_drop": min(math.exp(x) - 1 for x in r),
    }


def tilt_values(f: dict) -> dict:
    """Annual drift tilts (at t=0) and their decay constants."""
    out = {}
    if f.get("trend_score") is not None:
        out["trend"] = (TILT["trend"]["per_unit"] * f["trend_score"], TILT["trend"]["tau"])
    if f.get("momentum_score") is not None:
        out["momentum"] = (TILT["momentum"]["per_unit"] * f["momentum_score"], TILT["momentum"]["tau"])
    if f.get("news_norm") is not None:
        out["news"] = (TILT["news"]["per_unit"] * f["news_norm"] * f.get("news_conf", 1.0), TILT["news"]["tau"])
    if f.get("macro_score") is not None:
        out["macro"] = (TILT["macro"]["per_unit"] * f["macro_score"], TILT["macro"]["tau"])
    return out


def vol_multiplier(f: dict, ew_over_lr: float) -> tuple[float, float, str]:
    """(short-term multiplier on today's EWMA vol, regime multiplier on long-run vol, note).
    Negative news/macro raise short-term vol only if the EWMA is not already elevated
    (a vol spike already contains the news). Political regime multiplier hits long-run vol."""
    m = 1.0
    if f.get("macro_score") is not None and f["macro_score"] < 0:
        m *= 1 + 0.08 * abs(f["macro_score"])
    if f.get("news_norm") is not None and f["news_norm"] < 0:
        m *= 1 + 0.15 * abs(f["news_norm"]) * f.get("news_conf", 1.0)
    note = ""
    if m > 1 and ew_over_lr >= 1.5:
        note = f"Kurzfrist-Vol bereits erhöht (×{ew_over_lr:.1f} ggü. langfristig): News/Makro-Vol-Aufschlag nicht zusätzlich angewandt"
        m = 1.0
    return m, float(f.get("political_vol_mult", 1.0)), note


# --------------------------------------------------------------------------
# Monte Carlo
# --------------------------------------------------------------------------

def build_grid(H: int, daily_until: int, wk: int, checkpoints: list[int]) -> list[int]:
    cps = sorted(set(checkpoints))
    b, grid = 0, [0]
    while b < H:
        nxt = next(c for c in cps + [H] if c > b)
        inc = 1 if b < daily_until else min(wk, nxt - b)
        b += inc
        grid.append(b)
    return grid


def simulate(cal: dict, f: dict, events: list[dict], horizons: list[int], n_paths: int,
             seed: int, asset_class: str, extra_fan: int = 30) -> dict:
    cfg = ASSET[asset_class]
    A = cal["A"]
    H = max(horizons)
    fan_pts = sorted(set([round(H * i / extra_fan) for i in range(1, extra_fan + 1)] + horizons))
    fan_pts = [p for p in fan_pts if p > 0]
    grid = build_grid(H, cfg["daily_until"], cfg["wk"], horizons + fan_pts)
    # snap fan points to grid
    gset = set(grid)
    fan_pts = sorted(set(min(grid, key=lambda g: abs(g - p)) for p in fan_pts) | (set(horizons) & gset))

    tilts = tilt_values(f)
    vm_s, vm_r, vm_note = vol_multiplier(f, math.sqrt(cal["ew_var_d"] / cal["lr_var_d"]))
    ew, lr0 = cal["ew_var_d"] * vm_s * vm_s, cal["lr_var_d"]
    vm = vm_s
    cap = cfg["cap"]

    steps = []          # (end_day, drift, sigma)
    contrib_steps = []  # per-step contribution of each drift source (log units)
    for a, b in zip(grid, grid[1:]):
        dt = b - a
        tm = a + dt / 2
        lr = lr0 * (1 + (vm_r - 1) * math.exp(-tm / POL_TAU)) ** 2
        var_d = lr + (ew - lr) * math.exp(-tm / VOL_TAU)
        c = {"Basis": cal["mu_base"] * dt / A}
        for k, (val, tau) in tilts.items():
            c[k] = val * tau * (math.exp(-a / tau) - math.exp(-b / tau)) / A
        total = sum(c.values())
        lim = cap * dt / A
        if abs(total) > lim:   # cap total annualized drift
            scale = lim / abs(total)
            c = {k: v * scale for k, v in c.items()}
            total = lim if total > 0 else -lim
        convex = -0.5 * var_d * dt
        steps.append((b, total + convex, math.sqrt(var_d * dt)))
        contrib_steps.append((b, c, convex))

    df = cal["df"]
    t_scale = math.sqrt((df - 2) / df)
    rng = random.Random(seed)
    gauss, gamma = rng.gauss, rng.gammavariate
    half_df = df / 2

    hset = set(horizons)
    fset = set(fan_pts)
    at_h = {h: [] for h in horizons}       # log price at horizon
    min_h = {h: [] for h in horizons}      # running min log price
    max_h = {h: [] for h in horizons}      # running max log price
    dd_h = {h: [] for h in horizons}       # max drawdown
    fan = {p: [] for p in fan_pts}

    # event pre-processing
    singles = [e for e in events if not e["group"]]
    grouped: dict[str, list] = {}
    for e in events:
        if e["group"]:
            grouped.setdefault(e["group"], []).append(e)
    ev_hits = {e["name"]: 0 for e in events}

    for _ in range(n_paths):
        jumps = []
        for e in singles:
            if rng.random() < e["probability"]:
                jumps.append((e["day"] or rng.randint(1, e["window_days"]), e))
        for g, lst in grouped.items():
            u, acc = rng.random(), 0.0
            for e in lst:
                acc += e["probability"]
                if u < acc:
                    jumps.append((e["day"] or rng.randint(1, e["window_days"]), e))
                    break
        jumps.sort(key=lambda x: x[0])
        for _, e in jumps:
            ev_hits[e["name"]] += 1
        ji = 0
        x = peak = lo = hi = 0.0
        mdd = 0.0
        for b, drift, sig in steps:
            z = gauss(0.0, 1.0)
            if df < 29.5:
                z = z / math.sqrt(2.0 * gamma(half_df, 1.0) / df) * t_scale
            x += drift + sig * z
            while ji < len(jumps) and jumps[ji][0] <= b:
                e = jumps[ji][1]
                x += math.log(1 + e["impact_pct"] / 100) + gauss(0.0, 1.0) * e["impact_sd_pct"] / 100
                ji += 1
            if x > peak:
                peak = x
            d = 1 - math.exp(x - peak)
            if d > mdd:
                mdd = d
            if x < lo: lo = x
            if x > hi: hi = x
            if b in fset:
                fan[b].append(x)
            if b in hset:
                at_h[b].append(x); min_h[b].append(lo); max_h[b].append(hi); dd_h[b].append(mdd)

    # drift decomposition per horizon (expected log-return contribution, %-points)
    decomp = {}
    for h in horizons:
        agg: dict[str, float] = {}
        conv = 0.0
        for b, c, cv in contrib_steps:
            if b > h:
                break
            for k, v in c.items():
                agg[k] = agg.get(k, 0) + v
            conv += cv
        ev_mean = 0.0
        for e in events:
            if e["window_days"] <= h:
                share = 1.0
            else:
                share = h / e["window_days"]
            ev_mean += e["probability"] * share * math.log(1 + e["impact_pct"] / 100)
        agg["Politik/Events"] = ev_mean
        agg["Volatilitätsabschlag"] = conv
        decomp[h] = {k: round(v * 100, 2) for k, v in agg.items()}

    return {"at_h": at_h, "min_h": min_h, "max_h": max_h, "dd_h": dd_h, "fan": fan,
            "decomp": decomp, "ev_hits": ev_hits, "vol_mult": vm, "vol_mult_regime": vm_r,
            "vol_note": vm_note, "tilts": tilts,
            "grid_steps": len(steps)}


# --------------------------------------------------------------------------
# Statistics
# --------------------------------------------------------------------------

def horizon_stats(S0: float, sim: dict, h: int, targets: list[float], asset_class: str) -> dict:
    xs = sorted(sim["at_h"][h])
    n = len(xs)
    rets = [math.exp(x) - 1 for x in xs]
    q = lambda p: S0 * math.exp(pct(xs, p))
    worst = rets[: max(1, int(0.05 * n))]
    dds = sorted(sim["dd_h"][h])
    mins = sim["min_h"][h]
    maxs = sim["max_h"][h]
    out = {
        "days": h,
        "label": HORIZON_LABEL.get(h, f"{h}T"),
        "p05": q(0.05), "p10": q(0.10), "p25": q(0.25), "p50": q(0.50),
        "p75": q(0.75), "p90": q(0.90), "p95": q(0.95),
        "prob_up": sum(1 for r in rets if r > 0) / n,
        "prob_gt_10": sum(1 for r in rets if r >= 0.10) / n,
        "prob_lt_m10": sum(1 for r in rets if r <= -0.10) / n,
        "prob_lt_m20": sum(1 for r in rets if r <= -0.20) / n,
        "prob_lt_m50": sum(1 for r in rets if r <= -0.50) / n,
        "exp_return": st.fmean(rets),
        "median_return": math.exp(pct(xs, 0.5)) - 1,
        "var95": -pct(rets, 0.05),
        "es95": -st.fmean(worst),
        "maxdd_median": pct(dds, 0.5),
        "maxdd_p95": pct(dds, 0.95),
        "prob_touch_m20": sum(1 for m in mins if m <= math.log(0.8)) / n,
        "targets": [],
    }
    for T in targets:
        lt = math.log(T / S0)
        if T >= S0:
            end = sum(1 for x in xs if x >= lt) / n
            touch = sum(1 for m in maxs if m >= lt) / n
        else:
            end = sum(1 for x in xs if x <= lt) / n
            touch = sum(1 for m in mins if m <= lt) / n
        out["targets"].append({"target": T, "prob_end_beyond": end, "prob_touch": touch,
                               "direction": "≥" if T >= S0 else "≤"})
    return out


def sensitivity(cal: dict, f: dict, h: int) -> dict:
    """Closed-form lognormal approximation: P(up) and median at horizon h."""
    A = cal["A"]
    T = h / A
    base_mu = cal["mu_base"] + sum(v * tau * (1 - math.exp(-h / tau)) / h for v, tau in tilt_values(f).values())
    vol = math.sqrt((cal["vol_now"] ** 2 * (VOL_TAU / h) * (1 - math.exp(-h / VOL_TAU))) +
                    cal["vol_longrun"] ** 2 * (1 - (VOL_TAU / h) * (1 - math.exp(-h / VOL_TAU))))
    grid = {}
    for dl, dmu in (("Bär (−10 PP Rendite p.a.)", -0.10), ("Basis", 0.0), ("Bulle (+10 PP p.a.)", 0.10)):
        row = {}
        for vl, vmul in (("Vol ×0,75", 0.75), ("Vol ×1", 1.0), ("Vol ×1,5", 1.5)):
            s = vol * vmul
            m = (base_mu + dmu - 0.5 * s * s) * T
            sd = s * math.sqrt(T)
            row[vl] = {"prob_up": norm_cdf(m / sd), "median_return": math.exp(m) - 1,
                       "p05_return": math.exp(m - 1.645 * sd) - 1}
        grid[dl] = row
    return {"horizon_days": h, "base_drift": base_mu, "vol": vol, "grid": grid}


def stress_tests(cal: dict, asset_class: str, S0: float, position_value: Optional[float],
                 beta: Optional[float]) -> dict:
    kind = "crypto" if asset_class == "crypto" else "equity"
    scen = STRESS_CRYPTO if kind == "crypto" else STRESS_EQUITY
    if beta is None:
        ratio = cal["vol_longrun"] / REF_VOL[kind]
        b = clamp(ratio * (1.0 if kind == "crypto" else 0.8), 0.3, 3.0)
        how = f"Vol-Proxy (σ {cal['vol_longrun']*100:.0f} % vs. Referenz {REF_VOL[kind]*100:.0f} %)"
    else:
        b, how = beta, "Beta zur Benchmark (Regression)"
    rows = []
    for name, shock, dur, rec in scen:
        r = (1 + shock) ** b - 1
        rows.append({"scenario": name, "market_shock": shock, "asset_shock": r,
                     "price_after": S0 * (1 + r), "duration": dur, "recovery_market": rec,
                     "eur_loss": (position_value * r) if position_value else None})
    return {"beta": b, "beta_method": how, "reference": kind, "rows": rows}


def beta_vs(close: list[float], bench: list[float], A: int) -> Optional[float]:
    n = min(len(close), len(bench), 3 * A)
    if n < 120:
        return None
    ra, rb = log_returns(close[-n:]), log_returns(bench[-n:])
    m = min(len(ra), len(rb))
    ra, rb = ra[-m:], rb[-m:]
    vb = st.pvariance(rb)
    if vb == 0:
        return None
    ma, mb = st.fmean(ra), st.fmean(rb)
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb)) / m
    return clamp(cov / vb, -1.0, 4.0)


def calibration_check(close: list[float], h: int, A: int) -> Optional[dict]:
    """Walk-forward: did realized h-day returns fall inside EWMA-based 80/95 % bands?"""
    r = log_returns(close)
    if len(r) < 252 + h:
        return None
    hit80 = hit95 = tot = 0
    var = st.pvariance(r[:60])
    for i in range(60, len(r) - h):
        var = EWMA_LAMBDA * var + (1 - EWMA_LAMBDA) * r[i - 1] ** 2
        if i < 252 or (i - 252) % 5:
            continue
        realized = sum(r[i:i + h])
        z = realized / math.sqrt(var * h)
        tot += 1
        hit80 += abs(z) <= 1.2816
        hit95 += abs(z) <= 1.96
    if tot < 20:
        return None
    return {"horizon_days": h, "samples": tot, "coverage80": hit80 / tot, "coverage95": hit95 / tot}


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------

def run(close: list[float], symbol: str, asset_class: str, factors: dict,
        horizons: Optional[list[int]] = None, targets: Optional[list[float]] = None,
        n_paths: int = 5000, seed: int = 7, prior: Optional[float] = None,
        position_value: Optional[float] = None, bench: Optional[list[float]] = None) -> dict:
    if asset_class not in ASSET:
        raise ValueError(f"asset_class must be one of {list(ASSET)}")
    cal = calibrate(close, asset_class, prior)
    A = cal["A"]
    horizons = sorted(set(horizons or DEFAULT_HORIZONS[A]))
    warnings = []
    years_needed = max(horizons) / A
    if cal["years"] < 3:
        warnings.append(f"nur {cal['years']} J. Kurshistorie: Langfrist-Volatilität und Tail-Schätzung unsicher")
    if cal["years"] < years_needed / 2:
        warnings.append(f"Horizont {max(horizons)} Tage ist > 2x die verfügbare Historie: Langfristwerte stark annahmegetrieben")
    if cal["max_1d_drop"] < -0.15:
        warnings.append(f"Tagesverlust {cal['max_1d_drop']*100:.0f} % in den Daten: Event/Split/Datenfehler prüfen")

    f = dict(factors)
    # trend & momentum from the desk's own pillar scorer
    if f.get("trend_score") is None or f.get("momentum_score") is None:
        try:
            import score as S  # noqa: E402
            card = S.score_symbol(close, symbol=symbol)
            f.setdefault("trend_score", card["pillars"]["trend"]["score"])
            f.setdefault("momentum_score", card["pillars"]["momentum"]["score"])
            if f.get("trend_score") is None:
                f["trend_score"] = card["pillars"]["trend"]["score"]
            if f.get("momentum_score") is None:
                f["momentum_score"] = card["pillars"]["momentum"]["score"]
            f["_score_detail"] = {"trend": card["pillars"]["trend"]["detail"],
                                  "momentum": card["pillars"]["momentum"]["detail"],
                                  "decision": card["decision"].get("action") if isinstance(card.get("decision"), dict) else None}
        except Exception as e:  # noqa: BLE001
            warnings.append(f"Trend/Momentum nicht berechnet: {e}")
    news = f.get("news") or {}
    if news.get("sentiment") is not None:
        scale = 1.0 if news.get("scale") == "normalized" else AV_SENT_SCALE
        f["news_norm"] = clamp(float(news["sentiment"]) / scale, -1, 1)
        f["news_conf"] = min(1.0, float(news.get("articles", 10)) / 10)
    else:
        warnings.append("keine News-Stimmung: News-Faktor nicht eingerechnet")
    if f.get("macro_score") is None:
        warnings.append("kein Makro-Score: Makro-Faktor nicht eingerechnet")
    events = validate_events(f.get("events", []))
    if not events and not f.get("politics_checked"):
        warnings.append("keine Politik/Event-Liste: politische Risiken nicht eingerechnet")

    sim = simulate(cal, f, events, horizons, n_paths, seed, asset_class)
    if sim["vol_note"]:
        warnings.append(sim["vol_note"])
    S0 = close[-1]
    hs = [horizon_stats(S0, sim, h, targets or [], asset_class) for h in horizons]
    beta = beta_vs(close, bench, A) if bench else None
    fan = [{"day": 0, "p05": S0, "p25": S0, "p50": S0, "p75": S0, "p95": S0}]
    for d in sorted(sim["fan"]):
        xs = sorted(sim["fan"][d])
        fan.append({"day": d, **{k: S0 * math.exp(pct(xs, q)) for k, q in
                                 (("p05", .05), ("p25", .25), ("p50", .5), ("p75", .75), ("p95", .95))}})
    sens_h = next((h for h in horizons if h >= A), horizons[-1])
    return {
        "symbol": symbol, "asset_class": asset_class, "last_price": S0, "n_bars": len(close),
        "paths": n_paths, "seed": seed,
        "model": {
            "vol_now": cal["vol_now"], "vol_now_raw": cal["vol_now_raw"], "vol_longrun": cal["vol_longrun"], "vol_multiplier": sim["vol_mult"],
            "vol_multiplier_regime": sim["vol_mult_regime"], "vol_hist": cal["vol_hist"],
            "w_vol": cal["w_vol"], "vol_anchor": cal["vol_anchor"],
            "student_t_df": cal["df"], "excess_kurtosis": cal["excess_kurtosis"],
            "mu_hist": cal["mu_hist"], "prior": cal["prior"], "w_hist": cal["w_hist"], "mu_base": cal["mu_base"],
            "history_years": cal["years"], "moves_gt_4sd": cal["moves_gt_4sd"], "max_1d_drop": cal["max_1d_drop"],
            "days_per_year": A, "grid_steps": sim["grid_steps"],
        },
        "factors": {
            "trend_score": f.get("trend_score"), "momentum_score": f.get("momentum_score"),
            "score_detail": f.get("_score_detail"),
            "news": news, "news_label": sentiment_label(news.get("sentiment"), news.get("scale") == "normalized"),
            "macro_score": f.get("macro_score"), "macro_note": f.get("macro_note"),
            "political_vol_mult": f.get("political_vol_mult", 1.0),
            "tilts_annual": {k: v for k, (v, _) in sim["tilts"].items()},
            "events": [{**e, "simulated_frequency": sim["ev_hits"][e["name"]] / n_paths} for e in events],
        },
        "horizons": hs,
        "decomposition_pp": sim["decomp"],
        "sensitivity": sensitivity(cal, f, sens_h),
        "stress": stress_tests(cal, asset_class, S0, position_value, beta),
        "calibration": calibration_check(close, 21 if A == 252 else 30, A),
        "fan": fan,
        "warnings": warnings,
    }


# --------------------------------------------------------------------------
# Rendering (German)
# --------------------------------------------------------------------------

def _p(x): return f"{x*100:5.1f} %"
def _r(x): return f"{x*100:+6.1f} %"


def _money(x):
    if x >= 1000: return f"{x:,.0f}".replace(",", ".")
    if x >= 10: return f"{x:,.2f}"
    return f"{x:.4f}"


def outlook_word(p_up: float) -> str:
    if p_up >= 0.65: return "deutlich positiv"
    if p_up >= 0.55: return "leicht positiv"
    if p_up > 0.45: return "ausgeglichen"
    if p_up > 0.35: return "leicht negativ"
    return "deutlich negativ"


def render(res: dict) -> str:
    m, fa = res["model"], res["factors"]
    L = []
    L.append("═" * 78)
    L.append(f" PROGNOSE & RISIKO · {res['symbol']} ({res['asset_class']}) · Kurs {_money(res['last_price'])} "
             f"· {res['paths']} Pfade")
    L.append("═" * 78)
    L.append(f" Volatilität p.a.: jetzt {m['vol_now']*100:.1f} % (roh-EWMA {m['vol_now_raw']*100:.0f} %) → langfristig {m['vol_longrun']*100:.1f} % "
             f"(Historie {m['vol_hist']*100:.1f} %, {m['w_vol']*100:.0f} % gewichtet, Anker {m['vol_anchor']*100:.0f} %)")
    L.append(f" Vol-Multiplikatoren: kurzfristig ×{m['vol_multiplier']:.2f} (News/Makro) · Politik-Regime ×{m['vol_multiplier_regime']:.2f} (klingt über ~1 J. ab)")
    L.append(f" Fat Tails: Student-t df={m['student_t_df']:.1f} (Exzess-Kurtosis {m['excess_kurtosis']:.1f}, "
             f"{m['moves_gt_4sd']} Tage >4σ, größter Tagesverlust {m['max_1d_drop']*100:.1f} %)")
    L.append(f" Basis-Drift p.a.: {m['mu_base']*100:+.1f} % = {m['w_hist']*100:.0f} % Historie ({m['mu_hist']*100:+.1f} %) "
             f"+ {100-m['w_hist']*100:.0f} % Prior ({m['prior']*100:+.1f} %)")
    L.append("─" * 78)
    L.append(" FAKTOREN (voll eingerechnet)")
    def fs(v): return "n/a" if v is None else f"{v:+d}" if isinstance(v, int) else f"{v:+.2f}"
    tl = fa["tilts_annual"]
    L.append(f"  Trend      {fs(fa['trend_score']):>5}   Drift-Tilt {tl.get('trend',0)*100:+.1f} % p.a. (abklingend ~6 M.)")
    L.append(f"  Momentum   {fs(fa['momentum_score']):>5}   Drift-Tilt {tl.get('momentum',0)*100:+.1f} % p.a. (abklingend ~1 M.)")
    ns = fa["news"].get("sentiment") if fa["news"] else None
    src = (fa["news"] or {}).get("source", "Alpha Vantage" if fa["news"] and fa["news"].get("scale") != "normalized" else "")
    L.append(f"  News       {fs(ns):>5}   {fa['news_label']}, {fa['news'].get('articles',0) if fa['news'] else 0} Artikel"
             f"{' ('+src+')' if src else ''}, Tilt {tl.get('news',0)*100:+.1f} % p.a. (abklingend ~2 W.)")
    L.append(f"  Makro      {fs(fa['macro_score']):>5}   Tilt {tl.get('macro',0)*100:+.1f} % p.a."
             + (f" · {fa['macro_note']}" if fa.get("macro_note") else ""))
    L.append(f"  Politik-Vol ×{fa['political_vol_mult']:.2f}")
    for e in fa["events"]:
        L.append(f"  Event: {e['name']}: p={e['probability']*100:.0f} % in {e['window_days']} T., "
                 f"Wirkung {e['impact_pct']:+.0f} % (±{e['impact_sd_pct']:.0f}){' · Gruppe '+e['group'] if e['group'] else ''}")
    L.append("─" * 78)
    L.append(" KURSKORRIDORE (Wahrscheinlichkeit, dass der Kurs im Band liegt)")
    L.append(f"  {'Horiz.':6} {'5 %':>9} {'25 %':>9} {'Median':>9} {'75 %':>9} {'95 %':>9}  {'P(↑)':>7}  Ausblick")
    for h in res["horizons"]:
        L.append(f"  {h['label']:6} {_money(h['p05']):>9} {_money(h['p25']):>9} {_money(h['p50']):>9} "
                 f"{_money(h['p75']):>9} {_money(h['p95']):>9}  {_p(h['prob_up']):>7}  {outlook_word(h['prob_up'])}")
    L.append("─" * 78)
    L.append(" WAHRSCHEINLICHKEITEN & RISIKO")
    L.append(f"  {'Horiz.':6} {'≥+10%':>7} {'≤−10%':>7} {'≤−20%':>7} {'≤−50%':>7} {'Ø Rend.':>8} "
             f"{'VaR95':>7} {'ES95':>7} {'MaxDD med/p95':>14} {'−20% berührt':>12}")
    for h in res["horizons"]:
        L.append(f"  {h['label']:6} {_p(h['prob_gt_10']):>7} {_p(h['prob_lt_m10']):>7} {_p(h['prob_lt_m20']):>7} "
                 f"{_p(h['prob_lt_m50']):>7} {_r(h['exp_return']):>8} {_p(h['var95']):>7} {_p(h['es95']):>7} "
                 f"{h['maxdd_median']*100:5.1f}/{h['maxdd_p95']*100:4.1f} % {_p(h['prob_touch_m20']):>12}")
    if res["horizons"] and res["horizons"][0]["targets"]:
        L.append("─" * 78)
        L.append(" KURSZIELE")
        for h in res["horizons"]:
            for t in h["targets"]:
                L.append(f"  {h['label']:6} Ziel {t['direction']} {_money(t['target'])}: am Ende {_p(t['prob_end_beyond'])}"
                         f" · zwischendurch erreicht {_p(t['prob_touch'])}")
    L.append("─" * 78)
    L.append(" WOHER KOMMT DIE ERWARTETE RENDITE? (Beitrag zur erwarteten Log-Rendite, Prozentpunkte)")
    keys = ["Basis", "trend", "momentum", "news", "macro", "Politik/Events", "Volatilitätsabschlag"]
    names = {"trend": "Trend", "momentum": "Momentum", "news": "News", "macro": "Makro"}
    L.append("  " + f"{'Horiz.':6}" + "".join(f"{names.get(k,k)[:10]:>11}" for k in keys))
    for h in res["horizons"]:
        d = res["decomposition_pp"][h["days"]]
        L.append("  " + f"{h['label']:6}" + "".join(f"{d.get(k,0):>+11.2f}" for k in keys))
    s = res["sensitivity"]
    L.append("─" * 78)
    L.append(f" SENSITIVITÄT {HORIZON_LABEL.get(s['horizon_days'], s['horizon_days'])} (Näherung): P(↑) / Median-Rendite")
    cols = list(next(iter(s["grid"].values())).keys())
    L.append("  " + f"{'':28}" + "".join(f"{c:>18}" for c in cols))
    for row, vals in s["grid"].items():
        L.append("  " + f"{row:28}" + "".join(f"{_p(v['prob_up'])} / {_r(v['median_return'])}".rjust(18) for v in vals.values()))
    stt = res["stress"]
    L.append("─" * 78)
    L.append(f" STRESSTESTS (historische Schocks, übertragen mit Beta {stt['beta']:.2f} · {stt['beta_method']})")
    for r in stt["rows"]:
        eur = f" · {r['eur_loss']:+,.0f} €".replace(",", ".") if r["eur_loss"] is not None else ""
        L.append(f"  {r['scenario'][:40]:40} Markt {_r(r['market_shock'])} → hier {_r(r['asset_shock'])} "
                 f"(Kurs {_money(r['price_after'])}){eur} · Erholung Markt {r['recovery_market']}")
    trap = [h["label"] for h in res["horizons"] if h["median_return"] < 0 < h["exp_return"]]
    if trap:
        L.append(f"  ℹ Volatilitätsfalle ({', '.join(trap)}): Durchschnitt positiv, typischer Verlauf (Median) negativ –")
        L.append("    wenige sehr gute Pfade ziehen den Durchschnitt hoch; die Mehrheit der Pfade endet tiefer.")
    c = res["calibration"]
    L.append("─" * 78)
    if c:
        L.append(f" KALIBRIERUNG ({c['horizon_days']}-Tage-Bänder, {c['samples']} Stichproben rückwirkend): "
                 f"80 %-Band traf {c['coverage80']*100:.0f} %, 95 %-Band traf {c['coverage95']*100:.0f} %")
        if c["coverage80"] < 0.74:
            L.append("  → Bänder historisch zu eng: reale Schwankungen größer als das Modell, Risiko eher unterschätzt")
        elif c["coverage80"] > 0.86:
            L.append("  → Bänder historisch eher zu weit: Modell konservativ")
        else:
            L.append("  → Volatilitätsmodell historisch gut kalibriert")
    else:
        L.append(" KALIBRIERUNG: zu wenig Historie")
    if res["warnings"]:
        L.append("─" * 78)
        for w in res["warnings"]:
            L.append(f"  ⚠ {w}")
    L.append("─" * 78)
    L.append(" Modell, keine Vorhersage: Wahrscheinlichkeiten gelten nur unter den Annahmen oben.")
    L.append(" Keine Anlageberatung. Politik-/Event-Einschätzungen sind Schätzungen, keine Fakten.")
    return "\n".join(L)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _load_close(path: str) -> tuple[str, list[float]]:
    with open(path) as fh:
        d = json.load(fh)
    if isinstance(d, list):
        return os.path.splitext(os.path.basename(path))[0], [float(x) for x in d]
    c = d["close"]
    if c and isinstance(c[0], dict):
        c = [x["close"] for x in c]
    return d.get("symbol") or os.path.splitext(os.path.basename(path))[0], [float(x) for x in c]


def main() -> int:
    ap = argparse.ArgumentParser(description="Probabilistic outlook + risk (Monte Carlo).")
    ap.add_argument("input", nargs="?", help="ticker_<SYM>.json from prepare_csv.py. Without: self-test.")
    ap.add_argument("--asset-class", default=None, choices=list(ASSET))
    ap.add_argument("--factors", help="JSON with macro_score, news, events, political_vol_mult, ...")
    ap.add_argument("--news-file", help="raw Alpha Vantage NEWS_SENTIMENT JSON")
    ap.add_argument("--news-ticker", help="ticker as used by Alpha Vantage news (e.g. NVDA, CRYPTO:BTC)")
    ap.add_argument("--macro-score", type=int, choices=[-2, -1, 0, 1, 2])
    ap.add_argument("--benchmark", help="ticker JSON of a benchmark (e.g. SPY) for beta in stress tests")
    ap.add_argument("--targets", help="comma-separated price targets")
    ap.add_argument("--horizons", help="comma-separated horizons in (trading) days")
    ap.add_argument("--position-value", type=float, help="position value in EUR (Parqet) for EUR stress losses")
    ap.add_argument("--prior", type=float, help="override long-run drift prior (e.g. 0.07)")
    ap.add_argument("--paths", type=int, default=5000)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if not args.input:
        errs = _self_test()
        if errs:
            print("SELF-TEST FAILED:\n  " + "\n  ".join(errs), file=sys.stderr)
            return 1
        print("self-test ok", file=sys.stderr)
        return 0

    sym, close = _load_close(args.input)
    factors = {}
    if args.factors:
        with open(args.factors) as fh:
            factors = json.load(fh)
    ac = args.asset_class or factors.get("asset_class") or "stock"
    if args.news_file:
        with open(args.news_file) as fh:
            raw = json.load(fh)
        factors["news"] = news_from_alpha_vantage(raw, args.news_ticker or sym)
    if args.macro_score is not None:
        factors["macro_score"] = args.macro_score
    bench = _load_close(args.benchmark)[1] if args.benchmark else None
    res = run(close, sym, ac, factors,
              horizons=[int(x) for x in args.horizons.split(",")] if args.horizons else None,
              targets=[float(x) for x in args.targets.split(",")] if args.targets else None,
              n_paths=args.paths, seed=args.seed, prior=args.prior,
              position_value=args.position_value, bench=bench)
    if args.json:
        res["decomposition_pp"] = {str(k): v for k, v in res["decomposition_pp"].items()}
        print(json.dumps(res, ensure_ascii=False, indent=1, default=float))
    else:
        print(render(res))
    return 0


# --------------------------------------------------------------------------
# Self-test
# --------------------------------------------------------------------------

def _gbm(n, mu, sig, seed, A=252, s0=100.0):
    rng = random.Random(seed)
    out, v = [], s0
    for _ in range(n):
        v *= math.exp((mu - 0.5 * sig * sig) / A + sig / math.sqrt(A) * rng.gauss(0, 1))
        out.append(v)
    return out


def _self_test() -> list[str]:
    errs = []
    # 1. Pure GBM, no factors: MC should match theory
    close = _gbm(1500, 0.08, 0.20, 1)
    res = run(close, "TEST", "etf", {"trend_score": 0, "momentum_score": 0, "politics_checked": True},
              horizons=[252], n_paths=4000, seed=3, prior=0.08)
    h = res["horizons"][0]
    vol = res["model"]["vol_longrun"]
    mu = res["model"]["mu_base"]
    theo_up = norm_cdf((mu - 0.5 * vol ** 2) / vol)
    if abs(h["prob_up"] - theo_up) > 0.06:
        errs.append(f"P(up) {h['prob_up']:.3f} vs theory {theo_up:.3f}")
    if not (h["p05"] < h["p25"] < h["p50"] < h["p75"] < h["p95"]):
        errs.append("percentiles not ordered")
    if not (0 < h["var95"] < h["es95"]):
        errs.append("VaR/ES ordering wrong")
    # 2. Positive news + trend must raise P(up), negative event must lower it
    pos = run(close, "T", "etf", {"trend_score": 2, "momentum_score": 2, "macro_score": 2,
                                  "news": {"sentiment": 0.4, "articles": 20}, "politics_checked": True},
              horizons=[63], n_paths=3000, seed=3)["horizons"][0]["prob_up"]
    neg = run(close, "T", "etf", {"trend_score": 0, "momentum_score": 0, "politics_checked": True,
                                  "events": [{"name": "shock", "probability": 0.8, "impact_pct": -15, "window_days": 30}]},
              horizons=[63], n_paths=3000, seed=3)["horizons"][0]["prob_up"]
    base = run(close, "T", "etf", {"trend_score": 0, "momentum_score": 0, "politics_checked": True},
               horizons=[63], n_paths=3000, seed=3)["horizons"][0]["prob_up"]
    if not pos > base > neg:
        errs.append(f"factor direction wrong: pos {pos:.3f} base {base:.3f} neg {neg:.3f}")
    # 3. Group probabilities > 1 rejected
    try:
        validate_events([{"name": "a", "probability": 0.7, "impact_pct": 5, "group": "g"},
                         {"name": "b", "probability": 0.6, "impact_pct": -5, "group": "g"}])
        errs.append("group validation missing")
    except ValueError:
        pass
    # 4. News parser
    raw = {"feed": [{"time_published": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S"),
                     "ticker_sentiment": [{"ticker": "ABC", "relevance_score": "0.9", "ticker_sentiment_score": "0.3"},
                                          {"ticker": "XYZ", "relevance_score": "0.9", "ticker_sentiment_score": "-0.9"}]}]}
    n = news_from_alpha_vantage(raw, "abc")
    if n["articles"] != 1 or abs(n["sentiment"] - 0.3) > 1e-9:
        errs.append(f"news parser: {n}")
    # 5. Crypto runs on 365-day calendar
    cc = _gbm(900, 0.3, 0.7, 5, A=365)
    rc = run(cc, "BTC", "crypto", {"politics_checked": True}, n_paths=500, seed=1)
    if rc["horizons"][-1]["days"] != 1825:
        errs.append("crypto horizons not on 365-day calendar")
    if rc["horizons"][-1]["prob_lt_m50"] <= res["horizons"][0]["prob_lt_m50"]:
        errs.append("crypto tail risk not larger than ETF")
    return errs


if __name__ == "__main__":
    raise SystemExit(main())
