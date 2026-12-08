#!/usr/bin/env python3
"""
Rebuild one past week with the lineup we actually followed that week, and save it to docs/history/<from>.json.
Used for weeks the live tracker never saved (the first week, Nov 25 to Dec 1, ran on the desktop app).

  python backfill.py 2026-11-25 2026-12-01 "justwins,BreakTheBank,..." "tenniz"
  (third arg: bettors counted that week; fourth: watch-only that week; everyone else is left out)
"""
import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import whale_live as wl

frm, to, active, watch = sys.argv[1], sys.argv[2], sys.argv[3].split(","), [x for x in sys.argv[4].split(",") if x]
roster = {}
for n in active + watch:
    cfg = dict(wl.BETTORS[n]); cfg.pop("since", None)
    cfg["watch"] = n in watch
    roster[n] = cfg
wl.BETTORS = roster
eng = wl.Engine(frm, to)
eng.refresh()
st = json.loads(eng.snapshot())
st.update(source="backfill", lineup={"active": active, "watch": watch}, built=int(time.time()))
os.makedirs("docs/history", exist_ok=True)
out = f"docs/history/{frm}.json"
json.dump(st, open(out, "w"), separators=(",", ":"))
n = {s: sum(b["status"].startswith(s) for b in st["bets"]) for s in ("OPEN", "W", "L", "SKIP")}
net = sum(b.get("u_pnl") or 0 for b in st["bets"] if b["status"] in ("W", "L") and not b.get("watch"))
print(f"{out}: {len(st['bets'])} bets {n}, net {net:+.2f}u, errors {st['errors']}")
