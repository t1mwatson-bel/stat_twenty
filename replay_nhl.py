"""Offline only. Run python replay_nhl.py DIRECTORY to print adaptive_reference.json."""

import json
import os
import sys
import tempfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import hockey_lab as lab
import intelligence as ai


def replay(folder, scratch):
    import pyarrow.parquet as pq

    results = {}
    for year in [2024, 2025, 2026]:
        season = f"{year - 1}/{str(year)[-2:]}"
        league = "Северная Америка · НХЛ " + season
        os.environ["HOCKEY_LAB_DB"] = str(scratch / f"replay{year}.sqlite")
        db = lab.connect()
        ai.init(db)
        games = sorted(
            [
                g
                for g in pq.read_table(
                    folder / f"nhl_schedule_{year}.parquet"
                ).to_pylist()
                if g["game_type"] == "R"
            ],
            key=lambda x: x["game_time"],
        )
        assert len(games) == len({g["game_id"] for g in games}) == 1312
        goals = defaultdict(list)
        for r in pq.read_table(
            folder / f"scoring_{year}.parquet",
            columns=["game_id", "period_number", "period_type", "teamAbbrev.default"],
        ).to_pylist():
            if r["period_type"] == "REG":
                goals[r["game_id"]].append(
                    (r["period_number"], r["teamAbbrev.default"])
                )
        days = defaultdict(list)
        for g in games:
            h, a = g["home_team_abbr"], g["away_team_abbr"]
            parts = [[0, 0] for _ in range(3)]
            for i, t in goals[g["game_id"]]:
                assert t in (h, a) and 1 <= i <= 3
                parts[i - 1][int(t == a)] += 1
            x, z, _ = lab.form(parts, 0)
            assert (x == g["home_score"] and z == g["away_score"] and x != z) or (
                x == z and sorted([g["home_score"], g["away_score"]]) == [x, x + 1]
            )
            dt = datetime.fromisoformat(g["game_time"])
            stamp = int(dt.timestamp())
            uid = str(g["game_id"])
            game = (
                uid,
                league,
                h,
                a,
                g["home_team_name"],
                g["away_team_name"],
                stamp,
                stamp - 3600,
            )
            days[dt.astimezone(ZoneInfo("America/New_York")).date()].append(
                (game, parts)
            )
        for entries in days.values():
            for game, parts in entries:
                ai.update(db, {game[0]: game}, game[-1], lab.outcomes)
            for game, parts in entries:
                db.execute(
                    "INSERT INTO history VALUES(?,?,?,?,?,?)",
                    (*game[:4], game[-2], json.dumps(parts)),
                )
            ai.update(db, {}, entries[-1][0][-2] + 10800, lab.outcomes)
        db.commit()
        data = ai.view(db, [league])
        total = data["done"]
        wins = data["hits"]
        results[season] = {"total": total, "wins": wins, "games": len(games)}
        db.close()
    return results


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("python replay_nhl.py DIRECTORY")
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(replay(Path(sys.argv[1]), Path(tmp)), indent=2))
