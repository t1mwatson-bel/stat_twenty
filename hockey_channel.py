"""Publish only frozen league priorities. Network calls never hold SQLite locks."""

import json
import os
import time
from contextlib import closing
from html import escape

import requests

import hockey_lab as lab
import intelligence as ai


def enabled():
    return os.getenv("HOCKEY_PRIORITY_SEND", "1").strip().lower() in {
        "1",
        "true",
        "on",
        "yes",
    }


def init(db):
    ai.init(db)
    db.execute("""CREATE TABLE IF NOT EXISTS hi_posts (
        id TEXT PRIMARY KEY, destination TEXT NOT NULL, body TEXT NOT NULL,
        status TEXT NOT NULL, attempted INTEGER NOT NULL, message_id INTEGER,
        sent INTEGER, rendered TEXT, next_try INTEGER NOT NULL DEFAULT 0,
        problem TEXT NOT NULL DEFAULT '')""")
    db.execute("""CREATE TABLE IF NOT EXISTS hi_classic (
        id TEXT PRIMARY KEY, league TEXT, home TEXT, away TEXT, host TEXT, guest TEXT,
        start INTEGER, created INTEGER, market TEXT, state TEXT DEFAULT 'pending',
        score TEXT, hit INTEGER)""")


CLASSIC_TITLES = {
    "all3": "Гол в каждом периоде",
    "over45": "ТБ 4,5",
    "over55": "ТБ 5,5",
    "over65": "ТБ 6,5",
}


def classic_pick(db, game, bet):
    """Old league filter, ML and decision rule. No path from here to Telegram."""
    market = (
        "all3" if bet["bet_type"] == "period" else "over" + str(int(bet["line"] * 10))
    )
    if market not in CLASSIC_TITLES:
        return
    db.execute(
        """INSERT OR IGNORE INTO hi_classic
        (id,league,home,away,host,guest,start,created,market) VALUES(?,?,?,?,?,?,?,?,?)""",
        (*game, market),
    )


def settle_classic(db, now):
    db.execute(
        "UPDATE hi_classic SET state='missing' WHERE state='pending' AND start<?",
        (now - 72 * 3600,),
    )
    for row in db.execute(
        """SELECT c.id,c.market,h.periods FROM hi_classic c JOIN history h USING(id)
            WHERE c.state IN ('pending','missing') AND c.league=h.league AND c.home=h.home
              AND c.away=h.away AND c.start=h.start AND c.created<h.start AND h.start<?""",
        (now,),
    ).fetchall():
        parts = json.loads(row["periods"])
        x, y, _ = lab.form(parts, 0)
        hit = (
            x + y >= 7
            if row["market"] == "over65"
            else lab.outcomes(parts)[row["market"]][0]
        )
        db.execute(
            "UPDATE hi_classic SET state='done',score=?,hit=? WHERE id=?",
            (f"{x}:{y}", hit, row["id"]),
        )


def pick(row):
    idx = row["active"]
    if idx is None or row["picks"][idx] not in "123":
        return None
    target = row["picks"][idx]
    hit = ai.observe(target, row["outcome"], idx)[0] if row["state"] == "done" else None
    return {**ai.profile(idx), "target": int(target), "hit": hit}


def title(row, signal):
    name = lab.RULES[signal["market"]][0]
    if signal["target"] in (2, 3):
        team = row["host"] if signal["target"] == 2 else row["guest"]
        return f"{name} · {team}"
    return name


def intro(row, state=None):
    signal = pick(row)
    validation = []
    if state:
        for record in state["log"]:
            if (
                record["action"] == "Приоритет"
                and record["at"] == state["since"]
                and record["profile"]["index"] == row["active"]
            ):
                validation.append(
                    f"До назначения · {record['w']} из {record['n']} на проверке"
                )
                break
    return "\n".join(
        [
            "🏒 <b>HOCKEY INTELLIGENCE</b>",
            f"<i>{escape(row['league'])}</i>",
            "",
            f"<b>{escape(row['host'])} — {escape(row['guest'])}</b>",
            f"🗓 {lab.msk(row['start'])} МСК",
            "",
            f"🎯 <b>{escape(title(row, signal))}</b>",
            "Основное время · без ОТ и буллитов",
            "",
            f"🔬 {signal['mode']} · по {signal['depth']} игр",
            *validation,
        ]
    )


def render(body, row, periods=None):
    state = row["state"]
    if state == "done":
        status = "✅ Зашло" if pick(row)["hit"] else "❌ Не зашло"
        detail = "   ".join(f"{h}:{a}" for h, a in periods) if periods else ""
        summary = f"🏁 <b>{row['score']}</b>" + (f"  ({detail})" if detail else "")
        return f"{body}\n\n{summary}\n<b>{status}</b>"
    status = {
        "pending": "⏳ Ожидаем финал",
        "void": "⚪ Отмена или перенос · без расчёта",
        "missing": "⚪ Нет подтверждённого итога · без расчёта",
    }[state]
    return f"{body}\n\n<i>{status}</i>"


def telegram(api, chat, text, message_id=None):
    """Return disposition, confirmed message ID, delay. Never log URLs/tokens."""
    payload = {"chat_id": chat, "text": text, "parse_mode": "HTML"}
    method = "sendMessage"
    if message_id:
        method = "editMessageText"
        payload["message_id"] = message_id
    try:
        response = requests.post(
            f"{api}/{method}", json=payload, timeout=(4, 10), allow_redirects=False
        )
        data = response.json()
        if data.get("ok") is True:
            mid = message_id or data["result"]["message_id"]
            if isinstance(mid, int) and mid > 0:
                return "sent", mid, 0
        if data.get("ok") is False:
            code = int(data.get("error_code", response.status_code))
            if (
                message_id
                and code == 400
                and "message is not modified"
                in str(data.get("description", "")).lower()
            ):
                return "sent", message_id, 0
            if code == 429:
                return (
                    "retry",
                    None,
                    max(1, int(data.get("parameters", {}).get("retry_after", 60))),
                )
            if 400 <= code < 500:
                return f"HTTP {code}", None, 600
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
        pass
    # An ambiguous send may have reached Telegram. Only edits are safe to replay.
    return "unknown", None, 300


def eligible(db, game, now, window):
    uid, league, home, away, _, _, start, _ = game
    if not lab.publication_window(league, start, now, window):
        return None
    row = db.execute(
        """SELECT * FROM hi_games WHERE id=? AND source='forward'
        AND league=? AND home=? AND away=? AND start=? AND state='pending'
        AND active IS NOT NULL AND created<start AND NOT EXISTS
        (SELECT 1 FROM history WHERE id=hi_games.id)""",
        (uid, league, home, away, start),
    ).fetchone()
    if not row or not pick(row):
        return None
    state = ai.state_for(db, league)
    if state["active"] != row["active"] or row["created"] < state["since"]:
        return None
    return row


def publish(db, game, api, chat, now, window):
    uid = game[0]
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = eligible(db, game, now, window)
        if not row:
            return False
        # A provider may expose one fixture under two event IDs.
        if db.execute(
            """SELECT 1 FROM hi_posts p JOIN hi_games other ON other.id=p.id
            WHERE other.id!=? AND other.league=? AND other.start=? AND other.home=? AND other.away=?
            AND p.status IN ('sending','sent','unknown') LIMIT 1""",
            (uid, row["league"], row["start"], row["home"], row["away"]),
        ).fetchone():
            return False
        body = intro(row, ai.state_for(db, row["league"]))
        # Commit a unique claim before external I/O, including across restarts.
        claimed = db.execute(
            """INSERT INTO hi_posts(id,destination,body,status,attempted)
            VALUES(?,?,?,'sending',?) ON CONFLICT(id) DO UPDATE SET
            status='sending',attempted=excluded.attempted,problem='',body=excluded.body
            WHERE status='retry' AND next_try<=excluded.attempted AND destination=excluded.destination""",
            (uid, str(chat), body, now),
        ).rowcount
    if not claimed:
        return False
    result, mid, delay = telegram(api, chat, render(body, row))
    status = "sent" if mid else "unknown" if result == "unknown" else "retry"
    problem = "" if mid else result
    with db:
        db.execute(
            """UPDATE hi_posts SET status=?,message_id=?,sent=?,rendered=?,
            problem=?,next_try=? WHERE id=?""",
            (
                status,
                mid,
                now if mid else None,
                "pending" if mid else None,
                problem,
                now + delay,
                uid,
            ),
        )
    print(f"📨 Приоритет {uid} · {result}", flush=True)
    return True


def dispatch(batch, api, chat, window, clock=time.time):
    with closing(lab.connect()) as db:
        init(db)
        now = int(clock())
        with db:
            settle_classic(db, now)
            db.execute(
                """UPDATE hi_posts SET status='unknown',problem='unknown'
                WHERE status='sending' AND attempted<?""",
                (now - 120,),
            )
            db.execute(
                """UPDATE hi_posts SET status='expired' WHERE status='retry' AND id IN
                (SELECT id FROM hi_games WHERE state!='pending' OR start<?)""",
                (now + window[0] * 60,),
            )
        if not enabled():
            return
        paced = False
        for game in sorted(batch.values(), key=lambda g: g[6]):
            now = int(clock())
            if not eligible(db, game, now, window):
                continue
            if db.execute(
                """SELECT 1 FROM hi_posts WHERE id=? AND (status!='retry' OR next_try>?)""",
                (game[0], now),
            ).fetchone():
                continue
            if paced:
                time.sleep(1.05)
            paced = publish(db, game, api, chat, int(clock()), window) or paced
        # Always finish existing posts, even when the profile has been replaced.
        rows = db.execute(
            """SELECT g.*,p.message_id,p.body,h.periods FROM hi_posts p
            JOIN hi_games g USING(id) LEFT JOIN history h USING(id)
            WHERE p.status='sent' AND p.destination=? AND p.rendered!=g.state
              AND p.next_try<=? ORDER BY g.start LIMIT 30""",
            (str(chat), int(clock())),
        ).fetchall()
        for row in rows:
            if paced:
                time.sleep(1.05)
            parts = json.loads(row["periods"]) if row["periods"] else None
            result, mid, delay = telegram(
                api, chat, render(row["body"], row, parts), row["message_id"]
            )
            paced = True
            with db:
                db.execute(
                    """UPDATE hi_posts SET rendered=CASE WHEN ? THEN ? ELSE rendered END,
                    problem=?,next_try=? WHERE id=?""",
                    (
                        bool(mid),
                        row["state"],
                        "" if mid else result,
                        int(clock()) + delay,
                        row["id"],
                    ),
                )
            print(f"🏁 Итог Telegram {row['id']} · {result}", flush=True)


def report(db, classic=False, league=""):
    init(db)
    source = "hi_classic g" if classic else "hi_posts p JOIN hi_games g USING(id)"
    cols = "g.*" if classic else "g.*,p.sent,p.status,p.problem,p.rendered"
    rows = db.execute(f"SELECT {cols} FROM {source} ORDER BY g.start DESC,g.id")
    options = set()
    recent = []
    issues = []
    wins = done = waiting = excluded = 0
    by_league = {}
    for row in rows:
        options.add(row["league"])
        if league and league != row["league"]:
            continue
        if not classic and row["problem"] and len(issues) < 5:
            issues.append(dict(row))
        if not classic and row["status"] != "sent":
            continue
        if classic:
            hit = row["hit"]
            forecast = CLASSIC_TITLES[row["market"]]
        else:
            signal = pick(row)
            hit = signal["hit"]
            forecast = title(row, signal)
        if len(recent) < 50:
            recent.append({**dict(row), "hit": hit, "forecast": forecast})
        counts = by_league.setdefault(row["league"], [0, 0])
        if hit is not None:
            wins += hit
            done += 1
            counts[0] += hit
            counts[1] += 1
        elif row["state"] == "pending":
            waiting += 1
        else:
            excluded += 1
    return {
        "options": sorted(options),
        "league": league,
        "recent": recent,
        "issues": issues,
        "wins": wins,
        "done": done,
        "waiting": waiting,
        "excluded": excluded,
        "by_league": by_league,
        "total": done + waiting + excluded,
        "rate": 100 * wins / done if done else None,
    }


def summary():
    with closing(lab.connect()) as db:
        r = report(db)
    rate = f"{r['rate']:.1f}%" if r["done"] else "—"
    return (
        f"🏒 <b>HOCKEY INTELLIGENCE</b>\n\nПубликаций · {r['total']}\n"
        f"✅ Зашло · {r['wins']}\n❌ Не зашло · {r['done'] - r['wins']}\n"
        f"⏳ Ожидают · {r['waiting']}\nБез расчёта · {r['excluded']}\n"
        f"Проходимость · <b>{rate}</b>"
    )


def comparison(db, league=""):
    """Compare only graded forecasts on identical fixtures, including different markets."""
    n = priority = classic = 0
    for row in db.execute(
        """SELECT g.*,c.hit AS classic FROM hi_games g
        JOIN hi_classic c USING(id) JOIN hi_posts p USING(id) WHERE p.status='sent'
        AND g.state='done' AND c.state='done' AND g.league=c.league AND g.start=c.start
        AND g.home=c.home AND g.away=c.away AND (?='' OR g.league=?)""",
        (league, league),
    ):
        n += 1
        priority += pick(row)["hit"]
        classic += row["classic"]
    return {"n": n, "priority": priority, "classic": classic}


def annotate(db, upcoming, analysts):
    """Explain channel status separately from the fixed ten-game lab."""
    init(db)
    states = {a["league"]: a for a in analysts}
    for g in upcoming:
        stage = states.get(g["league"])
        if not stage:
            continue
        row = db.execute(
            """SELECT g.*,p.status AS delivery FROM hi_games g
            LEFT JOIN hi_posts p USING(id) WHERE g.id=?""",
            (g.get("uid"),),
        ).fetchone()
        if row and row["delivery"]:
            g["post"] = {
                "sent": "В Telegram",
                "retry": "Повтор отправки",
                "sending": "Отправляем",
                "unknown": "Проверить доставку",
                "expired": "Не доставлено",
            }[row["delivery"]]
        elif not enabled():
            g["post"] = "Отправка на паузе"
        elif lab.night_nhl(g["league"],g["start"]) and not lab.publication_window(g["league"],g["start"],int(time.time()),(25,60)):
            g["post"]="Дневное окно закрыто"
        elif not stage["priority"]:
            if stage["candidate"]:
                g["post"] = f"Проверка · {stage['test'].get('n', 0)}/20"
            elif stage["count"] < ai.MIN_GAMES:
                g["post"] = f"Сбор · {stage['count']}/{ai.MIN_GAMES}"
            else:
                g["post"] = "Поиск стратегии"
        elif g.get("in_window"):
            if not row or row["picks"][stage["active"]] == "-":
                g["post"] = "Мало истории"
            elif row["active"] != stage["active"] or row["created"] < stage["since"]:
                g["post"] = "Смена стратегии"
            elif row["state"] != "pending":
                g["post"] = "Матч исключён"
            elif not pick(row):
                g["post"] = "Нет сигнала"
            else:
                g["post"] = "Без подтверждения"
        else:
            g["post"] = "Есть приоритет"
