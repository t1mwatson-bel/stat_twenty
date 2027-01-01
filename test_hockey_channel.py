"""No test makes a network request. All games and Telegram responses are synthetic."""

import os
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import requests

import hockey_channel as channel
import hockey_lab as lab
import intelligence as ai
from test_hockey_lab import NOW, event, fixtures
from web_server import web_app

STAMP = int(NOW.timestamp())


def response(code=200, mid=114, **extra):
    r = Mock(status_code=code)
    data = {"ok": code == 200, "error_code": code, **extra}
    if code == 200:
        data["result"] = {"message_id": mid}
    r.json.return_value = data
    return r


class Channel(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(
            patch.dict(
                os.environ,
                HOCKEY_LAB_DB=os.path.join(tmp, "h.db"),
                BOT_TOKEN="test",
                CHAT_ID_FOOTBALL="test",
                HOCKEY_PRIORITY_SEND="1",
            )
        )
        import bot

        self.bot = bot
        self.post = stack.enter_context(
            patch.object(requests, "post", return_value=response())
        )
        stack.enter_context(patch.object(requests, "get", side_effect=AssertionError))
        stack.enter_context(patch.object(channel.time, "sleep"))
        self.clock = stack.enter_context(patch.object(bot, "datetime", wraps=datetime))
        self.clock.now.return_value = NOW
        self.clock.fromisoformat.side_effect = datetime.fromisoformat
        stack.enter_context(patch.object(bot, "_lab_history_ts", None))
        stack.enter_context(patch.object(bot, "predictions", {}))
        stack.enter_context(patch.object(bot, "stats", []))
        stack.enter_context(
            patch.object(
                bot,
                "ruscore_history_cache",
                {"ts": bot.time.time(), "events": fixtures()},
            )
        )
        self.db = lab.connect()
        stack.callback(self.db.close)
        channel.init(self.db)
        self.game = event(111, 1, 2, 45)
        self.game["home"]["name"] = "A & B <test>"
        self.client = web_app.test_client()

    def assign(self, active=3, trial=None, league="НХЛ"):
        state = ai.state_for(self.db, league)
        state.update(active=active, trial=trial, since=STAMP - 5)
        with self.db:
            ai.save(self.db, league, state)

    def sync(self, hours=0, game=None):
        self.clock.now.return_value = NOW + timedelta(hours=hours)
        return self.bot.update_lab([game or self.game])

    def result(self):
        final = event(111, 1, 2, 45, [(1, 0), (0, 1), (1, 1)])
        final["score"].append({"type": "overtime", "home": "1", "away": "0"})
        return final

    def test_only_active_per_game_and_edit_after_pause(self):
        self.assign(3, 4)
        self.sync()
        self.sync()
        self.post.assert_called_once()
        data = self.post.call_args.kwargs["json"]
        self.assertIn("A &amp; B &lt;test&gt;", data["text"])
        self.assertIn("Гол в каждом периоде", data["text"])
        self.assertNotIn("ИТБ", data["text"])
        self.assertEqual(channel.report(self.db)["waiting"], 1)
        self.assign(None)
        self.sync(4, self.result())
        self.sync(5, self.result())
        self.assertEqual(self.post.call_count, 2)
        self.assertTrue(self.post.call_args.args[0].endswith("editMessageText"))
        edited = self.post.call_args.kwargs["json"]
        self.assertEqual(edited["message_id"], 114)
        self.assertIn("2:2", edited["text"])
        self.assertIn("1:0   0:1   1:1", edited["text"])
        self.assertIn("✅ Зашло", edited["text"])
        self.assertNotIn("Ожидаем", edited["text"])
        self.assertEqual(channel.report(self.db)["wins"], 1)
        self.assertIn("100.0%", self.bot.build_stats_short())
        self.assertEqual(self.bot.stats, [])

    def test_trial_never_retroactive(self):
        self.assign(None, 3)
        self.sync()
        self.assign()
        self.sync()
        self.post.assert_not_called()
        self.assertEqual(channel.report(self.db)["total"], 0)

    def test_no_signal_or_no_depth(self):
        self.assign(0)
        self.sync()
        self.assign(240)
        self.sync(game=event(112, 1, 2, 45))
        self.post.assert_not_called()

    def test_excluded_league_eligible(self):
        self.assign(4, league="Россия · ВХЛ")
        for e in [self.game, *self.bot.ruscore_history_cache["events"]]:
            e.update(_lab_category="Россия", _league_name="ВХЛ")
        self.assertEqual(self.bot.get_today_matches([self.game]), [])
        self.sync()
        self.assertIn("ИТБ 2,5 · A &amp; B", self.post.call_args.kwargs["json"]["text"])
        self.sync(
            3, {**self.result(), "_lab_category": "Россия", "_league_name": "ВХЛ"}
        )
        self.assertIn("❌ Не зашло", self.post.call_args.kwargs["json"]["text"])

    def test_legacy_post_prevents_duplicate(self):
        self.assign()
        key = f"{self.bot.ruscore_normalize_team(self.game['home']['name'])}|team2|{STAMP + 2700}"
        self.bot.predictions[key] = {"message_id": 11}
        self.sync()
        self.post.assert_not_called()

    def test_automatic_retry_only_after_rejection(self):
        self.assign()
        self.post.side_effect = [
            response(429, parameters={"retry_after": 100}),
            response(),
        ]
        self.sync()
        self.sync()
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(channel.report(self.db)["total"], 0)
        self.sync(0.1)
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(channel.report(self.db)["total"], 1)

    def test_timeout_not_reposted(self):
        self.assign()
        self.post.side_effect = requests.Timeout()
        self.sync()
        self.sync(0.1)
        self.post.assert_called_once()
        self.assertIn(
            "Доставка не подтверждена",
            self.client.get("/telegram").get_data(as_text=True),
        )

    def test_recheck_priority_and_window_before_retry(self):
        self.assign()
        self.post.return_value = response(403)
        batch = self.sync()
        self.assign(None)
        self.sync(0.2)
        self.assign()
        channel.dispatch(batch, "unused", "test", (25, 60), lambda: STAMP + 1250)
        self.post.assert_called_once()
        self.assertEqual(channel.report(self.db)["total"], 0)

    def test_live_and_expired_window(self):
        self.assign()
        self.sync(game=event(4, 1, 2, 45, status="live"))
        self.sync(game=event(5, 1, 2, 24))
        self.sync(game=event(6, 1, 2, 61))
        self.post.assert_not_called()

    def test_cancel_and_edit_retry(self):
        self.assign()
        self.post.side_effect = [
            response(),
            response(500),
            response(400, description="Bad Request: message is not modified"),
        ]
        self.sync()
        game = event(111, 1, 2, 45, status="отменён")
        self.sync(0, game)
        self.sync(0.2, game)
        self.sync(0.3, game)
        self.assertEqual(self.post.call_count, 3)
        self.assertIn("без расчёта", self.post.call_args.kwargs["json"]["text"])
        r = channel.report(self.db)
        self.assertEqual((r["done"], r["excluded"], r["issues"]), (0, 1, []))

    def test_wait_then_late_finish(self):
        self.assign()
        self.sync()
        self.sync(5, event(111, 1, 2, 45, [(1, 1), (2, 0)]))
        self.assertEqual(self.post.call_count, 1)
        self.sync(80)
        self.assertIn("Нет подтверждённого", self.post.call_args.kwargs["json"]["text"])
        self.sync(81, self.result())
        self.assertEqual(channel.report(self.db)["wins"], 1)

    def test_classic_is_separate_and_matched(self):
        self.assign()
        with (
            patch.object(self.bot, "get_updates", return_value=[]),
            patch.object(
                self.bot,
                "ruscore_get_events",
                side_effect=[[self.game], [], [self.game], []],
            ),
            patch.object(self.bot, "train_from_events"),
            patch.object(self.bot, "analyze", return_value={"a": 1}),
            patch.object(
                self.bot, "decide_bet", return_value={"bet_type": "total", "line": 6.5}
            ),
            patch.object(self.bot, "xbet_get_odds_for_bet", side_effect=AssertionError),
        ):
            self.bot.monitor()
        self.post.assert_called_once()
        self.sync(4, self.result())
        self.assertEqual(
            channel.comparison(self.db), {"n": 1, "classic": 0, "priority": 1}
        )
        self.assertEqual(
            channel.report(self.db, classic=True)["recent"][0]["forecast"], "ТБ 6,5"
        )
        for url in (
            "/",
            "/leagues",
            "/telegram",
            "/telegram?mode=classic",
            "/telegram?mode=archive",
        ):
            res = self.client.get(url)
            self.assertEqual(res.status_code, 200, url)
            self.assertNotIn("<test>", res.get_data(as_text=True))

    def test_switch_and_time_change(self):
        self.assign()
        with patch.dict(os.environ, HOCKEY_PRIORITY_SEND="0"):
            self.sync()
        self.sync(game=event(111, 1, 2, 50))
        self.post.assert_not_called()

    def test_from_selection_to_first_confirmed_send(self):
        # The first profile has index zero. History and validation must not leak.
        for i in range(90):
            stage = i >= 60
            j = i % 60
            picks = str(int(j < (20 if stage else 40))) + ai.DORMANT[1:]
            outcome = str(int(j < (16 if stage else 32))) + "0" * 9
            self.db.execute(
                """INSERT INTO hi_games(id,league,start,created,source,picks,outcome,trial,phase,state)
                 VALUES(?,'НХЛ',?,?,?,?,?,?,?,'done')""",
                (
                    f"old{i}",
                    i + 1,
                    i,
                    "forward" if stage else "history",
                    picks,
                    outcome,
                    0 if stage else None,
                    int(stage),
                ),
            )
            if i == 59:
                self.assertEqual(ai.review(self.db, "НХЛ", STAMP - 600)["trial"], 0)
        self.assertEqual(ai.review(self.db, "НХЛ", STAMP - 100)["active"], 0)
        self.db.commit()
        self.assertEqual(channel.report(self.db)["total"], 0)
        for e in self.bot.ruscore_history_cache["events"]:
            e["score"][0]["home"] = "3"
        self.sync()
        self.post.assert_called_once()
        text = self.post.call_args.kwargs["json"]["text"]
        self.assertIn("16 из 20", text)
        self.assertIn("ТБ 4,5", text)
        self.assertEqual(channel.report(self.db)["total"], 1)

    def test_second_id_for_same_fixture_is_not_posted(self):
        self.assign()
        self.bot.update_lab([self.game, {**self.game, "id": 112}])
        self.post.assert_called_once()

    def test_archive_survives_database_failure(self):
        with (
            patch.object(lab, "connect", side_effect=lab.sqlite3.OperationalError),
            self.assertLogs(level="ERROR"),
        ):
            self.assertIn(
                "Показываем архив", self.client.get("/telegram").get_data(as_text=True)
            )

    def test_no_send_after_failed_adaptation(self):
        self.assign()
        with patch.dict(os.environ, HOCKEY_PRIORITY_SEND="0"):
            self.sync()
        with (
            patch.object(ai, "update", side_effect=ValueError),
            self.assertLogs(level="ERROR"),
        ):
            self.sync()
        self.post.assert_not_called()

    def test_classic_alone_never_publishes(self):
        batch = self.sync()
        with self.db:
            channel.classic_pick(self.db, batch["111"], {"bet_type": "period"})
        self.sync()
        self.sync(4, self.result())
        self.post.assert_not_called()
        self.assertEqual(channel.report(self.db, True)["wins"], 1)
        self.assertEqual(channel.report(self.db)["total"], 0)

    def test_nhl_next_day_scan_and_no_night_repeat(self):
        self.assign()
        game=event(111,1,2,600)  # 17:00 -> 03:00 next day
        with patch.object(self.bot,"get_updates",return_value=[]), patch.object(
            self.bot,"ruscore_get_events",side_effect=[[],[],[],[game]]*2) as feed:
            self.bot.monitor()
            self.bot.monitor()
            feed.assert_called_with(NOW.date()+timedelta(days=1))
        self.post.assert_called_once()
        self.assertIn("25.12 03:00",self.post.call_args.kwargs["json"]["text"])
        self.assertEqual(lab.dashboard({})["games"],0)
        self.sync(9.25,game)
        self.post.assert_called_once()
        self.sync(14,event(111,1,2,600,[(1,0),(1,1),(0,1)]))
        self.assertEqual(channel.report(self.db)["wins"],1)

    def test_night_no_late_post(self):
        self.assign()
        self.sync(9.25,event(111,1,2,600))
        self.post.assert_not_called()

    def test_day_boundaries(self):
        start=int(datetime(2027,1,1,4,tzinfo=lab.MSK).timestamp())
        for h,ok in [(11,False),(12,True),(19,True),(20,False)]:
            now=int(datetime(2026,12,31,h,tzinfo=lab.MSK).timestamp())
            for league in ("США · НХЛ 26/27","NHL"):
                self.assertEqual(lab.publication_window(league,start,now,(25,60)),ok)
            for league in ("КХЛ","АХЛ","NHLX"):
                self.assertFalse(lab.publication_window(league,start,now,(25,60)))
                self.assertTrue(lab.publication_window(league,start,start-2700,(25,60)))
        self.assertTrue(lab.publication_window("НХЛ",STAMP+2700,STAMP,(25,60)))

    def test_all_ten_markets(self):
        parts = [(2, 1), (1, 0), (1, 1)]
        for idx, key in enumerate(ai.MARKETS):
            for code in "23" if key.startswith("team_") else "1":
                row = {
                    "host": "Home",
                    "guest": "Away",
                    "league": "L",
                    "start": STAMP,
                    "active": idx,
                    "state": "done",
                    "picks": "-" * idx + code,
                    "outcome": ai.encode(lab.outcomes(parts)),
                }
                hit = lab.outcomes(parts)[key][int(code == "3")]
                self.assertEqual(channel.pick(row)["hit"], hit)
                self.assertIn(lab.RULES[key][0], channel.intro(row))
                if code == "3":
                    self.assertIn("· Away", channel.intro(row))
