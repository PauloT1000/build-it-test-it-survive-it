"""
test_trendbot.py - checks the book edition of TrendBot WITHOUT touching the broker.

It swaps the broker for a pretend one and checks four things from the book:
  1. Sizing: the Chapter 4 example (GBP 1,000, stop 60.34 points) gives size 0.21, risk ~GBP 9.73.
  2. Moving a stop re-sends the take-profit, and falls back to the stop alone if refused (Chapter 7).
  3. The target level is worked out correctly for buys and sells.
  4. A trade only remembers its target if the broker accepted it.
Then it runs the backtester once on made-up prices, just to show it works.
That result is random and means nothing.

Put it in the same folder as TrendBot.py and run:   python test_trendbot.py
It sends no orders and writes no files.
"""
import numpy as np, pandas as pd
import TrendBot as T

T.log = lambda m: print("  LOG:", m)
T.save_state = lambda: None
T.STATE = {"deals": {}, "day": None, "day_start": None, "peak": None, "streak": 0, "pause_until": 0.0, "closed": []}

# 1. Sizing: the Chapter 4 worked example (US 500, stop 60.34 pts, 1 pt = GBP 0.7676 at size 1, GBP 1,000, 1% risk)
T.to_gbp = lambda ccy: 0.7676
det = {"dealingRules": {"minDealSize": {"value": 0.01}, "maxDealSize": {"value": 1000},
                        "minSizeIncrement": {"value": 0.01}, "minStopOrProfitDistance": {"value": 0.0}},
       "instrument": {"tickSize": 0.0, "lotSize": 1, "currency": "USD", "marginFactor": 5, "epic": "US500"}}
size, risk, sd, margin = T.size_for(det, 7398.6, 60.33589, 1000.0)
print("1. size", size, "risk", round(risk, 2)); assert size == 0.21 and abs(risk - 9.73) < 0.01

# 2. move_stop sends the target with the stop, and falls back to the stop alone if refused
class R:
    def __init__(s, code, text=""): s.status_code, s.text = code, text
    def json(s): return {}
sent = []
def put_ok(url, timeout=10, json=None): sent.append(json); return R(200)
T.session.put = put_ok
assert T.move_stop("D1", 7350.0, 7447.0) and sent[-1] == {"guaranteedStop": False, "stopLevel": 7350.0, "profitLevel": 7447.0}
calls = []
def put_refuse_pair(url, timeout=10, json=None):
    calls.append(json); return R(400, "bad target") if "profitLevel" in json else R(200)
T.session.put = put_refuse_pair
assert T.move_stop("D1", 7350.0, 7447.0) and calls[-1] == {"guaranteedStop": False, "stopLevel": 7350.0}
assert T.move_stop("D1", 7350.0) and "profitLevel" not in calls[-1]
print("2. move_stop: target re-sent; falls back to stop alone when refused")

# 3. target_level: broker's own target first, else entry +/- stored distance
assert T.target_level({"limitLevel": 7447.0, "level": 7398.6, "direction": "BUY"}, {"tp_dist": 48.27}) == 7447.0
assert abs(T.target_level({"level": 7398.6, "direction": "BUY"}, {"tp_dist": 48.27}) - 7446.87) < 1e-9
assert abs(T.target_level({"level": 7398.6, "direction": "SELL"}, {"tp_dist": 48.27}) - 7350.33) < 1e-9
assert T.target_level({"level": 7398.6, "direction": "BUY"}, {"tp_dist": None}) is None
print("3. target_level ok")

# 4. open_trade records the target distance only when the broker accepted it
T.MARKETS = {"US 500": det}
T.deal_confirm = lambda ref, timeout_s=8: {"dealStatus": "ACCEPTED", "affectedDeals": [{"dealId": "D9"}]}
T.session.post = lambda url, timeout=12, json=None: R(200)
R.json = lambda s: {"dealReference": "o_1"}
assert T.open_trade("US 500", "BUY", 0.21, 60.34, 9.73, "test", 0.0, 48.27)
assert T.STATE["deals"]["D9"]["tp_dist"] == 48.27
def post_refuse_tp(url, timeout=12, json=None):
    return R(400, "target too close") if "profitDistance" in json else R(200)
T.session.post = post_refuse_tp
T.deal_confirm = lambda ref, timeout_s=8: {"dealStatus": "ACCEPTED", "affectedDeals": [{"dealId": "D10"}]}
assert T.open_trade("US 500", "BUY", 0.21, 60.34, 9.73, "test", 0.0, 48.27)
assert T.STATE["deals"]["D10"]["tp_dist"] is None
print("4. open_trade stores tp_dist only when accepted")

# 5. The backtest simulator still runs on made-up hourly prices
rng = np.random.default_rng(7)
close = 7000 + np.cumsum(rng.normal(0.4, 12, 3000))
df = pd.DataFrame({"timestamp": pd.date_range("2026-01-01", periods=3000, freq="h"),
                   "open": close + rng.normal(0, 3, 3000), "close": close})
df["high"] = df[["open", "close"]].max(axis=1) + abs(rng.normal(0, 6, 3000))
df["low"] = df[["open", "close"]].min(axis=1) - abs(rng.normal(0, 6, 3000))
r = T.simulate(T.add_indicators(df), T.P, 0.8, "US 500")
print("5. backtester ran on made-up prices (random, means nothing):", T.fmt(T.stats(r)))
print("ALL CHECKS PASSED")
