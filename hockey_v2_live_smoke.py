# -*- coding: utf-8 -*-
"""Read-only live smoke test for the hockey research feeds. Never sends Telegram messages."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

from hockey_v2_research import extract_total_markets, normalize_finished_matches

XBET_URL = "https://1xlite-9737.pro/service-api/main-line-feed/v3/games1x2"
XBET_PARAMS = {
    "cfView": 3, "count": 40, "fcountry": 1, "gr": 415,
    "grMode": 4, "lng": "ru", "ref": 7,
    "selectedMs": "1.2,2.2,10.2",
}
XBET_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru,en;q=0.9",
    "x-app-n": "__BETTING_APP__",
    "x-requested-with": "XMLHttpRequest",
    "x-svc-source": "__BETTING_APP__",
    "Referer": "https://1xlite-9737.pro/ru/line/ice-hockey",
}


def walk_games(value):
    if isinstance(value, dict):
        if isinstance(value.get("opponent1"), dict) and isinstance(value.get("opponent2"), dict):
            yield value
            return
        for child in value.values():
            yield from walk_games(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk_games(child)


def check_xbet():
    print("=== 1XBET LIVE FEED (read-only) ===", flush=True)
    response = requests.get(XBET_URL, params=XBET_PARAMS, headers=XBET_HEADERS, timeout=25)
    print(f"HTTP: {response.status_code}", flush=True)
    print(f"Content-Type: {response.headers.get('content-type', '-')}", flush=True)
    response.raise_for_status()
    payload = response.json()
    print(f"Root type: {type(payload).__name__}", flush=True)
    if isinstance(payload, dict):
        print(f"Root keys: {','.join(list(payload.keys())[:30])}", flush=True)

    games = list(walk_games(payload))
    print(f"Discovered hockey event objects: {len(games)}", flush=True)
    if not games:
        raise RuntimeError("No event objects with opponent1/opponent2 found in live 1xBet response")

    with_markets = 0
    for index, game in enumerate(games):
        one = game.get("opponent1") or {}
        two = game.get("opponent2") or {}
        league = game.get("liga") or {}
        markets = extract_total_markets(game)
        if markets:
            with_markets += 1
        if index < 12:
            print(
                "MATCH | "
                + str(one.get("fullName") or one.get("fullNameEng") or "?")
                + " - "
                + str(two.get("fullName") or two.get("fullNameEng") or "?")
                + " | league=" + str(league.get("name") or league.get("nameEng") or "?")
                + " | total_markets=" + str(len(markets))
                + " | sample=" + str(markets[:4]),
                flush=True,
            )
    print(f"Events with parsed totals: {with_markets}/{len(games)}", flush=True)
    if with_markets == 0:
        raise RuntimeError("Events found, but hockey_v2_research.extract_total_markets parsed zero totals")


def check_ruscore():
    print("=== RUSCORE LIVE HISTORY (read-only) ===", flush=True)
    api_key = os.getenv("RUSCORE_API_KEY", "").strip()
    if not api_key:
        print("SKIP: RUSCORE_API_KEY is not configured as a GitHub Actions secret.", flush=True)
        return
    tz = ZoneInfo("Europe/Moscow")
    today = datetime.now(tz).date()
    all_events = []
    for offset in (1, 2, 3):
        day = today - timedelta(days=offset)
        params = {
            "app_id": "ruscore", "api_key": api_key, "lang": "ru",
            "tz": "Europe/Moscow", "sport": 5, "date": day.isoformat(),
        }
        response = requests.get(
            "https://api-statistics.ruscore.ru/v1/events",
            params=params,
            headers={"User-Agent": "Mozilla/5.0", "Origin": "https://ruscore.ru",
                     "Referer": "https://ruscore.ru/"},
            timeout=25,
        )
        print(f"Ruscore {day}: HTTP {response.status_code}", flush=True)
        response.raise_for_status()
        payload = response.json()
        leagues = payload.get("data", []) if isinstance(payload, dict) else []
        events_count = sum(
            len(x.get("events", []) or []) for x in leagues if isinstance(x, dict)
        )
        all_events.extend(
            event
            for league in leagues if isinstance(league, dict)
            for event in (league.get("events", []) or [])
            if isinstance(event, dict)
        )
        print(f"  leagues={len(leagues)} events={events_count}", flush=True)

    rows = normalize_finished_matches(all_events)
    print(f"Finished matches normalized: {len(rows)}", flush=True)
    if rows:
        print(f"Sample normalized row: {rows[-1]}", flush=True)
    if not rows:
        raise RuntimeError("Ruscore returned no normalized finished hockey matches")


if __name__ == "__main__":
    try:
        check_xbet()
        check_ruscore()
    except Exception as exc:
        print(f"LIVE SMOKE TEST FAILED: {type(exc).__name__}: {exc}", flush=True)
        sys.exit(1)
