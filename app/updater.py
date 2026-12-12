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
ASK = re.compile(r"\b(update|status|eta|location|where (are|is) (you|the truck|he|she))\b", re.I)


def groups():
    value = os.environ.get("UPDATER_GROUPS", "").replace(" ", "")
    if value == "auto":
        return "auto"
    return {int(part) for part in value.split(",") if part}


def every_hours():
    return float(os.environ.get("UPDATER_EVERY_HOURS", "0") or 0)


def shift():
    start, end = os.environ.get("UPDATER_SHIFT", "17-2").split("-")
    return int(start), int(end)


def on_shift(moment=None):
    from zoneinfo import ZoneInfo
    hour = (moment or datetime.now(timezone.utc)).astimezone(ZoneInfo(os.environ.get("UPDATER_TZ", "Asia/Tashkent"))).hour
    start, end = shift()
    return start <= hour < end if start < end else hour >= start or hour < end


def flag(key, default="1"):
    from .db import one
    row = one("select value from helper_settings where key = %s", (f"updater-flag:{key}",))
    return row["value"] if row else default


def set_flag(key, value):
    from .db import execute
    execute("""insert into helper_settings (key, value) values (%s, %s)
               on conflict (key) do update set value = excluded.value, updated_at = now()""", (f"updater-flag:{key}", value))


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
    return one("""select id, unit_number, latitude, longitude, location, located_at, speed_mph from trucks
                  where telegram_chat_id = %s and status not in ('sold', 'archived') order by id limit 1""", (chat_id,))


def miles_between(a, b):
    from math import asin, cos, radians, sin, sqrt
    lat1, lon1, lat2, lon2 = map(radians, (a[0], a[1], b[0], b[1]))
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 3958.8 * 2 * asin(sqrt(h))


def where(truck):
    latitude, longitude = float(truck["latitude"]), float(truck["longitude"])
    return f"Current location: {truck['location'] or ''}\nCoordinates: {latitude:.5f}, {longitude:.5f}"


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


def read_load(text=None, image=None):
    from . import trips
    if image is not None:
        found = trips.read_load_image(image)
        if not found:
            return None
        load = found[0]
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


def mark_arrivals(current, truck):
    if truck is None or truck["latitude"] is None:
        return current
    here = (float(truck["latitude"]), float(truck["longitude"]))
    now = datetime.now(timezone.utc)
    reached = set(current.get("reached", []))
    for index, stop in enumerate(current["load"]["stops"]):
        if index in reached:
            continue
        near = "latitude" in stop and miles_between(here, (stop["latitude"], stop["longitude"])) <= ARRIVED_MILES
        due = deadline(stop)
        grace = timedelta(hours=2 if stop["kind"] == "pickup" else 12)
        long_past = due is not None and now > due + grace
        later_reached = any(i > index for i in reached)
        passed = False
        following = [s for s in current["load"]["stops"][index + 1:] if "latitude" in s]
        if "latitude" in stop and following:
            target = (following[0]["latitude"], following[0]["longitude"])
            from_stop = miles_between((stop["latitude"], stop["longitude"]), target)
            passed = (miles_between(here, target) < from_stop - 50
                      and miles_between(here, (stop["latitude"], stop["longitude"])) > 30)
        if near or long_past or later_reached or passed:
            reached.add(index)
            if near:
                current.setdefault("at", {})[str(index)] = now.isoformat()
    current["reached"] = sorted(reached)
    return current


def eta_for(truck, stop):
    from . import trips
    here = (float(truck["latitude"]), float(truck["longitude"]))
    _, legs, _ = trips.osrm([here, (stop["latitude"], stop["longitude"])])
    hours = trips.truck_hours(legs[0])
    return datetime.now(timezone.utc) + timedelta(hours=hours)


def status(chat_id):
    from . import trips
    current = state(chat_id)
    truck = truck_of(chat_id)
    if truck is None or truck["latitude"] is None:
        return None, "no truck with a Samsara location is linked to this group"
    stale = truck["located_at"] and datetime.now(timezone.utc) - truck["located_at"] > timedelta(hours=STALE_HOURS)
    if stale:
        return None, f"Samsara location is old ({truck['located_at']:%m/%d %H:%M} UTC)"
    if not current:
        return None, "no load seen in the group yet"
    current = mark_arrivals(current, truck)
    keep(chat_id, current)
    stops = current["load"]["stops"]
    here = (float(truck["latitude"]), float(truck["longitude"]))
    upcoming = [i for i in range(len(stops)) if i not in current["reached"]]
    at = [i for i in current["reached"] if "latitude" in stops[i] and miles_between(here, (stops[i]["latitude"], stops[i]["longitude"])) <= ARRIVED_MILES]
    if at:
        word = "pickup" if stops[at[-1]]["kind"] == "pickup" else "delivery"
        return f"Status update on the load\nWe are at the {word}\n{where(truck)}", None
    if not upcoming:
        keep(chat_id, None)
        return None, "load looks delivered"
    stop = stops[upcoming[0]]
    word = "pickup" if stop["kind"] == "pickup" else "delivery"
    if "latitude" not in stop:
        return None, f"could not find the {word} address on the map"
    eta = eta_for(truck, stop)
    due = deadline(stop)
    if due is not None and eta > due:
        when = trips.local(eta, stop["longitude"]).strftime("%m/%d %-I:%M %p %Z")
        appt = due.strftime("%m/%d %-I:%M %p %Z")
        return None, f"running late to {word}: ETA {when}, appointment {appt}"
    line = "ETA is on time" if due is not None else f"ETA {trips.local(eta, stop['longitude']).strftime('%m/%d %-I:%M %p %Z')}"
    return f"Status update on the load\nWe are on the way to {word}\n{line}\n{where(truck)}", None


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

    async def tell(self, chat_id, text):
        log.info("%s: %s", chat_id, text)
        target = notify_to()
        if target:
            message = await self.client.send_message(target, f"{self.titles.get(chat_id, chat_id)}\n{text}")
            self.sent.add(message.id)

    def posted_at(self, chat_id):
        current = state(chat_id) or {}
        value = current.get("posted_at")
        return datetime.fromisoformat(value) if value else None

    def mark_posted(self, chat_id):
        current = state(chat_id)
        if current:
            current["posted_at"] = datetime.now(timezone.utc).isoformat()
            keep(chat_id, current)

    async def post(self, chat_id, reply_to=None, asked=False):
        lock = self.locks.setdefault(chat_id, asyncio.Lock())
        async with lock:
            try:
                text, problem = await asyncio.to_thread(status, chat_id)
            except Exception:
                log.exception("status for %s failed", chat_id)
                return False
            if problem:
                if asked:
                    await self.tell(chat_id, f"not posted: {problem}")
                return False
            async with self.client.action(chat_id, "typing"):
                await asyncio.sleep(min(8, 2 + len(text) / 25) + random.uniform(0, 2))
            message = await self.client.send_message(chat_id, text, reply_to=reply_to)
            self.sent.add(message.id)
            await asyncio.to_thread(self.mark_posted, chat_id)
            log.info("posted update in %s", chat_id)
            return True

    async def learn(self, message, chat_id, quiet=False):
        image = None
        if message.photo or (message.document and (message.file.mime_type or "").startswith("image/")):
            if (message.file.size or 0) > 8 * 1024 * 1024:
                return False
            image = await message.download_media(bytes)
        elif len(message.raw_text or "") < 60:
            return False
        try:
            load = await asyncio.to_thread(read_load, message.raw_text, image)
        except Exception:
            log.exception("load in %s not read", chat_id)
            return False
        if not load:
            return False
        old = state(chat_id) or {}
        keep(chat_id, {"load": load, "reached": [], "message_id": message.id, "posted_at": old.get("posted_at"),
                       "seen_at": datetime.now(timezone.utc).isoformat()})
        if not quiet:
            stops = ", ".join(f"{s['kind']} {s.get('address') or '?'}" for s in load["stops"])
            await self.tell(chat_id, f"load {load.get('load_number') or ''} saved: {stops}")
        return True

    async def backfill(self, chat_id):
        since = datetime.now(timezone.utc) - timedelta(hours=48)
        images = 0
        async for message in self.client.iter_messages(chat_id, limit=200):
            if message.date < since or images >= 3:
                return
            if message.photo or message.document:
                images += 1
            if await self.learn(message, chat_id, quiet=True):
                log.info("backfilled load in %s from message %s", chat_id, message.id)
                return

    async def refresh(self):
        if self.fixed is not None:
            chats = {chat_id: "" for chat_id in self.fixed}
        else:
            chats = await asyncio.to_thread(linked_chats)
        mine = {}
        async for dialog in self.client.iter_dialogs():
            if dialog.is_group and dialog.id in chats:
                mine[dialog.id] = dialog.name
        new = [chat_id for chat_id in mine if chat_id not in self.titles]
        self.titles = mine
        self.units = {chat_id: chats[chat_id] for chat_id in mine}
        for chat_id in new:
            if not await asyncio.to_thread(state, chat_id):
                try:
                    await self.backfill(chat_id)
                except Exception:
                    log.exception("backfill %s failed", chat_id)

    def find(self, unit):
        unit = unit.lstrip("#").lower()
        for chat_id, title in self.titles.items():
            if str(self.units.get(chat_id, "")).lower().split(" ")[0] == unit or re.search(rf"#\s*{re.escape(unit)}\b", title.lower()):
                return chat_id
        return None

    def listing(self):
        lines = [f"auto updates {'ON' if flag('all') == '1' else 'OFF'}, every {every_hours():g} h, "
                 f"shift {shift()[0]}:00-{shift()[1]}:00 Tashkent ({'on shift' if on_shift() else 'off shift'})"]
        for chat_id, title in sorted(self.titles.items(), key=lambda item: item[1]):
            current = state(chat_id)
            off = flag(f"chat:{chat_id}") == "0"
            load = "no load" if not current else f"load {current['load'].get('load_number') or '?'}"
            last = self.posted_at(chat_id)
            when = f", last {last.astimezone(timezone(timedelta(hours=5))):%H:%M}" if last else ""
            lines.append(f"{title[:40]}: {'OFF, ' if off else ''}{load}{when}")
        return "\n".join(lines)

    async def on_command(self, event):
        if event.id in self.sent:
            return
        text = (event.raw_text or "").strip().lower()
        words = text.split()
        if not words or words[0] not in ("on", "off", "list", "now", "help"):
            return
        if words[0] == "help":
            await self.say("on / off: all auto updates\non 109 / off 109: one truck\nnow 109: post an update now\nlist: trucks, loads, last post")
            return
        if words[0] == "list":
            await self.say(await asyncio.to_thread(self.listing))
            return
        if len(words) == 1 and words[0] in ("on", "off"):
            await asyncio.to_thread(set_flag, "all", "1" if words[0] == "on" else "0")
            await self.say(f"auto updates {words[0].upper()}")
            return
        chat_id = self.find(words[1]) if len(words) > 1 else None
        if chat_id is None:
            await self.say(f"no group for {words[1] if len(words) > 1 else '?'}")
            return
        if words[0] == "now":
            if not await self.post(chat_id, asked=True):
                return
            await self.say(f"posted in {self.titles[chat_id]}")
            return
        await asyncio.to_thread(set_flag, f"chat:{chat_id}", "1" if words[0] == "on" else "0")
        await self.say(f"{self.titles[chat_id]}: {words[0].upper()}")

    async def on_message(self, event):
        chat_id = event.chat_id
        if chat_id not in self.titles:
            return
        if event.out:
            if event.id not in self.sent and ASK.search(event.raw_text or ""):
                await asyncio.to_thread(self.mark_posted, chat_id)
            return
        sender = await event.get_sender()
        if sender is None or getattr(sender, "bot", False):
            return
        if await self.learn(event.message, chat_id):
            return
        if ASK.search(event.raw_text or "") and on_shift() and flag("all") == "1" and flag(f"chat:{chat_id}") != "0":
            await self.post(chat_id, reply_to=event.id, asked=True)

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
            hours = every_hours()
            auto = hours and on_shift() and await asyncio.to_thread(flag, "all") == "1"
            for chat_id in list(self.titles):
                try:
                    current = await asyncio.to_thread(state, chat_id)
                    if not current:
                        continue
                    truck = await asyncio.to_thread(truck_of, chat_id)
                    await asyncio.to_thread(keep, chat_id, mark_arrivals(current, truck))
                    if not auto or await asyncio.to_thread(flag, f"chat:{chat_id}") == "0":
                        continue
                    last = await asyncio.to_thread(self.posted_at, chat_id)
                    if last is None or datetime.now(timezone.utc) - last >= timedelta(hours=hours):
                        if await self.post(chat_id):
                            await asyncio.sleep(random.uniform(20, 60))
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
        await updater.refresh()
        client.add_event_handler(updater.on_message, events.NewMessage())
        client.add_event_handler(updater.on_command, events.NewMessage(chats=[updater.me.id], outgoing=True))
        asyncio.ensure_future(updater.watch())
        log.info("updater up as %s in %s", updater.me.id, sorted(updater.titles))
        await client.run_until_disconnected()

    asyncio.run(main())


def login(phone=None, code=None, password=None):
    from .helper import login as helper_login
    helper_login(phone, code, password, session_file=SESSION_FILE, pending_file=PENDING_FILE, command="updater-login")
