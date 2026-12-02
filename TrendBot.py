"""
TREND BOT v5.2 BOOK EDITION - from "Build It, Test It, Survive It" by JJ Paul.
Hourly Donchian trend bot for a Capital.com DEMO account. Teaching code, not a finished product:
run it on demo, read its log, and test every safety switch (Chapter 6) before trusting it.

Book edition changes from v5.1:
  * Standard settings from the risk dial (Chapter 6): SIZING_MODE "risk" at 1% a trade,
    open risk 3%, daily limit 3%, halt 15% below the peak, pause after 4 losses in a row.
  * Moving a stop now re-sends the take-profit. Capital.com drops the target when only
    the stop level is sent (Chapter 7); if the broker refuses the pair, the stop moves alone
    and the bot keeps checking the target itself every minute.
  * Markets: US 500, UK 100, Germany 40 and GBP/USD (Chapter 5). Natural Gas and EUR/GBP
    were dropped: their spread was too big a share of the stop. market_scan.py checks a market.

--- notes from v5.1 ---
TREND BOT v5.1 - hourly Donchian trend, with a memory that learns from closed trades.

Same entry and exit rules as v5. v5.1 fixes the plumbing around them:

  Safety switches work again
    v5 reset peak / day-start (and deleted the halt flag) whenever the
    realised balance moved, i.e. after every closed trade, so the 6% daily
    loss limit and the 20% peak drawdown halt could never fire. Now only a
    jump of 10%+ in one step (a demo top-up) resets them. If you LOWER the
    demo balance yourself, run:  python TrendBot.py reset

  Friday flat before the markets shut
    UK 100 stops at 21:00 UK time on Friday, so the old 21:30 UTC flatten
    could not close it. Now: last entry 19:00 UK time, flat 20:30 UK time
    (follows BST by itself). Weekend closes are logged, and only this bot's
    markets are touched.

  Real P&L
    When one trade closes, its result is taken from the broker's change in
    realised balance, not the last 1-minute snapshot (which ran ~GBP1-6 a
    trade too kind). The ledger and the memory both use the real figure.

  News filter looks ahead
    Entries are blocked if a high-impact USD/GBP/EUR release is due in the
    next 60 min (the 13:01 scan used to miss 13:30 US data) or went out in
    the last 20. A failed news download retries every 15 min, not every minute.

  Smaller things
    Only the unfinished hourly bar is dropped, and a market whose last
    finished bar is not the previous hour is not traded (no Friday signal
    taken at Sunday's open). Close failures are logged. Quieter profit-lock
    log. New "report" command.

  24/5 session
    Entries: Sunday 22:00 UTC through Friday 19:00 UK time.
    Flat:    Friday 20:30 UK time, all Saturday, Sunday before 22:00 UTC.
    There is no office-hours filter and no hard 21:00-23:00 blackout. A wide
    rollover quote is still refused by the spread check, and the memory can
    learn that a particular hour loses.

  Mistake memory
    It never invents a trade. The Donchian rules still have to fire.
    After a close it updates three ledgers (market+direction, then session,
    then trend-strength) and a small logistic model. Losses are weighted
    harder than wins. A setup is skipped only after about 10 closes with a
    negative average R. Every 8th signal in a banned setup is a half-size
    probe, so a ban can lift if the market changes. An empty memory takes
    the rule signal - it will not ban anything off one or two trades.

USAGE
  python TrendBot.py backtest
  python TrendBot.py
  python TrendBot.py report    # results per market and what the memory has learned
  python TrendBot.py reset     # re-base peak/day-start, clear halt (after changing the demo balance)

Demo account only until a walk-forward and a long demo sample agree.
The memory cuts repeated mistakes. It is not an edge by itself.
"""
import os
import sys
import json
import math
import time
from datetime import datetime, timezone, timedelta

import requests
import numpy as np
import pandas as pd
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(dotenv_path=os.path.join(BASE_DIR, ".env"), override=True)

API_KEY = os.getenv("CAPITAL_API_KEY")
IDENTIFIER = os.getenv("CAPITAL_IDENTIFIER")
PASSWORD = os.getenv("CAPITAL_PASSWORD")
TARGET_ACCOUNT_NAME = os.getenv("CAPITAL_ACCOUNT_NAME")
BASE_URL = "https://demo-api-capital.backend-capital.com"   # DEMO only

# ----------------------------------------------------------------------------
# CONFIG
# ----------------------------------------------------------------------------
MARKET_SEARCH_TERMS = ["US 500", "UK 100", "Germany 40", "GBP/USD"]
# The memory gives each market its own slot, in this order. If you change markets, leave old ones
# in this list and add new ones on the end, so what the memory has learned stays lined up.
ASSET_ORDER = ["US 500", "UK 100", "GERMANY 40", "GBP/USD"]
# One open trade per group: the three stock indices move together, so only one of them at a time.
CORR_GROUP = {"US 500": "EQUITY", "UK 100": "EQUITY", "GERMANY 40": "EQUITY", "GBP/USD": "FX"}

P = dict(
    entry_n=30,
    trend_ema=100,
    adx_min=20.0,
    er_n=20, er_min=0.20,
    max_ext=2.5,
    stop_atr=2.5,
    trail_after_r=1.0,
    trail_atr=3.0,
    max_hold_h=96, stale_r=0.5,
    lock_on=True,
    lock1_r=0.3, lock1_keep=0.03,
    lock2_r=0.6, lock2_keep=0.20,
    lock_frac=0.5,
    tp_r=0.8,
    tp_min_spreads=3.0,
    early_on=True,
    adx_exit=15.0,
)

SIZING_MODE = "risk"         # book edition: size by risk. "pot" sizes by margin and risks far more
DEPLOY_PCT = 0.95
RISK_PCT = 0.01
HARD_RISK_CAP = 0.05
MAX_OPEN = 3
MAX_HEAT_PCT = 0.03          # Standard: total risk across open trades
MAX_SPREAD_TO_STOP = 0.08
DAILY_LOSS_LIMIT = 0.03      # Standard: no new trades after -3% in a day (UTC)
PEAK_DD_HALT = 0.15          # Standard: halt 15% below the peak, until you run reset
MARK_STEP = 0.01
LOSS_STREAK_PAUSE = 4
# 24/5 week. Sunday open in UTC. Friday wind-down and flat in UK time (BST-aware),
# because UK 100 stops trading at 21:00 UK time on Friday. No daily blackout.
SESSION_OPEN_SUN = (22, 0)           # Sunday, UTC
SESSION_LAST_ENTRY_FRI_UK = (19, 0)  # Friday, UK time: no new risk after this
SESSION_FLAT_FRI_UK = (20, 30)       # Friday, UK time: close everything
NEWS_BEFORE_MIN = 60   # block entries if a high-impact release is due within this (next scan is an hour away)
NEWS_AFTER_MIN = 20    # ...or went out less than this many minutes ago
NEWS_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
NEWS_CCY = {"USD", "GBP", "EUR"}
DEPOSIT_JUMP_PCT = 0.10  # realised balance moving this much in one hourly step = top-up / demo reset, not trading
TRADEABLE = {"TRADEABLE", "TRADEABLE_24_HOURS"}
POLL_SECONDS = 60
ML_DIM = 10 + len(ASSET_ORDER)

STATE_PATH = os.path.join(BASE_DIR, "trend_v4_state.json")
LEDGER_PATH = os.path.join(BASE_DIR, "trend_v4_ledger.txt")
HALT_FLAG = os.path.join(BASE_DIR, "HALT_TRADING.flag")

session = requests.Session()
session.headers["Connection"] = "close"
CUR = {}
MARKETS = {}
STATE = {}
NEWS = {"events": [], "t": 0.0, "ok": False, "n": None, "warned": False}
LAST_BAR = {}
FLAT_WARNED = {}
PHASE = {"last": None}


def now_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def sf(v, d=0.0):
    try:
        if v is None:
            return d
        v = float(v)
        return d if math.isnan(v) else v
    except Exception:
        return d


def log(msg):
    line = f"[{now_utc():%Y-%m-%d %H:%M:%S}] {msg}"
    try:
        print(line)
    except UnicodeEncodeError:
        print(line.encode("ascii", "replace").decode())
    try:
        with open(LEDGER_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def load_state():
    global STATE, LEARNER
    base = {"deals": {}, "day": None, "day_start": None, "peak": None,
            "streak": 0, "pause_until": 0.0, "closed": []}
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            STATE = {**base, **json.load(f)}
    except Exception:
        STATE = base
    LEARNER = MistakeMemory(STATE.get("ml"))


def save_state():
    try:
        STATE["ml"] = LEARNER.to_dict()
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(STATE, f, indent=1)
        os.replace(tmp, STATE_PATH)
    except Exception as e:
        log(f"state save failed: {e}")


def atr_s(df, n=14):
    pc = df["close"].shift()
    tr = pd.concat([df.high - df.low, (df.high - pc).abs(), (df.low - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def adx_s(df, n=14):
    up, dn = df.high.diff(), -df.low.diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    a = atr_s(df, n)
    pdi = 100 * pdm.ewm(alpha=1 / n, adjust=False).mean() / (a + 1e-12)
    mdi = 100 * mdm.ewm(alpha=1 / n, adjust=False).mean() / (a + 1e-12)
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi + 1e-12)
    return dx.ewm(alpha=1 / n, adjust=False).mean()


def add_indicators(df, p=P):
    d = df.copy().reset_index(drop=True)
    d["atr"] = atr_s(d)
    d["adx"] = adx_s(d)
    d["ema_t"] = d.close.ewm(span=p["trend_ema"], adjust=False).mean()
    d["ema_f"] = d.close.ewm(span=20, adjust=False).mean()
    d["hh"] = d.high.rolling(p["entry_n"]).max().shift(1)
    d["ll"] = d.low.rolling(p["entry_n"]).min().shift(1)
    n = p["er_n"]
    d["er"] = (d.close - d.close.shift(n)).abs() / (d.close.diff().abs().rolling(n).sum() + 1e-12)
    ext = (d.close - d.ema_f) / d.atr
    trending = (d.adx >= p["adx_min"]) & (d.er >= p["er_min"])
    d["long_sig"] = (d.close > d.hh) & (d.close > d.ema_t) & trending & (ext <= p["max_ext"])
    d["short_sig"] = (d.close < d.ll) & (d.close < d.ema_t) & trending & (ext >= -p["max_ext"])
    return d


# ----------------------------------------------------------------------------
# MISTAKE MEMORY - veto only. Rules still decide that a trade exists.
# ----------------------------------------------------------------------------
def _clip(x, a, b):
    return a if x < a else b if x > b else x


def as_dt(ts):
    try:
        if isinstance(ts, datetime):
            return ts.replace(tzinfo=None)
        t = pd.Timestamp(ts)
        if pd.isna(t):
            return now_utc()
        if t.tzinfo is not None:
            t = t.tz_convert("UTC").tz_localize(None)
        return t.to_pydatetime()
    except Exception:
        return now_utc()


def session_bucket(when):
    h = when.hour
    if h >= 22 or h < 7:
        return "ASIA"
    if h < 13:
        return "LON"
    if h < 17:
        return "NY"
    return "LATE"


def ml_features(asset, direction, adx, er, close, ema_f, atr, spread, stop_dist, when):
    d = 1.0 if direction in (1, "BUY") else -1.0
    atr = max(sf(atr), 1e-12)
    ext = _clip((sf(close) - sf(ema_f)) / atr, -3.0, 3.0) / 3.0
    spr = 0.0 if sf(stop_dist) <= 0 else _clip(sf(spread) / sf(stop_dist), 0.0, 1.0)
    hour = when.hour + when.minute / 60.0
    ah = 2 * math.pi * hour / 24.0
    ad = 2 * math.pi * when.weekday() / 7.0
    name = str(asset).upper()
    oh = [1.0 if name == a else 0.0 for a in ASSET_ORDER]
    return [1.0, d, _clip(sf(adx) / 50.0, 0.0, 2.0), _clip(sf(er), 0.0, 1.0), ext * d, spr,
            math.sin(ah), math.cos(ah), math.sin(ad), math.cos(ad), *oh]


def setup_keys(asset, direction, when, adx):
    d = "L" if direction in (1, "BUY") else "S"
    adx_b = "LO" if sf(adx) < 25 else "HI" if sf(adx) >= 35 else "MID"
    base = f"{str(asset).upper()}|{d}"
    mid = f"{base}|{session_bucket(when)}"
    return [base, mid, f"{mid}|{adx_b}"]


class MistakeMemory:
    """Online logistic model + decaying average R at three levels of detail."""

    def __init__(self, blob=None):
        blob = blob or {}
        w = blob.get("w") or []
        # A memory saved with fewer markets is padded with zeros for the new ones, not thrown away.
        self.w = [float(v) for v in w] + [0.0] * (ML_DIM - len(w)) if 0 < len(w) <= ML_DIM else [0.0] * ML_DIM
        self.n = int(blob.get("n") or 0)
        self.buckets = {}
        for k, b in (blob.get("buckets") or {}).items():
            if not isinstance(b, dict):
                continue
            self.buckets[str(k)] = {"n": sf(b.get("n")), "sum": sf(b.get("sum")), "wins": sf(b.get("wins"))}
        self.quiet = {str(k): int(v) for k, v in (blob.get("quiet") or {}).items()}

    def to_dict(self):
        return {"w": [round(v, 6) for v in self.w], "n": self.n, "buckets": self.buckets, "quiet": self.quiet}

    def _p(self, x):
        z = _clip(sum(a * b for a, b in zip(self.w, x)), -20.0, 20.0)
        return 1.0 / (1.0 + math.exp(-z))

    def _mean(self, key):
        b = self.buckets.get(key)
        if not b or b["n"] < 0.5:
            return None
        return b["n"], b["sum"] / b["n"]

    def advise(self, x, keys):
        p = self._p(x)
        fine, mid, parent = (self._mean(keys[2]), self._mean(keys[1]), self._mean(keys[0]))
        veto = None
        if fine and fine[0] >= 10 and fine[1] < -0.08:
            veto = f"this hour and strength is a loser ({fine[1]:+.2f}R over {fine[0]:.0f})"
        elif mid and mid[0] >= 10 and mid[1] < -0.08:
            veto = f"this session keeps losing ({mid[1]:+.2f}R over {mid[0]:.0f})"
        elif parent and parent[0] >= 10 and parent[1] < -0.08:
            veto = f"this market and direction has been a mistake ({parent[1]:+.2f}R over {parent[0]:.0f})"
        elif self.n >= 40 and p < 0.38:
            veto = f"model win rate {p:.0%} after {self.n} closes"
        if veto:
            seen = self.quiet.get(keys[0], 0) + 1
            self.quiet[keys[0]] = seen
            if seen % 8 == 0:
                return "take", 0.5, p, f"probe - {veto}"
            return "skip", 0.0, p, veto
        mult = 1.0
        if parent and 4 <= parent[0] < 10 and parent[1] < -0.05:
            mult = 0.5
        if parent and parent[0] >= 10 and parent[1] > 0.05:
            mult = 1.0
        why = f"half size, this direction is unproven ({p:.0%})" if mult < 1 else f"allowed, win rate {p:.0%}"
        return "take", mult, p, why

    def learn(self, x, keys, r):
        x = list(x) + [0.0] * (len(self.w) - len(x))   # a trade opened before markets were added
        y = 1.0 if r > 0 else 0.0
        p = self._p(x)
        weight = 1.0 + min(1.5, abs(min(0.0, float(r))))
        err = (p - y) * weight
        lr, l2 = 0.05, 0.001
        self.w = [wi - lr * (err * xi + l2 * wi) for wi, xi in zip(self.w, x)]
        self.n += 1
        for key in keys:
            b = self.buckets.setdefault(key, {"n": 0.0, "sum": 0.0, "wins": 0.0})
            b["n"] = b["n"] * 0.985 + 1.0
            b["sum"] = b["sum"] * 0.985 + float(r)
            b["wins"] = b["wins"] * 0.985 + (1.0 if r > 0 else 0.0)

    def blocked_parents(self):
        out = []
        for k, b in self.buckets.items():
            if k.count("|") != 1 or b["n"] < 10:
                continue
            mean = b["sum"] / b["n"]
            if mean < -0.08:
                out.append(f"{k} {mean:+.2f}R")
        return out


LEARNER = MistakeMemory()


def simulate(d, p, spread, asset="ASSET", learn=False):
    trades, pos, pending = [], None, None
    brain = MistakeMemory() if learn else None
    warm = max(p["entry_n"], p["trend_ema"]) + 5
    has_ts = "timestamp" in d.columns

    def settle(r):
        trades.append(r)
        if brain is not None and pos.get("ctx"):
            brain.learn(pos["ctx"]["x"], pos["ctx"]["keys"], r)

    for t in range(warm, len(d)):
        row = d.iloc[t]
        if pending and pos is None:
            dirn, stop_dist, ctx = pending
            entry = row.open
            pos = dict(dir=dirn, entry=entry, stop_dist=stop_dist,
                       stop=entry - dirn * stop_dist, best=entry, t0=t, ctx=ctx)
            pending = None
        if pos:
            dirn = pos["dir"]
            hit = (row.low <= pos["stop"]) if dirn == 1 else (row.high >= pos["stop"])
            exit_px = None
            if hit:
                gap = row.open <= pos["stop"] if dirn == 1 else row.open >= pos["stop"]
                exit_px = row.open if gap else pos["stop"]
            else:
                pos["best"] = max(pos["best"], row.high) if dirn == 1 else min(pos["best"], row.low)
                r_now = dirn * (row.close - pos["entry"]) / pos["stop_dist"]
                if p.get("tp_r"):
                    target = max(p["tp_r"] * pos["stop_dist"], p.get("tp_min_spreads", 0.0) * spread)
                    reached = (row.high >= pos["entry"] + target) if dirn == 1 else (row.low <= pos["entry"] - target)
                    if reached:
                        settle((target - spread) / pos["stop_dist"])
                        pos = None
                        continue
                if p.get("lock_on"):
                    peak_r = dirn * (pos["best"] - pos["entry"]) / pos["stop_dist"]
                    keep = (p["lock2_keep"] if peak_r >= p["lock2_r"]
                            else p["lock1_keep"] if peak_r >= p["lock1_r"] else None)
                    if keep is not None:
                        keep = max(keep, p.get("lock_frac", 0.0) * peak_r)
                        lvl = pos["entry"] + dirn * (keep * pos["stop_dist"] + spread)
                        pos["stop"] = max(pos["stop"], lvl) if dirn == 1 else min(pos["stop"], lvl)
                if p.get("early_on") and r_now < p["trail_after_r"]:
                    flip = (row.close < row.ema_t) if dirn == 1 else (row.close > row.ema_t)
                    if flip or (row.adx < p["adx_exit"] and r_now < 0):
                        exit_px = row.close
                if r_now >= p["trail_after_r"]:
                    new = pos["best"] - dirn * p["trail_atr"] * row.atr
                    pos["stop"] = max(pos["stop"], new) if dirn == 1 else min(pos["stop"], new)
                if (t - pos["t0"]) >= p["max_hold_h"] and r_now < p["stale_r"]:
                    exit_px = row.close
            if exit_px is not None:
                settle((dirn * (exit_px - pos["entry"]) - spread) / pos["stop_dist"])
                pos = None
        if pos is None and pending is None and t < len(d) - 1:
            sd = p["stop_atr"] * row.atr
            if sd > 0 and spread <= MAX_SPREAD_TO_STOP * sd:
                direction = 1 if row.long_sig else -1 if row.short_sig else 0
                if direction:
                    ctx = None
                    if brain is not None:
                        when = as_dt(row["timestamp"]) if has_ts else datetime(2024, 1, 1)
                        x = ml_features(asset, direction, row.adx, row.er, row.close, row.ema_f, row.atr, spread, sd, when)
                        keys = setup_keys(asset, direction, when, row.adx)
                        act, _mult, _pwin, _why = brain.advise(x, keys)
                        if act == "skip":
                            continue
                        ctx = {"x": x, "keys": keys}
                    pending = (direction, sd, ctx)
    return np.array(trades)


def stats(r):
    if len(r) == 0:
        return dict(n=0, win=0, avgR=0, pf=0, dd=0, tot=0)
    w, l = r[r > 0], r[r <= 0]
    eq = np.cumsum(r)
    dd = float(np.max(np.maximum.accumulate(eq) - eq))
    pf = w.sum() / abs(l.sum()) if len(l) and l.sum() != 0 else float("inf")
    return dict(n=len(r), win=100 * len(w) / len(r), avgR=r.mean(), pf=pf, dd=dd, tot=r.sum())


def fmt(s):
    return (f"n={s['n']:3d} win={s['win']:4.1f}% avgR={s['avgR']:+.2f} "
            f"PF={s['pf']:.2f} maxDD={s['dd']:.1f}R totalR={s['tot']:+.1f}")


def run_backtest():
    if not (start_session() and init_markets()):
        return
    grid = [(en, sa) for en in (30, 40, 55) for sa in (2.0, 2.5, 3.0)]
    for asset, det in MARKETS.items():
        epic = det["instrument"]["epic"]
        df = fetch_history(epic, "HOUR", 5000)
        if df is None or len(df) < 600:
            log(f"{asset}: not enough history")
            continue
        snap = det.get("snapshot", {})
        spread = max(sf(snap.get("offer")) - sf(snap.get("bid")), 0.0) * 1.5
        log(f"=== {asset}: {len(df)} hourly bars, spread assumption {spread:.5f}")
        d = add_indicators(df)
        cut = int(len(d) * 0.6)
        log("  in-sample  (first 60%): " + fmt(stats(simulate(d.iloc[:cut].reset_index(drop=True), P, spread, asset))))
        log("  OUT-sample (last 40%) : " + fmt(stats(simulate(d.iloc[cut:].reset_index(drop=True), P, spread, asset))))
        whole = d.reset_index(drop=True)
        log("  rules, all bars             : " + fmt(stats(simulate(whole, P, spread, asset, learn=False))))
        log("  learner, walk-forward       : " + fmt(stats(simulate(whole, P, spread, asset, learn=True))))
        pos_cells = 0
        for en, sa in grid:
            p2 = {**P, "entry_n": en, "stop_atr": sa}
            s = stats(simulate(add_indicators(df, p2), p2, spread, asset))
            pos_cells += s["avgR"] > 0
            log(f"  grid entry={en:2d} stop={sa}: " + fmt(s))
        log(f"  robustness: {pos_cells}/{len(grid)} parameter cells positive "
            f"(want most cells positive, not one lucky cell)")
    log("The learner line is not a promise. Trust an asset only if OUT-sample avgR>0, "
        "most grid cells are positive, and n is large. Otherwise drop it from MARKET_SEARCH_TERMS.")


def tokens(r):
    if r.headers.get("CST"):
        session.headers["CST"] = r.headers["CST"]
    if r.headers.get("X-SECURITY-TOKEN"):
        session.headers["X-SECURITY-TOKEN"] = r.headers["X-SECURITY-TOKEN"]
    session.headers["X-CAP-API-KEY"] = API_KEY or ""


def start_session():
    try:
        r = session.post(f"{BASE_URL}/api/v1/session",
                         json={"identifier": IDENTIFIER, "password": PASSWORD},
                         headers={"X-CAP-API-KEY": API_KEY or "", "Content-Type": "application/json"}, timeout=12)
        if r.status_code != 200:
            log(f"login failed {r.status_code} {r.text[:200]}")
            return False
        tokens(r)
        body = r.json()
        CUR["id"] = body.get("currentAccountId")
        if TARGET_ACCOUNT_NAME:
            cur = next((a for a in body.get("accounts", []) if a.get("accountId") == body.get("currentAccountId")), {})
            if str(cur.get("accountName", "")).lower() != TARGET_ACCOUNT_NAME.lower():
                tgt = next((a for a in body.get("accounts", [])
                            if str(a.get("accountName", "")).lower() == TARGET_ACCOUNT_NAME.lower()), None)
                if not tgt:
                    log("target account not found; stopping")
                    return False
                r2 = session.put(f"{BASE_URL}/api/v1/session", json={"accountId": tgt["accountId"]}, timeout=10)
                if r2.status_code != 200:
                    return False
                tokens(r2)
                CUR["id"] = tgt["accountId"]
        if not CUR.get("logged"):
            accts = body.get("accounts", [])
            nm = next((a.get("accountName") for a in accts if a.get("accountId") == CUR["id"]), "?")
            log(f"Using account '{nm}' (id {CUR['id']})")
            if not TARGET_ACCOUNT_NAME and len(accts) > 1:
                log("WARNING: CAPITAL_ACCOUNT_NAME is not set in .env, so the broker's default account is used.")
            CUR["logged"] = True
        return True
    except Exception as e:
        log(f"session error: {e}")
        return False


def get_json(path, **kw):
    try:
        r = session.get(f"{BASE_URL}{path}", timeout=kw.pop("timeout", 12), **kw)
        return r.json() if r.status_code == 200 else None
    except Exception:
        return None


def resolve(term):
    j = get_json("/api/v1/markets", params={"searchTerm": term})
    ms = (j or {}).get("markets", [])
    if not ms:
        return None
    key = term.lower().replace(" ", "").replace("/", "")
    best = next((m for m in ms if str(m.get("instrumentName", "")).lower().replace(" ", "").replace("/", "") == key), ms[0])
    return best.get("epic")


def init_markets():
    global MARKETS
    out = {}
    for term in MARKET_SEARCH_TERMS:
        epic = resolve(term)
        det = get_json(f"/api/v1/markets/{epic}") if epic else None
        if not det:
            log(f"could not resolve {term}")
            continue
        out[term.upper()] = det
        log(f"{term} -> {epic} status={det['snapshot'].get('marketStatus')}")
    MARKETS = out
    return bool(out)


def fetch_history(epic, res, total):
    frames, remaining, to = [], total, None
    while remaining > 0:
        chunk = min(1000, remaining)
        params = {"resolution": res, "max": chunk}
        if to:
            params["to"] = to
        j = get_json(f"/api/v1/prices/{epic}", params=params, timeout=25)
        pr = (j or {}).get("prices", [])
        if not pr:
            break
        rows = [{"timestamp": p.get("snapshotTimeUTC") or p.get("snapshotTime"),
                 "open": sf((p.get("openPrice") or {}).get("bid")), "high": sf((p.get("highPrice") or {}).get("bid")),
                 "low": sf((p.get("lowPrice") or {}).get("bid")), "close": sf((p.get("closePrice") or {}).get("bid"))}
                for p in pr]
        f = pd.DataFrame(rows)
        frames.append(f)
        to = f["timestamp"].iloc[0]
        remaining -= len(f)
        if len(f) < chunk:
            break
        time.sleep(0.15)
    if not frames:
        return None
    out = pd.concat(frames, ignore_index=True)
    out["timestamp"] = pd.to_datetime(out["timestamp"], utc=True).dt.tz_convert(None)
    out = out.drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)
    return out[(out.high > 0) & (out.low > 0) & (out.close > 0)]


def account():
    j = get_json("/api/v1/accounts", timeout=8)
    for a in (j or {}).get("accounts", []):
        if CUR.get("id") and a.get("accountId") != CUR["id"]:
            continue
        b = a.get("balance", {})
        if "balance" in b:
            CUR["raw"] = {k: round(sf(b.get(k)), 2) for k in ("balance", "deposit", "profitLoss", "available")}
            return sf(b.get("balance"))
    return None


def positions():
    j = get_json("/api/v1/positions")
    return None if j is None else j.get("positions", [])


def quote_mid(epic):
    s = (get_json(f"/api/v1/markets/{epic}") or {}).get("snapshot", {})
    b, o = sf(s.get("bid")), sf(s.get("offer"))
    return (b + o) / 2 if b > 0 and o > 0 else None, (o - b) if b > 0 and o > 0 else None


def to_gbp(ccy):
    ccy = str(ccy or "GBP").upper()
    if ccy == "GBP":
        return 1.0
    pair = {"USD": "GBP/USD", "EUR": "EUR/GBP"}.get(ccy)
    epic = resolve(pair) if pair else None
    q = quote_mid(epic)[0] if epic else None
    if not q:
        return 1.0
    return 1.0 / q if ccy == "USD" else q


def rules(det):
    r = det.get("dealingRules", {})
    mn = sf((r.get("minDealSize") or {}).get("value"), 0.01)
    mx = sf((r.get("maxDealSize") or {}).get("value"), 1e5)
    step = sf((r.get("minSizeIncrement") or {}).get("value"), mn)
    minpct = sf((r.get("minStopOrProfitDistance") or {}).get("value"), 0.0)
    tick = sf(det.get("instrument", {}).get("tickSize"), 0.0)
    lot = max(1e-9, sf(det.get("instrument", {}).get("lotSize"), 1.0))
    return mn, mx, step, minpct, tick, lot


def size_for(det, price, stop_dist, equity, margin_used=0.0, size_mult=1.0):
    mn, mx, step, minpct, tick, lot = rules(det)
    stop_dist = max(stop_dist, price * minpct / 100.0)
    if tick > 0:
        stop_dist = math.ceil(stop_dist / tick - 1e-9) * tick
    gbp = to_gbp(det["instrument"].get("currency", "GBP"))
    unit_risk = stop_dist * lot * gbp
    mf = sf(det["instrument"].get("marginFactor"), 20.0) / 100.0
    unit_margin = price * lot * gbp * mf
    if unit_risk <= 0 or unit_margin <= 0:
        return None, 0.0, stop_dist, 0.0
    if SIZING_MODE == "pot":
        slot_margin = equity * DEPLOY_PCT / MAX_OPEN
        room = max(0.0, equity * DEPLOY_PCT - margin_used)
        size_m = min(slot_margin, room) / unit_margin
        size_r = equity * HARD_RISK_CAP / unit_risk
        raw = min(size_m, size_r)
    else:
        raw = equity * RISK_PCT / unit_risk
    raw *= max(0.0, size_mult)
    size = round(math.floor(raw / step + 1e-9) * step, 8)
    if size < mn:
        return None, 0.0, stop_dist, 0.0
    size = min(size, mx)
    return size, size * unit_risk, stop_dist, size * unit_margin


def deal_confirm(ref, timeout_s=8):
    end = time.time() + timeout_s
    while time.time() < end:
        j = get_json(f"/api/v1/confirms/{ref}", timeout=6)
        if j and j.get("dealStatus"):
            return j
        time.sleep(0.4)
    return None


def open_trade(asset, direction, size, stop_dist, risk, info, margin=0.0, tp_dist=None, ml=None):
    epic = MARKETS[asset]["instrument"]["epic"]
    try:
        payload = {"epic": epic, "direction": direction, "size": size,
                   "guaranteedStop": False, "stopDistance": stop_dist}
        if tp_dist:
            payload["profitDistance"] = tp_dist
        r = session.post(f"{BASE_URL}/api/v1/positions", timeout=12, json=payload)
        if r.status_code != 200 and tp_dist:
            log(f"{asset}: broker refused the take-profit level ({r.text[:120]}) - retrying without it; bot-side TP still active")
            payload.pop("profitDistance")
            r = session.post(f"{BASE_URL}/api/v1/positions", timeout=12, json=payload)
        if r.status_code != 200:
            log(f"{asset}: order rejected {r.text[:200]}")
            return False
        c = deal_confirm(r.json().get("dealReference"))
        if not c or str(c.get("dealStatus")).upper() not in {"ACCEPTED", "OPEN"}:
            log(f"{asset}: not accepted {c}")
            return False
        deals = c.get("affectedDeals") or []
        did = (deals[0].get("dealId") if deals else None) or c.get("dealId")
        if did:
            # tp_dist is kept only if the broker accepted the target, so move_stop can re-send it.
            STATE["deals"][str(did)] = {"asset": asset, "dir": direction, "risk": risk, "stop_dist": stop_dist,
                                        "margin": margin, "last_upl": 0.0, "info": info, "ml": ml or {},
                                        "tp_dist": payload.get("profitDistance")}
            save_state()
        log(f"FILLED {asset} {direction} size={size} stopDist={stop_dist:.5f} risk~GBP{risk:.2f} {info}")
        return True
    except Exception as e:
        log(f"{asset}: order error {e}")
        return False


def close_deal(did):
    try:
        r = session.delete(f"{BASE_URL}/api/v1/positions/{did}", timeout=12)
        return r.status_code == 200
    except Exception:
        return False


def target_level(pos, meta):
    """The take-profit price to keep on the broker: the one it holds now, or else entry + the target distance."""
    lvl = sf(pos.get("limitLevel")) or sf(pos.get("profitLevel"))
    if lvl > 0:
        return lvl
    td, entry = sf((meta or {}).get("tp_dist")), sf(pos.get("level"))
    if td > 0 and entry > 0:
        return entry + (td if pos.get("direction") == "BUY" else -td)
    return None


def move_stop(did, level, tp_level=None):
    """Move the stop. Capital.com drops the take-profit if only the stop is sent, so the target goes too."""
    try:
        body = {"guaranteedStop": False, "stopLevel": level}
        if tp_level:
            body["profitLevel"] = tp_level
        r = session.put(f"{BASE_URL}/api/v1/positions/{did}", timeout=10, json=body)
        if r.status_code != 200 and tp_level:
            log(f"stop move with target refused ({r.text[:120]}) - moving the stop alone; bot-side target still active")
            r = session.put(f"{BASE_URL}/api/v1/positions/{did}", timeout=10,
                            json={"guaranteedStop": False, "stopLevel": level})
        return r.status_code == 200
    except Exception:
        return False


def refresh_news():
    """High-impact USD/GBP/EUR events this week. Refreshed every 4h; after a failure, retried every 15 min
    (v5 retried every minute when the list was empty, which can get the feed to block you)."""
    if time.time() - NEWS["t"] < (4 * 3600 if NEWS["ok"] else 900):
        return
    NEWS["t"] = time.time()
    try:
        r = requests.get(NEWS_URL, timeout=10)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        ev = []
        for e in r.json():
            if str(e.get("impact", "")).lower() != "high" or str(e.get("country", "")).upper() not in NEWS_CCY:
                continue
            try:
                dt = datetime.fromisoformat(str(e["date"]).replace("Z", "+00:00"))
                dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
            except Exception:
                continue
            ev.append((dt, f"{e.get('country', '')} {e.get('title', '')}".strip()))
        NEWS["events"], NEWS["ok"], NEWS["warned"] = ev, True, False
        if NEWS["n"] != len(ev):
            NEWS["n"] = len(ev)
            log(f"news: {len(ev)} high-impact USD/GBP/EUR events loaded for this week")
    except Exception as e:
        NEWS["ok"] = False
        if not NEWS["warned"]:
            NEWS["warned"] = True
            log(f"news feed failed ({e}) - "
                + ("keeping the events already loaded" if NEWS["events"] else "news filter is OFF until it loads")
                + "; retrying every 15 min")


def in_news():
    """Name of a high-impact event due in the next NEWS_BEFORE_MIN or released in the last NEWS_AFTER_MIN."""
    n = now_utc()
    for dt, name in NEWS["events"]:
        mins = (dt - n).total_seconds() / 60
        if -NEWS_AFTER_MIN <= mins <= NEWS_BEFORE_MIN:
            return f"{name} at {dt:%H:%M} UTC"
    return None


def uk_offset_hours(n):
    """1 during British Summer Time (last Sunday of March 01:00 UTC to last Sunday of October 01:00 UTC), else 0."""
    def last_sunday(month):
        d = datetime(n.year, month, 31, 1, 0)
        return d - timedelta(days=(d.weekday() + 1) % 7)
    return 1 if last_sunday(3) <= n < last_sunday(10) else 0


def session_phase(n=None):
    """open | winddown | closed. Opens Sunday 22:00 UTC; Friday wind-down and flat are in UK time."""
    n = n or now_utc()
    wd, mins = n.weekday(), n.hour * 60 + n.minute
    uk = n + timedelta(hours=uk_offset_hours(n))
    uwd, umins = uk.weekday(), uk.hour * 60 + uk.minute
    if wd == 5 or uwd == 5:
        return "closed"
    if wd == 6 and mins < SESSION_OPEN_SUN[0] * 60 + SESSION_OPEN_SUN[1]:
        return "closed"
    if uwd == 4 and umins >= SESSION_FLAT_FRI_UK[0] * 60 + SESSION_FLAT_FRI_UK[1]:
        return "closed"
    if uwd == 4 and umins >= SESSION_LAST_ENTRY_FRI_UK[0] * 60 + SESSION_LAST_ENTRY_FRI_UK[1]:
        return "winddown"
    return "open"


def entry_window_ok():
    return session_phase() == "open"


def is_flatten_time():
    return session_phase() == "closed"


def reset_risk_baseline(equity, why):
    STATE["peak"], STATE["day_start"], STATE["day"] = equity, equity, now_utc().date().isoformat()
    STATE["streak"], STATE["pause_until"], STATE["mark"] = 0, 0.0, equity
    dep = sf((CUR.get("raw") or {}).get("deposit"), 0.0)
    if dep > 0:
        STATE["deposit"] = dep
    try:
        if os.path.exists(HALT_FLAG):
            os.remove(HALT_FLAG)
    except OSError as e:
        log(f"could not remove halt flag: {e}")
    save_state()
    log(f"RISK BASELINE RESET ({why}): peak/day_start now GBP{equity:.2f}, halt flag cleared")


def kill_switches(equity):
    # Capital.com's "deposit" is the realised balance, so it moves after every closed trade and every
    # overnight fee. Only a big one-step jump means the account itself was topped up or reset.
    dep = sf((CUR.get("raw") or {}).get("deposit"), 0.0)
    old = sf(STATE.get("deposit"), 0.0)
    if dep > 0 and old > 0:
        step = dep / old - 1.0
        if step >= DEPOSIT_JUMP_PCT:
            reset_risk_baseline(equity, f"realised balance jumped {old:.2f} -> {dep:.2f} (top-up or demo reset)")
        elif step <= -DEPOSIT_JUMP_PCT:
            log(f"WARNING: realised balance fell {old:.2f} -> {dep:.2f} in one step. If you lowered the demo "
                f"balance yourself, run:  python TrendBot.py reset   (otherwise the drawdown halt may trip)")
    if dep > 0:
        STATE["deposit"] = dep
    day = now_utc().date().isoformat()
    if STATE["day"] != day:
        STATE["day"], STATE["day_start"] = day, equity
    STATE["peak"] = max(sf(STATE["peak"], equity), equity)
    if os.path.exists(HALT_FLAG):
        return "HALT flag present - run 'python TrendBot.py reset' to resume"
    if equity <= STATE["peak"] * (1 - PEAK_DD_HALT):
        with open(HALT_FLAG, "w") as f:
            f.write("peak drawdown halt - run 'python TrendBot.py reset' to resume\n")
        log(f"PEAK DRAWDOWN HALT: pot GBP{equity:.2f} is {PEAK_DD_HALT:.0%}+ below peak GBP{STATE['peak']:.2f}. "
            f"No new trades; open ones are still managed. To resume: python TrendBot.py reset")
        return "peak drawdown halt"
    if equity <= sf(STATE["day_start"], equity) * (1 - DAILY_LOSS_LIMIT):
        return (f"daily loss limit (day started GBP{sf(STATE['day_start']):.2f}, now GBP{equity:.2f}) "
                f"- resumes after 00:00 UTC")
    if time.time() < STATE["pause_until"]:
        return "losing-streak pause"
    return None


def record_closed(live_ids, dep_delta=None):
    """Book trades that have dropped off the position list. If exactly one went since the last poll and the
    realised balance moved by a believable amount, that move is the real result (fill price, slippage, fees).
    Otherwise fall back to the last snapshot of its open P&L, which is up to a minute old."""
    gone = [d for d in STATE["deals"] if d not in live_ids]
    for did in gone:
        t = STATE["deals"].pop(did)
        risk = sf(t.get("risk"))
        est = sf(t.get("last_upl"))
        pnl, src = est, "est"
        if (len(gone) == 1 and dep_delta is not None and 0.01 <= abs(dep_delta) <= 3 * max(risk, 1.0)
                and not (abs(est) >= 5 and abs(dep_delta) < 0.25 * abs(est))):
            pnl, src = dep_delta, "booked"
        r = pnl / risk if risk else 0.0
        STATE["closed"] = (STATE["closed"] + [{"asset": t["asset"], "dir": t.get("dir"), "pnl": round(pnl, 2),
                                               "r": round(r, 2), "src": src,
                                               "t": now_utc().strftime("%Y-%m-%d %H:%M")}])[-200:]
        STATE["streak"] = 0 if pnl > 0 else STATE["streak"] + 1
        if STATE["streak"] >= LOSS_STREAK_PAUSE:
            STATE["pause_until"] = time.time() + 24 * 3600
            STATE["streak"] = 0
            log("losing streak -> entries paused 24h")
        ctx = t.get("ml") or {}
        if ctx.get("x") and ctx.get("keys"):
            LEARNER.learn(ctx["x"], ctx["keys"], r)
            log(f"LEARN {ctx['keys'][0]} {r:+.2f}R - memory {LEARNER.n} closes")
        note = f" (snapshot said GBP{est:.2f})" if src == "booked" and abs(est - pnl) >= 1 else ""
        log(f"CLOSED {t['asset']} {t['dir']} pnl~GBP{pnl:.2f} ({r:+.2f}R) {src}{note}")
    save_state()


def manage(pos_list, bars):
    for p in pos_list:
        pos, mk = p.get("position", {}), p.get("market", {})
        did = str(pos.get("dealId"))
        meta = STATE["deals"].get(did)
        if meta is None:
            continue
        meta["last_upl"] = sf(pos.get("upl"))
        d = bars.get(meta["asset"])
        if d is None or len(d) < 30:
            continue
        dirn = 1 if pos.get("direction") == "BUY" else -1
        entry, stop = sf(pos.get("level")), sf(pos.get("stopLevel"))
        sd = meta["stop_dist"]
        since = pd.to_datetime(str(pos.get("createdDateUTC") or pos.get("createdDate")), errors="coerce")
        seg = d[d.timestamp >= since] if pd.notna(since) else d.tail(24)
        if seg.empty:
            seg = d.tail(1)
        best = seg.high.max() if dirn == 1 else seg.low.min()
        last = d.iloc[-1]
        r_now = dirn * (last.close - entry) / sd if sd else 0
        if P.get("early_on") and r_now < P["trail_after_r"]:
            flip = (last.close < last.ema_t) if dirn == 1 else (last.close > last.ema_t)
            collapse = last.adx < P["adx_exit"] and r_now < 0
            if flip or collapse:
                ok = close_deal(did)
                log(f"{meta['asset']}: early exit ({'trend flipped' if flip else 'ADX collapsed'}, {r_now:+.2f}R)"
                    + ("" if ok else " - CLOSE FAILED, will try again next hour"))
                continue
        if r_now >= P["trail_after_r"]:
            new = best - dirn * P["trail_atr"] * last.atr
            tick = rules(MARKETS[meta["asset"]])[4]
            if tick > 0:
                new = (math.floor(new / tick) if dirn == 1 else math.ceil(new / tick)) * tick
            better = (new > stop + 1e-12) if dirn == 1 else (stop <= 0 or new < stop - 1e-12)
            if better and move_stop(did, new, target_level(pos, meta)):
                log(f"{meta['asset']}: trail stop -> {new:.5f} ({r_now:+.2f}R)")
        held_h = (now_utc() - since.to_pydatetime()).total_seconds() / 3600 if pd.notna(since) else 0
        if held_h >= P["max_hold_h"] and r_now < P["stale_r"]:
            ok = close_deal(did)
            log(f"{meta['asset']}: time stop after {held_h:.0f}h ({r_now:+.2f}R)"
                + ("" if ok else " - CLOSE FAILED, will try again next hour"))


def scan_entries(bars, equity, pos_list, fresh=None):
    open_assets = {STATE["deals"].get(str(p["position"].get("dealId")), {}).get("asset") for p in pos_list}
    open_groups = {CORR_GROUP.get(a) for a in open_assets if a}
    heat = sum(m.get("risk", 0) for m in STATE["deals"].values())
    if len(pos_list) >= MAX_OPEN:
        return
    for asset, d in bars.items():
        if asset in open_assets or CORR_GROUP.get(asset) in open_groups:
            continue
        row = d.iloc[-1]
        direction = "BUY" if row.long_sig else "SELL" if row.short_sig else None
        if not direction:
            continue
        if fresh is not None and not fresh.get(asset, False):
            log(f"{asset}: {direction} signal skipped - last finished bar is not the previous hour "
                f"(market just reopened or data gap)")
            continue
        epic = MARKETS[asset]["instrument"]["epic"]
        live = (get_json(f"/api/v1/markets/{epic}") or {}).get("snapshot", {})
        status = str(live.get("marketStatus", "")).upper()
        if status not in TRADEABLE:
            log(f"{asset}: {direction} signal skipped - market status {status or 'UNKNOWN'}")
            continue
        bid, offer = sf(live.get("bid")), sf(live.get("offer"))
        if bid <= 0 or offer <= bid:
            continue
        mid, spread = (bid + offer) / 2, offer - bid
        stop_dist = P["stop_atr"] * row.atr
        if spread > MAX_SPREAD_TO_STOP * stop_dist:
            log(f"{asset}: {direction} signal skipped - spread {spread:.5f} > {MAX_SPREAD_TO_STOP:.0%} of stop")
            continue
        when = as_dt(row["timestamp"]) if "timestamp" in d.columns else now_utc()
        x = ml_features(asset, direction, row.adx, row.er, row.close, row.ema_f, row.atr, spread, stop_dist, when)
        keys = setup_keys(asset, direction, when, row.adx)
        act, mult, pwin, why = LEARNER.advise(x, keys)
        if act == "skip":
            log(f"{asset}: {direction} signal skipped by memory - {why}")
            save_state()
            continue
        margin_used = sum(m.get("margin", 0) for m in STATE["deals"].values())
        size, risk, stop_dist, margin = size_for(MARKETS[asset], mid, stop_dist, equity, margin_used, mult)
        if size is None:
            log(f"{asset}: cannot size inside pot budget - skipped")
            continue
        if heat + risk > equity * MAX_HEAT_PCT:
            log(f"{asset}: portfolio heat cap - skipped")
            continue
        tp_dist = None
        if P.get("tp_r"):
            _, _, _, minpct, tick, _ = rules(MARKETS[asset])
            tp_dist = max(P["tp_r"] * stop_dist, P.get("tp_min_spreads", 0.0) * spread, mid * minpct / 100.0 * 1.2)
            if tick > 0:
                tp_dist = math.ceil(tp_dist / tick - 1e-9) * tick
        if mult < 0.999:
            log(f"{asset}: memory cut size to {mult:.0%} - {why}")
        info = (f"adx={row.adx:.0f} er={row.er:.2f} atr={row.atr:.5f} margin~GBP{margin:.2f} "
                f"tp_dist={tp_dist} pwin={pwin:.2f}")
        ml = {"x": [round(float(v), 6) for v in x], "keys": keys}
        if open_trade(asset, direction, size, stop_dist, risk, info, margin, tp_dist, ml):
            heat += risk
            open_groups.add(CORR_GROUP.get(asset))
            if len(STATE["deals"]) >= MAX_OPEN:
                return


def lock_profits(pos_list):
    if not P.get("lock_on"):
        return
    dirty = False
    for p in pos_list:
        pos, mk = p.get("position", {}), p.get("market", {})
        did = str(pos.get("dealId"))
        meta = STATE["deals"].get(did)
        if meta is None:
            continue
        meta["last_upl"] = sf(pos.get("upl"))
        bid, offer = sf(mk.get("bid")), sf(mk.get("offer"))
        entry, stop, sd = sf(pos.get("level")), sf(pos.get("stopLevel")), meta.get("stop_dist", 0)
        if bid <= 0 or offer <= 0 or entry <= 0 or sd <= 0:
            continue
        dirn = 1 if pos.get("direction") == "BUY" else -1
        px = bid if dirn == 1 else offer
        r_now = dirn * (px - entry) / sd
        if P.get("tp_r"):
            target = max(P["tp_r"] * sd, P.get("tp_min_spreads", 0.0) * (offer - bid))
            if dirn * (px - entry) >= target:
                log(f"{meta['asset']}: TAKE PROFIT {r_now:+.2f}R (~GBP{sf(pos.get('upl')):.2f})")
                close_deal(did)
                continue
        if r_now > sf(meta.get("peak_r"), -9.0):
            meta["peak_r"] = r_now
            dirty = True
        peak = meta["peak_r"]
        if peak >= P["lock2_r"]:
            keep = P["lock2_keep"]
        elif peak >= P["lock1_r"]:
            keep = P["lock1_keep"]
        else:
            continue
        keep = max(keep, P.get("lock_frac", 0.0) * peak)
        if r_now <= keep:
            log(f"{meta['asset']}: PROFIT LOCK exit (peak {peak:+.2f}R, now {r_now:+.2f}R, lock {keep:+.2f}R)")
            close_deal(did)
            continue
        det = MARKETS.get(meta["asset"])
        if det is None:
            continue  # a market since removed from MARKET_SEARCH_TERMS: its broker stop and take-profit stand
        new = entry + dirn * keep * sd
        tick = rules(det)[4]
        if tick > 0:
            new = (math.ceil(new / tick - 1e-9) if dirn == 1 else math.floor(new / tick + 1e-9)) * tick
        mindist = px * rules(det)[3] / 100.0
        if (dirn == 1 and new > bid - mindist) or (dirn == -1 and new < offer + mindist):
            continue
        better = (new > stop + 1e-12) if dirn == 1 else (stop <= 0 or new < stop - 1e-12)
        if better and move_stop(did, new, target_level(pos, meta)):
            # The stop still follows every minute; the log only notes each 0.1R step of the lock.
            if keep >= sf(meta.get("lock_logged"), -9.0) + 0.1:
                meta["lock_logged"] = keep
                log(f"{meta['asset']}: PROFIT LOCK stop -> {new:.5f} locks {keep:+.2f}R "
                    f"(peak {peak:+.2f}R, now {r_now:+.2f}R)")
            dirty = True
    if dirty:
        save_state()


def flatten_for_weekend(pos_list):
    """Close this bot's positions for the weekend. Every close is logged; a market that has already shut is
    reported once (its broker stop stays in place and it is managed again when the market reopens)."""
    epics = {det["instrument"]["epic"] for det in MARKETS.values()}
    for p in pos_list:
        pos, mk = p.get("position", {}), p.get("market", {})
        did = str(pos.get("dealId"))
        meta = STATE["deals"].get(did)
        if meta is None and mk.get("epic") not in epics:
            continue  # not one of ours
        name = (meta or {}).get("asset") or mk.get("instrumentName") or mk.get("epic") or did
        status = str(mk.get("marketStatus") or "").upper()
        if status and status not in TRADEABLE:
            if FLAT_WARNED.get(did) != status:
                FLAT_WARNED[did] = status
                log(f"WEEKEND FLAT: cannot close {name} - market is {status}. It stays open over the weekend "
                    f"with its broker stop at {sf(pos.get('stopLevel')):.5f}.")
            continue
        if close_deal(did):
            FLAT_WARNED.pop(did, None)
            log(f"WEEKEND FLAT: closed {name} {pos.get('direction')} (~GBP{sf(pos.get('upl')):.2f})")
        elif FLAT_WARNED.get(did) != "failed":
            FLAT_WARNED[did] = "failed"
            log(f"WEEKEND FLAT: close of {name} was refused - retrying every couple of minutes")


def closed_bars(df, n):
    """Drop the unfinished hourly bar if the broker sent one. fresh=False when the last finished bar is not
    the previous hour (market just reopened, or a gap) - its signal is old news."""
    hour = pd.Timestamp(n.replace(minute=0, second=0, microsecond=0))
    if len(df) and df["timestamp"].iloc[-1] >= hour:
        df = df.iloc[:-1]
    fresh = bool(len(df)) and df["timestamp"].iloc[-1] >= hour - pd.Timedelta(hours=1)
    return df, fresh


def run_live():
    log(f"TrendBot v5.2 book edition starting (DEMO) - 24/5 session, mistake memory on; Friday last entry "
        f"{SESSION_LAST_ENTRY_FRI_UK[0]:02d}:{SESSION_LAST_ENTRY_FRI_UK[1]:02d}, flat "
        f"{SESSION_FLAT_FRI_UK[0]:02d}:{SESSION_FLAT_FRI_UK[1]:02d} UK time")
    if not (API_KEY and IDENTIFIER and PASSWORD):
        log("missing credentials in .env")
        return
    if not start_session() or not init_markets():
        return
    load_state()
    log(f"memory has {LEARNER.n} closed trades"
        + (f"; refusing {', '.join(LEARNER.blocked_parents())}" if LEARNER.blocked_parents() else "; nothing refused yet"))
    eq0 = account()
    if eq0 is not None and not STATE.get("baseline_v4b"):
        reset_risk_baseline(eq0, "first start: setting the risk baseline")
        STATE["baseline_v4b"] = True
        save_state()
    last_login = time.time()
    while True:
        try:
            if time.time() - last_login > 480:
                if start_session():
                    last_login = time.time()
                else:
                    time.sleep(POLL_SECONDS)
                    continue
            refresh_news()
            prev_dep = (CUR.get("raw") or {}).get("deposit")
            pos_list = positions()
            equity = account()
            if pos_list is None or equity is None:
                time.sleep(POLL_SECONDS)
                continue
            new_dep = (CUR.get("raw") or {}).get("deposit")
            dep_delta = new_dep - prev_dep if (prev_dep is not None and new_dep is not None) else None
            record_closed({str(p["position"].get("dealId")) for p in pos_list}, dep_delta)
            phase = session_phase()
            if phase == "closed":
                if PHASE["last"] != "closed":
                    log("WEEKEND: market week is over - flat until Sunday 22:00 UTC")
                PHASE["last"] = "closed"
                flatten_for_weekend(pos_list)
                time.sleep(120)
                continue
            if PHASE["last"] == "closed":
                FLAT_WARNED.clear()
            PHASE["last"] = phase
            lock_profits(pos_list)
            now = now_utc()
            hour_key = now.strftime("%Y%m%d%H")
            if now.minute >= 1 and LAST_BAR.get("k") != hour_key:
                bars, fresh = {}, {}
                for asset, det in MARKETS.items():
                    df = fetch_history(det["instrument"]["epic"], "HOUR", 400)
                    if df is None:
                        continue
                    df, ok = closed_bars(df, now)
                    if len(df) > P["trend_ema"] + 60:
                        bars[asset] = add_indicators(df)
                        fresh[asset] = ok
                LAST_BAR["k"] = hour_key
                manage(pos_list, bars)
                block = kill_switches(equity)
                news = in_news()
                if block:
                    log(f"entries blocked: {block}")
                elif phase == "winddown":
                    log("entries blocked: Friday wind-down into the weekend flat")
                elif phase != "open":
                    log("entries blocked: outside the 24/5 session")
                elif news:
                    log(f"entries blocked: high-impact news ({news})")
                else:
                    scan_entries(bars, equity, pos_list, fresh)
                mk = sf(STATE.get("mark"), equity)
                if STATE.get("mark") is None:
                    STATE["mark"] = equity
                while equity >= mk * (1 + MARK_STEP):
                    mk *= (1 + MARK_STEP)
                    STATE["mark"] = mk
                    log(f"[+1% MARK] pot passed GBP{mk:.2f} (now GBP{equity:.2f}) - compounding into next trades")
                used = sum(m.get("margin", 0) for m in STATE["deals"].values())
                refused = LEARNER.blocked_parents()
                log(f"pot GBP{equity:.2f} open={len(pos_list)} margin~GBP{used:.2f} ({used / equity:.0%} deployed) "
                    f"day_start={sf(STATE['day_start']):.2f} peak={sf(STATE['peak']):.2f} "
                    f"memory={LEARNER.n} refusing={refused or 'none'} raw={CUR.get('raw')}")
                save_state()
            time.sleep(POLL_SECONDS)
        except KeyboardInterrupt:
            log("stopped")
            break
        except Exception as e:
            log(f"loop error {type(e).__name__}: {e}")
            time.sleep(10)


def run_reset():
    if not start_session():
        return
    load_state()
    eq = account()
    if eq is None:
        log("reset: could not read balance")
        return
    reset_risk_baseline(eq, "manual reset command")


def run_report():
    """Offline summary from the state file: results per market/direction and what the memory holds."""
    load_state()
    closed = STATE.get("closed") or []
    if not closed:
        print("No closed trades in the state file yet.")
        return
    groups = {}
    for c in closed:
        a = c.get("asset", "?")
        groups.setdefault(a, []).append(c)
        if c.get("dir"):
            groups.setdefault(f"{a} {c['dir']}", []).append(c)

    def row(name, cs):
        rs = [sf(c.get("r")) for c in cs]
        gbp = sum(sf(c.get("pnl")) for c in cs)
        wins = sum(r > 0 for r in rs)
        return (f"  {name:18s} n={len(rs):3d}  win={100 * wins / len(rs):3.0f}%  totalR={sum(rs):+6.2f}  "
                f"avgR={sum(rs) / len(rs):+.2f}  GBP{gbp:+8.2f}")

    booked = sum(c.get("src") == "booked" for c in closed)
    print(f"Last {len(closed)} closed trades in {os.path.basename(STATE_PATH)} "
          f"({booked} broker-booked; the rest are 1-minute snapshot estimates, which run a little high)")
    print(row("ALL", closed))
    for k in sorted(groups):
        print(row(k, groups[k]))
    print(f"\nMemory: {LEARNER.n} closes learned (weights decay, so recent trades count most)")
    for k, b in sorted(LEARNER.buckets.items()):
        if k.count("|") == 1 and b["n"] >= 0.5:
            mean = b["sum"] / b["n"]
            tag = "REFUSED" if b["n"] >= 10 and mean < -0.08 else "half size" if 4 <= b["n"] < 10 and mean < -0.05 else ""
            print(f"  {k:18s} weight={b['n']:5.1f}  avgR={mean:+.2f}  {tag}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "backtest":
        run_backtest()
    elif cmd == "reset":
        run_reset()
    elif cmd == "report":
        run_report()
    else:
        run_live()