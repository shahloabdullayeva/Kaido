import contextvars
import json
import time

import requests

from .config import config
from .logs import get, redact

API = "https://api.telegram.org"
log = get("telegram")


class TelegramDown(Exception):
    pass


_tokens = {}


OVERRIDE = contextvars.ContextVar("bot_token", default=None)


_group_tokens = {}
GROUP_TOKEN_SECONDS = 600


def token_for(chat_id):
    if OVERRIDE.get():
        return OVERRIDE.get()
    if not (config.COMPANY_BOT_TOKENS or config.GROUP_BOT_TOKENS) or not chat_id:
        return config.TELEGRAM_BOT_TOKEN
    try:
        key = int(chat_id)
    except (TypeError, ValueError):
        return config.TELEGRAM_BOT_TOKEN
    if key > 0:
        if key not in _tokens:
            from .db import one
            from .onboarding import company_bot
            user = one("select id from users where telegram_chat_id = %s", (key,))
            bot = company_bot(user["id"]) if user else None
            _tokens[key] = bot["token"] if bot else None
        return _tokens[key] or config.TELEGRAM_BOT_TOKEN
    cached = _group_tokens.get(key)
    if not cached or time.time() - cached[1] > GROUP_TOKEN_SECONDS:
        from .db import one
        row = one("select company_id from alert_groups where chat_id = %s", (key,)) or one(
            "select company_id from trucks where telegram_chat_id = %s order by id limit 1", (key,))
        token = None
        if row:
            token = config.COMPANY_BOT_TOKENS.get(row["company_id"])
            if not token and config.GROUP_BOT_TOKENS.get(row["company_id"]):
                token = config.GROUP_BOT_TOKENS[row["company_id"]] if member(config.GROUP_BOT_TOKENS[row["company_id"]], key) else None
        cached = (token, time.time())
        _group_tokens[key] = cached
    return cached[0] or config.TELEGRAM_BOT_TOKEN


def member(token, chat_id):
    try:
        response = requests.get(f"https://api.telegram.org/bot{token}/getChatMember",
                                params={"chat_id": chat_id, "user_id": token.split(":")[0]}, timeout=10)
        status = ((response.json().get("result") or {}).get("status")) if response.ok else None
    except (requests.RequestException, ValueError):
        return False
    return status in ("member", "administrator", "creator")


def enabled():
    return bool(config.TELEGRAM_BOT_TOKEN)


FUEL = contextvars.ContextVar("fuel", default=False)


def fuel_only(chat_id):
    from .db import one
    row = one("select fuel_only from bot_groups where chat_id = %s", (int(chat_id),))
    return bool(row and row["fuel_only"])


def muted(chat_id):
    from .db import one
    row = one("select muted from bot_groups where chat_id = %s", (int(chat_id),))
    return bool(row and row["muted"])


def held(chat_id):
    if not chat_id or int(chat_id) > 0:
        return False
    if muted(chat_id):
        return True
    if fuel_only(chat_id) and not FUEL.get():
        return True
    if not config.TEST_GROUPS or int(chat_id) in config.TEST_GROUPS:
        return False
    if FUEL.get() and config.FUEL_AUTOSEND:
        return False
    from .db import one
    if FUEL.get() and one("""select 1 from fuel_offers where chat_id = %s and message_id is not null
                              and created_at > now() - interval '12 hours'""", (int(chat_id),)):
        return False
    return not one("select 1 from alert_groups where chat_id = %s", (int(chat_id),))


def send(chat_id, text, **extra):
    if not chat_id:
        return {"ok": False, "reason": "no_chat_id"}
    if held(chat_id):
        log.info("held message to %s (test groups only)", chat_id)
        return {"ok": False, "reason": "held"}
    if not enabled():
        flat = text.replace("\n", " | ")
        print(f"[telegram:disabled] to {chat_id}: {flat}")
        return {"ok": False, "reason": "no_token"}
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    payload.update(extra)
    try:
        response = requests.post(
            f"{API}/bot{token_for(chat_id)}/sendMessage", json=payload, timeout=10
        )
        data = response.json()
        if not data.get("ok"):
            log.warning("send to %s failed: %s", chat_id, data.get("description"))
        return {"ok": bool(data.get("ok")), "reason": data.get("description"),
                "message_id": (data.get("result") or {}).get("message_id")}
    except (requests.RequestException, ValueError) as err:
        reason = redact(str(err))
        log.warning("send to %s failed: %s", chat_id, reason)
        return {"ok": False, "reason": reason}


def get_updates(offset=None):
    if not enabled():
        return []
    params = {"timeout": 25}
    if offset:
        params["offset"] = offset
    try:
        response = requests.get(f"{API}/bot{config.TELEGRAM_BOT_TOKEN}/getUpdates", params=params, timeout=35)
        data = response.json()
    except (requests.RequestException, ValueError) as err:
        # The exception text carries the URL, and the URL carries the bot token.
        raise TelegramDown(redact(str(err))) from None
    if not data.get("ok"):
        raise TelegramDown(data.get("description") or f"HTTP {response.status_code}")
    return data.get("result", [])


INTRO = "Hello, I'm Kaido. I'll suggest truck stops on your route to help you save on fuel."


def introduce(chat_id):
    if not chat_id or int(chat_id) > 0:
        return
    from .db import execute, one
    if not one("select 1 from bot_groups where chat_id = %s and introduced_at is null", (int(chat_id),)):
        return
    execute("update bot_groups set introduced_at = now() where chat_id = %s", (int(chat_id),))
    try:
        requests.post(f"{API}/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage",
                      json={"chat_id": chat_id, "text": INTRO}, timeout=10)
    except requests.RequestException as err:
        log.warning("intro to %s failed: %s", chat_id, redact(str(err)))


def call(method, payload=None, files=None):
    if not enabled():
        print(f"[telegram:disabled] {method}")
        return {"ok": False, "reason": "no_token"}
    if method.startswith("send") and held((payload or {}).get("chat_id")):
        log.info("held %s to %s (test groups only)", method, (payload or {}).get("chat_id"))
        return {"ok": False, "reason": "held"}
    if method.startswith("send") and FUEL.get():
        introduce((payload or {}).get("chat_id"))
    try:
        url = f"{API}/bot{token_for((payload or {}).get('chat_id'))}/{method}"
        if files:
            data = {k: (v if isinstance(v, (str, int, float)) else json.dumps(v)) for k, v in (payload or {}).items()}
            response = requests.post(url, data=data, files=files, timeout=120)
        else:
            response = requests.post(url, json=payload or {}, timeout=10)
        data = response.json()
        if not data.get("ok"):
            log.warning("%s failed: %s", method, data.get("description"))
        result = data.get("result")
        return {"ok": bool(data.get("ok")), "reason": data.get("description"), "result": result,
                "message_id": result.get("message_id") if isinstance(result, dict) else None}
    except (requests.RequestException, ValueError) as err:
        reason = redact(str(err))
        log.warning("%s failed: %s", method, reason)
        return {"ok": False, "reason": reason}


def send_photo(chat_id, png, caption=None, **extra):
    if not chat_id:
        return {"ok": False, "reason": "no_chat_id"}
    payload = {"chat_id": chat_id, "parse_mode": "HTML", **extra}
    if caption:
        payload["caption"] = caption[:1024]
    return call("sendPhoto", payload, files={"photo": ("report.png", png, "image/png")})


def send_document(chat_id, data, filename, caption=None, **extra):
    if not chat_id:
        return {"ok": False, "reason": "no_chat_id"}
    payload = {"chat_id": chat_id, "parse_mode": "HTML", **extra}
    if caption:
        payload["caption"] = caption[:1024]
    return call("sendDocument", payload, files={"document": (filename, data, "application/pdf")})


def send_video(chat_id, video, caption=None, **extra):
    if not chat_id:
        return {"ok": False, "reason": "no_chat_id"}
    payload = {"chat_id": chat_id, "parse_mode": "HTML", "supports_streaming": "true", **extra}
    if caption:
        payload["caption"] = caption[:1024]
    return call("sendVideo", payload, files={"video": ("event.mp4", video, "video/mp4")})


def edit(chat_id, message_id, text, **extra):
    return call("editMessageText", {"chat_id": chat_id, "message_id": message_id, "text": text,
                                    "parse_mode": "HTML", "disable_web_page_preview": True, **extra})


def answer(callback_id, text=None):
    return call("answerCallbackQuery", {"callback_query_id": callback_id, **({"text": text[:190]} if text else {})})
