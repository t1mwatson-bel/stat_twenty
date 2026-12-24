"""Per-league, prospective strategy selection. No network or Telegram dependencies."""

import json
import math
from collections import defaultdict, deque

# Index order is immutable for v1. A new search space requires a new version.
MARKETS = (
    "over45",
    "over55",
    "under65",
    "all3",
    "team_over",
    "under55",
    "team_under",
    "p1",
    "p2",
    "p3",
)
DEPTHS = (5, 7, 10, 15, 20)
MODES = (
    "Базовая",
    "Свежая форма",
    "Дома и в гостях",
    "Личные встречи",
    "Короткий отдых",
    "Строгий порог",
)
PROFILES = [(m, n, mode) for n in DEPTHS for mode in MODES for m in MARKETS]
MIN_GAMES, MIN_SIGNALS, VALIDATE, MAX_TRIAL = 60, 40, 20, 80
RECENT, REVIEW, EDGE = 30, 10, 3.0
DORMANT = "-" * len(PROFILES)


def profile(idx):
    if idx is None:
        return None
    market, n, mode = PROFILES[idx]
    return {"market": market, "depth": n, "mode": mode, "index": idx}


def add_match(teams, h, a, stamp, parts):
    periods = tuple(sum(p) for p in parts)
    x, y = (sum(p[i] for p in parts) for i in range(2))
    teams[h].appendleft((x, y, periods, a, True, stamp))
    teams[a].appendleft((y, x, periods, h, False, stamp))


def team_data():
    return defaultdict(lambda: deque(maxlen=max(DEPTHS)))


def features(rows, opp, venue, mode):
    weights = []
    for i, (_, _, _, other, home, _) in enumerate(rows):
        boost = (
            (mode == 1 and i < 3)
            or (mode == 2 and home == venue)
            or (mode == 3 and other == opp)
        )
        weights.append(2 if boost else 1)
    return [
        sum(r[j] * w for r, w in zip(rows, weights)) / sum(weights) for j in (0, 1)
    ], weights


def signals(teams, h, a, stamp):
    """Integer target encoded as one char per profile. '-' means insufficient history."""
    H, A = list(teams[h]), list(teams[a])
    result = []
    for n in DEPTHS:
        if min(len(H), len(A)) < n:
            break
        home, away = H[:n], A[:n]
        periods = [r[2] for r in home + away]
        for mode, _ in enumerate(MODES):
            (hf, ha), hw = features(home, a, True, mode)
            (af, aa), aw = features(away, h, False, mode)
            weights = hw + aw
            every = sum(w for w, p in zip(weights, periods) if all(p))
            doubles = [
                sum(w for w, p in zip(weights, periods) if p[i] >= 2) for i in range(3)
            ]
            x, y = (hf + aa) / 2, (af + ha) / 2
            if mode == 4:
                x -= 0.25 * (stamp - home[0][5] < 36 * 3600)
                y -= 0.25 * (stamp - away[0][5] < 36 * 3600)
            x, y = round(x, 6), round(y, 6)
            total = round(x + y, 6)
            gap = 0.25 if mode == 5 else 0
            extra = (
                5
                if mode == 5
                or (mode == 4 and stamp - max(home[0][5], away[0][5]) < 36 * 3600)
                else 0
            )
            targets = [
                total >= 5.5 + gap,
                total >= 6.5 + gap,
                total <= 5.5 - gap,
                100 * every >= sum(weights) * (70 + extra),
                (2 if x > y else 3) if max(x, y) >= 3.5 + gap and x != y else 0,
                total <= 4.5 - gap,
                (2 if x < y else 3) if min(x, y) <= 2 - gap and x != y else 0,
                *(100 * k >= sum(weights) * (60 + extra) for k in doubles),
            ]
            result.extend(str(int(s)) for s in targets)
    return "".join(result) + DORMANT[len(result) :]


def encode(values):
    # bit 0 = game or home result, bit 1 = away result, stored per market
    return "".join(
        str(int(values[m][0]) + (2 * int(values[m][1]) if len(values[m]) > 1 else 0))
        for m in MARKETS
    )


def observe(code, result, idx):
    bits = int(result[idx % len(MARKETS)])
    base = (bits % 2 + bits // 2) / 2 if PROFILES[idx][0].startswith("team_") else bits
    return (None if code in "-0" else int(bool(bits & (2 if code == "3" else 1)))), base


def sample(rows, idx, limit=None):
    w = n = games = 0
    base = 0.0
    for picks, out in reversed(rows):
        if picks[idx] == "-":
            continue
        hit, b = observe(picks[idx], out, idx)
        games += 1
        base += b
        if hit is not None:
            n += 1
            w += hit
            if n == limit:
                break
    rate = 100 * w / n if n else None
    baseline = 100 * base / games if games else None
    return {
        "n": n,
        "w": w,
        "games": games,
        "rate": rate,
        "base": baseline,
        "delta": rate - baseline if n else None,
    }


def leaderboard(rows):
    if len(rows) < MIN_GAMES:
        return []
    ranks = []
    for i in range(len(PROFILES)):
        s = sample(rows, i)
        if (
            s["games"] < MIN_GAMES
            or s["n"] < MIN_SIGNALS
            or s["delta"] < EDGE
            or s["rate"] < 60
        ):
            continue
        # Favour improvement over the market's own baseline and larger samples.
        score = s["delta"] - 65 / math.sqrt(s["n"])
        ranks.append({**profile(i), **s, "score": score})
    return sorted(ranks, key=lambda r: (-r["score"], -r["n"], r["index"]))


def init(db):
    # No executescript here: it would commit the caller's transaction.
    db.execute("""CREATE TABLE IF NOT EXISTS hi_games(
        id TEXT PRIMARY KEY, league TEXT, home TEXT, away TEXT, host TEXT, guest TEXT,
        start INTEGER, created INTEGER, source TEXT, picks TEXT, outcome TEXT, score TEXT,
        active INTEGER, trial INTEGER, phase INTEGER, resolved INTEGER, state TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS hi_league ON hi_games(league,state,start)")
    db.execute("CREATE INDEX IF NOT EXISTS hi_state_index ON hi_games(state,start)")
    db.execute("""CREATE TABLE IF NOT EXISTS hi_state(
        league TEXT PRIMARY KEY, payload TEXT NOT NULL)""")


def state_for(db, league):
    row = db.execute(
        "SELECT payload FROM hi_state WHERE league=?", (league,)
    ).fetchone()
    if row:
        return json.loads(row[0])
    return {
        "phase": 0,
        "trial": None,
        "active": None,
        "since": 0,
        "cooldown": {},
        "count": 0,
        "review": 0,
        "log": [],
        "ranking": [],
        "test": {},
        "current": {},
    }


def save(db, league, state):
    db.execute(
        "INSERT OR REPLACE INTO hi_state VALUES(?,?)",
        (league, json.dumps(state, ensure_ascii=False)),
    )


def change(state, stamp, kind, idx, stats, reason):
    state["log"] = [
        {
            "at": stamp,
            "action": kind,
            "reason": reason,
            "profile": profile(idx),
            "n": stats["n"],
            "w": stats["w"],
            "delta": stats["delta"],
        }
    ] + state["log"][:19]


def review(db, league, now):
    s = state_for(db, league)
    count = db.execute(
        "SELECT count(*) FROM hi_games WHERE league=? AND state='done'", (league,)
    ).fetchone()[0]
    if count == s["count"] and count:
        return s
    s["count"] = count
    active = s["active"]
    if active is not None:
        rows = db.execute(
            """SELECT picks,outcome FROM hi_games WHERE league=? AND state='done'
            AND active=? AND created>=? AND source='forward' ORDER BY start,id""",
            (league, active, s["since"]),
        ).fetchall()
        current = sample(rows, active, RECENT)
        s["current"] = current
        if current["n"] >= RECENT and (current["delta"] <= 0 or current["rate"] < 55):
            change(
                s,
                now,
                "Пауза",
                active,
                current,
                "Проход ниже 55%"
                if current["rate"] < 55
                else "Приоритет не даёт преимущества",
            )
            s["cooldown"][str(active)] = count + 40
            s["active"] = None
            s["current"] = {}
    trial = s["trial"]
    if trial is not None:
        rows = db.execute(
            """SELECT picks,outcome FROM hi_games WHERE league=? AND state='done'
               AND source='forward' AND phase=? AND trial=? ORDER BY start,id""",
            (league, s["phase"], trial),
        ).fetchall()
        stats = sample(rows, trial)
        s["test"] = stats
        if stats["n"] >= VALIDATE or len(rows) >= MAX_TRIAL:
            passing = (
                stats["n"] >= VALIDATE
                and stats["delta"] >= EDGE
                and stats["rate"] >= 60
            )
            if passing and s["active"] is not None:
                incumbent = sample(rows, s["active"])
                passing = (
                    incumbent["n"] >= VALIDATE
                    and stats["delta"] >= incumbent["delta"] + EDGE
                    and stats["rate"] >= incumbent["rate"]
                )
            if passing:
                s.update(active=trial, since=now, current={})
                change(s, now, "Приоритет", trial, stats, "Подтверждено на новых играх")
            else:
                reason = (
                    "Меньше 20 прогнозов за 80 игр"
                    if stats["n"] < VALIDATE
                    else "Проход ниже 60%"
                    if stats["rate"] < 60
                    else "Преимущество меньше 3 п. п."
                    if stats["delta"] < EDGE
                    else "Недостаточно прогнозов действующей стратегии"
                    if incumbent["n"] < VALIDATE
                    else "Не удалось превзойти действующую стратегию"
                )
                change(s, now, "Не прошла", trial, stats, reason)
                s["cooldown"][str(trial)] = count + 40
            s.update(trial=None, test={})
            s["review"] = 0
    if count >= MIN_GAMES and count - s["review"] >= REVIEW:
        history = db.execute(
            """SELECT picks,outcome FROM hi_games WHERE league=? AND state='done'
                   ORDER BY start DESC,id DESC LIMIT 240""",
            (league,),
        ).fetchall()[::-1]
        ranks = leaderboard(history)
        s["ranking"] = ranks[:8]
        s["review"] = count
        if s["trial"] is None:
            for candidate in ranks:
                idx = candidate["index"]
                if idx == s["active"] or s["cooldown"].get(str(idx), 0) > count:
                    continue
                # Do not challenge the incumbent with an identical recent signal stream.
                if (
                    s["active"] is not None
                    and PROFILES[idx][0] == PROFILES[s["active"]][0]
                    and all(rec[0][idx] == rec[0][s["active"]] for rec in history)
                ):
                    continue
                s.update(trial=idx, phase=s["phase"] + 1, test={})
                change(s, now, "Проверка", idx, candidate, "По результатам отбора")
                break
    save(db, league, s)
    return s


def bootstrap(db, league, now, form_outcomes):
    """Seed ranking only. Never count replays as trials or active forecasts."""
    rows = db.execute(
        """SELECT * FROM history WHERE league=? AND start<? ORDER BY start,id""",
        (league, now),
    ).fetchall()
    teams = team_data()
    queue = deque()
    for r in rows:
        # Keep games on the same Moscow date out of each other's history.
        while queue and (queue[0][0] + 10800) // 86400 < (r["start"] + 10800) // 86400:
            t, h, a, parts = queue.popleft()
            add_match(teams, h, a, t, parts)
        h, a = r["home"], r["away"]
        periods = json.loads(r["periods"])
        if min(len(teams[h]), len(teams[a])) >= 5:
            codes = signals(teams, h, a, r["start"])
            db.execute(
                """INSERT OR IGNORE INTO hi_games
                (id,league,home,away,start,created,source,picks,outcome,resolved,state)
                VALUES(?,?,?,?,?,?,'history',?,?,?,'done')""",
                (
                    r["id"],
                    league,
                    h,
                    a,
                    r["start"],
                    now,
                    codes,
                    encode(form_outcomes(periods)),
                    now,
                ),
            )
        queue.append((r["start"], h, a, periods))


def update(db, candidates, now, form_outcomes, scheduled=()):
    init(db)
    dirty = set()
    db.execute(
        "UPDATE hi_games SET state='missing' WHERE state='pending' AND start<?",
        (now - 72 * 3600,),
    )
    rows = db.execute(
        """SELECT g.id,g.league,h.periods FROM hi_games g JOIN history h USING(id)
        WHERE g.state IN ('pending','missing') AND g.home=h.home AND g.away=h.away
        AND g.league=h.league AND g.created<h.start AND h.start<?""",
        (now,),
    ).fetchall()
    for row in rows:
        parts = json.loads(row["periods"])
        score = ":".join(str(sum(p[i] for p in parts)) for i in range(2))
        db.execute(
            "UPDATE hi_games SET outcome=?,score=?,resolved=?,state='done' WHERE id=?",
            (encode(form_outcomes(parts)), score, now, row["id"]),
        )
        dirty.add(row["league"])
    for league in dirty:
        review(db, league, now)
    # Warm scheduled leagues before the first window, using only local results.
    for league in set(scheduled) | {g[1] for g in candidates.values()}:
        if (
            not db.execute(
                "SELECT 1 FROM hi_state WHERE league=?", (league,)
            ).fetchone()
            and db.execute(
                "SELECT 1 FROM history WHERE league=? AND start<? LIMIT 1 OFFSET 4",
                (league, now),
            ).fetchone()
        ):
            bootstrap(db, league, now, form_outcomes)
            review(db, league, now)
    for uid, game in candidates.items():
        _, league, h, a, _host, _guest, start, created = game
        if not created <= now < start:
            continue
        if db.execute("SELECT 1 FROM hi_games WHERE id=?", (uid,)).fetchone():
            continue
        if db.execute("SELECT 1 FROM history WHERE id=?", (uid,)).fetchone():
            continue
        teams = team_data()
        for row in db.execute(
            """SELECT home,away,start,periods FROM history WHERE league=?
            AND (home IN (?,?) OR away IN (?,?)) AND start<? ORDER BY start,id""",
            (league, h, a, h, a, min(now, start)),
        ):
            add_match(
                teams,
                row["home"],
                row["away"],
                row["start"],
                json.loads(row["periods"]),
            )
        picks = signals(teams, h, a, start)
        if picks == DORMANT:
            continue
        s = state_for(db, league)
        db.execute(
            """INSERT INTO hi_games
            (id,league,home,away,host,guest,start,created,source,picks,active,trial,phase,state)
            VALUES(?,?,?,?,?,?,?,?,'forward',?,?,?,?,'pending')""",
            (*game, picks, s["active"], s["trial"], s["phase"]),
        )


def view(db, options, selected=""):
    init(db)
    saved = {
        row[0]: json.loads(row[1])
        for row in db.execute("SELECT league,payload FROM hi_state")
    }
    leagues = []
    for league in sorted(set(options) | set(saved)):
        state = saved.get(league) or state_for(db, league)
        leagues.append(
            {
                **state,
                "league": league,
                "priority": profile(state["active"]),
                "candidate": profile(state["trial"]),
            }
        )
    leagues.sort(
        key=lambda s: (
            s["active"] is None,
            s["trial"] is None,
            -s["count"],
            s["league"],
        )
    )
    ledger = []
    hits = done = pending = 0
    for r in db.execute(
        """SELECT start,host,guest,league,score,state,active,trial,picks,outcome
            FROM hi_games WHERE source='forward' AND (trial IS NOT NULL OR active IS NOT NULL)
            AND (?='' OR league=?) ORDER BY start DESC,id""",
        (selected, selected),
    ):
        for field in ("active", "trial"):
            i = r[field]
            if i is None or r["picks"][i] in "0-":
                continue
            code = r["picks"][i]
            hit = observe(code, r["outcome"], i)[0] if r["state"] == "done" else None
            if field == "active":
                if hit is not None:
                    hits += hit
                    done += 1
                pending += int(r["state"] == "pending")
            if len(ledger) < 50:
                ledger.append(
                    {
                        **dict(r),
                        **profile(i),
                        "hit": hit,
                        "target": int(code),
                        "kind": field,
                    }
                )
    return {
        "analysts": leagues,
        "priority_count": sum(s["active"] is not None for s in leagues),
        "trials": sum(s["trial"] is not None for s in leagues),
        "ledger": ledger,
        "done": done,
        "hits": hits,
        "pending": pending,
        "profiles": len(PROFILES),
    }
