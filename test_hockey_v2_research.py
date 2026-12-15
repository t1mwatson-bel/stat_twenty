import unittest

from hockey_v2_research import (
    estimate_total_distribution,
    extract_total_markets,
    evaluate_market,
    select_value_bet,
    settlement_probabilities,
    team_pair_match_score,
)


def dist_at(goal_count, mass=1.0):
    values = [0.0] * 12
    values[goal_count] = mass
    return values


class HockeyTotalsResearchTests(unittest.TestCase):
    def test_integer_line_has_push(self):
        result = settlement_probabilities(dist_at(5), 5.0, "over")
        self.assertEqual(result, {"win": 0.0, "push": 1.0, "lose": 0.0})

    def test_quarter_line_splits_stake(self):
        result = settlement_probabilities(dist_at(5), 5.25, "over")
        self.assertAlmostEqual(result["push"], 0.5)
        self.assertAlmostEqual(result["lose"], 0.5)
        self.assertAlmostEqual(result["win"], 0.0)

    def test_quarter_line_under_splits_stake(self):
        result = settlement_probabilities(dist_at(5), 5.25, "under")
        self.assertAlmostEqual(result["push"], 0.5)
        self.assertAlmostEqual(result["win"], 0.5)
        self.assertAlmostEqual(result["lose"], 0.0)

    def test_half_line_has_no_push(self):
        result = settlement_probabilities(dist_at(5), 5.5, "over")
        self.assertEqual(result["lose"], 1.0)
        self.assertEqual(result["push"], 0.0)

    def test_distribution_is_normalized(self):
        matches = []
        for i in range(12):
            matches.append({
                "date": None, "league": "NHL",
                "home_id": "A", "away_id": "B",
                "home_goals": 2 + i % 3, "away_goals": 1 + i % 4,
                "total": 3 + i % 3 + i % 4,
            })
            matches.append({
                "date": None, "league": "NHL",
                "home_id": "B", "away_id": "A",
                "home_goals": 2 + i % 4, "away_goals": 1 + i % 3,
                "total": 3 + i % 4 + i % 3,
            })
        result = estimate_total_distribution("A", "B", matches)
        self.assertAlmostEqual(sum(result["probabilities"]), 1.0, places=8)
        self.assertIn(result["family"], ("poisson", "negative_binomial"))

    def test_normalize_finished_matches(self):
        from hockey_v2_research import normalize_finished_matches
        events = [{
            "status": {"label": "Finished"},
            "time": "2026-12-14T18:00:00Z",
            "_league_name": "NHL",
            "home": {"id": 10, "name": "Home"},
            "away": {"id": 20, "name": "Away"},
            "score": [{"type": "overall", "home": 3, "away": 2}],
        }]
        rows = normalize_finished_matches(events)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["total"], 5)
        self.assertEqual(rows[0]["league"], "NHL")

    def test_team_form_is_filtered_by_league(self):
        matches = []
        for league, home_goals, away_goals in (("NHL", 2, 2), ("AHL", 6, 5)):
            for i in range(6):
                matches.append({
                    "date": None, "league": league,
                    "home_id": "A", "away_id": "B",
                    "home_goals": home_goals, "away_goals": away_goals,
                    "total": home_goals + away_goals,
                })
                matches.append({
                    "date": None, "league": league,
                    "home_id": "B", "away_id": "A",
                    "home_goals": away_goals, "away_goals": home_goals,
                    "total": home_goals + away_goals,
                })
        nhl = estimate_total_distribution("A", "B", matches, league="NHL")
        ahl = estimate_total_distribution("A", "B", matches, league="AHL")
        self.assertLess(nhl["expected_total"], ahl["expected_total"])

    def test_market_parser_reads_over_and_under(self):
        game = {
            "centralBlockEventGroups": [{
                "groupId": 17,
                "events": [[
                    {"type": 9, "parameter": 5.5, "cf": 1.70},
                    {"type": 10, "parameter": 5.5, "cf": 2.20},
                    {"type": 9, "parameter": 6.5, "cf": 2.10},
                ]]
            }]
        }
        self.assertEqual(extract_total_markets(game), [
            {"line": 5.5, "over": 1.7, "under": 2.2},
            {"line": 6.5, "over": 2.1},
        ])

    def test_three_quarter_line_splits_stake(self):
        result = settlement_probabilities(dist_at(6), 5.75, "over")
        self.assertAlmostEqual(result["push"], 0.5)
        self.assertAlmostEqual(result["win"], 0.5)
        self.assertAlmostEqual(result["lose"], 0.0)

    def test_alternative_group_99_totals(self):
        game = {
            "eventGroups": [{
                "groupId": 99,
                "events": [{
                    "market": [
                        {"type": 3827, "parameter": 5.75, "cf": 2.03},
                        {"type": 3828, "parameter": 5.75, "cf": 1.63},
                    ]
                }]
            }]
        }
        self.assertEqual(extract_total_markets(game), [
            {"line": 5.75, "over": 2.03, "under": 1.63},
        ])


    def test_team_pair_match_handles_cyrillic_english_names_and_order(self):
        score, first, second = team_pair_match_score(
            "Динамо Молодечно", "Неман Гродно",
            ["Neman Grodno", "Dinamo Molodechno"],
            ["Dinamo Molodechno", "Neman Grodno"],
        )
        self.assertGreaterEqual(first, 0.80)
        self.assertGreaterEqual(second, 0.80)
        self.assertGreaterEqual(score, 0.80)

    def test_team_pair_match_rejects_unrelated_teams(self):
        score, first, second = team_pair_match_score(
            "Динамо Молодечно", "Неман Гродно",
            ["Boston Bruins"], ["Florida Panthers"],
        )
        self.assertLess(first, 0.80)
        self.assertLess(second, 0.80)


    def test_market_parser_accepts_string_ids_from_api(self):
        game = {
            "centralBlockEventGroups": [{
                "groupId": "17",
                "events": [[
                    {"type": "9", "parameter": "5.5", "cf": "1.70"},
                    {"type": "10", "parameter": "5.5", "cf": "2.20"},
                ]]
            }]
        }
        self.assertEqual(extract_total_markets(game), [
            {"line": 5.5, "over": 1.7, "under": 2.2},
        ])

    def test_value_bet_uses_real_market_odds(self):
        result = evaluate_market(dist_at(6), 5.5, "over", 2.0)
        self.assertAlmostEqual(result["ev"], 1.0)
        selected = select_value_bet(
            dist_at(6), [{"line": 5.5, "over": 2.0}], min_ev=0.03
        )
        self.assertEqual(selected["side"], "over")

    def test_no_odds_means_no_recommendation(self):
        self.assertIsNone(select_value_bet(dist_at(6), [{"line": 5.5}], 0.0))


if __name__ == "__main__":
    unittest.main()
