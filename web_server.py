"""Отдельный веб-сервер панели статистики."""

import json
import os
import re

from flask import Flask, jsonify, redirect, render_template, request

from hockey_storage import data_file

# =====================================================================
# ВЕБ-ПАНЕЛЬ (Flask)
# =====================================================================
web_app = Flask(__name__)

STATS_FILE_WEB = data_file("stats.json")
START_BANK = 100_000
FLAT_BET = 1000


def _load_stats_web():
    try:
        with open(STATS_FILE_WEB, "r", encoding="utf-8") as f:
            data = json.load(f)
            if not isinstance(data, list):
                raise TypeError("invalid stats")
            return data, ""
    except FileNotFoundError:
        return (
            [],
            "Файл статистики пока не найден. Если до обновления здесь были результаты, проверьте резервную копию stats.json.",
        )
    except (OSError, ValueError, TypeError):
        return [], "Не удалось прочитать stats.json. Проверьте файл и права доступа."


def _get_odds(s):
    """Реальный коэффициент или стабильный оценочный коэффициент для отчёта."""
    odds = s.get("odds")
    if odds:
        try:
            return float(odds)
        except (ValueError, TypeError):
            pass
    try:
        import hashlib

        value = int(
            hashlib.md5(str(s.get("gid", s.get("match", ""))).encode()).hexdigest(), 16
        )
        return round(1.5 + ((value % 1000) / 1000.0) * 0.2, 2)
    except (ValueError, TypeError):
        return 1.6


def _calc_metrics(stats_web):
    total = len(stats_web)
    if total == 0:
        return {
            "total": 0,
            "wins": 0,
            "loses": 0,
            "refunds": 0,
            "winrate": 0,
            "roi": 0,
            "profit": 0,
            "bank": START_BANK,
        }

    wins = sum(1 for s in stats_web if s.get("outcome") == "win")
    loses = sum(1 for s in stats_web if s.get("outcome") == "lose")
    refunds = sum(1 for s in stats_web if s.get("outcome") == "refund")

    profit = 0
    for s in stats_web:
        odds = _get_odds(s)
        oc = s.get("outcome")
        if oc == "win":
            profit += FLAT_BET * (odds - 1)
        elif oc == "lose":
            profit -= FLAT_BET

    total_staked = FLAT_BET * total
    roi = (profit / total_staked * 100) if total_staked else 0

    return {
        "total": total,
        "wins": wins,
        "loses": loses,
        "refunds": refunds,
        "winrate": round(wins / total * 100, 1) if total else 0,
        "roi": round(roi, 1),
        "profit": round(profit),
        "bank": round(START_BANK + profit),
    }


def _by_league(stats_web):
    result = {}
    for s in stats_web:
        result.setdefault(s.get("league", "?"), []).append(s)

    out = []
    for league, arr in result.items():
        total = len(arr)
        wins = sum(1 for s in arr if s.get("outcome") == "win")
        profit = 0
        for s in arr:
            odds = _get_odds(s)
            if s.get("outcome") == "win":
                profit += FLAT_BET * (odds - 1)
            elif s.get("outcome") == "lose":
                profit -= FLAT_BET
        out.append(
            {
                "league": league,
                "total": total,
                "wins": wins,
                "winrate": round(wins / total * 100, 1) if total else 0,
                "profit": round(profit),
                "roi": round(profit / (FLAT_BET * total) * 100, 1) if total else 0,
            }
        )
    out.sort(key=lambda x: x["total"], reverse=True)
    return out


def _by_bet_type(stats_web):
    result = {}
    for s in stats_web:
        result.setdefault(s.get("bet_type", "?"), []).append(s)

    out = []
    for bt, arr in result.items():
        total = len(arr)
        wins = sum(1 for s in arr if s.get("outcome") == "win")
        name = "Гол в каждом периоде" if bt == "period" else "Тотал"
        out.append(
            {
                "bet_type": bt,
                "name": name,
                "total": total,
                "wins": wins,
                "winrate": round(wins / total * 100, 1) if total else 0,
            }
        )
    return out


def _by_confidence(stats_web):
    out = []
    for lo, hi in [(60, 70), (70, 80), (80, 90), (90, 101)]:
        arr = [s for s in stats_web if lo <= s.get("confidence", 0) < hi]
        if not arr:
            continue
        total = len(arr)
        wins = sum(1 for s in arr if s.get("outcome") == "win")
        out.append(
            {
                "range": f"{lo}-{hi - 1}%",
                "total": total,
                "wins": wins,
                "winrate": round(wins / total * 100, 1) if total else 0,
            }
        )
    return out


def _daily_series(stats_web):
    by_date = {}
    for s in stats_web:
        date = (s.get("date") or "")[:10]
        if date:
            by_date.setdefault(date, []).append(s)

    out = []
    cum = 0
    for date in sorted(by_date.keys()):
        profit = 0
        for s in by_date[date]:
            odds = _get_odds(s)
            if s.get("outcome") == "win":
                profit += FLAT_BET * (odds - 1)
            elif s.get("outcome") == "lose":
                profit -= FLAT_BET
        cum += profit
        out.append(
            {
                "date": date,
                "profit": round(profit),
                "cumulative": round(cum),
            }
        )
    return out


def percent(value):
    return "—" if value is None else f"{value:.1f}".replace(".", ",") + "%"


def league_title(name):
    return re.sub(r"\s+\d{2,4}/\d{2}$", "", name.split(" · ")[-1]).replace(
        "FONBET ", ""
    )


def initials(name):
    words = re.findall(r"[a-zа-яё]+", name.lower())
    if not words:
        return name[:2]
    return (words[0][:3] if len(words) == 1 else words[0][0] + words[1][0]).upper()


web_app.jinja_env.filters.update(
    pct=percent, league_title=league_title, initials=initials
)


@web_app.get("/")
@web_app.get("/lab")
@web_app.get("/leagues")
@web_app.get("/telegram")
def web_index():
    from contextlib import closing
    from datetime import datetime
    from pathlib import Path

    import hockey_channel as channel
    import hockey_lab
    import intelligence

    page = request.path[1:] or "home"
    args = request.args if page == "lab" else {"league": request.args.get("league", "")}
    now = datetime.now(hockey_lab.MSK)
    mode = request.args.get("mode", "")
    if mode not in ("archive", "classic"):
        mode = "priority"
    data = {"meta": {}, "mode": mode, "sending": channel.enabled()}
    if page != "telegram":
        try:
            data.update(hockey_lab.dashboard(args))
            if page in ("home", "leagues"):
                selected = request.args.get("league", "") if page == "leagues" else ""
                with closing(hockey_lab.connect()) as db:
                    intel = intelligence.view(db, data["options"], selected)
                    if page == "home":
                        channel.annotate(db, data["upcoming"], intel["analysts"])
                data.update(intel)
                if page == "leagues":
                    analyst = next(
                        (x for x in intel["analysts"] if x["league"] == selected), None
                    )
                    if selected and not analyst:
                        return redirect("/leagues")
                    data.update(analyst=analyst)
            if data["archive"]:
                ref = json.loads(
                    Path(__file__).with_name("adaptive_reference.json").read_text()
                )
                data["replay"] = {
                    k: v
                    for k, v in ref.items()
                    if not data["league"] or k == data["league"]
                }
        except (OSError, hockey_lab.sqlite3.Error, ValueError):
            web_app.logger.exception("Hockey lab unavailable")
            return render_template("error.html"), 503
    if page == "telegram" and mode != "archive":
        try:
            with closing(hockey_lab.connect()) as db:
                selection = request.args.get("league", "")
                data["meta"] = dict(db.execute("SELECT * FROM meta").fetchone() or {})
                scan = db.execute("SELECT payload FROM scan WHERE id=1").fetchone()
                payload = json.loads(scan[0]) if scan else {}
                data["meta"]["adaptive_error"] = payload.get("adaptive_error", False)
                data["meta"]["feed_status"] = payload.get("feed_status", "")
                options = {g["league"] for g in payload.get("upcoming", [])}
                options.update(
                    r[0] for r in db.execute("SELECT DISTINCT league FROM games")
                )
                intel = intelligence.view(db, options)
                data.update(intel)
                data["rules"] = hockey_lab.RULES
                data["report"] = channel.report(db, mode == "classic", selection)
                if selection and selection not in data["report"]["options"]:
                    return redirect("/telegram?mode=" + mode)
                data["duel"] = channel.comparison(db, selection)
                data["leaders"] = sorted(
                    intel["analysts"],
                    key=lambda a: (
                        a["active"] is None,
                        a["trial"] is None,
                        -a["test"].get("n", 0),
                        -a["count"],
                    ),
                )[:4]
        except (OSError, hockey_lab.sqlite3.Error, ValueError):
            web_app.logger.exception("Channel data unavailable")
            data.update(mode="archive", offline=True)
    if page == "telegram" and data["mode"] == "archive":
        stats, message = _load_stats_web()
        options = sorted({str(r.get("league") or "—") for r in stats})
        selection = request.args.get("league", "")
        if selection in options:
            stats = [r for r in stats if str(r.get("league") or "—") == selection]
        data.update(
            options=options,
            league=selection,
            file_status=message,
            report=_calc_metrics(stats),
            breakdown=_by_league(stats),
            by_type=_by_bet_type(stats),
            confidence=_by_confidence(stats),
            daily=_daily_series(stats)[-30:],
            predictions=stats[-30:][::-1],
            estimated=sum(not r.get("odds") for r in stats),
        )
    data.update(
        msk=hockey_lab.msk,
        page=page,
        now=now,
        fresh=0 <= now.timestamp() - data["meta"].get("checked", 0) < 900,
        today=f"{now.day} "
        + [
            "января",
            "февраля",
            "марта",
            "апреля",
            "мая",
            "июня",
            "июля",
            "августа",
            "сентября",
            "октября",
            "ноября",
            "декабря",
        ][now.month - 1],
    )
    return render_template(page + ".html", **data), 200, {"Cache-Control": "no-store"}


@web_app.route("/api/stats")
def web_api_stats():
    stats_web, file_status = _load_stats_web()
    return jsonify(
        {
            "file_status": file_status,
            "metrics": _calc_metrics(stats_web),
            "by_league": _by_league(stats_web),
            "by_bet_type": _by_bet_type(stats_web),
            "by_confidence": _by_confidence(stats_web),
            "daily": _daily_series(stats_web),
            "recent": stats_web[-30:][::-1],
            "config": {"flat_bet": FLAT_BET, "start_bank": START_BANK},
        }
    )


def run_web_panel():
    port = int(os.getenv("PORT", "3000"))
    web_app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)
