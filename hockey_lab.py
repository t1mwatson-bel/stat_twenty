"""Isolated pre-match experiment. Only completed regulation periods count."""

import json
import os
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hockey_storage import data_file

MSK = timezone(timedelta(hours=3))
RULES = {
    "over45": ("ТБ 4,5", "Ожидаемый тотал от 5,5"),
    "over55": ("ТБ 5,5", "Ожидаемый тотал от 6,5"),
    "under65": ("ТМ 6,5", "Ожидаемый тотал до 5,5 включительно"),
    "all3": (
        "Гол в каждом периоде",
        "В 14 из 20 игр или чаще забивали во всех трёх периодах",
    ),
    "team_over": ("ИТБ 2,5", "Команда с большей оценкой, от 3,5 шайбы"),
    "under55": ("ТМ 5,5", "Ожидаемый тотал до 4,5 включительно"),
    "team_under": ("ИТМ 2,5", "Команда с меньшей оценкой, до 2 шайб включительно"),
    **{
        f"p{i}": (
            f"{i}-й период · ТБ 1,5",
            "В этом периоде забивали минимум дважды в 12 из 20 игр или чаще",
        )
        for i in range(1, 4)
    },
}


def form(periods, side):
    return (
        sum(p[side] for p in periods),
        sum(p[1 - side] for p in periods),
        tuple(sum(p) for p in periods),
    )


def select(home, away):
    """0 = control only, 1 = match, 2/3 = home/away. Integer thresholds avoid rounding."""
    if len(home) != 10 or len(away) != 10:
        return {}
    a = sum(r[0] for r in home) + sum(r[1] for r in away)
    b = sum(r[0] for r in away) + sum(r[1] for r in home)
    periods = [r[2] for r in home + away]
    return {
        "over45": int(a + b >= 110),
        "over55": int(a + b >= 130),
        "under65": int(a + b <= 110),
        "all3": int(sum(all(p) for p in periods) >= 14),
        "team_over": (2 if a > b else 3) if max(a, b) >= 70 and a != b else 0,
        "under55": int(a + b <= 90),
        "team_under": (2 if a < b else 3) if min(a, b) <= 40 and a != b else 0,
        **{f"p{i + 1}": int(sum(p[i] >= 2 for p in periods) >= 12) for i in range(3)},
    }


def outcomes(periods):
    a, b, p = form(periods, 0)
    return {
        "over45": (a + b >= 5,),
        "over55": (a + b >= 6,),
        "under65": (a + b <= 6,),
        "all3": (all(p),),
        "team_over": (a >= 3, b >= 3),
        "under55": (a + b <= 5,),
        "team_under": (a <= 2, b <= 2),
        **{f"p{i + 1}": (p[i] >= 2,) for i in range(3)},
    }


def evaluate(picks, periods):
    for key, values in outcomes(periods).items():
        target = picks[key]
        hit = int(values[max(0, target - 2)]) if target else None
        yield key, hit, sum(values), len(values)


def regulation(event):
    try:
        parts = [
            s for s in event.get("score") or [] if s.get("type") == "regular_period"
        ]
        if len(parts) != 3:
            return None
        if not all(str(s.get(k)).isdecimal() for s in parts for k in ("home", "away")):
            return None
        return [(int(s["home"]), int(s["away"])) for s in parts]
    except (TypeError, ValueError, AttributeError):
        return None


def connect():
    db = sqlite3.connect(
        os.getenv("HOCKEY_LAB_DB") or data_file("hockey_lab.sqlite3"), timeout=2
    )
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS history (
            id TEXT PRIMARY KEY, league TEXT, home TEXT, away TEXT, start INTEGER, periods TEXT);
        CREATE INDEX IF NOT EXISTS recent_form ON history(league, start);
        CREATE TABLE IF NOT EXISTS games (
            id TEXT PRIMARY KEY, league TEXT, home TEXT, away TEXT, host TEXT, guest TEXT,
            start INTEGER, created INTEGER, state TEXT DEFAULT 'pending', score TEXT);
        CREATE TABLE IF NOT EXISTS picks (
            id TEXT, rule TEXT, target INTEGER, hit INTEGER, base_w INTEGER, base_n INTEGER,
            PRIMARY KEY(id, rule));
        CREATE TABLE IF NOT EXISTS scan (id INTEGER PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS meta (id INTEGER PRIMARY KEY, checked INTEGER,
            received INTEGER, in_window INTEGER, ready INTEGER);
    """)
    return db


def prematch_block(event, status, label):
    """Only called for future starts. Empty score placeholders are not live play."""
    text = " ".join(label.replace("_", " ").replace("-", " ").split())
    if (
        status.get("isLive")
        or event.get("lastPeriodStartDateTime")
        or any(
            marker in text
            for marker in (
                "live",
                "перерыв",
                "период",
                "в игре",
                "ongoing",
                "inprogress",
                "in progress",
                "pause",
                "period",
                "intermission",
                "overtime",
                "буллит",
                "овертайм",
                "shootout",
                "игра идёт",
                "игра идет",
            )
        )
    ):
        return "Есть признаки начавшейся игры"
    if (
        str(status.get("label") or "").strip().lower()
        in (
            "started",
            "ended",
            "ap",
            "aet",
            "ft",
            "ot",
            "finished",
            "retired",
            "delayed",
            "abandoned",
            "interrupted",
        )
        or "started match" in text
    ):
        return "Статус не допускает прематч"
    scores = event.get("score") or []
    if isinstance(scores, dict):
        scores = [scores]
    empty = {"", "-", "—", "–", "−", ":", "0", "0.0"}
    for row in scores:
        if not isinstance(row, dict):
            return "Неизвестный формат табло"
        if any(
            str(row.get(side) if row.get(side) is not None else "").strip() not in empty
            for side in ("home", "away")
        ):
            return "Указан счёт игры"
    if (
        scores
        and not any(
            word in text
            for word in (
                "scheduled",
                "notstarted",
                "not started",
                "не нач",
                "ожида",
                "предстоит",
                "не старт",
                "prematch",
                "pre match",
                "upcoming",
                "заплан",
            )
        )
        and (
            status.get("isLive") is not False
            or any(row.get("type") not in (None, "overall") for row in scores)
        )
    ):
        return "Не подтверждён прематч"
    return ""


def night_nhl(league, start):
    name = league.split(" · ")[-1]
    return bool(re.search(r"\b(?:НХЛ|NHL)\b", name, re.I)) and datetime.fromtimestamp(start, MSK).hour < 10


def publication_window(league, start, now, window):
    if night_nhl(league, start):
        local = datetime.fromtimestamp(now, MSK)
        tomorrow = local.date() + timedelta(days=1)
        return 12 <= local.hour < 20 and datetime.fromtimestamp(start, MSK).date() == tomorrow
    return window[0] * 60 <= start - now <= window[1] * 60


def ingest(db, events, now, parse_date, finished, leagues, window, schedule=None):
    upcoming = {}
    seen = set()
    classic = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hi_classic'"
    ).fetchone()
    adaptive = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hi_games'"
    ).fetchone()
    for e in events:
        try:
            league = str(e.get("_league_name") or "")
            enabled = bool(league) and (
                leagues is None or any(k.lower() in league.lower() for k in leagues)
            )
            if not enabled and schedule is None:
                continue
            category = e.get("_lab_category")
            if isinstance(category, dict):
                category = category.get("name")
            if isinstance(category, str) and category.strip():
                league = f"{category.strip()} · {league}"
            dt = parse_date(e)
            h, a = e["home"], e["away"]
            if not dt:
                continue
            start = int(dt.timestamp())
            home, away = str(h.get("id") or ""), str(a.get("id") or "")
            valid = bool(
                home and away and home != away and h.get("name") and a.get("name")
            )
            uid = str(e.get("id") or f"{league}|{home}|{away}|{start}")
            status = e.get("status") or {}
            label = (
                str(status.get("label", "")) + " " + str(status.get("shortName", ""))
            ).lower()
            cancel = any(
                s in label
                for s in (
                    "отмен",
                    "перенес",
                    "перенёс",
                    "отлож",
                    "прерван",
                    "cancel",
                    "postpon",
                    "abandon",
                    "suspend",
                )
            )
            done = finished(e)
        except (TypeError, KeyError, AttributeError, ValueError, OverflowError):
            continue
        if uid in seen:
            continue
        seen.add(uid)
        early = night_nhl(league, start) and publication_window(league, start, now, window)
        block = (
            prematch_block(e, status, label)
            if start > now and not done and not cancel
            else ""
        )
        if (
            schedule is not None
            and start > now
            and not done
            and not cancel
            and not status.get("isLive")
        ):
            if not enabled:
                reason = "Лига вне отбора"
            elif not valid:
                reason = "Нет данных команд"
            elif block:
                reason = block
                if status.get("label"):
                    reason += " · " + str(status["label"])[:40]

            elif early:
                reason = "Дневной отбор НХЛ"
            elif db.execute("SELECT 1 FROM games WHERE id=?", (uid,)).fetchone():
                reason = "Уже в журнале"
            elif start - now > window[1] * 60:
                reason = "Отбор с " + msk(start - window[1] * 60)
            elif start - now < window[0] * 60:
                reason = "Окно закрыто"
            else:
                reason = "Проверка истории"
            schedule[uid] = {
                "uid": uid,
                "start": start,
                "league": league,
                "host": h.get("name") or "—",
                "guest": a.get("name") or "—",
                "reason": reason,
                "enabled": enabled,
            }
        if not valid or not enabled:
            continue
        # A confirmed postponement or a moved start invalidates an already frozen pick.
        if cancel or (schedule is not None and not done and start > now and not block):
            if adaptive:
                db.execute(
                    "UPDATE hi_games SET state='void' WHERE id=? AND state IN ('pending','missing') AND (? OR start!=?)",
                    (uid, cancel, start),
                )
            if classic:
                db.execute(
                    "UPDATE hi_classic SET state='void' WHERE id=? AND state IN ('pending','missing') AND (? OR start!=?)",
                    (uid, cancel, start),
                )
        if cancel:
            db.execute(
                "UPDATE games SET state='void' WHERE id=? AND state='pending'", (uid,)
            )
        elif done and start < now:
            periods = regulation(e)
            if periods:
                saved = db.execute(
                    "SELECT home,away,league FROM games WHERE id=?", (uid,)
                ).fetchone()
                if saved and tuple(saved) != (home, away, league):
                    continue
                db.execute(
                    """INSERT INTO history VALUES(?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET periods=excluded.periods, start=excluded.start,
                    home=excluded.home, away=excluded.away, league=excluded.league
                    WHERE history.periods!=excluded.periods OR history.start!=excluded.start
                    OR history.home!=excluded.home OR history.away!=excluded.away OR history.league!=excluded.league""",
                    (uid, league, home, away, start, json.dumps(periods)),
                )
        elif (
            not done
            and (early or window[0] * 60 <= start - now <= window[1] * 60)
            and not block
            and h.get("name")
            and a.get("name")
        ):
            upcoming[uid] = (uid, league, home, away, h["name"], a["name"], start, now)
    return upcoming


def settle(db, now):
    db.execute(
        "UPDATE games SET state='missing' WHERE state='pending' AND start<?",
        (now - 72 * 3600,),
    )
    for row in db.execute("""SELECT g.id,h.periods FROM games g JOIN history h USING(id)
            WHERE g.state IN ('pending','missing') AND g.home=h.home AND g.away=h.away
            AND g.created<h.start AND g.league=h.league""").fetchall():
        uid = row["id"]
        periods = json.loads(row["periods"])
        picks = dict(db.execute("SELECT rule,target FROM picks WHERE id=?", (uid,)))
        for key, hit, bw, bn in evaluate(picks, periods):
            db.execute(
                "UPDATE picks SET hit=?,base_w=?,base_n=? WHERE id=? AND rule=?",
                (hit, bw, bn, uid, key),
            )
        a, b, _ = form(periods, 0)
        db.execute(
            "UPDATE games SET score=?,state='done' WHERE id=?", (f"{a}:{b}", uid)
        )


def tick(
    events,
    history,
    now,
    parse_date,
    finished,
    leagues,
    window=(25, 60),
    feed_status="",
    *,
    batch=None,
):
    stamp = int(now.timestamp())
    with closing(connect()) as db, db:
        # Current responses take priority over yesterday's cached data.
        schedule = {}
        candidates = ingest(
            db, events, stamp, parse_date, finished, leagues, window, schedule
        )
        if history:
            ingest(db, history, stamp, parse_date, finished, leagues, window)
        db.execute("DELETE FROM history WHERE start<?", (stamp - 120 * 86400,))
        settle(db, stamp)
        # Keep the original fixed-depth lab working if an experiment fails.
        db.execute("SAVEPOINT adaptive")
        adaptive_error = False
        try:
            import intelligence

            intelligence.update(
                db,
                candidates,
                stamp,
                outcomes,
                (g["league"] for g in schedule.values() if g["enabled"]),
            )
            db.execute("""UPDATE hi_games SET state='void' WHERE state='pending'
                       AND id IN (SELECT id FROM games WHERE state='void')""")
        except Exception:
            import logging

            db.execute("ROLLBACK TO adaptive")
            adaptive_error = True
            logging.getLogger(__name__).exception("Ошибка адаптации лиг")
        finally:
            db.execute("RELEASE adaptive")
        if batch is not None and not adaptive_error:
            batch.update(candidates)
        for uid, game in candidates.items():
            if game[6]-stamp > window[1]*60:
                schedule[uid]["in_window"] = True
        candidates = {k:g for k,g in candidates.items() if g[6]-stamp <= window[1]*60}
        ready = 0
        for uid, game in candidates.items():
            schedule[uid]["in_window"] = True

            if db.execute("SELECT 1 FROM games WHERE id=?", (uid,)).fetchone():
                ready += 1
                continue
            if db.execute("SELECT 1 FROM history WHERE id=?", (uid,)).fetchone():
                continue
            forms = []
            for team in game[2:4]:
                rows = db.execute(
                    """SELECT home,periods FROM history WHERE league=? AND
                    (home=? OR away=?) AND start<? ORDER BY start DESC LIMIT 10""",
                    (game[1], team, team, stamp),
                )
                forms.append(
                    [
                        form(json.loads(r["periods"]), int(r["home"] != team))
                        for r in rows
                    ]
                )
            picks = select(*forms)
            if not picks:
                schedule[uid]["reason"] = (
                    f"История {len(forms[0])}/10 и {len(forms[1])}/10"
                )
                continue
            schedule[uid]["reason"] = "В журнале"
            db.execute(
                """INSERT INTO games(id,league,home,away,host,guest,start,created)
                       VALUES(?,?,?,?,?,?,?,?)""",
                game,
            )
            db.executemany(
                "INSERT INTO picks(id,rule,target) VALUES (?,?,?)",
                [(uid, k, v) for k, v in picks.items()],
            )
            ready += 1
        db.execute(
            "INSERT OR REPLACE INTO meta VALUES (1,?,?,?,?)",
            (stamp, len(events), len(candidates), ready),
        )
        payload = {
            "feed_status": feed_status,
            "adaptive_error": adaptive_error,
            "upcoming": sorted(schedule.values(), key=lambda g: g["start"]),
        }
        db.execute(
            "INSERT OR REPLACE INTO scan VALUES(1,?)",
            (json.dumps(payload, ensure_ascii=False),),
        )
        return len(candidates), ready


def metrics(key, counts):
    n, w, waiting, void, bw, bn = counts
    rate = 100 * w / n if n else None
    base = 100 * bw / bn if bn else None
    return {
        "key": key,
        "title": RULES[key][0],
        "description": RULES[key][1],
        "n": n,
        "wins": w,
        "losses": n - w,
        "pending": waiting,
        "skipped": void,
        "rate": rate,
        "base": base,
        "base_n": bn,
        "delta": rate - base if rate is not None and base is not None else None,
    }


def dashboard(args):
    archive = args.get("mode") == "archive"
    rule = args.get("rule", "")
    rule = rule if rule in RULES else ""
    status = args.get("status", "")
    if status not in ("pending", "done", "void", "missing"):
        status = ""
    summary = defaultdict(lambda: [0] * 6)
    recent, meta = [], {}
    upcoming = []
    if archive:
        data = json.loads(
            Path(__file__).with_name("nhl_reference.json").read_text(encoding="utf-8")
        )
        options = list(data)
        league = args.get("league") if args.get("league") in options else ""
        games = 0
        for season, block in data.items():
            if league and league != season:
                continue
            games += block["games"]
            for key, counts in block["rules"].items():
                summary[key] = [a + b for a, b in zip(summary[key], counts)]
    else:
        with closing(connect()) as db:
            meta = dict(db.execute("SELECT * FROM meta").fetchone() or {})
            scan = db.execute("SELECT payload FROM scan WHERE id=1").fetchone()
            if scan:
                payload = json.loads(scan[0])
                upcoming = payload["upcoming"]
                meta["feed_status"] = payload["feed_status"]
                meta["adaptive_error"] = payload.get("adaptive_error", False)
                meta["future"] = len(upcoming)
                meta["league_count"] = len({g["league"] for g in upcoming})
                meta["enabled"] = sum(g["enabled"] for g in upcoming)
            options = sorted(
                {r[0] for r in db.execute("SELECT DISTINCT league FROM games")}
                | {g["league"] for g in upcoming}
            )
            league = args.get("league") if args.get("league") in options else ""
            games = db.execute(
                "SELECT count(*) FROM games WHERE ?='' OR league=?", (league, league)
            ).fetchone()[0]
            for r in db.execute(
                """SELECT rule,count(hit),coalesce(sum(hit),0),
                    sum(target>0 AND state='pending'),sum(target>0 AND state IN ('missing','void')),
                    coalesce(sum(base_w),0),coalesce(sum(base_n),0)
                    FROM games JOIN picks USING(id) WHERE ?='' OR league=? GROUP BY rule""",
                (league, league),
            ):
                summary[r[0]] = r[1:]
            recent = [
                dict(r)
                for r in db.execute(
                    """SELECT start,created,host,guest,league,score,state,rule,target,hit
                FROM games JOIN picks USING(id) WHERE target>0 AND (?='' OR league=?)
                AND (?='' OR rule=?) AND (?='' OR state=?)
                ORDER BY start DESC, id, rule LIMIT 50""",
                    (league, league, rule, rule, status, status),
                )
            ]
    rows = [metrics(k, summary[k]) for k in RULES if not rule or rule == k]
    total = sum(r["n"] for r in rows)
    won = sum(r["wins"] for r in rows)
    return {
        "archive": archive,
        "upcoming": [g for g in upcoming if not league or g["league"] == league],
        "options": options,
        "league": league,
        "rule": rule,
        "rules": RULES,
        "status": status,
        "rows": rows,
        "recent": recent,
        "meta": meta,
        "games": games,
        "total": total,
        "won": won,
        "waiting": sum(r["pending"] for r in rows),
        "skipped": sum(r["skipped"] for r in rows),
    }


def msk(stamp):
    return datetime.fromtimestamp(stamp, MSK).strftime("%d.%m %H:%M")
