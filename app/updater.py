import asyncio
import json
import os
import random
import re
from datetime import datetime, timedelta, timezone

from .config import ROOT
from .logs import get

log = get("updater")

SESSION_FILE = ROOT / ".updater_session"
PENDING_FILE = ROOT / ".updater_login"
CHECK_SECONDS = 300
ARRIVED_MILES = 1.5
STALE_HOURS = 2
MAX_LOADS = 5
SCAN_DAYS = 60
SCAN_READS = 20
LOAD_DAYS = 7


def groups():
    value = os.environ.get("UPDATER_GROUPS", "").strip()
    if value == "auto":
        return "auto"
    chats = {}
    for part in value.split(","):
        part = part.strip()
        if part:
            chat, _, unit = part.partition(":")
            chats[int(chat)] = unit.strip()
    return chats


def company():
    value = os.environ.get("UPDATER_COMPANY", "").strip()
    return int(value) if value else None


def linked_chats():
    from .db import rows
    return {row["telegram_chat_id"]: row["unit_number"] for row in rows(
        """select telegram_chat_id, unit_number from trucks
           where telegram_chat_id is not null and status not in ('sold', 'archived')""")}


def notify_to():
    value = os.environ.get("UPDATER_NOTIFY", "me").strip()
    return int(value) if value.lstrip("-").isdigit() else value or None


def state(chat_id):
    from .db import one
    row = one("select value from helper_settings where key = %s", (f"updater:{chat_id}",))
    return json.loads(row["value"]) if row else None


def keep(chat_id, value):
    from .db import execute
    if value is None:
        execute("delete from helper_settings where key = %s", (f"updater:{chat_id}",))
        return
    execute("""insert into helper_settings (key, value) values (%s, %s)
               on conflict (key) do update set value = excluded.value, updated_at = now()""",
            (f"updater:{chat_id}", json.dumps(value)))


def truck_of(chat_id):
    from .db import one
    chats = groups()
    unit = chats.get(chat_id) if isinstance(chats, dict) else None
    if unit:
        return one("""select id, unit_number, latitude, longitude, location, located_at, speed_mph from trucks
                      where unit_number = %s and company_id = %s and status not in ('sold', 'archived')
                      order by located_at desc nulls last limit 1""", (unit, company()))
    if unit is not None:
        return None
    return one("""select id, unit_number, latitude, longitude, location, located_at, speed_mph from trucks
                  where telegram_chat_id = %s and status not in ('sold', 'archived') order by id limit 1""", (chat_id,))


def miles_between(a, b):
    from math import asin, cos, radians, sin, sqrt
    lat1, lon1, lat2, lon2 = map(radians, (a[0], a[1], b[0], b[1]))
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 3958.8 * 2 * asin(sqrt(h))


def where(truck):
    return f"Current location: {truck['location'] or ''}"


def locate_stops(load):
    from . import trips
    stops = []
    for stop in load["stops"]:
        place = trips.geocode_address(stop["address"]) if stop.get("address") else None
        zip_code = re.search(r"\b([A-Z]{2})\s*(\d{5})\b", stop.get("address") or "")
        if not place and zip_code:
            place = trips.geocode_address(f"{zip_code.group(2)}, {zip_code.group(1)}, USA")
        if place:
            stop = dict(stop, latitude=float(place["latitude"]), longitude=float(place["longitude"]))
        stops.append(stop)
    return stops


PICTURE_SYSTEM = (
    "You sort pictures posted in a truck's Telegram group. kind is 'load' for a load confirmation, rate confirmation or "
    "dispatch screenshot that lists pickup and delivery stops; 'bol' for a bill of lading (BOL), shipping papers or a "
    "signed pickup document; 'other' for anything else (receipts, trucks, dashboards, chats). For a load also return the "
    "load number, the rate in dollars and every stop in order: pickup or delivery, facility name, full street address "
    "with city, state and zip, and the appointment window as 'YYYY-MM-DD HH:MM' or 'YYYY-MM-DD HH:MM - YYYY-MM-DD HH:MM'. "
    "Leave out what the picture does not show."
)
LOADED_TEXT = re.compile(r"\b(loaded|got loaded|picked up|pick ?up (is )?done|pu done|left (the )?(shipper|pickup|pick up)|"
                         r"leaving (the )?(shipper|pickup)|rolling to|heading to (the )?(delivery|receiver|consignee)|"
                         r"on the way to (the )?(delivery|receiver|consignee))\b", re.I)
NOT_YET = re.compile(r"\?|\b(not|yet|still|wait|waiting|when|did|is he|are you|unload|unloaded|empty)\b", re.I)
LEFT_MILES = 3
BOL_TEXT = re.compile(r"\b(bol|b\.o\.l|bill of lading)\b", re.I)


def read_picture(data, media_type="image/jpeg"):
    import base64
    from io import BytesIO
    from typing import Literal
    import anthropic
    from PIL import Image
    from pydantic import BaseModel
    from . import advisor, trips
    from .config import config
    if not advisor.available() or advisor.over_budget():
        return None, None
    if media_type == "application/pdf":
        block = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                "data": base64.standard_b64encode(data).decode()}}
    else:
        image = Image.open(BytesIO(data))
        image.thumbnail((1600, 1600))
        out = BytesIO()
        image.convert("RGB").save(out, "JPEG", quality=85)
        block = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                             "data": base64.standard_b64encode(out.getvalue()).decode()}}

    class Stop(BaseModel):
        kind: str
        name: str
        address: str
        window: str

    class Picture(BaseModel):
        kind: Literal["load", "bol", "other"]
        load_number: str
        rate: float
        stops: list[Stop]

    response = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY).messages.parse(
        model=config.UPDATER_PHOTO_MODEL, max_tokens=1500, system=PICTURE_SYSTEM, output_config={"effort": "low"},
        messages=[{"role": "user", "content": [block, {"type": "text", "text": "What is this picture?"}]}],
        output_format=Picture,
    )
    advisor._remember(response.usage, config.UPDATER_PHOTO_MODEL)
    parsed = response.parsed_output
    if not parsed or parsed.kind == "other":
        return None, None
    if parsed.kind == "bol":
        return "bol", None
    load = {"load_number": parsed.load_number or None, "rate": parsed.rate or None, "stops": []}
    for stop in parsed.stops:
        start, end = trips.parse_window(stop.window or "")
        load["stops"].append({"kind": "pickup" if stop.kind.lower().startswith("p") else "delivery",
                              "name": stop.name or None, "address": stop.address or None,
                              "window_type": "APPT" if start else None, "window_start": start, "window_end": end})
    return "load", load


def read_load(text=None, image=None, media_type="image/jpeg"):
    from . import trips
    if image is not None:
        kind, load = read_picture(image, media_type)
        if kind != "load":
            return kind
    else:
        load = trips.parse_load(text[:8000])
    if not trips.is_load_post(load):
        return None
    load["stops"] = locate_stops(load)
    if not any("latitude" in stop for stop in load["stops"]):
        return None
    return load


def deadline(stop):
    from . import trips
    text = stop.get("window_end") or stop.get("window_start")
    if not text or "longitude" not in stop:
        return None
    return trips.window_moment(text, stop["longitude"])


def loads_of(current):
    if not current:
        return []
    if "loads" in current:
        return current["loads"]
    if "load" in current:
        return [{"load": current["load"], "reached": current.get("reached", []), "message_id": current.get("message_id"),
                 "seen_at": current.get("seen_at")}]
    return []


def same_load(a, b):
    if a.get("load_number") and a.get("load_number") == b.get("load_number"):
        return True
    def zips(load):
        return [(re.findall(r"\b\d{5}\b", s.get("address") or "") or [s.get("address")])[-1] for s in load["stops"]]
    return zips(a) == zips(b)


def add_load(current, load, message_id, seen_at):
    current = dict(current or {})
    loads = [item for item in loads_of(current) if not same_load(item["load"], load)]
    loads.append({"load": load, "reached": [], "message_id": message_id, "seen_at": seen_at})
    loads.sort(key=lambda item: item.get("seen_at") or "")
    current["loads"] = loads[-MAX_LOADS:]
    current.pop("load", None)
    current.pop("reached", None)
    return current


def mark_stops(item, here, now):
    stops = item["load"]["stops"]
    reached = set(item.get("reached", []))
    for index, stop in enumerate(stops):
        if index in reached:
            continue
        if stop["kind"] == "pickup":
            if "latitude" in stop:
                away = miles_between(here, (stop["latitude"], stop["longitude"]))
                if away <= ARRIVED_MILES:
                    item.setdefault("at", {})[str(index)] = now.isoformat()
                elif away > LEFT_MILES and str(index) in item.get("at", {}) and not item.get("bol_at"):
                    item["bol_at"] = now.isoformat()
                    item["picked_by"] = "left pickup (Samsara)"
            if item.get("bol_at"):
                reached.add(index)
            continue
        near = "latitude" in stop and miles_between(here, (stop["latitude"], stop["longitude"])) <= ARRIVED_MILES
        due = deadline(stop)
        long_past = stop["kind"] != "pickup" and due is not None and now > due + timedelta(hours=12)
        later_reached = any(i > index for i in reached)
        passed = False
        following = [s for s in stops[index + 1:] if "latitude" in s]
        if "latitude" in stop and following:
            target = (following[0]["latitude"], following[0]["longitude"])
            from_stop = miles_between((stop["latitude"], stop["longitude"]), target)
            passed = (miles_between(here, target) < from_stop - 50
                      and miles_between(here, (stop["latitude"], stop["longitude"])) > 30)
        if near or long_past or later_reached or passed:
            reached.add(index)
            if near:
                item.setdefault("at", {})[str(index)] = now.isoformat()
    item["reached"] = sorted(reached)
    return item


def label(item):
    load = item["load"]
    if load.get("load_number"):
        return f"load {load['load_number']}"
    drops = [s for s in load["stops"] if s["kind"] != "pickup"]
    city = re.search(r"([A-Za-z .'-]+),\s*([A-Z]{2})\b", (drops[-1].get("address") or "") if drops else "")
    return f"load to {city.group(1).strip()}, {city.group(2)}" if city else "load"


def done(item):
    return len(item["reached"]) == len(item["load"]["stops"])


def picked_up(item):
    return bool(item.get("bol_at"))


def add_bol(current, message_id, seen_at, why="BOL"):
    loads = loads_of(current)
    def too_early(item):
        firsts = [s for s in item["load"]["stops"] if s["kind"] == "pickup" and s.get("window_start") and "longitude" in s]
        if not firsts:
            return False
        from . import trips
        start = trips.window_moment(firsts[0]["window_start"], firsts[0]["longitude"])
        return datetime.fromisoformat(seen_at) < start - timedelta(hours=2)

    waiting = [item for item in loads if not item.get("bol_at") and (item.get("seen_at") or "") <= seen_at
               and not too_early(item)]
    if not waiting:
        return current, None
    item = waiting[0]
    item["bol_at"] = seen_at
    item["bol_message"] = message_id
    item["picked_by"] = why
    for earlier in loads[:loads.index(item)]:
        earlier["reached"] = list(range(len(earlier["load"]["stops"])))
    current = dict(current)
    current["loads"] = loads
    return current, item


def left_pickup(item, truck):
    from .db import rows
    pickups = [s for s in item["load"]["stops"] if s["kind"] == "pickup" and "latitude" in s]
    if not pickups or truck is None:
        return None
    since = item.get("seen_at") or (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    stop = pickups[-1]
    box = 0.05
    near = rows("""select recorded_at from truck_positions where truck_id = %s and recorded_at >= %s
                     and latitude between %s and %s and longitude between %s and %s order by recorded_at limit 500""",
                (truck["id"], since, stop["latitude"] - box, stop["latitude"] + box,
                 stop["longitude"] - box, stop["longitude"] + box))
    for row in near:
        later = rows("""select latitude, longitude, recorded_at from truck_positions
                        where truck_id = %s and recorded_at > %s order by recorded_at limit 200""", (truck["id"], row["recorded_at"]))
        for point in later:
            if miles_between((float(point["latitude"]), float(point["longitude"])), (stop["latitude"], stop["longitude"])) > LEFT_MILES:
                return point["recorded_at"].isoformat()
    return None


def mark_arrivals(current, truck):
    if not current:
        return current
    loads = loads_of(current)
    now = datetime.now(timezone.utc)
    if truck is not None and truck["latitude"] is not None:
        for item in loads:
            if not item.get("bol_at") and not item.get("history_checked_at", "") > (now - timedelta(minutes=30)).isoformat():
                item["history_checked_at"] = now.isoformat()
                left = left_pickup(item, truck)
                if left:
                    item["bol_at"] = left
                    item["picked_by"] = "left pickup (Samsara history)"
        here = (float(truck["latitude"]), float(truck["longitude"]))
        loads = [mark_stops(item, here, now) for item in loads]
    started = [i for i, item in enumerate(loads) if item.get("bol_at")]
    if started:
        for item in loads[:max(started)]:
            item["reached"] = list(range(len(item["load"]["stops"])))
    cutoff = (now - timedelta(days=LOAD_DAYS)).isoformat()
    current = dict(current)
    current["loads"] = [item for item in loads if not done(item) and (item.get("seen_at") or "") >= cutoff]
    current.pop("load", None)
    current.pop("reached", None)
    return current


def with_rests(driving):
    total, left = 0.0, driving
    while left > 11:
        total += 11 + 0.5 + 10
        left -= 11
    return total + left + (0.5 if left > 8 else 0)


def eta_for(truck, stop):
    from . import trips
    here = (float(truck["latitude"]), float(truck["longitude"]))
    _, legs, _ = trips.osrm([here, (stop["latitude"], stop["longitude"])])
    return datetime.now(timezone.utc) + timedelta(hours=with_rests(trips.truck_hours(legs[0])))


def status(chat_id):
    from . import trips
    current = state(chat_id)
    truck = truck_of(chat_id)
    if truck is None or truck["latitude"] is None:
        return None, "no Samsara location for this truck in Kaido"
    stale = truck["located_at"] and datetime.now(timezone.utc) - truck["located_at"] > timedelta(hours=STALE_HOURS)
    if stale:
        return None, f"Samsara location is old ({truck['located_at']:%m/%d %H:%M} UTC)"
    if not loads_of(current):
        return None, "no load seen in the group"
    current = mark_arrivals(current, truck)
    keep(chat_id, current)
    if not current["loads"]:
        return None, "no open load"
    item = current["loads"][0]
    if not picked_up(item):
        return None, f"{label(item)} not picked up yet"
    stops = item["load"]["stops"]
    here = (float(truck["latitude"]), float(truck["longitude"]))
    upcoming = [i for i in range(len(stops)) if i not in item["reached"]]
    at = [i for i in item["reached"] if stops[i]["kind"] != "pickup" and "latitude" in stops[i]
          and miles_between(here, (stops[i]["latitude"], stops[i]["longitude"])) <= ARRIVED_MILES]
    if at:
        return f"Status update on the load\nWe are at the delivery\n{where(truck)}", None
    stop = stops[upcoming[0]]
    if "latitude" not in stop:
        return None, "could not find the delivery address on the map"
    eta = eta_for(truck, stop)
    due = deadline(stop)
    when = trips.local(eta, stop["longitude"]).strftime("%m/%d %-I:%M %p %Z")
    if due is None:
        line = f"ETA: {when}"
    elif eta > due:
        line = f"We might be a bit late, ETA: {when}"
    else:
        line = f"ETA: {when}, on time"
    return f"Status update on the load\nWe are on the way to delivery\n{line}\n{where(truck)}", None


class Updater:
    def __init__(self, client):
        self.client = client
        self.me = None
        self.titles = {}
        self.units = {}
        self.locks = {}
        self.sent = set()
        self.fixed = None

    async def say(self, text):
        message = await self.client.send_message("me", text)
        self.sent.add(message.id)
        return message

    async def tell(self, chat_id, text):
        log.info("%s: %s", chat_id, text)
        target = notify_to()
        if target:
            message = await self.client.send_message(target, f"{self.titles.get(chat_id, chat_id)}\n{text}")
            self.sent.add(message.id)

    def posted_at(self, chat_id):
        value = (state(chat_id) or {}).get("posted_at")
        return datetime.fromisoformat(value) if value else None

    def mark_posted(self, chat_id):
        current = state(chat_id)
        if current:
            current["posted_at"] = datetime.now(timezone.utc).isoformat()
            keep(chat_id, current)

    async def post(self, chat_id, reply_to=None):
        lock = self.locks.setdefault(chat_id, asyncio.Lock())
        async with lock:
            try:
                text, problem = await asyncio.to_thread(status, chat_id)
            except Exception:
                log.exception("status for %s failed", chat_id)
                return "something went wrong, try again"
            if problem:
                log.info("%s skipped: %s", chat_id, problem)
                return problem
            async with self.client.action(chat_id, "typing"):
                await asyncio.sleep(min(8, 2 + len(text) / 25) + random.uniform(0, 2))
            message = await self.client.send_message(chat_id, text, reply_to=reply_to)
            self.sent.add(message.id)
            await asyncio.to_thread(self.mark_posted, chat_id)
            log.info("posted update in %s", chat_id)
            return None

    async def learn(self, message, chat_id, quiet=False):
        text = message.raw_text or ""
        name = (message.file.name or "") if message.file else ""
        image = None
        media_type = "image/jpeg"
        is_pdf = bool(message.document) and (message.file.mime_type or "") == "application/pdf"
        is_image = message.photo or (message.document and (message.file.mime_type or "").startswith("image/"))
        why = "BOL"
        if (message.media and BOL_TEXT.search(text)) or (message.document and not is_image and BOL_TEXT.search(name.replace("_", " "))):
            found = "bol"
        elif not message.media and LOADED_TEXT.search(text) and not NOT_YET.search(text) and len(text) < 200:
            found = "bol"
            why = f"message: {text[:60]}"
        else:
            if is_pdf:
                if (message.file.size or 0) > 8 * 1024 * 1024:
                    return None
                image = await message.download_media(bytes)
                media_type = "application/pdf"
            elif is_image:
                if (message.file.size or 0) > 8 * 1024 * 1024:
                    return None
                image = await message.download_media(bytes)
            elif len(text) < 60:
                return None
            try:
                found = await asyncio.to_thread(read_load, text, image, media_type)
            except Exception:
                log.exception("picture in %s not read", chat_id)
                return None
        if not found:
            return None
        current = await asyncio.to_thread(state, chat_id)
        seen_at = message.date.isoformat()
        if found == "bol":
            if not loads_of(current):
                return None
            current, item = add_bol(current, message.id, seen_at, why)
            if item is None:
                return None
            await asyncio.to_thread(keep, chat_id, current)
            log.info("picked up load %s in %s (message %s, %s)", item["load"].get("load_number") or "", chat_id, message.id, why)
            return "bol"
        await asyncio.to_thread(keep, chat_id, add_load(current, found, message.id, seen_at))
        stops = ", ".join(f"{s['kind']} {s.get('address') or '?'}" for s in found["stops"])
        log.info("load %s saved in %s: %s", found.get("load_number") or "", chat_id, stops)
        return "load"

    def is_driver(self, sender, chat_id):
        if getattr(sender, "is_self", False):
            return False
        title = self.titles.get(chat_id, "").lower()
        name = (getattr(sender, "first_name", None) or "").strip().lower()
        return bool(name) and len(name) > 2 and name.split()[0] in title

    async def backfill(self, chat_id):
        since = datetime.now(timezone.utc) - timedelta(days=SCAN_DAYS)
        newer = []
        reads = 0
        found = None
        async for message in self.client.iter_messages(chat_id, limit=2000):
            if message.date < since:
                break
            if message.id in self.sent or (message.raw_text or "").lower().startswith("status update"):
                continue
            sender = await message.get_sender()
            if sender is None or getattr(sender, "bot", False):
                continue
            media = message.photo or message.document
            if media and self.is_driver(sender, chat_id):
                newer.append(message)
                continue
            if media:
                reads += 1
                if reads > SCAN_READS:
                    break
            elif len(message.raw_text or "") < 60:
                newer.append(message)
                continue
            if await self.learn(message, chat_id, quiet=True) == "load":
                found = message
                break
            newer.append(message)
        if found is None:
            log.info("no load in %s in the last %s days", chat_id, SCAN_DAYS)
            return
        log.info("backfilled load in %s from message %s", chat_id, found.id)
        reads = 0
        for message in reversed(newer):
            if message.photo or message.document:
                reads += 1
                if reads > SCAN_READS:
                    break
            if await self.learn(message, chat_id, quiet=True) == "bol":
                return

    async def refresh(self):
        if self.fixed is not None:
            chats = dict(self.fixed)
        else:
            chats = await asyncio.to_thread(linked_chats)
        mine = {}
        async for dialog in self.client.iter_dialogs():
            if dialog.is_group and dialog.id in chats:
                mine[dialog.id] = dialog.name
        self.titles = mine
        self.units = {chat_id: chats[chat_id] for chat_id in mine}

    async def catch_new(self, chat_id, after):
        reads = 0
        async for message in self.client.iter_messages(chat_id, min_id=after, reverse=True, limit=500):
            if message.id in self.sent or (message.raw_text or "").lower().startswith("status update"):
                continue
            sender = await message.get_sender()
            if sender is None or getattr(sender, "bot", False):
                continue
            if message.photo or message.document:
                reads += 1
                if reads > SCAN_READS:
                    break
            await self.learn(message, chat_id, quiet=True)

    async def scan(self, chat_id):
        current = await asyncio.to_thread(state, chat_id)
        latest = [m async for m in self.client.iter_messages(chat_id, limit=1)]
        after = (current or {}).get("seen_id") or max(
            [item.get("message_id") or 0 for item in loads_of(current)] + [0])
        try:
            if loads_of(current) and after:
                await self.catch_new(chat_id, after)
            if not loads_of(await asyncio.to_thread(state, chat_id)):
                await self.backfill(chat_id)
        except Exception:
            log.exception("scan %s failed", chat_id)
        current = await asyncio.to_thread(state, chat_id) or {"loads": []}
        if latest:
            current["seen_id"] = latest[0].id
        current["scanned_at"] = datetime.now(timezone.utc).isoformat()
        await asyncio.to_thread(keep, chat_id, current)
        truck = await asyncio.to_thread(truck_of, chat_id)
        await asyncio.to_thread(keep, chat_id, mark_arrivals(current, truck))

    async def catch_up(self):
        from .db import one
        row = await asyncio.to_thread(one, "select value from helper_settings where key = 'updater-flag:last-command'")
        last = int(row["value"]) if row else 0
        since = datetime.now(timezone.utc) - timedelta(minutes=15)
        missed = [m async for m in self.client.iter_messages("me", limit=10) if m.out and m.id > last and m.date > since]
        for message in reversed(missed):
            await self.on_command(message)

    def find(self, unit):
        unit = unit.lstrip("#").lower()
        for chat_id, title in self.titles.items():
            if str(self.units.get(chat_id, "")).lower().rstrip(".").lstrip("0") == unit.rstrip(".").lstrip("0") or re.search(rf"#\s*{re.escape(unit)}\b", title.lower()):
                return chat_id
        return None

    def listing(self):
        lines = ["Write send 109 to post an update."]
        for chat_id, title in sorted(self.titles.items(), key=lambda item: item[1]):
            current = state(chat_id)
            open_loads = loads_of(current)
            load = "no load" if not open_loads else ", ".join(
                f"{label(item)}{' - loaded' if picked_up(item) else ' - not picked up'}" for item in open_loads)
            last = self.posted_at(chat_id)
            when = f", last sent {last.astimezone(timezone(timedelta(hours=5))):%m/%d %H:%M}" if last else ""
            lines.append(f"{title[:40]}: {load}{when}")
        return "\n".join(lines)

    async def on_command(self, event):
        if event.id in self.sent:
            return
        words = (event.raw_text or "").strip().lower().replace(",", " ").split()
        if "send" in words:
            words = ["send"] + [word for word in words if word != "send"]
        if not words or words[0] not in ("send", "list", "help"):
            return
        from .db import execute
        await asyncio.to_thread(execute, """insert into helper_settings (key, value) values ('updater-flag:last-command', %s)
                                            on conflict (key) do update set value = excluded.value, updated_at = now()""",
                                (str(event.id),))
        if words[0] == "help" or (words[0] == "send" and len(words) == 1):
            await self.say("send 109 - post an update in 109's group\nsend 109 714 - several trucks\n"
                           "send all - every truck that is loaded\nlist - trucks and their loads")
            return
        if words[0] == "list":
            await self.say(await asyncio.to_thread(self.listing))
            return
        if words[1] == "all":
            targets = [chat_id for chat_id in sorted(self.titles, key=lambda c: self.titles[c])
                       if any(picked_up(item) for item in loads_of(await asyncio.to_thread(state, chat_id)))]
            if not targets:
                await self.say("No loaded trucks right now, nothing sent.")
                return
        else:
            targets = []
            for unit in words[1:]:
                chat_id = self.find(unit)
                if chat_id is None:
                    await self.say(f"No group for {unit} in your list. Write list to see them.")
                else:
                    targets.append(chat_id)
        for chat_id in targets:
            title = self.titles[chat_id]
            note = await self.say(f"Checking {title}...")
            await self.scan(chat_id)
            problem = await self.post(chat_id)
            text = f"Done. Sent to {title}" if problem is None else f"{title}\nNot sent: {problem}"
            try:
                await note.edit(text)
            except Exception:
                await self.say(text)

    async def watch(self):
        checks = 0
        while True:
            await asyncio.sleep(CHECK_SECONDS)
            checks += 1
            if checks % 12 == 0:
                try:
                    await self.refresh()
                except Exception:
                    log.exception("refresh failed")
            for chat_id in list(self.titles):
                try:
                    current = await asyncio.to_thread(state, chat_id)
                    if current:
                        truck = await asyncio.to_thread(truck_of, chat_id)
                        await asyncio.to_thread(keep, chat_id, mark_arrivals(current, truck))
                except Exception:
                    log.exception("watch %s failed", chat_id)


def run():
    import logging
    from telethon import TelegramClient, events
    from telethon.sessions import StringSession
    from .helper import credentials, device
    if not SESSION_FILE.exists():
        raise SystemExit("No updater session. Run: manage.py updater-login --phone +1...")
    file = logging.FileHandler(ROOT / "logs" / "updater.log", encoding="utf-8")
    file.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(file)
    logging.getLogger("telethon").addHandler(file)
    log.setLevel(logging.INFO)
    chats = groups()
    if not chats:
        raise SystemExit("UPDATER_GROUPS is empty.")
    api_id, api_hash = credentials()

    async def main():
        client = TelegramClient(StringSession(SESSION_FILE.read_text().strip()), api_id, api_hash, **device())
        updater = Updater(client)
        updater.fixed = None if chats == "auto" else chats
        await client.start()
        updater.me = await client.get_me()
        client.add_event_handler(updater.on_command, events.NewMessage(chats=[updater.me.id], outgoing=True))
        await updater.refresh()
        await updater.catch_up()
        asyncio.ensure_future(updater.watch())
        log.info("updater up as %s in %s", updater.me.id, sorted(updater.titles))
        await client.run_until_disconnected()

    asyncio.run(main())


def login(phone=None, code=None, password=None):
    from .helper import login as helper_login
    helper_login(phone, code, password, session_file=SESSION_FILE, pending_file=PENDING_FILE, command="updater-login")
