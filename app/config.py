import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_env_file():
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


load_env_file()


def _int(name, default):
    raw = os.environ.get(name, "")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


class Config:
    ENV = os.environ.get("APP_ENV", "development")
    PORT = _int("PORT", 8790)
    HOST = os.environ.get("HOST", "127.0.0.1")
    APP_URL = os.environ.get("APP_URL", "http://localhost:8790")
    DATABASE_URL = os.environ.get("DATABASE_URL", "")
    SECRET_KEY = os.environ.get("SECRET_KEY", "")
    ENCRYPTION_KEY = os.environ.get("ENCRYPTION_KEY", "")
    TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_BOT_USERNAME = os.environ.get("TELEGRAM_BOT_USERNAME", "kaidofleet_bot")
    UNIT_BOT_TOKEN = os.environ.get("UNIT_BOT_TOKEN", "")
    UNIT_BOT_USERNAME = os.environ.get("UNIT_BOT_USERNAME", "").lstrip("@")
    UNIT_BOT_COMPANIES = {int(x) for x in os.environ.get("UNIT_BOT_COMPANIES", "").replace(" ", "").split(",") if x}
    COMPANY_BOT_TOKENS = {
        int(company): os.environ.get(key[:-len("_ALERTS")] + "_TOKEN", "")
        for key, flag in os.environ.items() if key.endswith("_BOT_ALERTS") and flag == "1"
        for company in os.environ.get(key[:-len("_ALERTS")] + "_COMPANIES", "").replace(" ", "").split(",") if company
    }
    COMPANY_BOT_NAMES = {
        int(company): os.environ.get(key[:-len("_ALERTS")] + "_USERNAME", "").lstrip("@")
        for key, flag in os.environ.items() if key.endswith("_BOT_ALERTS") and flag == "1"
        for company in os.environ.get(key[:-len("_ALERTS")] + "_COMPANIES", "").replace(" ", "").split(",") if company
    }
    GROUP_BOT_TOKENS = {
        int(company): os.environ.get(key[:-len("_GROUPS")] + "_TOKEN", "")
        for key, flag in os.environ.items() if key.endswith("_BOT_GROUPS") and flag == "1"
        for company in os.environ.get(key[:-len("_GROUPS")] + "_COMPANIES", "").replace(" ", "").split(",") if company
    }
    FUEL_AUTOSEND = os.environ.get("FUEL_AUTOSEND", "") == "1"
    MUTE_NEW_GROUPS = os.environ.get("MUTE_NEW_GROUPS", "") == "1"
    TEST_GROUPS = {int(x) for x in os.environ.get("TEST_GROUPS", "").replace(" ", "").split(",") if x}
    AI_PHOTO_MODEL = os.environ.get("AI_PHOTO_MODEL", "claude-sonnet-5-5")
    UPDATER_PHOTO_MODEL = os.environ.get("UPDATER_PHOTO_MODEL", "claude-haiku-5-5")
    CODE_TTL_MINUTES = _int("CODE_TTL_MINUTES", 10)
    SESSION_IDLE_HOURS = _int("SESSION_IDLE_HOURS", 12)
    SESSION_MAX_HOURS = _int("SESSION_MAX_HOURS", 168)
    MAX_PASSWORD_ATTEMPTS = _int("MAX_PASSWORD_ATTEMPTS", 5)
    MAX_CODE_ATTEMPTS = _int("MAX_CODE_ATTEMPTS", 5)
    LOCKOUT_MINUTES = _int("LOCKOUT_MINUTES", 15)
    HCAPTCHA_SITE_KEY = os.environ.get("HCAPTCHA_SITE_KEY", "")
    HCAPTCHA_SECRET = os.environ.get("HCAPTCHA_SECRET", "")
    BILLING_RATE = float(os.environ.get("BILLING_RATE", "4"))
    BILLING_MINIMUM = float(os.environ.get("BILLING_MINIMUM", "40"))
    TIMEZONE = os.environ.get("TIMEZONE", "America/Chicago")
    BEHIND_PROXY = os.environ.get("BEHIND_PROXY", "false").lower() == "true"
    SAMSARA_BASE_URL = os.environ.get("SAMSARA_BASE_URL", "https://api.samsara.com")
    HORIZON_BASE_URL = os.environ.get("HORIZON_BASE_URL", "https://api.hosconnect.com/v1")
    ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
    AI_MODEL = os.environ.get("AI_MODEL", "claude-sonnet-5-5")
    AI_CHAT_MODEL = os.environ.get("AI_CHAT_MODEL", "") or os.environ.get("AI_MODEL", "claude-sonnet-5-5")
    AI_DAILY_USD = float(os.environ.get("AI_DAILY_USD", "0.20"))
    SHOP_RADIUS_MILES = _int("SHOP_RADIUS_MILES", 50)
    DIESEL_PRICE = float(os.environ.get("DIESEL_PRICE", "3.85"))
    TRUCK_MPG = float(os.environ.get("TRUCK_MPG", "6.5"))
    IDLE_GALLONS_PER_HOUR = float(os.environ.get("IDLE_GALLONS_PER_HOUR", "0.8"))
    ROAD_SPEED_MPH = float(os.environ.get("ROAD_SPEED_MPH", "50"))
    GOOGLE_MAPS_API_KEY = os.environ.get("GOOGLE_MAPS_API_KEY", "")
    GOOGLE_MAPS_BROWSER_KEY = os.environ.get("GOOGLE_MAPS_BROWSER_KEY", "") or GOOGLE_MAPS_API_KEY
    TOMTOM_API_KEY = os.environ.get("TOMTOM_API_KEY", "")
    GOOGLE_DAILY_CALLS = _int("GOOGLE_DAILY_CALLS", 30)


config = Config()
IS_PROD = config.ENV == "production"

if not config.DATABASE_URL:
    raise RuntimeError("DATABASE_URL is not set")
if len(config.SECRET_KEY) < 32:
    raise RuntimeError("SECRET_KEY must be at least 32 characters")
if len(config.ENCRYPTION_KEY) < 32:
    raise RuntimeError("ENCRYPTION_KEY must be at least 32 characters")
