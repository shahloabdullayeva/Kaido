import re
import time
from datetime import datetime, timezone

import requests

from .config import config
from .db import one, rows
from .logs import get, redact
from .samsara import SamsaraError

API = "https://api.telegram.org"
log = get("unit-bot")

VEHICLE_TTL = 300
FRESH_HOURS = 24
MAX_UNITS = 10

NO_ACCESS = "You don't have access to this bot. Ask the office to add your Telegram username in Kaido."
HOW = "Tag me with the unit number, like @{bot} 4207"

_vehicles = {}


class Down(Exception):
    pass


def enabled():
    return bool(config.UNIT_BOT_TOKEN)


def call(method, payload=None, timeout=10):
    try:
        response = requests.post(f"{API}/bot{config.UNIT_BOT_TOKEN}/{method}", json=payload or {}, timeout=timeout)
        data = response.json()
    except (requests.RequestException, ValueError) as err:
        raise Down(redact(str(err))) from None
    if not data.get("ok"):
        if method == "getUpdates":
            raise Down(data.get("description") or f"HTTP {response.status_code}")
        log.warning("%s failed: %s", method, data.get("description"))
    return data.get("result")


def reply(message, text):
    try:
        call("sendMessage", {"chat_id": message["chat"]["id"], "text": text,
                             "reply_parameters": {"message_id": message["message_id"], "allow_sending_without_reply": True},
                             "disable_web_page_preview": True})
    except Down as err:
        log.warning("reply failed: %s", err)


def bot_username():
    if not config.UNIT_BOT_USERNAME:
        me = call("getMe") or {}
        config.UNIT_BOT_USERNAME = me.get("username") or ""
    return config.UNIT_BOT_USERNAME


def sender_user(sender):
    username = (sender.get("username") or "").lower()
    found = None
    if username:
        found = one("select * from users where status = 'active' and lower(telegram_username) = %s", (username,))
    if not found and sender.get("id"):
        found = one("select * from users where status = 'active' and telegram_chat_id = %s", (int(sender["id"]),))
    return found


def companies_for(user):
    if user.get("platform_role") == "owner":
        found = rows("select id, name from companies where status = 'active' order by id")
    else:
        found = rows("""select c.id, c.name from memberships m join companies c on c.id = m.company_id
                        where m.user_id = %s and c.status = 'active' order by c.id""", (user["id"],))
    if config.UNIT_BOT_COMPANIES:
        found = [c for c in found if c["id"] in config.UNIT_BOT_COMPANIES]
    return [c for c in found if one("""select 1 from integrations where company_id = %s and provider = 'samsara'
                                       and credential is not null""", (c["id"],))]


def norm(unit):
    unit = (unit or "").strip().strip("#()").lower()
    stripped = unit.lstrip("0")
    return stripped or ("0" if unit else "")


def name_unit(name):
    for token in re.split(r"[\s\-]+", name or ""):
        token = token.strip("#():,.")
        if re.search(r"\d", token):
            return norm(token)
    return ""


def wanted_units(text, me):
    text = re.sub(r"@\w+", " ", text or "")
    text = re.sub(r"(^|\s)/\w+", " ", text)
    found = []
    for token in re.split(r"[\s,;]+", text):
        token = token.strip("#().:!?")
        token = re.sub(r"^(unit|truck|u)#?", "", token, flags=re.I)
        if token and len(token) <= 12 and re.search(r"\d", token) and re.fullmatch(r"[A-Za-z0-9\-]+", token):
            if token not in found:
                found.append(token)
    return found[:MAX_UNITS]


def samsara_vehicles(company_id):
    from . import sync
    cached = _vehicles.get(company_id)
    if cached and time.time() - cached[0] < VEHICLE_TTL:
        return cached[1], cached[2]
    client, _ = sync.client_for(company_id)
    listed = client.vehicles()
    _vehicles[company_id] = (time.time(), client, listed)
    return client, listed


def last_gps(client, vehicle_ids):
    found = client.paginate("/fleet/vehicles/stats", {"types": "gps", "vehicleIds": ",".join(vehicle_ids)})
    return {str(r.get("id")): r.get("gps") or {} for r in found}


def parse_time(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def ago(moment):
    seconds = max(0, (datetime.now(timezone.utc) - moment).total_seconds())
    if seconds < 90:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 172800:
        return f"{int(seconds // 3600)} h ago"
    return f"{int(seconds // 86400)} days ago"


def check(unit, companies):
    target = norm(unit)
    errors = 0
    best = None
    for company in companies:
        try:
            client, listed = samsara_vehicles(company["id"])
            matches = [v for v in listed if name_unit(v.get("name")) == target]
            if not matches:
                continue
            gps = last_gps(client, [str(v["id"]) for v in matches])
        except SamsaraError as err:
            log.warning("samsara for company %s: %s", company["id"], redact(str(err)))
            errors += 1
            continue
        for vehicle in matches:
            point = gps.get(str(vehicle["id"])) or {}
            moment = parse_time(point.get("time")) if point.get("time") else None
            candidate = (moment or datetime.min.replace(tzinfo=timezone.utc), vehicle, point, moment)
            if not best or candidate[0] > best[0]:
                best = candidate
    if not best:
        if errors and errors == len(companies):
            return f"Unit {unit}: Samsara did not answer, try again in a minute."
        return f"Unit {unit}: not in Samsara."
    _, vehicle, point, moment = best
    if not moment:
        return f"Unit {unit}: in Samsara, but no data from the truck."
    place = ((point.get("reverseGeo") or {}).get("formattedLocation") or "").strip()
    if (datetime.now(timezone.utc) - moment).total_seconds() > FRESH_HOURS * 3600:
        lines = [f"Unit {unit}: in Samsara, but no data for {ago(moment).replace(' ago', '')}."]
    else:
        lines = [f"Unit {unit}: connected to Samsara.", f"Last data {ago(moment)}."]
    if place:
        lines.append(place)
    return "\n".join(lines)


def addressed(message, me):
    if message["chat"].get("type") == "private":
        return True
    text = message.get("text") or message.get("caption") or ""
    entities = message.get("entities") or message.get("caption_entities") or []
    for entity in entities:
        part = text[entity["offset"]:entity["offset"] + entity["length"]].lower()
        if entity.get("type") == "mention" and part == f"@{me.lower()}":
            return True
        if entity.get("type") == "bot_command" and entity["offset"] == 0:
            if "@" not in part or part.endswith(f"@{me.lower()}"):
                return True
    replied = (message.get("reply_to_message") or {}).get("from") or {}
    return (replied.get("username") or "").lower() == me.lower()


def handle(message):
    me = bot_username()
    if not message.get("from") or message["from"].get("is_bot") or not addressed(message, me):
        return
    text = message.get("text") or message.get("caption") or ""
    user = sender_user(message["from"])
    if not user:
        log.info("no access: %s (%s)", message["from"].get("username"), message["from"].get("id"))
        reply(message, NO_ACCESS)
        return
    units = wanted_units(text, me)
    if not units:
        reply(message, HOW.format(bot=me))
        return
    companies = companies_for(user)
    if not companies:
        reply(message, "Your company has no Samsara connected in Kaido.")
        return
    log.info("%s asked %s", user["email"], ",".join(units))
    reply(message, "\n\n".join(check(unit, companies) for unit in units))


def run():
    if not enabled():
        print("UNIT_BOT_TOKEN is not set in .env")
        return 1
    print(f"Unit bot @{bot_username()} listening. Ctrl-C to stop.")
    offset = None
    failures = 0
    while True:
        try:
            updates = call("getUpdates", {"timeout": 25, "offset": offset,
                                          "allowed_updates": ["message"]}, timeout=35) or []
            failures = 0
        except Down as err:
            failures += 1
            if failures in (1, 10) or failures % 100 == 0:
                log.warning("Telegram unreachable (%s in a row): %s", failures, err)
            time.sleep(min(60, 5 * failures))
            continue
        for update in updates:
            offset = update["update_id"] + 1
            message = update.get("message")
            if not message:
                continue
            try:
                handle(message)
            except Exception:
                log.exception("unit bot failed on update %s", update["update_id"])
