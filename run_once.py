#!/usr/bin/env python3
"""
One refresh for GitHub Actions: pull every followed bettor's fills, price and grade them on Kalshi
(same rules as the desktop app), and write docs/state.json for the GitHub Pages dashboard.

Week: Wednesday-to-Tuesday in US Eastern time, unless WF_FROM / WF_TO are set. From Tuesday 8 PM ET on it
switches to the coming week, so the dashboard is always tracking the upcoming slate.
Caches (Kalshi entry prices, kickoff times) live in state/cache.json between runs.
"""
import glob, json, math, os, sys, time, urllib.request
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import whale_live as wl

ROOT = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(ROOT, "state", "cache.json")
OUT = os.path.join(ROOT, "docs", "state.json")
NTFY = os.environ.get("NTFY_TOPIC") or "whalefollow-f318bacaefd8"   # phone alerts: subscribe to this topic in the ntfy app
SITE = "https://yvmah.github.io/whalefollow/"

def bet_key(b):
    """One bet per bettor, game and bet type, so a whale adding at a new line (Texas +9.5, then +10.5) is one bet."""
    t = b.get("ticker") or ""
    game = t.split("-")[1] if t.count("-") >= 2 else b.get("title")
    return "|".join(str(x) for x in (b.get("bettor"), b.get("kind"), game, b.get("date")))

UNIT_USD = 5   # 1u = $5 on a $100 bankroll (Dec 8, per Yash)

MIN_BET_USD = 2   # never bet less than $2 (Dec 10, per Yash): Kalshi rounds its fee up to the cent, which bites on $1 bets

def bet_usd(u):
    """Dollars to bet for u units: the unit size, but at least the $2 minimum."""
    return max(u * UNIT_USD, MIN_BET_USD)

def usd(u):
    v = u * UNIT_USD
    return f"${v:,.0f}" if abs(v - round(v)) < 0.005 else f"${v:,.2f}"   # $8, but $2.50 not $2

def stake(u):
    """'1.6u = $8', or '0.2u, bet $2 (minimum)' when the unit math comes out under $2."""
    us = f"{u:.2f}".rstrip("0").rstrip(".")
    return f"{us}u = {usd(u)}" if u * UNIT_USD >= MIN_BET_USD else f"{us}u, bet ${MIN_BET_USD} (minimum)"

def won_usd(b):
    """Dollars won or lost at what you actually bet (the $2 minimum included)."""
    u = b.get("units") or 0
    return (b.get("u_pnl") or 0) / u * bet_usd(u) if u else 0.0

def fmt_line(x):
    return f"{x:g}"

def _opposite(a, b):
    """Same game and bet type, other side. ML: a different team's market on the same side (YES/YES), or the
    same market on the other side. Spread/total: the other team, or Over vs Under, whatever the line."""
    if a.get("ticker") == b.get("ticker"):
        return a.get("kside") != b.get("kside")
    if a["kind"].split()[-1] in ("SPREAD", "TOTAL"):
        return (a.get("side") or "").lower() != (b.get("side") or "").lower()
    return a.get("kside") == b.get("kside")

def apply_netting(bets):
    """Two counted bettors on opposite sides of the same game (any sport): bet only the net. Each bet still
    grades on its own in the model; this only adds net_units and a note for what to actually bet."""
    groups = {}
    for b in bets:                         # start clean so running it twice (past weeks) never doubles a note
        b.pop("net_units", None)
        if b.get("note") and "opposite sides" in b["note"]:
            keep = [x for x in b["note"].split("; ") if not x.startswith("opposite sides")]
            if keep: b["note"] = "; ".join(keep)
            else: b.pop("note")
    for b in bets:
        t = b.get("ticker") or ""
        if b.get("watch") or b.get("pre") or b["status"] not in ("OPEN", "W", "L") or t.count("-") < 2:
            continue
        groups.setdefault((t.rsplit("-", 1)[0], b["kind"].split()[-1]), []).append(b)
    for g in groups.values():
        ref = g[0]
        sides = [(b, -1 if b is not ref and _opposite(ref, b) else 1) for b in g]
        if all(s == 1 for _, s in sides):
            continue
        net = sum(b["units"] * s for b, s in sides)
        win = 1 if net > 0 else -1
        wins = [b for b, s in sides if s == win]
        tot = sum(b["units"] for b in wins)
        size = abs(net) if abs(net) >= wl.MIN_BET_UNITS - 1e-9 else 0.0
        short = lambda x: pick(x).split(" (")[0]
        label = short(wins[0])
        for b, s in sides:
            others = ", ".join(f'{o["bettor"]} {short(o)} {o["units"]:g}u' for o, so in sides if so != s)
            if size == 0:
                b["net_units"], txt = 0.0, f"opposite sides with {others}: net under {wl.MIN_BET_UNITS:g}u, skip both"
            elif s == win:
                b["net_units"] = round(b["units"] / tot * size, 2)
                txt = f"opposite sides with {others}: bet the net, {label} {size:g}u"
            else:
                b["net_units"], txt = 0.0, f"opposite sides with {others}: skip, net is {label} {size:g}u"
            b["note"] = (b["note"] + "; " if b.get("note") else "") + txt
    return bets

def pick(b):
    """The bet as placed on Kalshi. If Kalshi lacked his line, show the Kalshi line and his in brackets."""
    t, side = b.get("title") or "", b.get("side") or ""
    kl = b.get("kline")
    if t.startswith("Spread:"):
        fav, line = t[7:].split("(")[0].strip(), t.split("(")[-1].rstrip(")").lstrip("-")
        his = f" (his {line})" if kl is not None else ""
        line = fmt_line(kl) if kl is not None else line
        return f"{fav} -{line}{his}" if side == fav else f"{side} +{line} vs {fav}{his}"
    if "O/U" in t:
        line = t.split('O/U')[-1].strip()
        his = f", his {line}" if kl is not None else ""
        line = fmt_line(kl) if kl is not None else line
        return f"{side} {line} ({t.split(':')[0]}{his})"
    if t.startswith("Will "):
        team = t[5:].split(" win on")[0].split(" vs")[0]
        return f"{team} to win" if side.lower() == "yes" else f"{team} not to win"
    return f"{side} ML ({t})"

def american(p):
    if p is None or p <= 0 or p >= 1: return "n/a"
    return f"{-round(p / (1 - p) * 100)}" if p >= .5 else f"+{round((1 - p) / p * 100)}"

def bfa_max(mx):
    """The same copy-rule max on BFA: no separate fee there, so the all-in Kalshi cost (price + fee) in American odds."""
    return american(mx + 0.07 * mx * (1 - mx))

def max_price(b):
    """Most you can pay on Kalshi and still follow: his price + 3c, rounded down to a whole cent."""
    return int(round(b["his"] * 100 + 3, 6)) / 100

def push(title, body, tags):
    try:   # JSON publish so team names with accents are fine
        data = json.dumps({"topic": NTFY, "title": title, "message": body, "tags": [tags], "click": SITE}).encode("utf-8")
        req = urllib.request.Request("https://ntfy.sh/", data=data, method="POST", headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=15).read()
    except Exception as e:
        print("ntfy failed:", e)

DROP_ALERT = 0.10   # Dec 28: price 10c+ below his before kickoff usually means news (Duke QB out); alert to check before betting

def flag_drops(prev, state, now=None):
    """Mark counted open bets whose Kalshi price has fallen DROP_ALERT or more below his price before kickoff.
    Grading is unchanged (bets are graded at the alert price); this only drives the check-the-news alert."""
    now = now or time.time()
    old = {bet_key(b): b.get("drop_since") for b in (prev or {}).get("bets", [])}
    for b in state["bets"]:
        b.pop("drop_c", None)
        if b.get("watch") or b["status"] != "OPEN" or (b.get("kick") or 0) <= now:
            if old.get(bet_key(b)): b["drop_since"] = old[bet_key(b)]
            continue
        px = b.get("mark") if b.get("mark") is not None else b.get("kalshi")
        if px is not None and b["his"] - px >= DROP_ALERT - 1e-9:
            b["drop_c"] = round((b["his"] - px) * 100, 1)
            b["drop_since"] = old.get(bet_key(b)) or int(now)
        elif old.get(bet_key(b)):
            b["drop_since"] = old[bet_key(b)]

def notify(prev, state):
    """Phone alerts for bets that are new or newly settled since the last run (same week only)."""
    if not NTFY or not prev or (prev.get("from"), prev.get("to")) != (state.get("from"), state.get("to")):
        return 0
    # only bets that were already counted: a bettor moving from watch to the bet list alerts his open bets as new
    old = {bet_key(b): b["status"] for b in prev.get("bets", []) if not b.get("watch")}
    old_bet = {bet_key(b): b for b in prev.get("bets", []) if not b.get("watch")}
    old_drop = {bet_key(b): b.get("drop_since") for b in prev.get("bets", [])}
    week = sum(b.get("u_pnl") or 0 for b in state["bets"] if b["status"] in ("W", "L") and not b.get("watch"))
    week_usd = sum(won_usd(b) for b in state["bets"] if b["status"] in ("W", "L") and not b.get("watch"))
    sent = 0
    for b in state["bets"]:
        if b.get("watch") or b["status"].startswith("SKIP"):
            continue
        k, was = bet_key(b), old.get(bet_key(b))
        if b["status"] == "OPEN" and b.get("drop_c") and not old_drop.get(k):
            px = b["his"] - b["drop_c"] / 100
            push(f"Check news first: {pick(b)}", f"{b['bettor']} · {b['kind']} · {stake(b.get('net_units') if b.get('net_units') is not None else b['units'])}\n"
                 f"Kalshi is now {round(px * 100)}c, {b['drop_c']:g}c below his {round(b['his'] * 100, 1)}c. A drop this big before the game usually means news he didn't have "
                 f"(injury, QB out, opt-outs). If there's real news, skip it. If there's none, it's a better price than he got.", "warning")
            sent += 1
        if b["status"] == "OPEN" and was is None and b.get("net_units") is not None:
            mx = max_price(b)
            push(f"New bet (opposite sides): {pick(b)}", f"{b['bettor']} · {b['kind']} · {b['units']:g}u\n"
                 f"{b['note']}\n"
                 f"Haven't bet either side yet? Bet only the net"
                 f"{' (' + stake(b['net_units']) + ' on this side)' if b['net_units'] else ', not this one'}.\n"
                 f"Already bet the other side? Betting this too ends up the same as the net, just more fees.\n"
                 f"Bet on Kalshi up to {round(mx * 100)}c ({american(mx)}), or BFA at {bfa_max(mx)} or better (same line or better). His price {round(b['his'] * 100, 1)}c", "scales")
            sent += 1
        elif b["status"] == "OPEN" and was is None:
            mx = max_price(b)
            push(f"New bet: {pick(b)}", f"{b['bettor']} · {b['kind']} · {stake(b['units'])}"
                 f"{' (' + b['note'] + ')' if b.get('note') else ''}\n"
                 f"Bet on Kalshi up to {round(mx * 100)}c ({american(mx)}). Skip above that.\n"
                 f"Or BFA at {bfa_max(mx)} or better, at this line or a better one.\n"
                 f"His price {round(b['his'] * 100, 1)}c · Kalshi was {round((b.get('kalshi') or 0) * 100)}c", "whale")
            sent += 1
        elif b["status"] == "OPEN" and was == "OPEN" and (old_bet[k].get("title"), old_bet[k].get("side")) != (b.get("title"), b.get("side")):
            mx = max_price(b)
            push(f"Updated: {pick(b)}", f"{b['bettor']} moved his {b['kind']} bet to this line, now {stake(b['units'])} total.\n"
                 f"Bet on Kalshi up to {round(mx * 100)}c ({american(mx)}). Skip above that.\n"
                 f"Or BFA at {bfa_max(mx)} or better, at this line or a better one.\n"
                 f"Was: {pick(old_bet[k])}. If you already bet that, you don't need both.", "arrows_counterclockwise")
            sent += 1
        elif b["status"] in ("W", "L") and was not in ("W", "L"):
            u = b.get("u_pnl") or 0
            push(f"{'Won' if b['status'] == 'W' else 'Lost'} {u:+.2f}u: {pick(b)}",
                 f"{b['bettor']} · {b['units']:.1f}u (${bet_usd(b['units']):,.2f} bet) at Kalshi {american(b.get('kalshi'))}\n"
                 f"{won_usd(b):+,.2f} dollars · Week so far: {week:+.2f}u ({week_usd:+,.2f} dollars)",
                 "white_check_mark" if b["status"] == "W" else "x")
            sent += 1
    return sent

def week_range(now=None):
    et = (now or datetime.now(timezone.utc)) - timedelta(hours=5)          # Eastern (standard time; close enough for a date)
    if et.weekday() == 1 and et.hour >= 20:                                # Tuesday 8 PM ET: roll to the coming week
        et += timedelta(days=1)
    start = et.date() - timedelta(days=(et.weekday() - 2) % 7)             # back to Wednesday
    return start.isoformat(), (start + timedelta(days=6)).isoformat()

HIST = os.path.join(ROOT, "docs", "history")

def prune_small(st):
    """Drop bets under wl.MIN_BET_UNITS from a saved week and fix its summaries. Returns True if anything changed."""
    small = lambda b: (b.get("units") or 0) < wl.MIN_BET_UNITS - 1e-9
    gone = [b for b in st.get("bets", []) if small(b)]
    if not gone:
        return False
    st["bets"] = [b for b in st["bets"] if not small(b)]
    for s in st.get("bettors", []):
        mine = [b for b in gone if b["bettor"] == s["bettor"]]
        g = [b for b in mine if b["status"] in ("W", "L") and not b.get("pre")]
        op = [b for b in mine if b["status"] == "OPEN" and not b.get("pre")]
        s["w"] -= sum(b["status"] == "W" for b in g); s["l"] -= sum(b["status"] == "L" for b in g)
        s["risked"] = round(s["risked"] - sum(b["units"] for b in g), 1)
        s["pnl"] = round(s["pnl"] - sum(b.get("u_pnl") or 0 for b in g), 2)
        s["roi"] = round(s["pnl"] / s["risked"], 4) if s["risked"] > 1e-9 else None
        s["open"] -= len(op); s["open_units"] = round(s["open_units"] - sum(b["units"] for b in op), 1)
        s["live"] = round(s.get("live", 0) - sum(b.get("u_live", 0) for b in op), 2)
        for key, test in (("skip_moved", lambda x: x == "SKIP price moved"),
                          ("skip_market", lambda x: x in ("SKIP no Kalshi market", "SKIP no Kalshi quote")),
                          ("skip_two", lambda x: x == "SKIP two-sided")):
            if key in s:
                s[key] -= sum(test(b["status"]) for b in mine)
    settled = sorted([b for b in st["bets"] if b["status"] in ("W", "L") and not b.get("watch")], key=lambda b: b.get("settled") or 0)
    tl, cum = [], 0.0
    for b in settled:
        cum += b.get("u_pnl") or 0
        tl.append({"t": b.get("settled"), "cum": round(cum, 2), "bettor": b["bettor"], "bet": f'{b["side"]} ({b["title"]})', "u": b.get("u_pnl")})
    st["timeline"] = tl
    return True

# Dec 18 median check: each bettor's median reset to his last 45 days of pregame bets. Past weeks are resized to
# the new medians once (old median -> new), so every week is on the same footing. HomeRunHazard was tracked at $283.
MEDIAN_FIX = {("BreakTheBank", "NFL TOTAL"): (14817.41, 71037.0), ("lightotunnel35", "CFB SPREAD"): (4907.25, 8727.0),
              ("primm", "CFB ML"): (3976.74, 5504.0), ("0x2c33", "SOCCER ML"): (3617.0, 6224.0),
              ("hi774c", "NBA SPREAD"): (1878.0, 1275.0), ("chongchong37", "NBA SPREAD"): (10000.0, 7175.0),
              ("gmpm2", "CFB SPREAD"): (5397.4, 4273.0), ("HomeRunHazard", "CBB TOTAL"): (283.0, 496.0)}
# Dec 19 recheck (watch list): 0x2c33, JAMJAMJAM4 and xabidaking reset to their recent medians.
MEDIAN_FIXES = {2: MEDIAN_FIX, 3: {("0x2c33", "SOCCER ML"): (6224.0, 9206.0), ("JAMJAMJAM4", "SOCCER ML"): (1462.0, 1957.0),
                                   ("xabidaking", "SOCCER ML"): (3045.0, 4487.0)}}
MEDIANS_V = 3
_SIZES = (1.0, 0.75, 0.5, 0.375, 0.33, 0.25, 0.165)

def resize_week(st):
    """Resize a saved week to the current medians, drop what falls under the floor, and rebuild its summaries."""
    v = st.get("medians_v", 1)
    if v >= MEDIANS_V:
        return False
    fixes = {}                                # chain every fix newer than this week's (oldest median -> newest)
    for ver in sorted(MEDIAN_FIXES):
        if ver > v:
            for key, (old, new) in MEDIAN_FIXES[ver].items():
                fixes[key] = (fixes[key][0] if key in fixes else old, new)
    keep = []
    for b in st.get("bets", []):
        fix = fixes.get((b["bettor"], b["kind"]))
        if fix and b.get("cost"):
            old, new = fix
            was = min(wl.MAX_UNITS, round(b["cost"] / old * 10) / 10) or b["units"]
            mult = min(_SIZES, key=lambda s: abs(s - b["units"] / was))      # his size (half, 3/4, bowl) at the time
            raw = b["cost"] / new
            if raw < wl.MIN_UNITS:
                continue
            u = round(min(wl.MAX_UNITS, round(raw * 10) / 10) * mult, 2)
            if u < wl.MIN_BET_UNITS - 1e-9:
                continue
            if b["status"] in ("W", "L") and b.get("kalshi"):
                kp = b["kalshi"]
                b["u_pnl"] = round((u * (1 - kp) / kp if b["status"] == "W" else -u) - u * 0.07 * (1 - kp), 2)
            b["units"] = u
        keep.append(b)
    st["bets"] = keep
    rebuild_week(st)
    return True

def rebuild_week(st):
    """Recompute a saved week's per-bettor summaries and timeline from its bets, and stamp the median version."""
    keep = st["bets"]
    for s in st.get("bettors", []):
        mine = [b for b in keep if b["bettor"] == s["bettor"]]
        g = [b for b in mine if b["status"] in ("W", "L") and not b.get("pre")]
        op = [b for b in mine if b["status"] == "OPEN" and not b.get("pre")]
        s["w"] = sum(b["status"] == "W" for b in g); s["l"] = sum(b["status"] == "L" for b in g)
        s["risked"] = round(sum(b["units"] for b in g), 1); s["pnl"] = round(sum(b["u_pnl"] or 0 for b in g), 2)
        s["roi"] = round(s["pnl"] / s["risked"], 4) if s["risked"] else None
        s["open"] = len(op); s["open_units"] = round(sum(b["units"] for b in op), 1)
        s["skip_moved"] = sum(b["status"] == "SKIP price moved" for b in mine)
        s["skip_market"] = sum(b["status"] in ("SKIP no Kalshi market", "SKIP no Kalshi quote") for b in mine)
        s["skip_two"] = sum(b["status"] == "SKIP two-sided" for b in mine)
    settled = sorted([b for b in keep if b["status"] in ("W", "L") and not b.get("watch")], key=lambda b: b.get("settled") or 0)
    tl, cum = [], 0.0
    for b in settled:
        cum += b.get("u_pnl") or 0
        tl.append({"t": b.get("settled"), "cum": round(cum, 2), "bettor": b["bettor"], "bet": f'{b["side"]} ({b["title"]})', "u": b.get("u_pnl")})
    st["timeline"] = tl
    st["medians_v"] = MEDIANS_V

# ---- closing line value and limit-order check (Dec 19) -----------------------------------------------
# For every bet once its game starts: the Kalshi price for our side at kickoff (close_c), how far it moved from the
# price we'd have paid (clv_c, + = market moved our way), and whether a resting buy at his price (lim_c) would have
# been reached between our alert and kickoff (lim_hit: our side's ask dipped to lim_c or lower). Kalshi 1-minute
# candles (hourly when the bet was placed more than 3 days out). Results are cached in state/cache.json.
CLV = {}
_clv_budget = [80]

def _clv_one(b):
    tk, kick, t = b.get("ticker"), b.get("kick"), b.get("t")
    if not (tk and kick and t and b.get("his")) or kick > time.time():
        return None
    t0, t1 = int(t + wl.COPY_LAG_S), int(kick)
    if t1 <= t0:
        return {"clv_na": True}
    per = 1 if t1 - t0 <= 3 * 86400 else 60
    j = wl.get_json(f"{wl.KAL}/series/{tk.split('-')[0]}/markets/{tk}/candlesticks",
                    {"start_ts": t0, "end_ts": t1, "period_interval": per})
    def g(c, side, f):
        try: return float((c.get(side) or {}).get(f))
        except (TypeError, ValueError): return None
    low = close = None
    for c in j.get("candlesticks") or []:
        if (c.get("end_period_ts") or 0) > t1 + per * 60:
            continue
        if b.get("kside", "YES") == "YES":
            lo, cl = g(c, "yes_ask", "low_dollars"), g(c, "yes_ask", "close_dollars")
        else:
            hb, cb = g(c, "yes_bid", "high_dollars"), g(c, "yes_bid", "close_dollars")
            lo, cl = (1 - hb if hb else None), (1 - cb if cb else None)
        if lo is not None and 0 < lo < 1: low = lo if low is None else min(low, lo)
        if cl is not None and 0 < cl < 1: close = cl
    if close is None:
        return {"clv_na": True}
    lim = math.floor(b["his"] * 100 + 1e-9) / 100
    return {"close_c": round(close * 100, 1), "clv_c": round((close - (b.get("kalshi") or b["his"])) * 100, 1),
            "lim_c": round(lim * 100), "low_c": round(low * 100, 1) if low is not None else None,
            "lim_hit": bool(low is not None and low <= lim + 1e-9)}

def add_clv(st):
    """Fill closing-line / limit fields on a week's bets and add per-bettor averages. Returns True if anything changed."""
    changed = False
    for b in st.get("bets", []):
        if b.get("pre") or b["status"] not in ("OPEN", "W", "L"):
            continue
        k = bet_key(b)
        if k not in CLV and _clv_budget[0] > 0 and (b.get("kick") or 1e12) < time.time():
            _clv_budget[0] -= 1
            try:
                r = _clv_one(b)
            except Exception as e:
                print("clv failed", b.get("ticker"), e); r = None
            if r is not None:
                CLV[k] = r
        if k in CLV:
            r = dict(CLV[k])
            if "lim_c" in r and b.get("kalshi"):     # a buy at his price is only a resting (maker) order if Kalshi was above it
                r["lim_hit"] = None if round(b["kalshi"] * 100) <= r["lim_c"] else bool(r.get("low_c") is not None and r["low_c"] <= r["lim_c"])
            if any(b.get(f) != v for f, v in r.items()):
                b.update(r); changed = True
    for s in st.get("bettors", []):
        xs = [b for b in st.get("bets", []) if b["bettor"] == s["bettor"] and "clv_c" in b and not b.get("pre")]
        new = {"clv": round(sum(b["clv_c"] for b in xs) / len(xs), 2) if xs else None, "clv_n": len(xs),
               "lim_rate": (round(sum(bool(b["lim_hit"]) for b in ls) / len(ls), 3) if (ls := [b for b in xs if b.get("lim_hit") is not None]) else None)}
        if any(s.get(f) != v for f, v in new.items()):
            s.update(new); changed = True
    return changed

def prune_history():
    """Past weeks follow the same 0.3u floor as new bets (backtest week included)."""
    changed = False
    for f in sorted(glob.glob(os.path.join(HIST, "*.json"))):
        try:
            st = json.load(open(f))
        except Exception:
            continue
        before = json.dumps(st["bets"], sort_keys=True)
        resized = resize_week(st)
        prune_small(st)
        apply_netting(st["bets"])            # past weeks show the opposite-sides netting too (Dec 13)
        clv_new = add_clv(st)
        if resized or clv_new or json.dumps(st["bets"], sort_keys=True) != before:
            json.dump(st, open(f, "w"), separators=(",", ":"))
            print("updated past week", os.path.basename(f))
            changed = True
    return changed

# Dec 30: finish_last_week saved fresh snapshots without medians_v, so prune_history re-applied every median fix to bets
# already sized at current medians, shrinking or dropping them (and re-sending Won alerts each run). Restore both weeks
# from their last snapshot before the double resize, grade anything still open from Kalshi, then stamp them.
REPAIRS = {"2026-12-16": "c6b44cf6d37c872f21a3013f3aa4013603535210",
           "2026-12-23": "0c6ccc37ce856507e4c37bf9e6a550e767bee75d"}

def repair_weeks():
    changed = False
    for wk, sha in REPAIRS.items():
        path = os.path.join(HIST, f"{wk}.json")
        try:
            if json.load(open(path)).get("repaired") == "dec30":
                continue
            st = json.loads(urllib.request.urlopen(
                f"https://raw.githubusercontent.com/yvmah/whalefollow/{sha}/docs/history/{wk}.json", timeout=30).read())
        except Exception as e:
            print("repair skipped", wk, e)
            continue
        for b in st["bets"]:
            if b["status"] != "OPEN" or not b.get("ticker") or not b.get("kalshi"):
                continue
            try:
                m = wl.get_json(f"{wl.KAL}/markets/{b['ticker']}")["market"]
            except Exception as e:
                print("repair: no market", b["ticker"], e)
                continue
            res = (m.get("result") or "").lower()
            if res not in ("yes", "no"):
                continue
            kp, u, win = b["kalshi"], b["units"], res == b["kside"].lower()
            b["u_pnl"] = round((u * (1 - kp) / kp if win else -u) - u * 0.07 * (1 - kp), 2)
            b["status"] = "W" if win else "L"
            ct = m.get("close_time") or m.get("expiration_time")
            b["settled"] = int(datetime.fromisoformat(ct.replace("Z", "+00:00")).timestamp()) if ct else b.get("kick")
        prune_small(st)
        apply_netting(st["bets"])
        rebuild_week(st)
        st["repaired"] = "dec30"
        json.dump(st, open(path, "w"), separators=(",", ":"))
        print("repaired", wk, len(st["bets"]), "bets")
        changed = True
    return changed

def finish_last_week(frm, starts, prices):
    """The week rolls at Tuesday 8 PM ET, before Tuesday's late games end. Keep grading the week that just
    finished until nothing is open (or 3 days pass), saving it to docs/history/<from>.json and sending the
    Won/Lost alerts for it. Returns True when that file changed."""
    pf = (datetime.fromisoformat(frm) - timedelta(days=7)).date().isoformat()
    pt = (datetime.fromisoformat(frm) - timedelta(days=1)).date().isoformat()
    path = os.path.join(HIST, f"{pf}.json")
    old = None
    if os.path.exists(path):
        try:
            old = json.load(open(path))
        except Exception:
            old = None
    if old is not None and old.get("source") == "backfill":
        return False                                        # a rebuilt past week (backtest): leave it alone
    still_open = old is None or any(b["status"] == "OPEN" for b in old.get("bets", []))
    too_late = datetime.now(timezone.utc).date() > (datetime.fromisoformat(pt) + timedelta(days=3)).date()
    if not still_open or (too_late and old is not None):
        return False
    eng = wl.Engine(pf, pt)
    eng.starts, eng.price_cache = starts, prices            # shared caches: only new prices get fetched
    eng.refresh()
    st = json.loads(eng.snapshot())
    apply_netting(st["bets"])
    st.update(source="final-week", built=int(time.time()), medians_v=MEDIANS_V)   # already at current medians (Dec 30 fix)
    print("last week:", sum(b["status"] == "OPEN" for b in st["bets"]), "still open; alerts sent:", notify(old, st))
    os.makedirs(HIST, exist_ok=True)
    json.dump(st, open(path, "w"), separators=(",", ":"))
    sig = lambda x: sorted((bet_key(b), b["status"]) for b in (x or {}).get("bets", []))
    return old is None or sig(old) != sig(st)                # publish right away only when a result changed

def last_week(frm):
    pf = (datetime.fromisoformat(frm) - timedelta(days=7)).date().isoformat()
    path = os.path.join(HIST, f"{pf}.json")
    if datetime.now(timezone.utc).date() > (datetime.fromisoformat(frm) + timedelta(days=3)).date() or not os.path.exists(path):
        return None
    try:
        h = json.load(open(path))
    except Exception:
        return None
    if h.get("source") == "backfill":
        return None
    return {"from": h.get("from"), "to": h.get("to"), "bets": h.get("bets", [])}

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
    try:
        CLV.update(json.load(open(CACHE)).get("clv", {}))
    except Exception:
        pass
    prev = None
    try:
        prev = json.load(open(OUT))
    except Exception:
        pass
    t0 = time.time()
    try:
        last_changed = repair_weeks()
        last_changed = prune_history() or last_changed
        last_changed = finish_last_week(frm, eng.starts, eng.price_cache) or last_changed
    except Exception as e:
        last_changed = False
        print("last week grading failed:", e)
    eng.refresh()
    state = json.loads(eng.snapshot())
    apply_netting(state["bets"])
    add_clv(state)
    flag_drops(prev, state)
    state["source"] = "github-actions"
    state["medians_v"] = MEDIANS_V
    lw = last_week(frm)
    if lw:
        state["last_week"] = lw          # last week's final results ride along for 3 days (Fairline settles from it)
    state["took_s"] = round(time.time() - t0)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(state, open(OUT, "w"), separators=(",", ":"))
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    json.dump({"starts": eng.starts, "prices": {"|".join(map(str, k)): v for k, v in eng.price_cache.items()}, "clv": CLV},
              open(CACHE, "w"), separators=(",", ":"))
    print("alerts sent:", notify(prev, state))
    sig = lambda s: sorted((bet_key(b), b["status"], b.get("units"), bool(b.get("watch"))) for b in (s or {}).get("bets", []))   # watch->counted publishes now
    if last_changed or not prev or sig(prev) != sig(state) or (prev.get("from"), prev.get("to")) != (state["from"], state["to"]):
        open(os.path.join(ROOT, "state", "changed"), "w").write("1")   # tells the workflow to publish now
    n = {s: sum(b["status"].startswith(s) for b in state["bets"]) for s in ("OPEN", "W", "L", "SKIP")}
    print(f"{frm} to {to}: {len(state['bets'])} bets {n}, errors {state['errors']}, {state['took_s']}s")
    if state["status"] != "ok" and not state["bets"]:
        sys.exit(1)

if __name__ == "__main__":
    main()
