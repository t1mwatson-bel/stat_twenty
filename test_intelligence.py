"""Integration and lifecycle tests for league-specific selection."""

import json
import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

import hockey_lab as lab
import intelligence as ai
import web_server
from test_hockey_lab import NOW, event, fixtures


class LeagueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, HOCKEY_LAB_DB=os.path.join(tmp.name, "test.db"))
        env.start()
        self.addCleanup(env.stop)
        self.db = lab.connect()
        self.addCleanup(self.db.close)
        ai.init(self.db)
        self.client = web_server.web_app.test_client()
        self.serial = 0

    def add(self, n, selected, hits, *, trial=None, active=None, phase=0):
        for i in range(n):
            self.serial += 1
            self.db.execute(
                """INSERT INTO hi_games
                (id,league,start,created,source,picks,outcome,active,trial,phase,state,host,guest)
                VALUES(?,'НХЛ',?,?,?,?,?,?,?,?,'done','A','B')""",
                (
                    str(self.serial),
                    self.serial + 1,
                    self.serial,
                    "forward" if phase else "history",
                    str(int(i < selected)) + ai.DORMANT[1:],
                    str(int(i < hits)) + "0" * 9,
                    active,
                    trial,
                    phase,
                ),
            )

    def test_promote_then_pause(self):
        self.add(60, 40, 32)
        s = ai.review(self.db, "НХЛ", 60)
        self.assertEqual((s["trial"], s["active"]), (0, None))
        self.assertEqual(ai.view(self.db, [])["ledger"], [])
        self.add(29, 19, 16, trial=0, phase=1)
        self.assertIsNone(ai.review(self.db, "НХЛ", 89)["active"])
        self.add(1, 1, 0, trial=0, phase=1)
        s = ai.review(self.db, "НХЛ", 90)
        self.assertEqual((s["trial"], s["active"]), (None, 0))
        self.assertEqual(ai.view(self.db, [])["done"], 0)
        self.db.commit()
        for path in ["/", "/leagues", "/leagues?league=НХЛ"]:
            self.assertIn("Приоритет", self.client.get(path).get_data(as_text=True))
        self.add(30, 30, 0, active=0, phase=1)
        s = ai.review(self.db, "НХЛ", 120)
        self.assertIsNone(s["active"])
        self.assertEqual(s["log"][0]["action"], "Пауза")
        self.assertEqual(ai.view(self.db, [])["done"], 30)
        self.assertEqual(ai.view(self.db, [], "КХЛ")["done"], 0)
        self.assertEqual(ai.state_for(self.db, "КХЛ")["count"], 0)

    def test_unconfirmed_trial_expires(self):
        self.add(60, 40, 32)
        ai.review(self.db, "НХЛ", 60)
        self.add(80, 19, 19, trial=0, phase=1)
        s = ai.review(self.db, "НХЛ", 140)
        self.assertEqual(s["log"][0]["action"], "Не прошла")
        self.assertIsNone(s["active"])
        self.assertEqual(s["cooldown"]["0"], 180)

    def test_challenger_cannot_replace_stronger_strategy(self):
        s = ai.state_for(self.db, "НХЛ")
        s.update(active=0, trial=1, phase=1)
        ai.save(self.db, "НХЛ", s)
        self.add(30, 20, 17, active=0, trial=1, phase=1)
        self.db.execute("""UPDATE hi_games SET picks=substr(picks,1,1)||substr(picks,1,1)||substr(picks,3),
            outcome=substr(outcome,1,1)||substr(outcome,1,1)||substr(outcome,3)""")
        s = ai.review(self.db, "НХЛ", 30)
        self.assertEqual(s["active"], 0)
        self.assertIsNone(s["trial"])

    def test_reference_and_target_direction(self):
        teams = ai.team_data()
        parts = [(0, 1), (1, 2), (0, 1)]
        for t in range(10):
            ai.add_match(teams, "h", "a", t, parts)
        encoded = ai.signals(teams, "h", "a", 10000)
        self.assertEqual(len(encoded), 300)
        self.assertEqual(set(encoded[180:]), {"-"})
        ref = lab.select([lab.form(parts, 0)] * 10, [lab.form(parts, 1)] * 10)
        self.assertEqual(encoded[120:130], "".join(str(ref[m]) for m in ai.MARKETS))
        outcome = ai.encode(lab.outcomes(parts))
        self.assertEqual(ai.observe("3", outcome, 4), (1, 0.5))
        self.assertEqual(ai.observe("2", outcome, 4), (0, 0.5))

    def test_strict_history_and_freeze(self):
        for i in range(12):
            self.db.execute(
                "INSERT INTO history VALUES(?,?,?,?,?,?)",
                (str(i), "НХЛ", "1", "2", i * 86400, json.dumps([[2, 1]] * 3)),
            )
        game = ("x", "НХЛ", "1", "2", "A", "B", 5 * 86400 + 1800, 5 * 86400)
        ai.update(self.db, {"x": game}, game[-1], lab.outcomes)
        frozen = self.db.execute("SELECT picks FROM hi_games WHERE id='x'").fetchone()[
            0
        ]
        self.assertEqual(set(frozen[60:]), {"-"})
        self.assertEqual(frozen[0], "1")
        self.db.execute("UPDATE history SET periods='[[0,0],[0,0],[0,0]]'")
        ai.update(self.db, {"x": game}, game[-1] + 60, lab.outcomes)
        self.assertEqual(
            self.db.execute("SELECT picks FROM hi_games WHERE id='x'").fetchone()[0],
            frozen,
        )
        self.db.execute(
            "INSERT INTO history VALUES(?,?,?,?,?,?)",
            (*game[:4], game[-2], "[[1,1],[1,1],[2,1]]"),
        )
        ai.update(self.db, {}, game[-2] + 10800, lab.outcomes)
        self.assertEqual(
            self.db.execute("SELECT score FROM hi_games WHERE id='x'").fetchone()[0],
            "4:3",
        )

    def sync(self, events, history):
        return lab.tick(
            events,
            history,
            NOW,
            lambda e: datetime.fromisoformat(e["time"]),
            lambda e: e["status"]["label"] == "ended",
            None,
        )

    def test_cancellation_with_short_history(self):
        self.sync([event(111, 1, 2, 45)], fixtures()[:5])
        self.sync([event(111, 1, 2, 45, status="cancelled")], [])
        self.assertEqual(
            self.db.execute("SELECT state FROM hi_games WHERE id='111'").fetchone()[0],
            "void",
        )

    def test_isolated_rollback(self):
        def fail(db, *_args):
            db.execute("INSERT INTO hi_state VALUES('bad','{}')")
            raise ValueError("simulated failure")

        with (
            patch.object(ai, "update", side_effect=fail),
            self.assertLogs(level="ERROR"),
        ):
            self.assertEqual(self.sync([event(111, 1, 2, 45)], fixtures()), (1, 1))
        self.assertTrue(lab.dashboard({})["meta"]["adaptive_error"])
        self.assertIsNone(
            self.db.execute("SELECT * FROM hi_state WHERE league='bad'").fetchone()
        )
        with (
            patch.object(lab, "connect", side_effect=AssertionError),
            patch.object(web_server, "_load_stats_web", return_value=([], "")),
        ):
            self.assertEqual(self.client.get("/telegram?mode=archive").status_code, 200)
            self.assertEqual(self.client.get("/lab?mode=archive").status_code, 200)


if __name__ == "__main__":
    unittest.main()
