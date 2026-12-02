"""
market_scan.py - which markets suit TrendBot? (Chapter 5)
Read-only: it places no trades and changes no settings.

For each market it shows:
  - the spread right now
  - the typical hourly move (ATR, the median of the last 100 hourly candles)
  - the spread as a share of TrendBot's stop (2.5 x ATR). TrendBot skips any trade where
    that's over 8%, and the backtest assumes a spread 1.5 x today's, so:
        OK        passes even at the backtest's 1.5 x spread
        TIGHT     passes live, but the backtest will skip most trades
        TOO WIDE  TrendBot will skip almost every trade, live or tested
Then it runs TrendBot's own backtest on every market in the list.

Run it in the TrendBot folder. Spreads widen outside the main trading hours, so for a
fair picture run it during the UK working day (roughly 09:00 to 16:00):
    python market_scan.py
Everything it prints is also saved to market_scan_results.txt. TrendBot's own log is untouched.

To try other markets, change the CANDIDATES list below. To change the markets TrendBot
trades, edit MARKET_SEARCH_TERMS, ASSET_ORDER (new ones on the end) and CORR_GROUP near the
top of TrendBot.py, then stop it with Ctrl+C and start it again.
"""
import statistics

import TrendBot as T

CANDIDATES = ["US 500", "UK 100", "Natural Gas", "EUR/GBP",
              "Germany 40", "US Tech 100", "Gold", "Silver", "EUR/USD", "GBP/USD"]

OUT = "market_scan_results.txt"


def log(msg):
    line = f"[{T.now_utc():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line)
    with open(OUT, "a", encoding="utf-8") as f:
        f.write(line + "\n")


T.log = log                              # write to our own results file, not TrendBot's ledger
T.MARKET_SEARCH_TERMS = CANDIDATES


def spread_check():
    log("SPREAD CHECK - spread compared with TrendBot's stop (2.5 x the typical hourly move)")
    for asset, det in T.MARKETS.items():
        snap = det.get("snapshot", {})
        spread = max(T.sf(snap.get("offer")) - T.sf(snap.get("bid")), 0.0)
        df = T.fetch_history(det["instrument"]["epic"], "HOUR", 300)
        if df is None or len(df) < 150 or spread <= 0:
            log(f"  {asset:12s} not enough data")
            continue
        atr = statistics.median(T.add_indicators(df)["atr"].dropna().tail(100))
        stop = T.P["stop_atr"] * atr
        share = spread / stop if stop else 1.0
        verdict = "OK" if share * 1.5 <= T.MAX_SPREAD_TO_STOP else ("TIGHT" if share <= T.MAX_SPREAD_TO_STOP else "TOO WIDE")
        log(f"  {asset:12s} spread {spread:<9.5g} hourly move {atr:<9.5g} stop {stop:<9.5g} "
            f"spread = {share:5.1%} of stop  {verdict}")


if __name__ == "__main__":
    log(f"market_scan.py starting - {len(CANDIDATES)} markets, read-only")
    if T.start_session() and T.init_markets():
        spread_check()
        T.run_backtest()
    log("Done. Shortlist markets marked OK whose backtest is positive out-of-sample with most grid cells positive.")
