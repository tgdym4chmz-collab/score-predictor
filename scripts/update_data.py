#!/usr/bin/env python3
"""Fetch the data the Score Predictor page reads, and save it in data/.

Runs inside a GitHub Action on a timetable. Uses only Python's standard library.

  data/odds.json      Premier League and FA Cup odds from The Odds API (median of UK bookmakers)
  data/injuries.json  Injury, doubt and suspension flags from the public Fantasy Premier League feed
  data/results.json   Final scores: Premier League from Fantasy Premier League (free),
                      FA Cup from The Odds API (only on days just after FA Cup games)

The Odds API key comes from the ODDS_API_KEY secret and is never written anywhere.

Credit rules (The Odds API charges per request):
  * The "events" list is free, so we check it first and only ask for odds when a
    competition has games in the next few days.
  * An odds request for one competition costs 2 credits (2 markets x 1 region).
  * An FA Cup scores request costs 2 credits, and is only made when an FA Cup game we
    have odds for finished in the last 3 days and we don't have its score yet.
  * Nothing more is spent once this month's usage reaches CREDIT_LIMIT.

Each part runs on its own: if one source is down, the others still update.
"""
import json
import os
import statistics
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

ODDS_API = os.environ.get("ODDS_API_BASE", "https://api.the-odds-api.com")  # override only for local testing
FPL_API = os.environ.get("FPL_BASE", "https://fantasy.premierleague.com")   # override only for local testing
KEY = os.environ.get("ODDS_API_KEY", "").strip()
DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")

SPORTS = {"soccer_epl": "Premier League", "soccer_fa_cup": "FA Cup"}
DAYS_AHEAD = 8        # how far ahead we look for games
KEEP_DAYS = 4         # keep odds of games that have kicked off this long (needed for results matching)
COST = 2              # credits per odds or scores request
CREDIT_LIMIT = 360    # stop well below 400
MAX_PLAYERS = 6       # injury flags shown per team
MIN_MINUTES = 270     # only flag players who have actually been playing this season

NOW = datetime.now(timezone.utc)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def fetch(url, params=None):
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; score-predictor-action)",
        "Accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r), r.headers


def read(name, default):
    try:
        with open(os.path.join(DATA, name)) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write(name, obj):
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, name), "w") as f:
        json.dump(obj, f, indent=1, ensure_ascii=False)
        f.write("\n")


def median_or_none(values):
    values = [v for v in values if isinstance(v, (int, float)) and v > 1]
    return round(statistics.median(values), 3) if values else None


# ---------------------------------------------------------------- The Odds API
class Credits:
    def __init__(self, saved):
        month = NOW.strftime("%Y-%m")
        self.used = saved.get("used", 0) if saved.get("month") == month else 0
        self.month = month

    def note(self, headers, spent=0):
        try:
            self.used = int(float(headers.get("x-requests-used")))
        except (TypeError, ValueError):
            self.used += spent

    def can_spend(self):
        return self.used + COST <= CREDIT_LIMIT

    def as_dict(self):
        return {"month": self.month, "used": self.used, "limit": CREDIT_LIMIT}


def odds_get(path, credits, spent, **params):
    params["apiKey"] = KEY
    data, headers = fetch(f"{ODDS_API}{path}", params)
    credits.note(headers, spent)
    return data


def summarise(event, comp):
    """Turn one event's bookmaker list into median prices."""
    home, away = event["home_team"], event["away_team"]
    h, d, a, over, under = [], [], [], [], []
    books = 0
    for bk in event.get("bookmakers", []):
        counted = False
        for m in bk.get("markets", []):
            if m.get("key") == "h2h":
                prices = {o.get("name"): o.get("price") for o in m.get("outcomes", [])}
                if home in prices and away in prices and "Draw" in prices:
                    h.append(prices[home]); d.append(prices["Draw"]); a.append(prices[away])
                    counted = True
            elif m.get("key") == "totals":
                for o in m.get("outcomes", []):
                    if o.get("point") == 2.5:
                        (over if o.get("name") == "Over" else under).append(o.get("price"))
        books += counted
    return {
        "id": event["id"], "comp": comp, "kickoff": event["commence_time"],
        "home": home, "away": away, "books": books,
        "h": median_or_none(h), "d": median_or_none(d), "a": median_or_none(a),
        "over": median_or_none(over), "under": median_or_none(under),
    }


def update_odds(old, credits, notes):
    window = {"commenceTimeFrom": iso(NOW), "commenceTimeTo": iso(NOW + timedelta(days=DAYS_AHEAD))}
    games = {g["id"]: g for g in old.get("games", [])}
    fetched = False
    for sport, comp in SPORTS.items():
        try:
            events = odds_get(f"/v4/sports/{sport}/events", credits, 0, **window)   # free
        except urllib.error.HTTPError as e:
            if e.code == 401:
                sys.exit("The Odds API rejected the key (401). Check the ODDS_API_KEY secret.")
            notes.append(f"{comp}: fixture check failed ({e.code})")
            continue
        except Exception as e:  # network trouble: try again next run
            notes.append(f"{comp}: fixture check failed ({type(e).__name__})")
            continue
        if not events:
            print(f"{comp}: no games in the next {DAYS_AHEAD} days, no credits spent")
            continue
        if not credits.can_spend():
            notes.append(f"{comp}: odds not refreshed, to stay under the monthly credit limit")
            continue
        try:
            data = odds_get(f"/v4/sports/{sport}/odds", credits, COST, regions="uk",
                            markets="h2h,totals", oddsFormat="decimal", dateFormat="iso", **window)
        except Exception as e:
            notes.append(f"{comp}: odds request failed ({getattr(e, 'code', type(e).__name__)})")
            continue
        fetched = True
        for ev in data:
            g = summarise(ev, comp)
            g["fetched"] = iso(NOW)
            games[g["id"]] = g
        # Games listed without odds yet: record them so the page can say "no odds yet".
        for ev in events:
            games.setdefault(ev["id"], {
                "id": ev["id"], "comp": comp, "kickoff": ev["commence_time"],
                "home": ev["home_team"], "away": ev["away_team"], "books": 0,
                "h": None, "d": None, "a": None, "over": None, "under": None})
        print(f"{comp}: {len(data)} games priced; credits used this month: {credits.used}")

    cutoff = iso(NOW - timedelta(days=KEEP_DAYS))
    kept = sorted((g for g in games.values() if g["kickoff"] >= cutoff), key=lambda g: (g["kickoff"], g["home"]))
    return {
        "updated": iso(NOW) if fetched else old.get("updated"),
        "games": kept,
    }


def update_fa_cup_scores(odds_games, results, credits, notes):
    """Fetch FA Cup scores, but only when there is a recent FA Cup game we have no score for."""
    have = {r["id"] for r in results}
    waiting = [g for g in odds_games if g["comp"] == "FA Cup" and g["id"] not in have
               and NOW - timedelta(days=3) <= parse_time(g["kickoff"]) <= NOW - timedelta(hours=2)]
    if not waiting:
        return
    if not credits.can_spend():
        notes.append("FA Cup results: not checked, to stay under the monthly credit limit")
        return
    try:
        data = odds_get("/v4/sports/soccer_fa_cup/scores", credits, COST, daysFrom=3, dateFormat="iso")
    except Exception as e:
        notes.append(f"FA Cup results: request failed ({getattr(e, 'code', type(e).__name__)})")
        return
    added = 0
    for ev in data:
        if not ev.get("completed") or not ev.get("scores") or ev["id"] in have:
            continue
        s = {x.get("name"): x.get("score") for x in ev["scores"]}
        try:
            hs, as_ = int(s[ev["home_team"]]), int(s[ev["away_team"]])
        except (KeyError, TypeError, ValueError):
            continue
        results.append({"id": ev["id"], "comp": "FA Cup", "kickoff": ev["commence_time"],
                        "home": ev["home_team"], "away": ev["away_team"], "hs": hs, "as": as_})
        added += 1
    print(f"FA Cup results: {added} added; credits used this month: {credits.used}")


# ---------------------------------------------------------------- Fantasy Premier League
STATUS = {"d": "doubtful", "i": "injured", "s": "suspended"}


def update_fpl(results, notes):
    """Returns the injuries file contents (or None if FPL could not be reached). Adds PL results."""
    try:
        boot, _ = fetch(f"{FPL_API}/api/bootstrap-static/")
    except Exception as e:
        notes.append(f"Fantasy Premier League: could not be reached ({getattr(e, 'code', type(e).__name__)})")
        return None
    teams = {t["id"]: t["name"] for t in boot.get("teams", [])}

    flagged = {name: [] for name in teams.values()}
    for p in boot.get("elements", []):
        if p.get("status") not in STATUS or (p.get("minutes") or 0) < MIN_MINUTES:
            continue
        flagged.setdefault(teams.get(p.get("team")), []).append({
            "p": p.get("web_name"),
            "s": STATUS[p["status"]],
            "c": p.get("chance_of_playing_next_round"),
            "n": (p.get("news") or "").strip(),
            "m": p.get("minutes") or 0,
        })
    for name, players in flagged.items():
        players.sort(key=lambda x: -x["m"])
        for x in players:
            del x["m"]
        flagged[name] = players[:MAX_PLAYERS]
    flagged.pop(None, None)

    try:
        fixtures, _ = fetch(f"{FPL_API}/api/fixtures/")
    except Exception as e:
        notes.append(f"Premier League results: could not be reached ({getattr(e, 'code', type(e).__name__)})")
        fixtures = []
    have = {r["id"] for r in results}
    added = 0
    for f in fixtures:
        done = f.get("finished") or f.get("finished_provisional")
        if not done or f.get("team_h_score") is None or not f.get("kickoff_time"):
            continue
        rid = f"fpl-{f['id']}"
        row = {"id": rid, "comp": "Premier League", "kickoff": f["kickoff_time"],
               "home": teams.get(f["team_h"], "?"), "away": teams.get(f["team_a"], "?"),
               "hs": f["team_h_score"], "as": f["team_a_score"]}
        if rid in have:  # scores can be corrected after the final whistle
            for r in results:
                if r["id"] == rid:
                    r.update(row)
        else:
            results.append(row)
            added += 1
    print(f"Fantasy Premier League: {sum(map(len, flagged.values()))} flags, {added} new results")
    return {"updated": iso(NOW), "teams": flagged}


# ---------------------------------------------------------------- main
def main():
    notes = []
    odds_old = read("odds.json", {})
    results_file = read("results.json", {})
    results = results_file.get("results", [])
    credits = Credits(odds_old.get("credits", {}))

    if KEY:
        odds = update_odds(odds_old, credits, notes)
        update_fa_cup_scores(odds["games"], results, credits, notes)
    else:
        notes.append("ODDS_API_KEY is not set: add it under Settings > Secrets and variables > Actions")
        odds = {"updated": odds_old.get("updated"), "games": odds_old.get("games", [])}

    injuries = update_fpl(results, notes)
    if injuries is not None:
        write("injuries.json", injuries)

    odds["credits"] = credits.as_dict()
    odds["notes"] = notes
    write("odds.json", {k: odds[k] for k in ("updated", "credits", "notes", "games")})

    oldest = iso(NOW - timedelta(days=330))
    results = sorted((r for r in results if r["kickoff"] >= oldest), key=lambda r: (r["kickoff"], r["home"]))
    write("results.json", {"updated": iso(NOW), "results": results})

    for n in notes:
        print("Note:", n)
    if not KEY:  # shows as a warning on the Actions page, without stopping the free data
        print("::warning::ODDS_API_KEY secret is missing, so odds were not updated")


if __name__ == "__main__":
    main()
