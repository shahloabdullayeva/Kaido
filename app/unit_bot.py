import logging
import os
import subprocess
import sys
import re
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

from .config import ROOT, config
from .db import execute, insert, one, rows
from .logs import get, redact
from .samsara import SamsaraError, lamp_summary, meters_to_miles, parse_fault_codes

API = "https://api.telegram.org"
log = get("unit-bot")

VEHICLE_TTL = 300
FRESH_HOURS = 2
MAX_UNITS = 10
SAME_SPOT_MILES = 0.3
COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]

NO_ACCESS = "You don't have access to this bot. Ask the office to add your Telegram username in Kaido."

_vehicles = {}
INSTANCE = "unit_bot"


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


def find(unit, companies):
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
            candidate = (moment or datetime.min.replace(tzinfo=timezone.utc), client, company, vehicle, point, moment)
            if not best or candidate[0] > best[0]:
                best = candidate
    if not best:
        if errors and errors == len(companies):
            return f"Unit {unit}: Samsara did not answer, try again in a minute."
        return f"Unit {unit}: not in Samsara"
    return best[1:]


def check(unit, companies):
    found = find(unit, companies)
    if isinstance(found, str):
        return found
    moment = found[4]
    if not moment:
        return f"Unit {unit}: connected but no data"
    if (datetime.now(timezone.utc) - moment).total_seconds() > FRESH_HOURS * 3600:
        return f"Unit {unit}: connected but no data for {ago(moment).replace(' ago', '')}"
    return f"Unit {unit}: connected"


def stats(client, vehicle_id, types):
    merged = {}
    for start in range(0, len(types), 4):
        group = types[start:start + 4]
        try:
            found = client.paginate("/fleet/vehicles/stats", {"types": ",".join(group), "vehicleIds": vehicle_id})
        except SamsaraError as err:
            if "licenses" not in str(err):
                raise
            found = []
            for single in group:
                try:
                    found += client.paginate("/fleet/vehicles/stats", {"types": single, "vehicleIds": vehicle_id})
                except SamsaraError as inner:
                    if "licenses" not in str(inner):
                        raise
        for row in found:
            merged.update(row)
    return merged


def stamp(moment, company):
    zone = ZoneInfo(company_tz(company))
    local = moment.astimezone(zone)
    return local.strftime("%b %d, %I:%M %p ").replace(" 0", " ") + local.tzname()


def company_tz(company):
    row = one("select timezone from companies where id = %s", (company["id"],))
    return (row or {}).get("timezone") or config.TIMEZONE


def value(stat):
    return (stat or {}).get("value")


def sitting_since(client, vehicle_id, point):
    from datetime import timedelta
    from .fuel import haversine
    lat, lon = point.get("latitude"), point.get("longitude")
    if lat is None:
        return None, False
    now = datetime.now(timezone.utc)
    for days in (1, 7):
        start = now - timedelta(days=days)
        found = client.paginate("/fleet/vehicles/stats/history", {
            "types": "gps", "vehicleIds": vehicle_id,
            "startTime": start.strftime("%Y-%m-%dT%H:%M:%SZ"), "endTime": now.strftime("%Y-%m-%dT%H:%M:%SZ")})
        points = [g for r in found for g in (r.get("gps") or [])]
        points.sort(key=lambda g: g.get("time") or "", reverse=True)
        since = None
        for g in points:
            moved = (g.get("speedMilesPerHour") or 0) >= 5 or haversine(lat, lon, g["latitude"], g["longitude"]) > SAME_SPOT_MILES
            if moved:
                return since, False
            since = parse_time(g.get("time"))
    return start, True


def duration(seconds):
    minutes = int(seconds // 60)
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    if days:
        return f"{days} day{'s' if days != 1 else ''} {hours} h"
    if hours:
        return f"{hours} h {minutes} min"
    return f"{minutes} min"


def status(unit, companies):
    found = find(unit, companies)
    if isinstance(found, str):
        return found
    client, company, vehicle, point, moment = found
    if not moment:
        return f"Unit {unit}: connected but no data"
    try:
        extra = stats(client, str(vehicle["id"]), ["engineStates", "obdOdometerMeters", "gpsOdometerMeters"])
    except SamsaraError:
        extra = {}
    speed = point.get("speedMilesPerHour") or 0
    engine = value(extra.get("engineState"))
    if speed >= 3:
        heading = point.get("headingDegrees")
        state = f"Moving, {speed:.0f} mph" + (f" {COMPASS[int((heading + 22.5) // 45) % 8]}" if heading is not None else "")
    elif engine in ("On", "Idle"):
        state = "Stopped, engine running"
    elif engine == "Off":
        state = "Parked, engine off"
    else:
        state = "Stopped"
    lines = [f"Unit {unit}: {state}"]
    place = ((point.get("reverseGeo") or {}).get("formattedLocation") or "").strip()
    lines.append("")
    if place:
        lines.append(place)
    if speed < 3:
        try:
            since, longer = sitting_since(client, str(vehicle["id"]), point)
        except SamsaraError:
            since, longer = None, False
        if since:
            lines.append("Sitting here over 7 days" if longer else
                         f"Sitting here {duration((datetime.now(timezone.utc) - since).total_seconds())}")
    meters = value(extra.get("obdOdometerMeters")) or value(extra.get("gpsOdometerMeters"))
    if meters:
        lines += ["", f"Odometer {meters_to_miles(meters):,} mi"]
    lines += ["", stamp(moment, company)]
    if (datetime.now(timezone.utc) - moment).total_seconds() > FRESH_HOURS * 3600:
        lines.append(f"No data for {ago(moment).replace(' ago', '')}")
    if point.get("latitude") is not None:
        lines += ["", f"https://maps.google.com/?q={point['latitude']},{point['longitude']}"]
    return "\n".join(lines)


SENSORS = ["faultCodes", "engineCoolantTemperatureMilliC", "engineOilPressureKPa", "batteryMilliVolts",
           "defLevelMilliPercent", "fuelPercents", "engineStates", "tirePressure"]


STALE_HOURS = 12
ENGINE = {"On": "running", "Idle": "idling", "Off": "off"}


def reading_time(stat, company):
    when = parse_time(stat.get("time")) if stat and stat.get("time") else None
    if not when:
        return ""
    text = stamp(when, company)
    if (datetime.now(timezone.utc) - when).total_seconds() > STALE_HOURS * 3600:
        text += f" - Warning: data {ago(when).replace(' ago', '')} old"
    return text


def sensor_lines(data, company):
    out = []
    for key, show in (
        ("engineCoolantTemperatureMilliC", lambda v: f"Coolant {v / 1000 * 9 / 5 + 32:.0f}°F"),
        ("engineOilPressureKPa", lambda v: f"Oil pressure {v * 0.145038:.0f} psi"),
        ("batteryMilliVolts", lambda v: f"Battery {v / 1000:.1f} V"),
        ("defLevelMilliPercent", lambda v: f"DEF {v / 1000:.0f}%"),
        ("fuelPercent", lambda v: f"Fuel {v:.0f}%"),
    ):
        stat = data.get(key)
        if value(stat) is not None:
            out.append(f"{show(value(stat))} ({reading_time(stat, company)})")
    return out


def proprietary(spn):
    return spn is not None and (520192 <= int(spn) <= 524287 or 516096 <= int(spn) <= 520191)


def model_name(model):
    return model.upper() if len(model) <= 4 else model.title()


def truck_line(vehicle):
    parts = [str(vehicle.get("year") or "").strip(), (vehicle.get("make") or "").strip().title(),
             model_name((vehicle.get("model") or "").strip())]
    return " ".join(p for p in parts if p)


def fault_lines(index, fault, make):
    raw = fault["raw"] or {}
    if fault["protocol"] == "j1939":
        code = f"SPN {fault['spn']} FMI {fault['fmi']}"
        what = raw.get("fmiDescription") or ""
        if not proprietary(fault["spn"]) and raw.get("spnDescription"):
            what = " / ".join(p for p in [raw.get("spnDescription"), raw.get("fmiDescription")] if p)
        lines = [f"{index}. {code}" + (f": {what}" if what else "")]
        if proprietary(fault["spn"]):
            lines.append(f"   Manufacturer specific ({make or 'truck maker'}), meaning is in their service info")
        source = raw.get("sourceAddressName")
        address = raw.get("txId")
        if source or address is not None:
            lines.append("   Sent by: " + (source or "unknown module") + (f" (source address {address})" if address is not None else ""))
        if raw.get("occurrenceCount"):
            lines.append(f"   Seen {raw['occurrenceCount']} times")
        return lines
    lines = [f"{index}. {fault['dtc_code']}" + (f": {fault['description']}" if fault["description"] != fault["dtc_code"] else "")]
    kind = fault["code_key"].split(":")[1] if ":" in fault["code_key"] else ""
    if kind:
        lines.append(f"   OBD-II {kind}")
    if fault["dtc_code"] and len(fault["dtc_code"]) > 1 and fault["dtc_code"][1] in "123":
        lines.append(f"   Manufacturer specific ({make or 'truck maker'})")
    if raw.get("txId") is not None or raw.get("sourceAddressName"):
        lines.append("   Sent by: " + (raw.get("sourceAddressName") or "module") + (f" (source address {raw['txId']})" if raw.get("txId") is not None else ""))
    return lines


FULL = ["engineLoadPercent", "engineRpm", "ambientAirTemperatureMilliC", "barometricPressurePa",
        "intakeManifoldTemperatureMilliC", "ecuSpeedMph", "obdEngineSeconds", "obdOdometerMeters", "gpsOdometerMeters",
        "fuelConsumedMilliliters", "idlingDurationMilliseconds", "seatbeltDriver", "engineImmobilizer"]


def full_lines(data, company):
    def c_to_f(v):
        return v / 1000 * 9 / 5 + 32
    shows = (
        ("engineLoadPercent", lambda v: f"Engine load {v:.0f}%"),
        ("engineRpm", lambda v: f"RPM {v:,.0f}"),
        ("ambientAirTemperatureMilliC", lambda v: f"Outside air {c_to_f(v):.0f}°F"),
        ("intakeManifoldTemperatureMillic", lambda v: f"Intake manifold {c_to_f(v):.0f}°F"),
        ("intakeManifoldTemperatureMilliC", lambda v: f"Intake manifold {c_to_f(v):.0f}°F"),
        ("barometricPressurePa", lambda v: f"Barometric pressure {v / 6894.76:.1f} psi"),
        ("ecuSpeedMph", lambda v: f"ECU speed {v:.0f} mph"),
        ("obdEngineSeconds", lambda v: f"Engine hours {v / 3600:,.0f} h"),
        ("obdOdometerMeters", lambda v: f"Odometer {meters_to_miles(v):,} mi"),
        ("gpsOdometerMeters", lambda v: f"GPS odometer {meters_to_miles(v):,} mi"),
        ("fuelConsumedMilliliters", lambda v: f"Fuel used (lifetime) {v / 3785.41:,.0f} gal"),
        ("idlingDurationMilliseconds", lambda v: f"Idle time (total) {duration(v / 1000)}"),
        ("seatbeltDriver", lambda v: f"Driver seatbelt {str(v).lower()}"),
        ("engineImmobilizer", lambda v: f"Immobilizer {v}"),
    )
    out = []
    for key, show in shows:
        stat = data.get(key)
        if value(stat) is None or (key.startswith("intakeManifold") and value(stat) == 0):
            continue
        out.append(f"{show(value(stat))} ({reading_time(stat, company)})")
    return out


def tire_line(data, company):
    tires = data.get("tirePressure") or {}
    if not isinstance(tires, dict) or not tires.get("time"):
        return ""
    named = []
    for key, val in tires.items():
        if key.endswith("KPa") and isinstance(val, (int, float)):
            label = re.sub(r"([A-Z])", r" \1", key.replace("TirePressureKPa", "").replace("PressureKPa", "")).strip().lower()
            named.append(f"{label} {val * 0.145038:.0f} psi")
    return ("Tires: " + ", ".join(named) + f" ({reading_time(tires, company)})") if named else ""


def alerts(unit, companies, full=False):
    found = find(unit, companies)
    if isinstance(found, str):
        return found
    client, company, vehicle, point, moment = found
    try:
        data = stats(client, str(vehicle["id"]), SENSORS + (FULL if full else []))
    except SamsaraError:
        return f"Unit {unit}: Samsara did not answer, try again in a minute."
    codes = data.get("faultCodes") or {}
    faults = parse_fault_codes(codes)
    make = (vehicle.get("make") or "").strip().title()
    lines = [f"Unit {unit}: " + (f"{len(faults)} fault code" + ("s" if len(faults) != 1 else "") if faults else "no fault codes")]
    truck = truck_line(vehicle)
    if truck:
        lines += ["", truck]
    lines.append("")
    engine = data.get("engineState")
    if value(engine):
        lines.append(f"Engine {ENGINE.get(value(engine), value(engine).lower())} ({reading_time(engine, company)})")
    lamp, _ = lamp_summary((codes.get("j1939") or {}).get("checkEngineLights"))
    if (codes.get("obdii") or {}).get("checkEngineLightIsOn"):
        lamp = "check engine"
    if codes.get("time"):
        lines.append(f"Codes read: {reading_time(codes, company)}")
    if lamp:
        lines.append(f"Lights on: {lamp.replace('+', ', ')}")
    shown = len(faults) if full else 8
    for number, fault in enumerate(faults[:shown], 1):
        lines += [""] + fault_lines(number, fault, make)
    if len(faults) > shown:
        lines += ["", f"and {len(faults) - shown} more"]
    readings = sensor_lines(data, company)
    tire = tire_line(data, company)
    if tire:
        readings.append(tire)
    if readings:
        lines.append("")
        lines += readings
    if full:
        more = full_lines(data, company)
        if more:
            lines.append("")
            lines += more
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


def group_unit(chat, companies):
    linked = one("select unit_number from trucks where telegram_chat_id = %s and company_id = any(%s) order by id limit 1",
                 (int(chat["id"]), [c["id"] for c in companies]))
    if linked:
        return name_unit(linked["unit_number"]) or linked["unit_number"]
    return name_unit(chat.get("title") or "")


WHEN = re.compile(r"(?:remind(?:\s+me)?\s+)?(?:in\s+)?(\d+(?:\.\d+)?)\s*(m|min|mins|minutes?|h|hr|hrs|hours?|d|days?)\b\.?$", re.I)


def reminder(message, user):
    from datetime import timedelta
    body = re.sub(r"^/reminder(@\w+)?", "", (message.get("text") or "").strip(), flags=re.I).strip()
    found = WHEN.search(body)
    if not found:
        reply(message, "Add when, like: /reminder replace radiator on 4207 remind in 2h")
        return
    amount = float(found.group(1))
    unit = found.group(2).lower()[0]
    delta = timedelta(minutes=amount) if unit == "m" else timedelta(hours=amount) if unit == "h" else timedelta(days=amount)
    note = body[:found.start()].strip(" ,.-")
    if not note or delta.total_seconds() <= 0 or delta > timedelta(days=60):
        reply(message, "Add what and when, like: /reminder replace radiator on 4207 remind in 2h")
        return
    due = datetime.now(timezone.utc) + delta
    insert("insert into bot_reminders (user_id, chat_id, note, remind_at, bot) values (%s, %s, %s, %s, %s) returning id",
           (user["id"], message["chat"]["id"], note[:1000], due, INSTANCE))
    companies = companies_for(user)
    reply(message, f"Reminder set for {stamp(due, companies[0]) if companies else due.strftime('%b %d %H:%M UTC')}:\n{note}")


def send_reminders():
    for row in rows("""select * from bot_reminders where sent_at is null and remind_at <= now() and bot = %s
                       order by remind_at limit 20""", (INSTANCE,)):
        execute("update bot_reminders set sent_at = now() where id = %s and sent_at is null", (row["id"],))
        try:
            call("sendMessage", {"chat_id": row["chat_id"], "text": f"Reminder: {row['note']}"})
        except Down as err:
            log.warning("reminder %s not sent: %s", row["id"], err)
            execute("update bot_reminders set sent_at = null where id = %s", (row["id"],))


COMMAND_WORDS = {"status", "alerts", "alert", "full"}


def understood(text, me):
    words = [w.strip("#().:!?,;").lower() for w in re.sub(r"@\w+", " ", text or "").replace("/", " ").split()]
    words = [w for w in words if w and w not in ("unit", "truck", "and")]
    if not words:
        return None
    commands = [w for w in words if w in COMMAND_WORDS]
    rest = [w for w in words if w not in COMMAND_WORDS]
    if any(not (re.search(r"\d", w) and re.fullmatch(r"(unit|truck)?#?[a-z0-9\-]{1,12}", w)) for w in rest):
        return None
    if not commands:
        return "check" if rest else None
    if commands == ["full"]:
        return None
    if "status" in commands:
        return "status" if set(commands) == {"status"} else None
    return "full" if "full" in commands else "alerts"


def alerts_companies(user):
    if os.environ.get(f"{INSTANCE.upper()}_ALERTS") != "1":
        return []
    return [c for c in companies_for(user) if one(
        """select 1 from memberships m join companies c on c.id = m.company_id
           where m.user_id = %s and m.company_id = %s and (m.role = 'admin' or %s) and c.alerts_group""",
        (user["id"], c["id"], user.get("platform_role") == "owner"))]


def link_alerts(chat, user):
    from . import alert_group, telegram
    from .bot_groups import seen
    companies = alerts_companies(user)
    if not companies:
        return False
    seen(chat)
    execute("update bot_groups set muted = false, fuel_only = false where chat_id = %s", (int(chat["id"]),))
    for company in companies:
        execute("""insert into alert_groups (company_id, chat_id, linked_by) values (%s, %s, %s)
                   on conflict (company_id) do update set chat_id = excluded.chat_id, linked_by = excluded.linked_by,
                     linked_at = now(), backfilled_at = null""", (company["id"], chat["id"], user["id"]))
    telegram._group_tokens.pop(int(chat["id"]), None)
    made = alert_group.ensure_topics(chat["id"]) if chat.get("is_forum") else 0
    names = ", ".join(c["name"] for c in companies)
    telegram.send(chat["id"], f"Alerts for {names} now come here.")
    subprocess.Popen([sys.executable, str(ROOT / "manage.py"), "alerts-history", "--chat", str(chat["id"])],
                     cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    log.info("linked alerts group %s (%s) for %s, %s topics", chat.get("title"), chat["id"], names, made)
    return True


def membership(update):
    change = update.get("my_chat_member") or {}
    chat = change.get("chat") or {}
    if (change.get("new_chat_member") or {}).get("status") != "administrator" or chat.get("type") != "supergroup":
        return
    if one("select 1 from alert_groups where chat_id = %s", (int(chat["id"]),)):
        return
    user = sender_user(change.get("from") or {})
    if user:
        link_alerts(chat, user)


def carries_company():
    return os.environ.get(f"{INSTANCE.upper()}_ALERTS") == "1"


def link_truck(chat, unit, companies):
    from . import telegram
    from .bot_groups import owner_title, seen
    if one("select 1 from trucks where telegram_chat_id = %s", (int(chat["id"]),)):
        return False
    target = norm(unit)
    trucks = [t for t in rows("""select id, unit_number from trucks where company_id = any(%s) and status = 'active'
                                 order by id""", ([c["id"] for c in companies],))
              if name_unit(t["unit_number"]) == target or norm(t["unit_number"]) == target]
    if len(trucks) != 1:
        return False
    execute("update trucks set telegram_chat_id = %s, telegram_chat_title = %s, updated_at = now() where id = %s",
            (int(chat["id"]), chat.get("title"), trucks[0]["id"]))
    seen(chat)
    if not owner_title(chat.get("title")):
        execute("update bot_groups set muted = false where chat_id = %s", (int(chat["id"]),))
    telegram._group_tokens.pop(int(chat["id"]), None)
    log.info("linked group %s (%s) to truck %s", chat.get("title"), chat["id"], trucks[0]["unit_number"])
    return True


def callback(query):
    from . import fuel_bot, telegram, trips
    token = telegram.OVERRIDE.set(config.UNIT_BOT_TOKEN)
    try:
        if (query.get("data") or "").startswith("t"):
            trips.handle_callback(query)
        else:
            fuel_bot.handle_callback(query)
    finally:
        telegram.OVERRIDE.reset(token)


def handle(message):
    me = bot_username()
    if not message.get("from") or message["from"].get("is_bot") or not addressed(message, me):
        return
    text = message.get("text") or message.get("caption") or ""
    if message["chat"].get("is_forum"):
        if re.match(r"^/alerts(@\w+)?\s*$", text, re.I) and not one(
                "select 1 from alert_groups where chat_id = %s", (int(message["chat"]["id"]),)):
            user = sender_user(message["from"])
            if user:
                link_alerts(message["chat"], user)
        return
    if message["chat"].get("type") == "private" and re.match(r"^/start\b", text):
        from . import onboarding, telegram
        token = telegram.OVERRIDE.set(config.UNIT_BOT_TOKEN)
        try:
            done = onboarding.link_by_username(message["chat"], telegram.send, config.UNIT_BOT_TOKEN if carries_company() else "-")
            log.info("start from @%s (%s): %s", message["chat"].get("username"), message["chat"]["id"], "linked" if done else "not linked")
        finally:
            telegram.OVERRIDE.reset(token)
        return
    if re.match(r"^/reminder(@\w+)?(\s|$)", text, re.I):
        user = sender_user(message["from"])
        if user and message["chat"].get("type") == "private":
            reminder(message, user)
        return
    mode = understood(text, me)
    if not mode:
        log.info("ignored: %r", text[:80])
        return
    user = sender_user(message["from"])
    if not user:
        log.info("no access: %s (%s)", message["from"].get("username"), message["from"].get("id"))
        if message["chat"].get("type") == "private":
            reply(message, NO_ACCESS)
        return
    companies = companies_for(user)
    if not companies:
        return
    private = message["chat"].get("type") == "private"
    if mode in ("status", "alerts", "full") and not private:
        unit = group_unit(message["chat"], companies)
        if not unit:
            log.info("group %s has no truck", message["chat"].get("title"))
            return
        units = [unit]
    else:
        units = wanted_units(text, me)
    if not units:
        return
    log.info("%s asked %s %s", user["email"], mode, ",".join(units))
    if mode == "status":
        reply(message, "\n\n".join(status(unit, companies) for unit in units))
    elif mode == "alerts":
        reply(message, "\n\n".join(alerts(unit, companies) for unit in units))
    elif mode == "full":
        reply(message, "\n\n".join(alerts(unit, companies, full=True) for unit in units))
    else:
        linked = (not private and len(units) == 1 and carries_company()
                  and link_truck(message["chat"], units[0], companies))
        text_out = "\n".join(check(unit, companies) for unit in units)
        reply(message, text_out + ("\nThis group is now linked to this truck." if linked else ""))


def use(prefix):
    global INSTANCE
    INSTANCE = prefix.lower()
    config.UNIT_BOT_TOKEN = os.environ.get(f"{prefix}_TOKEN", "")
    config.UNIT_BOT_USERNAME = os.environ.get(f"{prefix}_USERNAME", "").lstrip("@")
    raw = os.environ.get(f"{prefix}_COMPANIES", "")
    config.UNIT_BOT_COMPANIES = {int(x) for x in raw.replace(" ", "").split(",") if x}


def run(prefix="UNIT_BOT"):
    use(prefix)
    if not enabled():
        print(f"{prefix}_TOKEN is not set in .env")
        return 1
    name = "unit-bot" if prefix == "UNIT_BOT" else prefix.lower().replace("_", "-")
    handler = logging.FileHandler(ROOT / "logs" / f"{name}.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    print(f"Unit bot @{bot_username()} listening. Ctrl-C to stop.")
    offset = None
    failures = 0
    while True:
        try:
            send_reminders()
        except Exception:
            log.exception("reminders failed")
        try:
            updates = call("getUpdates", {"timeout": 20, "offset": offset,
                                          "allowed_updates": ["message", "my_chat_member", "callback_query"]}, timeout=35) or []
            failures = 0
        except Down as err:
            failures += 1
            if failures in (1, 10) or failures % 100 == 0:
                log.warning("Telegram unreachable (%s in a row): %s", failures, err)
            time.sleep(min(60, 5 * failures))
            continue
        for update in updates:
            offset = update["update_id"] + 1
            if update.get("callback_query"):
                try:
                    callback(update["callback_query"])
                except Exception:
                    log.exception("button %s failed", update["update_id"])
                continue
            if update.get("my_chat_member"):
                try:
                    membership(update)
                except Exception:
                    log.exception("membership update %s failed", update["update_id"])
                continue
            message = update.get("message")
            if not message:
                continue
            try:
                handle(message)
            except Exception:
                log.exception("unit bot failed on update %s", update["update_id"])
