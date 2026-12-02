"""
first_contact.py - your bot's first conversation with the broker.

It logs in to Capital.com's DEMO server, picks your demo account, shows your
balance, finds a market, and prints its live prices and last few hourly bars.
Run it with --trade and it also places ONE tiny demo trade with a stop,
checks the trade really exists at the broker, and closes it again.

    python first_contact.py
    python first_contact.py --trade
"""
import math
import os
import sys
import time

import requests
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"), override=True)

API_KEY = os.getenv("CAPITAL_API_KEY")
IDENTIFIER = os.getenv("CAPITAL_IDENTIFIER")
PASSWORD = os.getenv("CAPITAL_PASSWORD")
ACCOUNT_NAME = os.getenv("CAPITAL_ACCOUNT_NAME")

BASE_URL = "https://demo-api-capital.backend-capital.com"   # DEMO only
MARKET = "US 500"
OPEN_STATUSES = {"TRADEABLE", "TRADEABLE_24_HOURS"}

session = requests.Session()


def get(path, **params):
    """Ask the broker for something. Stop with a clear message if it says no."""
    r = session.get(f"{BASE_URL}{path}", params=params, timeout=15)
    if r.status_code != 200:
        sys.exit(f"GET {path} failed ({r.status_code}): {r.text[:200]}")
    return r.json()


def keep_passes(r):
    """Copy the two session passes from a broker reply onto every later request."""
    for name in ("CST", "X-SECURITY-TOKEN"):
        if r.headers.get(name):
            session.headers[name] = r.headers[name]


def log_in():
    """Start a session, then switch to the demo account named in .env."""
    if not all([API_KEY, IDENTIFIER, PASSWORD, ACCOUNT_NAME]):
        sys.exit("Something is missing from .env. Run check_env.py first.")
    session.headers["X-CAP-API-KEY"] = API_KEY
    r = session.post(f"{BASE_URL}/api/v1/session",
                     json={"identifier": IDENTIFIER, "password": PASSWORD},
                     timeout=15)
    if r.status_code != 200:
        sys.exit(f"Login failed ({r.status_code}): {r.text[:200]}")
    keep_passes(r)
    body = r.json()

    accounts = body.get("accounts", [])
    target = next((a for a in accounts
                   if str(a.get("accountName", "")).lower() == ACCOUNT_NAME.lower()), None)
    if target is None:
        names = [a.get("accountName") for a in accounts]
        sys.exit(f"No demo account called '{ACCOUNT_NAME}'. This login has: {names}")
    if target["accountId"] != body.get("currentAccountId"):
        r = session.put(f"{BASE_URL}/api/v1/session",
                        json={"accountId": target["accountId"]}, timeout=15)
        if r.status_code != 200:
            sys.exit(f"Could not switch account ({r.status_code}): {r.text[:200]}")
        keep_passes(r)
    print(f"Logged in. Using demo account '{target['accountName']}'.")
    return target["accountId"]


def show_balance(account_id):
    for a in get("/api/v1/accounts").get("accounts", []):
        if a.get("accountId") == account_id:
            b = a.get("balance", {})
            print(f"Balance {b.get('balance')} {a.get('currency', '')} | "
                  f"available {b.get('available')} | open profit/loss {b.get('profitLoss')}")


def find_market(name):
    """Turn a name like 'US 500' into the broker's code for it (its 'epic')."""
    markets = get("/api/v1/markets", searchTerm=name).get("markets", [])
    if not markets:
        sys.exit(f"No market found for '{name}'.")
    key = name.lower().replace(" ", "")
    best = next((m for m in markets
                 if str(m.get("instrumentName", "")).lower().replace(" ", "") == key),
                markets[0])
    print(f"'{name}' is epic {best['epic']} ({best.get('instrumentName')}).")
    return best["epic"]


def show_market(epic):
    """Live prices and the dealing rules for one market."""
    details = get(f"/api/v1/markets/{epic}")
    snap, rules = details["snapshot"], details["dealingRules"]
    bid, offer = float(snap["bid"]), float(snap["offer"])
    min_size = float(rules["minDealSize"]["value"])
    tick = float(details.get("instrument", {}).get("tickSize") or 0)
    status = str(snap.get("marketStatus", "")).upper()
    print(f"Status {status} | sell {bid} | buy {offer} | "
          f"spread {offer - bid:.5g} | smallest trade {min_size}")
    return offer, min_size, tick, status


def show_hourly_bars(epic, how_many=5):
    """The last few one-hour bars, using sell (bid) prices as TrendBot does."""
    prices = get(f"/api/v1/prices/{epic}", resolution="HOUR", max=how_many).get("prices", [])
    print(f"Last {len(prices)} hourly bars (sell prices):")
    for p in prices:
        when = p.get("snapshotTimeUTC") or p.get("snapshotTime")
        o = p.get("openPrice", {}).get("bid")
        h = p.get("highPrice", {}).get("bid")
        lo = p.get("lowPrice", {}).get("bid")
        c = p.get("closePrice", {}).get("bid")
        print(f"  {when}  open {o}  high {h}  low {lo}  close {c}")


def wait_for_confirm(ref, seconds=8):
    """An order isn't real until the broker confirms it. Ask until it answers."""
    end = time.time() + seconds
    while time.time() < end:
        r = session.get(f"{BASE_URL}/api/v1/confirms/{ref}", timeout=10)
        if r.status_code == 200 and r.json().get("dealStatus"):
            return r.json()
        time.sleep(0.5)
    return None


def test_trade(epic, offer, min_size, tick):
    """Open the smallest possible demo trade with a stop, check it, close it."""
    stop_distance = offer * 0.01                     # a stop 1% away from the price
    if tick > 0:                                     # round up to the market's tick size
        stop_distance = round(math.ceil(stop_distance / tick) * tick, 10)
    print(f"Placing a demo BUY of {min_size} with a stop {stop_distance} away...")
    r = session.post(f"{BASE_URL}/api/v1/positions", timeout=15,
                     json={"epic": epic, "direction": "BUY", "size": min_size,
                           "guaranteedStop": False, "stopDistance": stop_distance})
    if r.status_code != 200:
        sys.exit(f"Order refused ({r.status_code}): {r.text[:200]}")

    confirm = wait_for_confirm(r.json().get("dealReference"))
    if confirm is None:
        sys.exit("No confirmation. Check the platform by hand, and do NOT send the order again.")
    if str(confirm.get("dealStatus")).upper() not in {"ACCEPTED", "OPEN"}:
        sys.exit(f"Order not accepted: {confirm.get('dealStatus')} {confirm.get('reason')}")
    deals = confirm.get("affectedDeals") or []
    deal_id = (deals[0].get("dealId") if deals else None) or confirm.get("dealId")

    # Trust, then check: is the trade really in the account, with its stop?
    for p in get("/api/v1/positions").get("positions", []):
        pos = p.get("position", {})
        if pos.get("dealId") == deal_id:
            print(f"Found at the broker: entry {pos.get('level')}, stop {pos.get('stopLevel')}.")
            break
    else:
        sys.exit(f"Deal {deal_id} was accepted but isn't in your positions. Check by hand.")

    time.sleep(5)
    r = session.delete(f"{BASE_URL}/api/v1/positions/{deal_id}", timeout=15)
    if r.status_code == 200:
        print("Closed the test trade.")
    else:
        print(f"Close failed ({r.status_code}). Close it by hand: {r.text[:200]}")


if __name__ == "__main__":
    if "demo" not in BASE_URL:
        sys.exit("This script only talks to the demo server.")
    account_id = log_in()
    show_balance(account_id)
    epic = find_market(MARKET)
    offer, min_size, tick, status = show_market(epic)
    show_hourly_bars(epic)
    if "--trade" in sys.argv:
        if status not in OPEN_STATUSES:
            sys.exit(f"The market is {status}, so no test trade now. Try when it's open.")
        if input("Type YES to place one tiny demo trade: ").strip().upper() == "YES":
            test_trade(epic, offer, min_size, tick)
        else:
            print("No trade placed.")
