# -*- coding: utf-8 -*-
"""Настройки хоккейного бота OLD.

Сохраняем исходные имена переменных и поддерживаем дополнительные
legacy-имена для ID Telegram-чата, чтобы конфиг не зависел от одного алиаса.
"""
import os
import pytz


# =====================================================================
# ENV — исходные имена переменных окружения
# =====================================================================

BOT_TOKEN = os.getenv("BOT_TOKEN") or os.getenv("BOT_TOKEN_PROGNOZ")

# Основные исходные имена + распространённые legacy-имена.
# Значения на Bothost переименовывать не требуется.
CHANNEL_PROGNOZ = (
    os.getenv("CHAT_ID_21")
    or os.getenv("CHANNEL_PROGNOZ")
    or os.getenv("CHAT_ID")
    or os.getenv("CHANNEL_ID")
    or os.getenv("TELEGRAM_CHAT_ID")
)
CHAT_ID = CHANNEL_PROGNOZ
CHANNEL_STATS = os.getenv("CHANNEL_STATS")

if not BOT_TOKEN:
    raise RuntimeError("Не задан BOT_TOKEN или BOT_TOKEN_PROGNOZ")
if not CHAT_ID:
    raise RuntimeError(
        "Не найден ID Telegram-чата: проверь переменную CHAT_ID_21, "
        "CHANNEL_PROGNOZ, CHAT_ID, CHANNEL_ID или TELEGRAM_CHAT_ID"
    )


# =====================================================================
# TIME / DASHBOARD
# =====================================================================

MOSCOW_TZ = pytz.timezone("Europe/Moscow")
STATS_SITE_URL = os.getenv("STATS_SITE_URL") or "https://bot-1787342419-7555-timwatgrz.bothost.tech"


# =====================================================================
# LEAGUES
# =====================================================================

LEAGUE_KEYWORDS = [
    "Беларусь", "Экстралига",
    "НХЛ", "NHL", "АХЛ", "AHL",
    "Liiga", "Финляндия",
    "DEL", "Германия",
    "SHL", "Швеция", "Аллсвенскан",
    "NL", "Швейцария",
    "Чехия", "Университетская",
    "Австрия", "ICEHL",
    "Словакия", "Tipsport",
    "Норвегия", "Дания", "Франция", "Великобритания",
]


# =====================================================================
# RUSCORE
# =====================================================================

RUSCORE_URL = "https://api-statistics.ruscore.ru/v1/events"
RUSCORE_APP_ID = "ruscore"
RUSCORE_API_KEY = os.getenv("RUSCORE_API_KEY", "")
RUSCORE_SPORT = 5
RUSCORE_TIMEOUT = 15
RUSCORE_HISTORY_DAYS = 30
RUSCORE_CACHE_SEC = 3600
RUSCORE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 YaBrowser/26.8.0.0 Safari/537.36",
    "Accept": "*/*",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
    "Origin": "https://ruscore.ru",
    "Referer": "https://ruscore.ru/",
}


# =====================================================================
# 1XBET
# =====================================================================

XBET_URL = "https://1xlite-9737.pro/service-api/main-line-feed/v3/games1x2"
XBET_LEAGUE_IDS = {
    "NHL": 30619,
    "Czech": 1329569,
    "Belarus": 1706943,
    "Slovakia": 26279,
}
XBET_PARAMS = {
    "cfView": 3,
    "count": 40,
    "fcountry": 1,
    "gr": 415,
    "grMode": 4,
    "lng": "ru",
    "ref": 7,
    "selectedMs": "1.2,2.2,10.2",
}
XBET_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/150.0.0.0 YaBrowser/26.8.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru,en;q=0.9",
    "x-app-n": "__BETTING_APP__",
    "x-requested-with": "XMLHttpRequest",
    "x-svc-source": "__BETTING_APP__",
    "Referer": "https://1xlite-9737.pro/ru/line/ice-hockey",
}
XBET_CACHE_SEC = 240


# =====================================================================
# BOT LOGIC
# =====================================================================

HISTORY_COUNT = 10
H2H_COUNT = 10
PERIOD_THRESHOLD = 0.70
TOTAL_LINES = [4.5, 5.5, 6.5]
TOTAL_MARGIN = 1.0
SEND_BEFORE_MAX = 60
SEND_BEFORE_MIN = 25
CHECK_AFTER_HOURS = 3
MAX_WAIT_HOURS = 6
UPDATE_INTERVAL = 300
SLEEP_START = 1
SLEEP_END = 12


# =====================================================================
# DATA FILES — существующие имена файлов сохранены
# =====================================================================

PREDICTIONS_FILE = "predictions.json"
STATS_FILE = "stats.json"
REPORT_FILE = "report.txt"
STATE_FILE = "state.json"


# =====================================================================
# RESEARCH MODEL
# =====================================================================

# По умолчанию включён только расчёт в логах; Telegram и основная статистика
# этим модулем не изменяются. Флаг можно выключить через HOCKEY_V2_SHADOW=0.
HOCKEY_V2_SHADOW = os.getenv("HOCKEY_V2_SHADOW", "1").strip().lower() not in (
    "0", "false", "no", "off"
)

print("✅ Настройки хоккейного бота загружены", flush=True)
