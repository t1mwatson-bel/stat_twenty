# -*- coding: utf-8 -*-
"""Исследовательская модель хоккейных тоталов. Не отправляет ставки и не меняет данные бота."""
from __future__ import annotations

from datetime import datetime, timezone
from math import exp, lgamma, log
from typing import Any


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 10_000_000_000:
            ts /= 1000
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def normalize_finished_matches(events: list[dict], date_parser=None) -> list[dict]:
    """Преобразует Ruscore-подобные события в безопасный единый формат."""
    rows = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        status = event.get("status") or {}
        status_text = (str(status.get("label", "")) + " " +
                       str(status.get("shortName", ""))).lower()
        if status.get("isLive") or not any(
            marker in status_text
            for marker in ("ended", "finished", "completed", "final",
                           "заверш", "окончен", "закончен")
        ):
            continue

        score = event.get("score") or []
        overall = next((x for x in score
                        if isinstance(x, dict) and x.get("type") == "overall"), None)
        if not overall:
            continue
        try:
            home_goals = int(overall.get("home"))
            away_goals = int(overall.get("away"))
        except (TypeError, ValueError):
            continue
        if home_goals < 0 or away_goals < 0:
            continue

        home, away = event.get("home") or {}, event.get("away") or {}
        home_id, away_id = home.get("id"), away.get("id")
        if home_id is None or away_id is None:
            continue
        raw_date = event.get("time")
        match_date = date_parser(event) if date_parser else _as_datetime(raw_date)
        rows.append({
            "date": match_date,
            "league": str(event.get("_league_name") or event.get("league") or ""),
            "home_id": str(home_id),
            "away_id": str(away_id),
            "home_goals": home_goals,
            "away_goals": away_goals,
            "total": home_goals + away_goals,
        })
    rows.sort(key=lambda row: row["date"] or datetime(1970, 1, 1, tzinfo=timezone.utc))
    return rows


def _weighted_mean(values: list[float], dates: list[datetime | None] | None = None,
                   half_life_days: float = 30.0) -> float | None:
    if not values:
        return None
    valid_dates = [d for d in (dates or []) if isinstance(d, datetime)]
    if len(valid_dates) == len(values):
        latest = max(valid_dates)
        weights = [
            exp(-log(2) * max(0.0, (latest - d).total_seconds() / 86400.0)
                / half_life_days)
            for d in valid_dates
        ]
    else:
        # If the feed has no usable dates, use a deterministic recency fallback.
        weights = [exp(-log(2) * (len(values) - 1 - i) / 8.0)
                   for i in range(len(values))]
    denom = sum(weights)
    return sum(v * w for v, w in zip(values, weights)) / denom


def _shrink(value: float | None, sample_size: int, prior: float,
            prior_strength: float = 5.0) -> float:
    if value is None:
        return prior
    return (value * sample_size + prior * prior_strength) / (sample_size + prior_strength)


def _team_games(matches: list[dict], team_id: str, venue: str | None = None,
                league: str | None = None) -> list[dict]:
    result = []
    for row in matches:
        if league and row.get("league") != league:
            continue
        if venue == "home" and row["home_id"] != team_id:
            continue
        if venue == "away" and row["away_id"] != team_id:
            continue
        if row["home_id"] == team_id or row["away_id"] == team_id:
            result.append(row)
    return result


def _team_for_against(row: dict, team_id: str) -> tuple[int, int]:
    if row["home_id"] == team_id:
        return row["home_goals"], row["away_goals"]
    return row["away_goals"], row["home_goals"]


def estimate_total_distribution(home_id: str, away_id: str, matches: list[dict],
                                form_count: int = 10,
                                prior_strength: float = 5.0,
                                league: str | None = None) -> dict:
    """Оценивает суммарные голы через домашние/гостевые GF/GA и NB/Poisson."""
    if not matches:
        raise ValueError("Для оценки нужна история завершённых матчей")

    if league is None:
        league_counts = {}
        for row in matches:
            name = row.get("league")
            if name:
                league_counts[name] = league_counts.get(name, 0) + 1
        league = max(league_counts, key=league_counts.get) if league_counts else None
    league_matches = [m for m in matches if league and m.get("league") == league]
    league_matches = league_matches or matches
    league_team_mean = (
        sum(m["total"] for m in league_matches) / len(league_matches) / 2.0
    )

    home_all = _team_games(matches, str(home_id), league=league)
    away_all = _team_games(matches, str(away_id), league=league)
    home_venue = _team_games(matches, str(home_id), "home", league)
    away_venue = _team_games(matches, str(away_id), "away", league)
    if len(home_all) < 3 or len(away_all) < 3:
        raise ValueError("Недостаточно матчей одной или обеих команд (минимум 3)")

    def form(rows, team_id, index):
        sample = rows[-form_count:]
        gf, ga = zip(*[_team_for_against(r, team_id) for r in sample])
        dates = [r.get("date") for r in sample]
        values = list(gf if index == "gf" else ga)
        return _weighted_mean(values, dates), len(sample)

    hgf, hn1 = form(home_venue or home_all, str(home_id), "gf")
    hga, hn2 = form(home_venue or home_all, str(home_id), "ga")
    agf, an1 = form(away_venue or away_all, str(away_id), "gf")
    aga, an2 = form(away_venue or away_all, str(away_id), "ga")

    # Home attack vs away defence; away attack vs home defence.
    expected_home = (_shrink(hgf, hn1, league_team_mean, prior_strength) +
                     _shrink(aga, an2, league_team_mean, prior_strength)) / 2.0
    expected_away = (_shrink(agf, an1, league_team_mean, prior_strength) +
                     _shrink(hga, hn2, league_team_mean, prior_strength)) / 2.0
    mean = max(0.5, min(12.0, expected_home + expected_away))

    league_totals = [float(m["total"]) for m in league_matches]
    if len(league_totals) >= 5:
        avg = sum(league_totals) / len(league_totals)
        variance = sum((x - avg) ** 2 for x in league_totals) / (len(league_totals) - 1)
        # Shrink noisy variance toward modest hockey over-dispersion.
        variance = 0.5 * variance + 0.5 * max(avg, avg * 1.25)
    else:
        variance = mean * 1.25

    if variance > mean + 1e-8:
        dispersion = max(0.15, mean * mean / (variance - mean))
        p = dispersion / (dispersion + mean)
        distribution = []
        for goals in range(41):
            log_prob = (lgamma(goals + dispersion) - lgamma(dispersion)
                        - lgamma(goals + 1) + dispersion * log(p)
                        + goals * log(1.0 - p))
            distribution.append(exp(log_prob))
        family = "negative_binomial"
    else:
        distribution = [exp(-mean + goals * log(mean) - lgamma(goals + 1))
                        for goals in range(41)]
        family = "poisson"

    mass = sum(distribution)
    distribution = [x / mass for x in distribution]
    return {
        "expected_home": expected_home,
        "expected_away": expected_away,
        "expected_total": mean,
        "variance": variance,
        "family": family,
        "probabilities": distribution,
        "sample_home": len(home_all),
        "sample_away": len(away_all),
    }


def _single_line_result(goals: int, line: float, side: str) -> str:
    if goals == line:
        return "push"
    won = goals > line if side == "over" else goals < line
    return "win" if won else "lose"


def settlement_probabilities(distribution: list[float], line: float,
                              side: str) -> dict:
    """Вероятности win/push/lose с корректным делением четвертных азиатских линий."""
    if side not in ("over", "under"):
        raise ValueError("side должен быть 'over' или 'under'")
    quarter = round(line * 4) / 4
    if abs(quarter - line) > 1e-8:
        raise ValueError("Поддерживаются линии с шагом 0.25")
    if int(round(line * 4)) % 2 == 0:
        component_lines = [(line, 1.0)]
    else:
        lower = int(line * 2) / 2
        upper = lower + 0.5
        component_lines = [(lower, 0.5), (upper, 0.5)]

    result = {"win": 0.0, "push": 0.0, "lose": 0.0}
    for goals, probability in enumerate(distribution):
        for component_line, fraction in component_lines:
            outcome = _single_line_result(goals, component_line, side)
            result[outcome] += probability * fraction
    return result


def evaluate_market(distribution: list[float], line: float, side: str,
                    odds: float) -> dict:
    if odds <= 1.0:
        raise ValueError("Коэффициент должен быть больше 1.0")
    probs = settlement_probabilities(distribution, line, side)
    ev = probs["win"] * (odds - 1.0) - probs["lose"]
    return {
        "line": float(line), "side": side, "odds": float(odds),
        **probs, "ev": ev,
    }


def select_value_bet(distribution: list[float], markets: list[dict],
                     min_ev: float = 0.03) -> dict | None:
    """Выбирает рынок только при положительном EV; не подставляет оценочные кэфы."""
    candidates = []
    for market in markets or []:
        try:
            for side in ("over", "under"):
                odds = market.get(side)
                if odds is None:
                    continue
                candidate = evaluate_market(
                    distribution, float(market["line"]), side, float(odds)
                )
                if candidate["ev"] >= min_ev:
                    candidates.append(candidate)
        except (KeyError, TypeError, ValueError):
            continue
    return max(candidates, key=lambda x: x["ev"]) if candidates else None


def _walk_event_items(value):
    if isinstance(value, dict):
        if "type" in value and ("parameter" in value or "cf" in value):
            yield value
        else:
            for child in value.values():
                yield from _walk_event_items(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_event_items(child)


_CYRILLIC_TO_LATIN = str.maketrans({
    "а":"a", "б":"b", "в":"v", "г":"g", "д":"d", "е":"e", "ё":"yo",
    "ж":"zh", "з":"z", "и":"i", "й":"y", "к":"k", "л":"l", "м":"m",
    "н":"n", "о":"o", "п":"p", "р":"r", "с":"s", "т":"t", "у":"u",
    "ф":"f", "х":"kh", "ц":"ts", "ч":"ch", "ш":"sh", "щ":"shch",
    "ъ":"", "ы":"y", "ь":"", "э":"e", "ю":"yu", "я":"ya",
})


def _team_key(value: Any) -> str:
    return "".join(ch for ch in str(value or "").lower().translate(_CYRILLIC_TO_LATIN)
                   if ch.isalnum())


def _team_similarity(left: str, right: str) -> float:
    from difflib import SequenceMatcher
    a, b = _team_key(left), _team_key(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if min(len(a), len(b)) >= 5 and (a in b or b in a):
        return 0.94
    ratio = SequenceMatcher(None, a, b).ratio()
    # Token overlap tolerates prefixes such as HC/HK and minor name variants.
    at = {x for x in __import__("re").split(r"[^a-z0-9]+", str(left).lower().translate(_CYRILLIC_TO_LATIN)) if len(x) > 2}
    bt = {x for x in __import__("re").split(r"[^a-z0-9]+", str(right).lower().translate(_CYRILLIC_TO_LATIN)) if len(x) > 2}
    overlap = len(at & bt) / max(1, min(len(at), len(bt)))
    return max(ratio, overlap * 0.92)


def team_pair_match_score(team1: str, team2: str,
                          candidates1: list[str], candidates2: list[str]) -> tuple[float, float, float]:
    """Returns best pair score and per-team scores, independent of home/away order."""
    direct1 = max((_team_similarity(team1, name) for name in candidates1), default=0.0)
    direct2 = max((_team_similarity(team2, name) for name in candidates2), default=0.0)
    reverse1 = max((_team_similarity(team1, name) for name in candidates2), default=0.0)
    reverse2 = max((_team_similarity(team2, name) for name in candidates1), default=0.0)
    direct = min(direct1, direct2)
    reverse = min(reverse1, reverse2)
    if reverse > direct:
        return reverse, reverse1, reverse2
    return direct, direct1, direct2


def extract_total_markets(game: dict) -> list[dict]:
    """Извлекает ТБ/ТМ из group 17 (type 9/10) и альтернативной group 99."""
    found: dict[float, dict] = {}
    sources = []
    for key in ("centralBlockEventGroups", "eventGroups"):
        sources.extend(game.get(key) or [])

    for group in sources:
        if not isinstance(group, dict):
            continue
        try:
            group_id = int(group.get("groupId"))
        except (TypeError, ValueError):
            continue
        if group_id not in (17, 99):
            continue
        for item in _walk_event_items(group.get("events") or []):
            try:
                line = float(item.get("parameter"))
                odds = float(item.get("cf"))
            except (TypeError, ValueError):
                continue
            if odds <= 1.0:
                continue
            try:
                event_type = int(item.get("type"))
            except (TypeError, ValueError):
                continue
            side = ("over" if event_type in (9, 3827)
                    else "under" if event_type in (10, 3828) else None)
            if side is None:
                continue
            slot = found.setdefault(line, {"line": line})
            # Group 17 is the primary market; don't overwrite it with group 99.
            if side not in slot or group_id == 17:
                slot[side] = odds

    return [found[line] for line in sorted(found)]


def market_for_match(game: dict, expected_line: float | None = None) -> dict | None:
    markets = extract_total_markets(game)
    if not markets:
        return None
    if expected_line is None:
        return {"markets": markets}
    return min(markets, key=lambda item: abs(item["line"] - expected_line))
