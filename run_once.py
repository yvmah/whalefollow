#!/usr/bin/env python3
"""
One refresh for GitHub Actions: pull every followed bettor's fills, price and grade them on Kalshi
(same rules as the desktop app), and write docs/state.json for the GitHub Pages dashboard.

Week: Wednesday-to-Tuesday in US Eastern time, unless WF_FROM / WF_TO are set. From Tuesday 8 PM ET on it
switches to the coming week, so the dashboard is always tracking the upcoming slate.
Caches (Kalshi entry prices, kickoff times) live in state/cache.json between runs.
"""
import json, os, sys, time
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import whale_live as wl

ROOT = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(ROOT, "state", "cache.json")
OUT = os.path.join(ROOT, "docs", "state.json")

def week_range(now=None):
    et = (now or datetime.now(timezone.utc)) - timedelta(hours=5)          # Eastern (standard time; close enough for a date)
    if et.weekday() == 1 and et.hour >= 20:                                # Tuesday 8 PM ET: roll to the coming week
        et += timedelta(days=1)
    start = et.date() - timedelta(days=(et.weekday() - 2) % 7)             # back to Wednesday
    return start.isoformat(), (start + timedelta(days=6)).isoformat()

def main():
    frm, to = os.environ.get("WF_FROM") or None, os.environ.get("WF_TO") or None
    if not (frm and to):
        frm, to = week_range()
    eng = wl.Engine(frm, to)
    if os.path.exists(CACHE):
        try:
            c = json.load(open(CACHE))
            eng.starts = {k: int(v) for k, v in c.get("starts", {}).items()}
            eng.price_cache = {tuple(k.split("|")[:2]) + (int(k.split("|")[2]),): v for k, v in c.get("prices", {}).items()}
        except Exception as e:
            print("cache ignored:", e)
    t0 = time.time()
    eng.refresh()
    state = json.loads(eng.snapshot())
    state["source"] = "github-actions"
    state["took_s"] = round(time.time() - t0)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(state, open(OUT, "w"), separators=(",", ":"))
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    json.dump({"starts": eng.starts, "prices": {"|".join(map(str, k)): v for k, v in eng.price_cache.items()}},
              open(CACHE, "w"), separators=(",", ":"))
    n = {s: sum(b["status"].startswith(s) for b in state["bets"]) for s in ("OPEN", "W", "L", "SKIP")}
    print(f"{frm} to {to}: {len(state['bets'])} bets {n}, errors {state['errors']}, {state['took_s']}s")
    if state["status"] != "ok" and not state["bets"]:
        sys.exit(1)

if __name__ == "__main__":
    main()
