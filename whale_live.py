#!/usr/bin/env python3
"""
Live whale-follow dashboard, priced on Kalshi.

  python3 whale_live.py                       # tracks Dec 2 to Dec 8, opens on http://localhost:8765
  python3 whale_live.py --from 2026-12-09 --to 2026-12-15 --port 8765 --refresh 120

Every REFRESH seconds it pulls each bettor's Polymarket fills, drops anything placed after kickoff (pre-game
only), keeps only his qualifying sport + bet type,
finds the same contract on Kalshi, prices it one minute after the midpoint of his buying, and counts the
bet only if Kalshi was at or below his price or at most MAX_SLIP above it. Settled bets are graded on Kalshi
at Kalshi's price after the taker fee; open bets are marked to Kalshi's current bid. Units = his position /
his median position in that category (cap 3u, ignore under 0.2u). Stdlib only. Read-only.
"""
import argparse, json, math, re, threading, time, unicodedata, urllib.parse, urllib.request, urllib.error
from datetime import datetime, timezone, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

POLY = "https://data-api.polymarket.com/v2"
KAL = "https://api.elections.kalshi.com/trade-api/v2"
MAX_SLIP, MIN_UNITS, MAX_UNITS, HEDGE_SKIP, COPY_LAG_S = 0.03, 0.2, 3.0, 0.25, 60
MIN_BET_UNITS = 0.5     # final size under 0.5u (after half size / bowls): dropped entirely, no bet, no alert (0.3 on Dec 13, 0.5 on Dec 19; applies to past weeks too)

BETTORS = {
    "justwins":           {"u": "0xa2cced8bfae7d645f7f437fb76becf2fcbb70cbc", "rules": [("nfl", "SPREAD", 0, 40386.17)]},
    "BreakTheBank":       {"u": "0xf0318c32136c2db7fec88b84869aee6a1106c80c", "rules": [("nfl", "TOTAL", 0, 71037.0), ("nfl", "ML", 0.45, 227535.96)]},
    "Mikal25":            {"u": "0xe5b70fd855af9258d9463992e4f1ed7987905ee3", "rules": [("nfl", "ML", 0, 30985.57)]},
    "primm":              {"u": "0xd38b71f3e8ed1af71983e5c309eac3dfa9b35029", "rules": [("cfb", "ML", 0, 5504.0)]},
    "Kch-Temp":           {"u": "0x924379a79c64b77ad5816ad362122a5f6228658e", "rules": [("cfb", "ML", 0, 35920.45)]},
    "lightotunnel35":     {"u": "0xeecca68c6ba447d104fe8945aa143344dd858392", "rules": [("cfb", "SPREAD", 0, 8727.0)]},
    "gmpm2":              {"u": "0x67542c3219b37fd1610aad290676ff91cdbfe3bc", "rules": [("cfb", "SPREAD", 0, 4273.0)], "watch": True},
    "beautifulobsession": {"u": "0x0b0e1eb890038cc0f98d26d34842bbe4d1434826", "rules": [("soccer", "ML", 0, 9939.99)]},
    # added Dec 2: NBA spreads, pre-game 60 games 68% this season (no history before it), full size per Yash
    "chongchong37":       {"u": "0x2879ded7fe05df00eddbb2fba412a0d30964411a", "rules": [("nba", "SPREAD", 0, 7175.0)]},
    "Greedo":             {"u": "0x457f2814dac53a0a9951b5c2ea5a9db20896aa1a", "rules": [("nba", "ML", 0, 9300.0)], "watch": True},
    # added Dec 7: NBA spreads 60-45 (+23%) pregame over 5 wks, but sprays 18 niches; high volume so watch to confirm
    # added Dec 7 at full size per Yash: #9 monthly sports PnL, pregame, NHL ML 20-7 and NBA spread 14-9 over ~5 wks
    "0x4924":             {"u": "0x492442eab586f242b53bda933fd5de859c8a3782", "rules": [("nba", "SPREAD", 0, 79924.0), ("nhl", "ML", 0, 94330.0)],
                           "since": 1796690700},   # followed from Dec 7, 7:45 PM ET
    "hi774c":             {"u": "0x21f333307ac6d2e65ac82f014b3dd2b64cbc35e3", "rules": [("nba", "SPREAD", 0, 1275.0)], "scale": 0.75,
                           "since": 1797211719, "until": 1797907827},   # watch Dec 2-13; 3/4 size Dec 13 to Dec 21 review (bets placed before then stay counted)
    "hi774c-watch":       {"u": "0x21f333307ac6d2e65ac82f014b3dd2b64cbc35e3", "rules": [("nba", "SPREAD", 0, 1275.0)], "watch": True,
                           "after": 1797907827},   # back on watch from Dec 21 review (bet list 3-5, -3.64u, CLV -2.4c)
    # added Dec 7 as watch only (screen of NHL/soccer pregame $1k+ bettors)
    "xabidaking":         {"u": "0x3f985e3a68f88e6ed8da1a22e1a5eda81c8e0aa1", "rules": [("soccer", "ML", 0, 4487.0), ("atp", "ML", 0, 2885.0), ("wta", "ML", 0, 2885.0)], "watch": True},   # tennis added Dec 27 screen; tennis median from $100+ rescreen
    # promoted Dec 10 per Yash: half size from now; full size at the Jan 4 rescreen if still positive over ~100 live bets
    "roldy":              {"u": "0x3e04fbc51adb75418129f6ce2091ae633070564d", "rules": [("nhl", "ML", 0, 2880.0)], "scale": 0.5,
                           "since": 1796920890, "until": 1797622415},   # bet list Dec 10 11:41 AM to Dec 18 review (bets he placed before then stay counted)
    "roldy-watch":        {"u": "0x3e04fbc51adb75418129f6ce2091ae633070564d", "rules": [("nhl", "ML", 0, 2880.0)], "watch": True,
                           "after": 1797622415},   # back on watch from Dec 18 review (bet list: 14-20, -2.87u)
    "JAMJAMJAM4":         {"u": "0xe8c4d68aff65b38cac46987b9b65e01eb47d395d", "rules": [("soccer", "ML", 0, 1957.0)], "watch": True},
    "ic4cream-NBA":       {"u": "0x27f738fe203827445690339104aae35b20bc44b0", "rules": [("nba", "ML", 0, 476.0)], "watch": True},    # Dec 13 screen
    "ic4cream-CFB":       {"u": "0x27f738fe203827445690339104aae35b20bc44b0", "rules": [("cfb", "ML", 0, 2301.0)], "watch": True},   # same wallet, tracked separately
    "qinlaoban":          {"u": "0x1aa20e9c2b2a3963dabb3bf8b36b39abbe2030cc", "rules": [("nba", "SPREAD", 0, 3840.0)], "watch": True},   # Dec 13 screen
    "HomeRunHazard":      {"u": "0x5268527977f700f9bf9b6d5cd843859e4e70135d", "rules": [("cbb", "TOTAL", 0, 496.0)], "scale": 0.33,
                           "since": 1797622415},   # watch Dec 13-18 (16-10, +11.28u at the old $283 median); 1/3 size, median fixed to $734 at Dec 18 review
    "MAGATheeStallion":   {"u": "0x2b344112f63e69a2e411b0cb7f200cbc0051176e", "rules": [("cbb", "SPREAD", 0, 3071.0)], "watch": True},   # Dec 13 CBB screen
    "tenniz":             {"u": "0xeae1e3f0da9c9adcdd69c021cd0385d9a6b4a67b", "rules": [("atp", "ML", 0, 13016.81), ("wta", "ML", 0, 13016.81)], "watch": True},
    # Dec 27 tennis screen (Jun-Nov 2026, pregame $500+ buys, graded net of Kalshi fee); watch only, judged on 2027 matches
    "tradecraft":         {"u": "0xde9f7f4e77a1595623ceb58e469f776257ccd43c", "rules": [("atp", "ML", 0, 827.0), ("wta", "ML", 0, 827.0)], "watch": True},   # median from $100+ rescreen (was $1620 at $500+)
    "Venusian":           {"u": "0x2559b5bae55fc693e15896e816aae2761d8eb2e3", "rules": [("nba", "SPREAD", 0, 484.0)], "watch": True},   # Dec 27 all-sports $100+ screen: 141 pregame bets, +23%, z 2.45, both halves positive
    "Kkunn":              {"u": "0xe7870d0e1bfc65a23e3d66caf00ca1b9129e5034", "rules": [("atp", "ML", 0, 4141.0), ("wta", "ML", 0, 4141.0)], "watch": True},
}
SOCCER = {"epl": "KXEPLGAME", "ucl": "KXUCLGAME", "uel": "KXUELGAME", "uecl": "KXUECLGAME", "lal": "KXLALIGAGAME",
          "sea": "KXSERIEAGAME", "bun": "KXBUNDESLIGAGAME", "fl1": "KXLIGUE1GAME", "mls": "KXMLSGAME",
          "ere": "KXEREDIVISIEGAME", "por": "KXLIGAPORTUGALGAME", "tur": "KXSUPERLIGGAME", "efl": "KXEFLCHAMPIONSHIPGAME",
          "elc": "KXEFLCHAMPIONSHIPGAME", "sco": "KXSCOTTISHPREMGAME", "bra": "KXBRASILEIROGAME", "arg": "KXARGPREMDIVGAME",
          "mex": "KXLIGAMXGAME", "facup": "KXFACUPGAME"}
SOC_PREFIX = set(SOCCER) | {"fifwc", "ecs", "unl", "fifa", "wcq", "lib", "sud"}
SER = {"nfl": {"ML": "KXNFLGAME", "SPREAD": "KXNFLSPREAD", "TOTAL": "KXNFLTOTAL"},
       "nba": {"ML": "KXNBAGAME", "SPREAD": "KXNBASPREAD"},
       "cfb": {"ML": "KXNCAAFGAME", "SPREAD": "KXNCAAFSPREAD"}, "nhl": {"ML": "KXNHLGAME"},
       "cbb": {"ML": "KXNCAAMBGAME", "SPREAD": "KXNCAAMBSPREAD", "TOTAL": "KXNCAAMBTOTAL"}, "atp": {"ML": "KXATPMATCH"}, "wta": {"ML": "KXWTAMATCH"}}
NFL = {"Cardinals":"ARI","Falcons":"ATL","Ravens":"BAL","Bills":"BUF","Panthers":"CAR","Bears":"CHI","Bengals":"CIN",
       "Browns":"CLE","Cowboys":"DAL","Broncos":"DEN","Lions":"DET","Packers":"GB","Texans":"HOU","Colts":"IND",
       "Jaguars":"JAC","Chiefs":"KC","Chargers":"LAC","Rams":"LAR","Raiders":"LV","Dolphins":"MIA","Vikings":"MIN",
       "Patriots":"NE","Saints":"NO","Giants":"NYG","Jets":"NYJ","Eagles":"PHI","Steelers":"PIT","Seahawks":"SEA",
       "49ers":"SF","Buccaneers":"TB","Titans":"TEN","Commanders":"WAS"}
NBA = {"Hawks":"ATL","Nets":"BKN","Celtics":"BOS","Hornets":"CHA","Bulls":"CHI","Cavaliers":"CLE","Mavericks":"DAL",
       "Nuggets":"DEN","Pistons":"DET","Warriors":"GSW","Rockets":"HOU","Pacers":"IND","Clippers":"LAC","Lakers":"LAL",
       "Grizzlies":"MEM","Heat":"MIA","Bucks":"MIL","Timberwolves":"MIN","Pelicans":"NOP","Knicks":"NYK","Thunder":"OKC",
       "Magic":"ORL","76ers":"PHI","Suns":"PHX","Trail Blazers":"POR","Kings":"SAC","Spurs":"SAS","Raptors":"TOR",
       "Jazz":"UTA","Wizards":"WAS"}
NHL = {"Ducks":"ANA","Bruins":"BOS","Sabres":"BUF","Flames":"CGY","Hurricanes":"CAR","Blackhawks":"CHI","Avalanche":"COL",
       "Blue Jackets":"CBJ","Stars":"DAL","Red Wings":"DET","Oilers":"EDM","Panthers":"FLA","Kings":"LA","Wild":"MIN",
       "Canadiens":"MTL","Predators":"NSH","Devils":"NJ","Islanders":"NYI","Rangers":"NYR","Senators":"OTT","Flyers":"PHI",
       "Penguins":"PIT","Sharks":"SJ","Kraken":"SEA","Blues":"STL","Lightning":"TB","Maple Leafs":"TOR","Mammoth":"UTA",
       "Utah Hockey Club":"UTA","Canucks":"VAN","Golden Knights":"VGK","Capitals":"WSH","Jets":"WPG"}
ABBR = {"nfl": NFL, "nba": NBA, "nhl": NHL}
# CFB postseason (Dec 7, per Yash): bowl games at half size, College Football Playoff games at full size.
# 2026-27 CFP field (Selection Day Dec 6); a CFP team only plays CFP games from here on.
BOWL_FROM = "2026-12-13"
CFP_TEAMS = {"georgia", "utah", "notre dame", "wake forest", "texas", "tennessee", "miami", "miami fl", "byu",
             "brigham young", "indiana", "texas tech", "iowa", "boise st"}
ALT_FROM_TS = 1796691600   # rule applies to bets placed after Dec 7 8 PM ET, so past skips stay skips
ALT_LINE_MAX = 1.5   # off-line rule (Dec 7, per Yash): if Kalshi lacks his line, take the nearest line within 1.5 pts that is same-or-better for us
MONTHS = {m: i + 1 for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split())}

# ---------------------------------------------------------------- http
def get_json(url, params=None):
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    for i in range(5):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "whale-live/1.0"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(3); continue
            if i == 4 or e.code < 500:
                raise
        except Exception:
            if i == 4:
                raise
        time.sleep(1.5 * (i + 1))

# ---------------------------------------------------------------- matching helpers
def norm(s):
    s = unicodedata.normalize("NFD", s)
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower().replace("&", " and ")
    s = re.sub(r"[.'’()]", "", s)
    s = re.sub(r"\bstate\b", "st", s); s = re.sub(r"\bsaint\b", "st", s)
    s = re.sub(r"\b(fc|afc|cf|sc|ac|cd|sv|ssc|as|us|rc|club|de|calcio)\b", " ", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()

def name_score(a, b):
    a, b = norm(a), norm(b)
    if not a or not b: return 0.0
    if a == b: return 1.0
    if a.startswith(b) or b.startswith(a): return 0.9
    ta, tb = set(a.split()), set(b.split())
    return len(ta & tb) / max(len(ta), len(tb))

def k_date(event_ticker):
    s = event_ticker.split("-")[1][:7]
    return datetime(2000 + int(s[:2]), MONTHS[s[2:5]], int(s[5:7])).date().isoformat()

def near(d1, d2):
    return abs((datetime.fromisoformat(d1) - datetime.fromisoformat(d2)).days) <= 1

def classify(slug, ev):
    m = re.search(r"(\d{4}-\d{2}-\d{2})$", ev or "")
    if not m: return None
    lg = ev.split("-")[0]; sp = "soccer" if lg in SOC_PREFIX else lg
    rest = slug[len(ev):].lstrip("-") if slug.startswith(ev) else "?"
    if rest == "": k = "ML"
    elif re.match(r"^(spread|handicap)", rest): k = "SPREAD"
    elif rest.startswith("total"): k = "TOTAL"
    elif sp == "soccer" and (rest == "draw" or re.fullmatch(r"[a-z0-9]{2,4}", rest)): k = "ML"
    else: k = "OTHER"
    return {"sp": sp, "lg": lg, "k": k, "d": m.group(1)}

def vs(title):
    parts = re.split(r" vs\.? ", re.sub(r":.*$", "", title))
    return [p.strip() for p in parts] if len(parts) == 2 else []

def cfp_game(title):
    m = re.match(r"^Spread:\s*(.+?)\s*\(", title)
    teams = [m.group(1)] if m else vs(title)
    return any(norm(t) in CFP_TEAMS for t in teams)

# ---------------------------------------------------------------- positions
def positions(rows, rules, frm, to):
    P = {}
    for a in rows:
        if a["t"] != "TRADE" or a["s"] != "BUY": continue
        c = classify(a["sl"], a["ev"])
        if not c or c["d"] < frm or c["d"] > to: continue
        rule = next((r for r in rules if r[0] == c["sp"] and r[1] == c["k"]), None)
        if not rule: continue
        g = P.setdefault(a["ev"] + "|" + c["k"], {**c, "ev": a["ev"], "rule": rule, "sides": {}})
        s = g["sides"].setdefault(a["o"], {"cost": 0.0, "fills": [], "mk": {}})
        s["cost"] += a["usd"]; s["fills"].append((a["ts"], a["usd"]))
        m = s["mk"].setdefault(a["cid"], {"cost": 0.0, "sh": 0.0, "title": a["title"], "cid": a["cid"]})
        m["cost"] += a["usd"]; m["sh"] += a["sz"]
    out = []
    for g in P.values():
        sides = sorted(g["sides"].items(), key=lambda kv: -kv[1]["cost"])
        o, s = sides[0]
        hedged = len(sides) > 1 and sides[1][1]["cost"] / s["cost"] >= HEDGE_SKIP
        main = max(s["mk"].values(), key=lambda m: m["cost"])
        if main["sh"] <= 0: continue
        wp = main["cost"] / main["sh"]
        if g["rule"][2] and wp < g["rule"][2]: continue
        fills = sorted(s["fills"]); cum, t_mid = 0.0, fills[0][0]
        for ts, usd in fills:
            cum += usd
            if cum >= s["cost"] / 2: t_mid = ts; break
        out.append({"ev": g["ev"], "lg": g["lg"], "k": g["k"], "sp": g["sp"], "d": g["d"], "side": o,
                    "cost": s["cost"], "hedged": hedged, "title": main["title"], "wp": wp, "t_mid": t_mid,
                    "median": g["rule"][3], "last_fill": fills[-1][0], "cid": main["cid"]})
    return out

# ---------------------------------------------------------------- engine
class Engine:
    def __init__(self, frm, to):
        self.frm, self.to = frm, to
        self.rows = {n: {} for n in BETTORS}           # bettor -> {key: row}
        self.max_ts = {n: 0 for n in BETTORS}
        self.price_cache = {}                          # (ticker, side, t_mid) -> (px, at)
        self.starts = {}                               # condition_id -> kickoff ts
        self.kcache = {}
        self.state = {"status": "starting", "bets": [], "bettors": [], "timeline": [], "updated": None}
        self.lock = threading.Lock()

    # --- data pulls
    def pull(self, name):
        u = BETTORS[name]["u"]
        start = self.max_ts[name] - 900 if self.max_ts[name] else \
            int(datetime.fromisoformat(self.frm).replace(tzinfo=timezone.utc).timestamp()) - 6 * 86400
        cur = None
        while True:
            j = get_json(f"{POLY}/activity", {"user": u, "start": start, "limit": 1000,
                                               "exclude_deposits_withdrawals": "true", "cursor": cur})
            for a in j.get("data") or []:
                if a.get("type") != "TRADE" or not a.get("slug"): continue
                r = {"ts": a["timestamp"], "t": a["type"], "s": a.get("side"), "sl": a["slug"],
                     "ev": a.get("event_slug") or "", "o": a.get("outcome") or "", "usd": float(a.get("usdc_size") or 0),
                     "sz": float(a.get("size") or 0), "cid": a.get("condition_id"), "title": a.get("title") or ""}
                key = (a.get("transaction_hash"), a.get("token_id"), r["sz"], r["s"], r["ts"])
                self.rows[name][key] = r
                self.max_ts[name] = max(self.max_ts[name], r["ts"])
            pg = j.get("pagination") or {}
            cur = pg.get("next_cursor")
            if not pg.get("has_more") or not cur: break

    def drop_live(self, rows):
        """Pre-game only: drop BUY fills at or after kickoff (Polymarket gameStartTime)."""
        def in_range(a):
            c = classify(a["sl"], a["ev"]); return c and self.frm <= c["d"] <= self.to
        need = sorted({a["cid"] for a in rows if a["t"] == "TRADE" and a["s"] == "BUY" and in_range(a)} - set(self.starts))
        for i in range(0, len(need), 20):
            q = "&".join("condition_ids=" + c for c in need[i:i + 20])
            for extra in ("", "&closed=true"):
                try:
                    for m in get_json("https://gamma-api.polymarket.com/markets?limit=50&" + q + extra):
                        s = m.get("gameStartTime") or ((m.get("events") or [{}])[0].get("startTime"))
                        if s:
                            s = s.replace(" ", "T").replace("+00:00", "Z").replace("+00", "Z")
                            self.starts[m["conditionId"]] = int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp())
                except Exception:
                    pass
        return [a for a in rows if not (a["t"] == "TRADE" and a["s"] == "BUY" and a["cid"] in self.starts and a["ts"] >= self.starts[a["cid"]])]

    def kmarkets(self, series):
        if series in self.kcache: return self.kcache[series]
        lo = int(datetime.fromisoformat(self.frm).replace(tzinfo=timezone.utc).timestamp()) - 86400
        hi = int(datetime.fromisoformat(self.to).replace(tzinfo=timezone.utc).timestamp()) + 4 * 86400
        out, cur = [], None
        while True:
            j = get_json(f"{KAL}/markets", {"series_ticker": series, "limit": 1000, "min_close_ts": lo,
                                            "max_close_ts": hi, "cursor": cur})
            out += j.get("markets") or []
            cur = j.get("cursor")
            if not cur: break
        self.kcache[series] = out
        return out

    def match(self, p):
        series = SOCCER.get(p["lg"]) if p["sp"] == "soccer" else SER.get(p["sp"], {}).get(p["k"])
        if not series: return None
        ms = [m for m in self.kmarkets(series) if near(k_date(m["event_ticker"]), p["d"])]
        st = self.starts.get(p["cid"])
        if st:   # closest kickoff first: a team can play back to back, and the two sites date late games differently (Dec 26 fix)
            def _gap(m):
                o = m.get("occurrence_datetime") or m.get("expected_expiration_time")
                try: return abs(datetime.fromisoformat(o.replace("Z", "+00:00")).timestamp() - st) if o else 1e9
                except ValueError: return 1e9
            ms.sort(key=_gap)
        ab = ABBR.get(p["sp"])
        title, side = p["title"], p["side"]
        if p["k"] == "ML" and p["sp"] != "soccer":
            teams = vs(title); opp = next((t for t in teams if t != side), None)
            if ab:
                a, b = ab.get(side), ab.get(opp)
                m = next((m for m in ms if a and m["ticker"].endswith("-" + a) and (not b or b in m["event_ticker"])), None)
                return m and (m, "YES", series)
            best, bs = None, 0.0
            for m in ms:
                s = name_score(side, m.get("yes_sub_title") or "")
                if s <= bs: continue
                ev_ok = not opp or any(x["event_ticker"] == m["event_ticker"] and x is not m and
                                       name_score(opp, x.get("yes_sub_title") or "") >= 0.5 for x in ms)
                if ev_ok: best, bs = m, s
            return (best, "YES", series) if bs >= 0.6 else None
        if p["k"] == "SPREAD":
            mm = re.match(r"^Spread:\s*(.+?)\s*\(-?([\d.]+)\)", title)
            if not mm: return None
            fav, line = mm.group(1), float(mm.group(2))
            cands = [m for m in ms if m.get("floor_strike") is not None and abs(float(m["floor_strike"]) - line) < 1e-9]
            m = None
            if ab:
                m = next((x for x in cands if re.sub(r"\d+$", "", x["ticker"].split("-")[-1]) == ab.get(fav)), None)
            else:
                bs = 0.0
                for x in cands:
                    s = name_score(fav, re.sub(r" wins by.*$", "", x.get("yes_sub_title") or ""))
                    if s > bs: bs, m = s, x
                if bs < 0.6: m = None
            if not m and p.get("t_mid", 0) >= ALT_FROM_TS:   # off-line: nearest same-or-better line for our side
                def is_fav(x):
                    if ab: return re.sub(r"\d+$", "", x["ticker"].split("-")[-1]) == ab.get(fav)
                    return name_score(fav, re.sub(r" wins by.*$", "", x.get("yes_sub_title") or "")) >= 0.6
                alts = [x for x in ms if x.get("floor_strike") is not None and is_fav(x)
                        and 0 < abs(float(x["floor_strike"]) - line) <= ALT_LINE_MAX + 1e-9
                        and (float(x["floor_strike"]) < line if side == fav else float(x["floor_strike"]) > line)]
                if alts:
                    m = min(alts, key=lambda x: abs(float(x["floor_strike"]) - line)); p["kline"] = float(m["floor_strike"])
            return m and (m, "YES" if side == fav else "NO", series)
        if p["k"] == "TOTAL":
            lm = re.search(r"O/U\s*([\d.]+)", title)
            if not lm: return None
            line = float(lm.group(1)); codes = [ab[t] for t in vs(title) if ab and t in ab]
            if not ab:   # no team codes (college): keep only the game whose Kalshi rules name both teams
                tv = vs(title)
                def same_game(x):
                    g = re.search(r" in the (.+?) vs\.? (.+?) (?:men's|women's|college|game)", x.get("rules_primary") or "")
                    return bool(g) and len(tv) == 2 and name_score(tv[0], g.group(1)) >= 0.6 and name_score(tv[1], g.group(2)) >= 0.6
                ms = [x for x in ms if same_game(x)]
                if not ms: return None
                codes = [ms[0]["event_ticker"]]
            m = next((x for x in ms if x.get("floor_strike") is not None and abs(float(x["floor_strike"]) - line) < 1e-9
                      and all(c in x["event_ticker"] for c in codes)), None)
            over = side.lower() == "over"
            if not m and p.get("t_mid", 0) >= ALT_FROM_TS and len(codes) == 2:   # off-line: lower total for an Over, higher for an Under
                alts = [x for x in ms if x.get("floor_strike") is not None and all(c in x["event_ticker"] for c in codes)
                        and 0 < abs(float(x["floor_strike"]) - line) <= ALT_LINE_MAX + 1e-9
                        and (float(x["floor_strike"]) < line if over else float(x["floor_strike"]) > line)]
                if alts:
                    m = min(alts, key=lambda x: abs(float(x["floor_strike"]) - line)); p["kline"] = float(m["floor_strike"])
            return m and (m, "YES" if over else "NO", series)
        if p["sp"] == "soccer":
            yes = "YES" if side.lower() == "yes" else "NO"
            dm = re.match(r"^Will (.+?) vs\.? (.+?) end in a draw", title, re.I)
            if dm:
                evs = []
                for e in {m["event_ticker"] for m in ms}:
                    subs = [m.get("yes_sub_title") or "" for m in ms if m["event_ticker"] == e]
                    if any(name_score(dm.group(1), s) >= 0.6 for s in subs) and any(name_score(dm.group(2), s) >= 0.6 for s in subs):
                        evs.append(e)
                m = next((x for x in ms if evs and x["event_ticker"] == evs[0] and (x.get("yes_sub_title") or "").lower() == "tie"), None)
                return m and (m, yes, series)
            tm = re.match(r"^Will (.+?) win on", title)
            if not tm: return None
            best, bs = None, 0.0
            for m in ms:
                s = name_score(tm.group(1), m.get("yes_sub_title") or "")
                if s > bs: best, bs = m, s
            return (best, yes, series) if bs >= 0.6 else None
        return None

    def kalshi_price(self, series, ticker, side, t):
        key = (ticker, side, t)
        if key in self.price_cache: return self.price_cache[key]
        tt = t + COPY_LAG_S
        j = get_json(f"{KAL}/series/{series}/markets/{ticker}/candlesticks",
                     {"start_ts": tt - 3 * 3600, "end_ts": tt + 600, "period_interval": 1})
        px = None
        for c in j.get("candlesticks") or []:
            try:
                ask = float((c.get("yes_ask") or {}).get("close_dollars"))
            except (TypeError, ValueError): ask = float("nan")
            try:
                bid = float((c.get("yes_bid") or {}).get("close_dollars"))
            except (TypeError, ValueError): bid = float("nan")
            v = ask if side == "YES" else (1 - bid if bid == bid else float("nan"))
            if not (v == v) or v <= 0 or v >= 1: continue
            if c["end_period_ts"] <= tt + 60: px = v
            else:
                if px is None: px = v
                break
        # only cache once the copy minute is in the past (otherwise a later candle could change it)
        if px is not None and time.time() > tt + 120: self.price_cache[key] = px
        if px is None:   # his later fills moved t past the close (market gone): keep the price we first copied at (Dec 26 fix)
            olds = sorted((k[2], v) for k, v in self.price_cache.items() if k[0] == ticker and k[1] == side)
            if olds: px = olds[0][1]
        return px

    # --- one refresh
    def refresh(self):
        self.kcache = {}
        bets, errors = [], []
        for name, cfg in BETTORS.items():
            try:
                self.pull(name)
                rows = self.drop_live(list(self.rows[name].values()))
                rules = cfg["rules"]
                for p in positions(rows, rules, self.frm, self.to):
                    raw = p["cost"] / p["median"]
                    if raw < MIN_UNITS: continue
                    units = round(min(MAX_UNITS, round(raw * 10) / 10) * cfg.get("scale", 1), 2)
                    bowl = p["sp"] == "cfb" and p["d"] >= BOWL_FROM and not cfp_game(p["title"])
                    if bowl: units = round(units / 2, 2)
                    if units < MIN_BET_UNITS - 1e-9: continue
                    if cfg.get("until") and p["t_mid"] >= cfg["until"]: continue   # moved off this entry: later bets go to its watch entry
                    if cfg.get("after") and p["t_mid"] < cfg["after"]: continue    # watch entry only takes bets placed after the move
                    b = {"bettor": name, "watch": bool(cfg.get("watch")), "date": p["d"], "kind": f'{p["sp"].upper()} {p["k"]}',
                         "title": p["title"], "side": p["side"], "cost": round(p["cost"]), "his": round(p["wp"], 4),
                         "units": units, "t": p["t_mid"], "status": None, "kick": self.starts.get(p["cid"])}
                    # a game that had already started (or finished) before we began following him is never counted;
                    # his bets on games still ahead count from the moment we follow him, so they can be copied
                    if (self.starts.get(p["cid"]) or p["t_mid"]) < cfg.get("since", 0):
                        b.update(watch=True, pre=True)
                    if p["hedged"]:
                        b["status"] = "SKIP two-sided"; bets.append(b); continue
                    mk = self.match(p)
                    if not mk:
                        b["status"] = "SKIP no Kalshi market"; bets.append(b); continue
                    m, kside, series = mk
                    b["ticker"], b["kside"] = m["ticker"], kside
                    if bowl: b["note"] = "bowl game: half size"
                    if p.get("kline") is not None: b["kline"] = p["kline"]
                    kp = self.kalshi_price(series, m["ticker"], kside, p["t_mid"])
                    res = (m.get("result") or "").lower()            # how it came out, even if we skip it (BFA may have passed)
                    if res in ("yes", "no"): b["result"] = "W" if res == kside.lower() else "L"
                    if kp is None:
                        b["status"] = "SKIP no Kalshi quote"; bets.append(b); continue
                    b["kalshi"] = round(kp, 4); b["diff_c"] = round((kp - p["wp"]) * 100, 1)
                    if kp > p["wp"] + MAX_SLIP + 1e-9:
                        b["status"] = "SKIP price moved"; bets.append(b); continue
                    res = (m.get("result") or "").lower()
                    if res in ("yes", "no"):
                        win = res == kside.lower(); fee = 0.07 * (1 - kp)
                        b["u_pnl"] = round((units * (1 - kp) / kp if win else -units) - units * fee, 2)
                        b["status"] = "W" if win else "L"
                        ct = m.get("close_time") or m.get("expiration_time")
                        b["settled"] = int(datetime.fromisoformat(ct.replace("Z", "+00:00")).timestamp()) if ct else p["last_fill"]
                    else:
                        def f(x):
                            try: return float(x)
                            except (TypeError, ValueError): return None
                        yb, ya = f(m.get("yes_bid_dollars")), f(m.get("yes_ask_dollars"))
                        mark = yb if kside == "YES" else (1 - ya if ya is not None else None)
                        b["status"] = "OPEN"
                        if mark is not None and 0 < mark < 1:
                            b["mark"] = round(mark, 4); b["u_live"] = round(units * (mark - kp) / kp, 2)
                    bets.append(b)
            except Exception as e:
                errors.append(f"{name}: {e}")
        self.publish(bets, errors)

    def publish(self, bets, errors):
        summ = []
        for name, cfg in BETTORS.items():
            mine = [b for b in bets if b["bettor"] == name]
            g = [b for b in mine if b["status"] in ("W", "L") and not b.get("pre")]
            op = [b for b in mine if b["status"] == "OPEN" and not b.get("pre")]
            risked = sum(b["units"] for b in g); pnl = sum(b["u_pnl"] for b in g)
            summ.append({"bettor": name, "watch": bool(cfg.get("watch")),
                         "tracks": ", ".join(f"{r[0].upper()} {r[1]}" + (f" {int(r[2]*100)}c+" if r[2] else "") for r in cfg["rules"])
                                   + (" · half size" if cfg.get("scale", 1) == 0.5 else (f" · {cfg['scale']}x size" if cfg.get("scale", 1) != 1 else "")),
                         "w": sum(b["status"] == "W" for b in g), "l": sum(b["status"] == "L" for b in g),
                         "risked": round(risked, 1), "pnl": round(pnl, 2), "roi": round(pnl / risked, 4) if risked else None,
                         "open": len(op), "open_units": round(sum(b["units"] for b in op), 1),
                         "live": round(sum(b.get("u_live", 0) for b in op), 2),
                         "skip_moved": sum(b["status"] == "SKIP price moved" for b in mine),
                         "skip_market": sum(b["status"] in ("SKIP no Kalshi market", "SKIP no Kalshi quote") for b in mine),
                         "skip_two": sum(b["status"] == "SKIP two-sided" for b in mine)})
        settled = sorted([b for b in bets if b["status"] in ("W", "L") and not b["watch"]], key=lambda b: b["settled"])
        tl, cum = [], 0.0
        for b in settled:
            cum += b["u_pnl"]
            tl.append({"t": b["settled"], "cum": round(cum, 2), "bettor": b["bettor"], "bet": f'{b["side"]} ({b["title"]})',
                       "u": b["u_pnl"]})
        bets.sort(key=lambda b: (b.get("settled") or b["t"]), reverse=True)
        with self.lock:
            self.state = {"status": "ok" if not errors else "partial", "errors": errors, "from": self.frm, "to": self.to,
                          "updated": int(time.time()), "bets": bets, "bettors": summ, "timeline": tl,
                          "rules": {"max_slip_c": MAX_SLIP * 100, "min_units": MIN_UNITS, "min_bet_units": MIN_BET_UNITS, "max_units": MAX_UNITS,
                                    "copy_lag_s": COPY_LAG_S}}

    def snapshot(self):
        with self.lock:
            return json.dumps(self.state)

def loop(engine, every):
    while True:
        t0 = time.time()
        try:
            engine.refresh()
            print(f"[{datetime.now():%H:%M:%S}] refreshed in {time.time()-t0:.0f}s")
        except Exception as e:
            print(f"refresh failed: {e}")
        time.sleep(max(10, every - (time.time() - t0)))

# ---------------------------------------------------------------- web
def make_handler(engine, page):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            if self.path.startswith("/api/state"):
                body, ctype = engine.snapshot().encode(), "application/json"
            elif self.path in ("/", "/index.html"):
                body, ctype = page.encode(), "text/html; charset=utf-8"
            else:
                self.send_response(404); self.end_headers(); return
            self.send_response(200)
            self.send_header("Content-Type", ctype); self.send_header("Cache-Control", "no-store")
            self.end_headers(); self.wfile.write(body)
    return H

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="frm", default="2026-12-02")
    ap.add_argument("--to", default="2026-12-08")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--refresh", type=int, default=120)
    a = ap.parse_args()
    import os
    page = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard.html"), encoding="utf-8").read()
    eng = Engine(a.frm, a.to)
    threading.Thread(target=loop, args=(eng, a.refresh), daemon=True).start()
    print(f"Whale dashboard on http://localhost:{a.port}  ({a.frm} to {a.to}, refresh every {a.refresh}s). Ctrl+C to stop.")
    ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(eng, page)).serve_forever()

if __name__ == "__main__":
    main()
