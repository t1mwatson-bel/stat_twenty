import os
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import hockey_lab as lab
from web_server import web_app

NOW = datetime(2026, 12, 24, 17, tzinfo=lab.MSK)


def event(uid, h, a, minutes, periods=None, status=None):
    state = status or ("ended" if periods else "scheduled")
    return {
        "id": uid,
        "home": {"id": h, "name": "Team " + str(h)},
        "away": {"id": a, "name": "Team " + str(a)},
        "_league_name": "НХЛ",
        "time": (NOW + timedelta(minutes=minutes)).isoformat(),
        "status": {"label": state, "isLive": state == "live"},
        "score": [
            {"type": "regular_period", "home": str(x), "away": str(y)}
            for x, y in periods or []
        ],
    }


def fixtures():
    return [event(i, 1, 2, -1440 * i, [(1, 0), (2, 0), (1, 1)]) for i in range(1, 11)]


class Laboratory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, HOCKEY_LAB_DB=os.path.join(tmp.name, "lab.db"))
        env.start()
        self.addCleanup(env.stop)
        self.client = web_app.test_client()
        self.game = event(100, 1, 2, 45)

    def sync(self, events, history=None, hours=0):
        return lab.tick(
            events,
            history,
            NOW + timedelta(hours=hours),
            lambda e: datetime.fromisoformat(e["time"]),
            lambda e: e["status"]["label"] == "ended" and not e["status"]["isLive"],
            ["НХЛ"],
        )

    def test_strict_window_and_history(self):
        self.sync(
            [
                event(15, 1, 2, -1),
                event(16, 1, 2, 24),
                event(17, 1, 2, 61),
                event(18, 1, 2, 45, status="live"),
                event(19, 1, 2, 45, status="cancelled"),
                event(20, 1, 2, 45, [(1, 0)] * 3),
            ],
            fixtures(),
        )
        self.assertEqual(lab.dashboard({})["games"], 0)
        self.sync([event(21, 3, 2, 45)], [event(31, 3, 2, -30)] * 12)
        self.assertEqual(lab.dashboard({})["games"], 0)
        self.sync(
            [dict(self.game, score=[{"type": "overall", "home": "0", "away": "0"}])]
        )
        self.assertEqual(lab.dashboard({})["games"], 1)

    def test_only_completed_and_deduplicated(self):
        self.sync([self.game], fixtures()[:-1] * 2)
        self.assertEqual(lab.dashboard({})["games"], 0)
        self.sync([self.game, self.game], fixtures())
        self.sync([self.game])
        before = lab.dashboard({})
        self.assertEqual(before["games"], 1)
        self.assertEqual(before["total"], 0)
        self.assertEqual(before["waiting"], 6)
        for incomplete in [
            event(101, 1, 2, 45, [(1, 1)] * 3),
            event(100, 1, 2, 45, [(2, 0)] * 2),
            event(100, 1, 2, 45, [(1, 0)] * 3, "live"),
            event(100, 2, 1, 45, [(0, 1)] * 3),
        ]:
            self.sync([incomplete], hours=4)
            self.assertEqual(lab.dashboard({})["total"], 0)
        final = event(100, 1, 2, 45, [(1, 1), (0, 0), (1, 1)])
        final["score"] += [
            {"type": "overtime", "home": 1, "away": 0},
            {"type": "overall", "home": 3, "away": 2},
        ]
        self.sync([final], hours=5)
        self.sync([final], hours=6)
        after = lab.dashboard({})
        self.assertEqual((after["games"], after["total"], after["waiting"]), (1, 6, 0))
        self.assertEqual(after["recent"][0]["score"], "2:2")
        self.assertEqual(lab.dashboard({"rule": "team_over"})["won"], 0)
        self.assertEqual(lab.dashboard({"rule": "team_under"})["won"], 1)
        self.assertEqual(lab.dashboard({"rule": "p1"})["rows"][0]["base"], 100)

    def test_missing_and_late(self):
        self.sync([self.game], fixtures())
        self.sync([], hours=80)
        self.assertEqual(lab.dashboard({})["skipped"], 6)
        self.assertEqual(lab.dashboard({})["total"], 0)
        self.sync([], [event(100, 1, 2, 45, [(1, 1)] * 3)], hours=90)
        self.assertEqual(lab.dashboard({})["total"], 6)

    def test_cancel(self):
        self.sync([self.game], fixtures())
        self.sync([event(100, 1, 2, 45, status="отменён")])
        self.assertEqual(lab.dashboard({})["skipped"], 6)
        self.assertEqual(lab.dashboard({})["total"], 0)

    def test_away_selection_and_tie(self):
        h = [(1, 4, (1, 2, 2))] * 10
        a = [(4, 1, (1, 2, 2))] * 10
        self.assertEqual(lab.select(h, a)["team_over"], 3)
        self.assertEqual(lab.select(h, a)["team_under"], 2)
        self.assertEqual(lab.select(h, h)["team_over"], 0)
        hits = {
            k: r
            for k, r, _, _ in lab.evaluate(lab.select(h, a), [(1, 1), (0, 1), (0, 1)])
        }
        self.assertEqual(
            (hits["team_over"], hits["team_under"], hits["all3"]), (1, 1, 1)
        )

    def test_web(self):
        for url in [
            "/",
            "/api/stats",
            "/lab",
            "/lab?mode=archive",
            "/lab?mode=archive&league=2024/25",
        ]:
            self.assertEqual(self.client.get(url).status_code, 200)
        self.game["home"]["name"] = "<script>alert(1)</script>"
        self.sync([self.game], fixtures())
        html = self.client.get("/lab?rule=team_over&status=pending").get_data(
            as_text=True
        )
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)
        self.assertNotIn("ROI", html)
        self.assertEqual(lab.dashboard({"mode": "archive"})["games"], 3434)
        self.assertEqual(
            lab.dashboard({"mode": "archive", "rule": "over45"})["won"], 1975
        )
        self.assertEqual(lab.dashboard({})["total"], 0)

    def test_bot_cycle_with_tomorrow_feed_without_telegram(self):
        from contextlib import ExitStack

        with patch.dict(os.environ, BOT_TOKEN="test", CHAT_ID_FOOTBALL="test"):
            import bot
        with ExitStack() as stack:

            def mock(name, **kwargs):
                return stack.enter_context(patch.object(bot, name, **kwargs))

            clock = mock("datetime", wraps=datetime)
            clock.now.return_value = NOW
            clock.fromisoformat.side_effect = datetime.fromisoformat
            mock("predictions", new={})
            mock("stats", new=[])
            mock("_lab_history_ts", new=None)
            mock(
                "ruscore_history_cache",
                new={"ts": bot.time.time(), "events": fixtures()},
            )
            mock("get_updates", return_value=[])
            mock("train_from_events")
            feed = mock(
                "ruscore_get_events", side_effect=[[self.game], [], [self.game], []]
            )
            send = mock("send_telegram")
            odds = mock("xbet_get_odds_for_bet")
            save = mock("save_json")
            mock("analyze", return_value=None)
            bot.monitor()
            self.assertEqual(feed.call_count, 4)
            self.assertEqual(lab.dashboard({})["waiting"], 6)
            clock.now.return_value = NOW + timedelta(hours=4)
            feed.side_effect = [[event(100, 1, 2, 45, [(1, 0)] * 3)], [], [], []]
            bot.monitor()
            self.assertEqual(lab.dashboard({})["total"], 6)
            for func in (save, send, odds):
                func.assert_not_called()

    def test_equal_league_names_do_not_mix(self):
        def country(e, name):
            return {**e, "_league_name": "НХЛ", "_lab_category": name}

        self.sync(
            [country(self.game, "Чехия")], [country(e, "Беларусь") for e in fixtures()]
        )
        self.assertEqual(lab.dashboard({})["games"], 0)
        self.sync([country(self.game, "Беларусь")])
        self.assertEqual(lab.dashboard({})["options"], ["Беларусь · НХЛ"])

    def test_schedule_includes_outside_window_and_excluded(self):
        later = event(102, 1, 2, 245)
        other = event(103, 1, 2, 55)
        other["_league_name"] = "КХЛ"
        self.sync(
            [self.game, other, later, event(104, 1, 2, 20), event(105, 1, 2, -1)],
            fixtures()[:7],
        )
        result = lab.dashboard({})
        self.assertEqual(result["games"], 0)
        self.assertEqual(result["meta"]["in_window"], 1)
        self.assertEqual(result["meta"]["future"], 4)
        self.assertEqual(result["meta"]["enabled"], 3)
        self.assertEqual(
            [x["reason"] for x in result["upcoming"]],
            [
                "Окно закрыто",
                "История 7/10 и 7/10",
                "Лига вне отбора",
                "Отбор с 24.12 20:05",
            ],
        )
        self.assertEqual(len(lab.dashboard({"league": "КХЛ"})["upcoming"]), 1)
        self.assertIn("История 7/10", self.client.get("/lab").get_data(as_text=True))

    def test_next_day_and_sleep(self):
        with patch.dict(os.environ, BOT_TOKEN="test", CHAT_ID_FOOTBALL="test"):
            import bot
        late = NOW.replace(hour=23, minute=35)
        midnight = event(401, 1, 2, 440)
        with (
            patch.object(bot, "datetime", wraps=datetime) as clock,
            patch.object(
                bot,
                "ruscore_history_cache",
                {"ts": bot.time.time(), "events": fixtures()},
            ),
            patch.object(bot, "_lab_history_ts", None),
            patch.object(bot, "ruscore_get_events", return_value=[midnight]) as feed,
        ):
            clock.now.return_value = late
            clock.fromisoformat.side_effect = datetime.fromisoformat
            bot.update_lab([])
            feed.assert_called_once_with(late.date() + timedelta(days=1))
            self.assertEqual(lab.dashboard({})["games"], 1)
            clock.now.return_value = NOW.replace(hour=3)
            other = event(402, 3, 4, -795)
            other["_league_name"] = "АХЛ"
            feed.return_value = [other]
            source = []
            with patch.object(bot, "predictions", {}):
                self.assertFalse(bot.is_active_time(source))
            bot.update_lab(source)
            self.assertEqual(lab.dashboard({})["meta"]["in_window"], 1)

    def test_data_directory(self):
        import json
        from pathlib import Path

        from hockey_storage import data_file, import_existing, save_atomic

        old = os.getcwd()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, DATA_DIR=tmp + "/data"),
        ):
            try:
                os.chdir(tmp)
                Path("stats.json").write_text('[{"gid":"old"}]')
                import_existing()
                stats = Path(data_file("stats.json"))
                self.assertEqual(json.loads(stats.read_text())[0]["gid"], "old")
                save_atomic(stats, [{"gid": "persistent"}])
                import_existing()
                self.assertEqual(json.loads(stats.read_text())[0]["gid"], "persistent")
                self.assertTrue(Path("stats.json").exists())
            finally:
                os.chdir(old)

    def test_feed_error_vs_empty(self):
        with patch.dict(os.environ, BOT_TOKEN="test", CHAT_ID_FOOTBALL="test"):
            import bot
        with (
            patch.object(bot.requests, "get") as get,
            patch.object(bot, "_feed_status", {}),
        ):
            get.return_value.status_code = 403
            self.assertEqual(bot.ruscore_get_events(NOW.date()), [])
            self.assertEqual(bot._feed_status[NOW.date()], "HTTP 403")
            get.return_value.status_code = 200
            get.return_value.json.return_value = {"data": []}
            self.assertEqual(bot.ruscore_get_events(NOW.date()), [])
            self.assertEqual(bot._feed_status[NOW.date()], "0 игр")

    def test_missing_stats_shown(self):
        with patch(
            "web_server.STATS_FILE_WEB",
            os.path.join(os.path.dirname(os.environ["HOCKEY_LAB_DB"]), "missing.json"),
        ):
            data = self.client.get("/api/stats").get_json()
            self.assertIn("не найден", data["file_status"])

    def test_khl_lab_only(self):
        with patch.dict(os.environ, BOT_TOKEN="test", CHAT_ID_FOOTBALL="test"):
            import bot
        league = "КХЛ 26/27"
        game = {**self.game, "_league_name": league}
        history = [{**e, "_league_name": league} for e in fixtures()]
        with (
            patch.object(bot, "datetime", wraps=datetime) as clock,
            patch.object(
                bot, "ruscore_history_cache", {"ts": bot.time.time(), "events": history}
            ),
            patch.object(bot, "_lab_history_ts", None),
            patch.object(bot, "send_telegram") as send,
        ):
            clock.now.return_value = NOW
            clock.fromisoformat.side_effect = datetime.fromisoformat
            self.assertEqual(bot.get_today_matches([game]), [])
            bot.update_lab([game])
            result = lab.dashboard({"league": league})
            self.assertEqual(result["games"], 1)
            self.assertEqual(result["waiting"], 6)
            send.assert_not_called()

    def test_prematch_score_placeholders(self):
        for i, (label, score) in enumerate(
            [
                ("not_started", ""),
                ("not_started", "—"),
                ("not-started", "-"),
                ("scheduled", 0),
                ("", "0"),
            ]
        ):
            game = event(200 + i, 1, 2, 45)
            game["status"] = {"label": label, "isLive": False}
            game["score"] = [{"type": "overall", "home": score, "away": score}]
            self.sync([game], fixtures())
            self.assertEqual(lab.dashboard({})["games"], i + 1)

    def test_never_predict_if_already_started(self):
        scoring = event(300, 1, 2, 45, status="not_started")
        scoring["score"] = [{"type": "overall", "home": "1", "away": "0"}]
        started = event(301, 1, 2, 45)
        started["lastPeriodStartDateTime"] = NOW.isoformat()
        self.sync(
            [
                scoring,
                started,
                event(302, 1, 2, 45, status="1st_period"),
                event(303, 1, 2, 45, status="in_progress"),
                event(304, 1, 2, 45, status="pause"),
                event(305, 1, 2, 45, status="started"),
            ],
            fixtures(),
        )
        self.assertEqual(lab.dashboard({})["games"], 0)
        self.assertEqual(lab.dashboard({})["meta"]["in_window"], 0)
