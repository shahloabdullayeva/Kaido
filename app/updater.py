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
    return {int(part) for part in os.environ.get("UPDATER_GROUPS", "").replace(" ", "").split(",") if part}


def every_hours():
    return float(os.environ.get("UPDATER_EVERY_HOURS", "0") or 0)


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
        self.last_post = {}
        self.locks = {}

    async def tell(self, chat_id, text):
        target = notify_to()
        log.info("%s: %s", chat_id, text)
        if target:
            title = self.titles.get(chat_id, chat_id)
            await self.client.send_message(target, f"{title}\n{text}")

    async def post(self, chat_id, reply_to=None, asked=False):
        lock = self.locks.setdefault(chat_id, asyncio.Lock())
        async with lock:
            try:
                text, problem = await asyncio.to_thread(status, chat_id)
            except Exception:
                log.exception("status for %s failed", chat_id)
                return
            if problem:
                if asked:
                    await self.tell(chat_id, f"not posted: {problem}")
                return
            async with self.client.action(chat_id, "typing"):
                await asyncio.sleep(min(8, 2 + len(text) / 25) + random.uniform(0, 2))
            await self.client.send_message(chat_id, text, reply_to=reply_to)
            self.last_post[chat_id] = datetime.now(timezone.utc)
            log.info("posted update in %s", chat_id)

    async def learn(self, event):
        chat_id = event.chat_id
        message = event.message
        image = None
        if message.photo or (message.document and (message.file.mime_type or "").startswith("image/")):
            if (message.file.size or 0) > 8 * 1024 * 1024:
                return False
            image = await message.download_media(bytes)
        elif len(message.raw_text or "") < 20:
            return False
        try:
            load = await asyncio.to_thread(read_load, message.raw_text, image)
        except Exception:
            log.exception("load in %s not read", chat_id)
            return False
        if not load:
            return False
        keep(chat_id, {"load": load, "reached": [], "message_id": message.id,
                       "seen_at": datetime.now(timezone.utc).isoformat()})
        stops = ", ".join(f"{s['kind']} {s.get('address') or '?'}" for s in load["stops"])
        await self.tell(chat_id, f"load {load.get('load_number') or ''} saved: {stops}")
        return True

    async def on_message(self, event):
        if event.out:
            return
        sender = await event.get_sender()
        if sender is None or getattr(sender, "bot", False):
            return
        if await self.learn(event):
            return
        if ASK.search(event.raw_text or ""):
            await self.post(event.chat_id, reply_to=event.id, asked=True)

    async def watch(self):
        while True:
            await asyncio.sleep(CHECK_SECONDS)
            for chat_id in self.titles:
                try:
                    current = await asyncio.to_thread(state, chat_id)
                    if not current:
                        continue
                    truck = await asyncio.to_thread(truck_of, chat_id)
                    await asyncio.to_thread(keep, chat_id, mark_arrivals(current, truck))
                    hours = every_hours()
                    last = self.last_post.get(chat_id)
                    if hours and (last is None or datetime.now(timezone.utc) - last >= timedelta(hours=hours)):
                        await self.post(chat_id)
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
        await client.start()
        updater.me = await client.get_me()
        await client.get_dialogs()
        for chat_id in chats:
            updater.titles[chat_id] = getattr(await client.get_entity(chat_id), "title", str(chat_id))
        client.add_event_handler(updater.on_message, events.NewMessage(chats=list(chats)))
        asyncio.ensure_future(updater.watch())
        log.info("updater up as %s in %s", updater.me.id, sorted(chats))
        await client.run_until_disconnected()

    asyncio.run(main())


def login(phone=None, code=None, password=None):
    from .helper import login as helper_login
    helper_login(phone, code, password, session_file=SESSION_FILE, pending_file=PENDING_FILE, command="updater-login")
