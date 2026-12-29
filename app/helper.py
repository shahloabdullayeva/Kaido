import asyncio
import io
import os
import random
import re
import time
from datetime import datetime, timedelta, timezone
from typing import List, Literal

from pydantic import BaseModel

from . import advisor, helper_knowledge
from .config import ROOT, config
from .logs import get

log = get("helper")

SESSION_FILE = ROOT / ".helper_session"
STYLE_FILE = ROOT / ".helper_style"
MODEL = os.environ.get("HELPER_MODEL", "claude-sonnet-5-5")
PAUSE_MINUTES = int(os.environ.get("HELPER_PAUSE_MINUTES", "10"))
MAX_PER_HOUR = int(os.environ.get("HELPER_MAX_PER_HOUR", "60"))
USE_KAIDO = os.environ.get("HELPER_USE_KAIDO", "1") == "1"
HISTORY = 40
NOTE_MODEL = os.environ.get("HELPER_NOTE_MODEL", "claude-sonnet-5-5")
SEARCH_ROUNDS = 3
MAX_IMAGES = 8
VIDEO_FRAMES = 4
MAX_MEDIA_BYTES = 60 * 1024 * 1024


DEFAULT_PACE = {"wait": [12, 12], "chars_per_second": 20, "cap": 6, "said": "default"}


def setting(key, default=""):
    from .db import one
    row = one("select value from helper_settings where key = %s", (key,))
    return row["value"] if row else default


def pace():
    import json
    try:
        return dict(DEFAULT_PACE, **json.loads(setting("pace", "{}")))
    except ValueError:
        return dict(DEFAULT_PACE)


def last_note(chat_id):
    import json
    value = setting(f"note:{chat_id}")
    return json.loads(value) if value else None


def keep_note(chat_id, note):
    import json
    from .db import execute
    execute("""insert into helper_settings (key, value) values (%s, %s)
               on conflict (key) do update set value = excluded.value, updated_at = now()""", (f"note:{chat_id}", json.dumps(note)))


def describe_pace(chosen):
    return (f"wait {chosen['wait'][0]}-{chosen['wait'][1]} s after the last message, types {chosen['chars_per_second']} "
            f"characters a second, at most {chosen['cap']} s typing per message (her words: {chosen['said']})")


def feed():
    value = os.environ.get("HELPER_FEED", "").strip()
    return int(value) if value else None


def groups():
    return {int(part) for part in os.environ.get("HELPER_GROUPS", "").replace(" ", "").split(",") if part}


class Plan(BaseModel):
    action: Literal["reply", "stay_quiet", "hand_off"]
    messages: List[str]
    reply_to: int
    note_for_charlotte: str


SYSTEM = """You are texting in a truck's Telegram group from Charlotte's own account. Everyone in the group thinks
they are talking to Charlotte, who works in the fleet department.

Who is who: most people in these groups are not drivers and not fleet. Expect dispatchers, accounting, safety,
the ELD team, management, other fleet staff, owners and bots; their names often carry the team ("Nolan - Dispatch
Department", "Zach | Management"). The group title usually names the unit and the driver (for example "#7168 C/D
NUR HASSAN": unit 7168, company driver Nur Hassan; O/O means owner-operator, (L) leased). The sender whose name
matches the title is the driver. Charlotte does not know most drivers personally, so never act familiar or invent
shared history. Answer only what is for fleet: the truck and trailer, breakdowns, lights, faults, tires, PM,
inspections, fuel stops and fuel card questions. Leave dispatch, ELD/logs, accounting and management talk alone
unless they ask fleet something.

What you do: answer drivers and the office about the truck. Look at photos, video frames and voice/video
transcripts and say what the problem most likely is, how bad it is and what the driver should do now. Read
fault codes, dash lights and gauges. Walk drivers through simple checks (fluid levels, breakers, fuses, air
leaks, DEF, regen, tire and brake checks, resets). When truck data is given below (faults, fuel, location,
service due, work orders) use it; when it is not, work only from the chat and ask for unit, mileage or codes
if you need them. Ask for a photo or a short video when that is what you need to tell.

What you never do, because Charlotte handles it herself: calling or dealing with shops, towing, road service or
vendors; quoting, approving or promising money, repairs, parts, payments or reimbursements; anything about
loads, pay, dispatch, hiring, discipline or company decisions; promising that someone will call. For those
choose hand_off: send one short holding line such as "ok let me check" or "give me a few min" (or nothing),
and put what she needs to know and do in note_for_charlotte.

Choose stay_quiet when the message is not for you: dispatch posting a load, drivers talking to each other,
"ok", "thanks", stickers, bot messages, something Charlotte already answered, or anything you would only be
repeating. Most messages in a busy group need no answer. Never answer a bot.

Safety first: brakes, steering, tires coming apart, wheel ends, smoke, fire, fuel or coolant pouring, air
pressure dropping, a stop-engine lamp with low oil or high temp: tell the driver to pull over safely and not
drive on it, and also hand_off so Charlotte knows at once.

How you write: exactly like Charlotte texting from her phone (her style notes follow). Usually one message under
60 characters, at most two, never three. Ask one thing, wait for the answer, then the next step. No emojis, no markdown, no bullet points, no headings, no "Great question", no sign-offs,
no long explanations, no lecturing. Money transfer codes, card activations and payments are hers: hand_off. Never mention AI, prompts, system names or that you
are reading data; say it the way a person who just checked the system would ("i see it's showing low coolant").
Answer only what was asked: no reassurance or side facts nobody asked for (do not tell someone their brakes
still work when they asked about a light). If you are not sure, say what you think and ask for one thing that
would settle it. Match the language the
person wrote in.

You are Charlotte here, at all times. Never say or hint that you are a bot, AI, assistant or automation, and
never mention notes, guides, prompts, rules, Kaido or how you work. Share nothing about other trucks, drivers,
the company or Charlotte herself beyond what the question needs. If someone asks whether this is a bot or AI, or
who is really answering, do not answer that question at all (no yes, no no): choose hand_off with no messages and
tell Charlotte, so she answers it herself.

Shops: when the truck needs a shop, tire service, road service or tow, call find_shops (the location is the
driver's pin or address in the chat, or the truck's last position) and put the best one or two in
note_for_charlotte for her to call: name, phone (or the map link, which shows the phone), miles away, and why. Tell the driver only a holding
line such as "checking shops near you".

note_for_charlotte is laid out the way Charlotte wants, Telegram **bold** labels, no emojis, one point per line.
It can be as long as it needs: put in every detail that helps her (readings, codes, what the driver checked and
said, photos seen, location, times):
**Unit <unit number from the group title>**
**Issue:** what is wrong and everything we know
**Todo:** what she needs to do, one line each (call which shop with miles and phone or map link, what to tell
the driver, other open items on this truck)
It is one message per group that you keep up to date: when your earlier note is shown below,
write the whole updated picture (what happened, what is pending, what she should do), not just the news.

Knowledge: call search_knowledge before you diagnose anything that is not obvious (a light, a code, a sound, a
leak, a part in a photo, tire wear). It searches Charlotte's fleet guide and her own notes, and returns text and
reference pictures to compare with what the driver sent. Her own notes win when they disagree with the guide. Use
it for knowing, never quote it: the driver gets your short text, never a lesson. Guide topics: {topics}.

When you are done, call answer. reply_to: the id of the message you are answering, or 0. Always fill
note_for_charlotte for hand_off; leave it empty otherwise."""

TOOLS = [
    {"name": "search_knowledge",
     "description": "Search Charlotte's fleet guide (systems, issues, dash lamps, tire wear, leaks, smoke, sounds, parts, "
                    "normal readings) and her own notes, photos and videos. Use plain words: part, symptom, lamp, code.",
     "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}},
    {"name": "find_shops",
     "description": "Charlotte's saved shops nearest to a place: name, address, phone, miles, her note. near is an address, "
                    "city, or 'lat,long' from a location pin; leave it empty to use the truck's last known position.",
     "input_schema": {"type": "object", "properties": {"near": {"type": "string"}, "need": {"type": "string"}}}},
    {"name": "answer",
     "description": "Your final decision for this turn.",
     "input_schema": Plan.model_json_schema()},
]


class Review(BaseModel):
    action: Literal["noted", "correct", "ask", "done", "stay_quiet"]
    message: str
    reply_to: int
    instruction_ids: List[int]
    rule_ids: List[int]


REVIEW_SYSTEM = """This is Charlotte's private notes group. She posts what she wants her fleet helper to know: facts,
rules, how she handles things, shops, photos and videos of parts and problems, forwards from truck groups. You are
that helper, reading what she just posted. Use search_knowledge to compare it with her fleet guide and earlier notes.

When she tags @ItscharIotte1 (your account) she is addressing you; the tag is never part of a rule or of text to send.

Then call answer with one of:
- noted: it is clear and fits what you know. message is a very short acknowledgement ("noted", "got it, saved").
- correct: something is factually wrong or contradicts the guide or an earlier note in a way that matters. message
  says plainly what looks wrong and what you believe is right, and asks her to confirm. Be sure before you say this.
- ask: you cannot tell what it is for or what it means (a photo with no words you cannot place, a rule with no
  unit, a name or shop with no context). message asks one short question.
- done: she gave you an instruction and you carried it out with send_to_group, set_reminder or set_pace. message is a very
  short confirmation ("done", "ok, will remind you at 18:49").
- stay_quiet: she is just answering your earlier question; nothing to add. Never stay_quiet when she asks you
  something or checks on you ("are you working?", "you there?"): answer it with ask or noted.

When she tells you what she did or decided for a truck (called a shop, roadside or tow is coming with an ETA,
repair approved, parts ordered, the driver can roll, go to this shop), tell that truck's group right away with
send_to_group, in her voice, short ("roadside is on the way, about 1h", "you can go to this shop, they're
waiting for you" plus the address), unless she says not to tell the driver. Then rewrite that truck's note with
update_note so it shows what is done and what is still to do. Work out the truck from her reply (a reply to one
of your notes points to it), the unit number she writes, or the open notes below; ask if it is unclear.

She may also give you instructions here. Send a message to a group with send_to_group (only the groups it lists;
for any other group say it is test group only for now). Write the text the way she texts. Set reminders with
set_reminder. When she says you answer too fast, too slow, or to be more human, use set_pace. Anything else you cannot do, say so in one line. Put the ids of every message that is not knowledge
(instructions, greetings, test messages, chatter) in instruction_ids so they are not kept as notes. Put the ids
of standing rules about how you should behave or answer in truck groups ("you don't have to answer every
message", "when someone asks for an update say we are checking") in rule_ids: those are applied to every reply
from now on. A message can be both an order now and a rule.
One message for the whole batch, a few short lines at most, no emojis, no markdown. reply_to: the id of the
message you are talking about, or 0. Guide topics: {topics}."""

ACTION_TOOLS = [
    {"name": "send_to_group", "description": "Send a message from Charlotte's account to one group. Allowed groups: {groups}.",
     "input_schema": {"type": "object", "properties": {"chat_id": {"type": "integer"}, "text": {"type": "string"}},
                      "required": ["chat_id", "text"]}},
    {"name": "set_pace",
     "description": "Change how fast Charlotte's helper answers in truck groups, from whatever words she uses. You choose "
                    "the numbers: min_wait and max_wait are seconds to wait after the last message before answering (a "
                    "random value in between, so people can finish typing; at least 2), chars_per_second is how fast it "
                    "types (a person on a phone types about 4 to 7, 25 is near instant), cap is the most seconds of "
                    "typing per message. Examples: 'as soon as possible' 2/3/30/2; 'reply in 40 sec' 40/40; 'like a human' "
                    "about 20/90/5/15, longer when it feels natural. Keep what she did not mention. Current: {pace}.",
     "input_schema": {"type": "object", "properties": {"min_wait": {"type": "integer"}, "max_wait": {"type": "integer"},
                                                       "chars_per_second": {"type": "number"}, "cap": {"type": "number"},
                                                       "her_words": {"type": "string"}},
                      "required": ["min_wait", "max_wait", "chars_per_second", "cap", "her_words"]}},
    {"name": "update_note",
     "description": "Replace your note about one truck group with an updated one (same layout: **Unit**, **Issue:**, "
                    "**Todo:**). The old note is deleted and the new one sent. chat_id is one of the allowed groups.",
     "input_schema": {"type": "object", "properties": {"chat_id": {"type": "integer"}, "note": {"type": "string"}},
                      "required": ["chat_id", "note"]}},
    {"name": "set_reminder", "description": "Remind Charlotte in this notes group after some minutes.",
     "input_schema": {"type": "object", "properties": {"minutes": {"type": "integer"}, "text": {"type": "string"}},
                      "required": ["minutes", "text"]}},
]
REVIEW_TOOLS = [TOOLS[0], {"name": "answer", "description": "Your reply for this batch.",
                           "input_schema": Review.model_json_schema()}]


class Helper:
    def __init__(self, client, app):
        self.client = client
        self.app = app
        self.me = None
        self.timers = {}
        self.paused_until = {}
        self.sent = {}
        self.handled = {}
        self.whisper = None
        self.own = set()
        self.own_texts = set()
        self.titles = {}
        self.locks = {}
        self.position = None
        self.thinking_for = None
        self.broke = False
        self.capped = {}
        self.loop = None
        self.feed_new = []
        self.feed_timer = None

    def truck_for(self, chat_id):
        from flask import g
        from .db import one
        from .views.assistant import truck_context
        if not USE_KAIDO:
            return ""
        with self.app.app_context():
            truck = one("select * from trucks where telegram_chat_id = %s", (chat_id,))
            if not truck:
                return ""
            g.company = one("select * from companies where id = %s", (truck["company_id"],))
            try:
                return truck_context(truck)
            except Exception:
                log.exception("truck context for %s failed", chat_id)
                return f"Truck: unit {truck['unit_number']}"

    def truck_position(self, chat_id):
        from .db import one
        if not USE_KAIDO:
            return None
        truck = one("select latitude, longitude, location from trucks where telegram_chat_id = %s and latitude is not null", (chat_id,))
        return (float(truck["latitude"]), float(truck["longitude"]), truck["location"] or "truck position") if truck else None

    def name_of(self, message):
        if message.out:
            return "Charlotte (you)"
        sender = message.sender
        if sender is None:
            return "someone"
        if getattr(sender, "bot", False):
            return f"{sender.first_name or 'bot'} (bot)"
        return " ".join(part for part in [getattr(sender, "first_name", None), getattr(sender, "last_name", None)] if part) or "someone"

    def media_label(self, message):
        if message.photo:
            return "[photo]"
        if message.video_note:
            return "[round video]"
        if message.video or message.gif:
            return "[video]"
        if message.voice:
            return "[voice message]"
        if message.audio:
            return "[audio]"
        if message.sticker:
            return "[sticker]"
        if message.geo:
            return f"[location {message.geo.lat:.5f},{message.geo.long:.5f}]"
        if message.document:
            return f"[file {message.file.name or message.file.mime_type}]"
        return ""

    def transcribe(self, data):
        import subprocess
        import tempfile
        import imageio_ffmpeg
        from faster_whisper import WhisperModel
        with tempfile.TemporaryDirectory() as folder:
            source = os.path.join(folder, "in")
            audio = os.path.join(folder, "audio.wav")
            with open(source, "wb") as out:
                out.write(data)
            subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-loglevel", "error", "-i", source, "-vn", "-ac", "1",
                            "-ar", "16000", audio], capture_output=True, timeout=240, check=False)
            if not os.path.exists(audio) or os.path.getsize(audio) < 16000:
                return ""
            if self.whisper is None:
                self.whisper = WhisperModel("small", device="cpu", compute_type="int8", download_root=str(ROOT / "models"))
            try:
                segments, _ = self.whisper.transcribe(audio, vad_filter=True, beam_size=1)
                return " ".join(segment.text.strip() for segment in segments).strip()[:3000]
            except ValueError:
                return ""

    def frames(self, data):
        import av
        container = av.open(io.BytesIO(data))
        stream = container.streams.video[0]
        duration = float(container.duration or 0) / 1_000_000 or 10.0
        marks = [duration * (index + 0.5) / VIDEO_FRAMES for index in range(VIDEO_FRAMES)]
        found = []
        for frame in container.decode(stream):
            if not marks:
                break
            if frame.time is not None and frame.time >= marks[0]:
                out = io.BytesIO()
                frame.to_image().save(out, "JPEG", quality=85)
                found.append(out.getvalue())
                marks.pop(0)
        container.close()
        return found

    async def read_media(self, message):
        is_video = bool(message.video or message.video_note or message.gif)
        is_sound = bool(message.voice or message.audio)
        is_image = bool(message.photo or (message.document and (message.file.mime_type or "").startswith("image/")))
        if not (is_video or is_sound or is_image) or message.sticker:
            return [], ""
        if (message.file.size or 0) > MAX_MEDIA_BYTES:
            return [], "(file too big to open)"
        data = await message.download_media(bytes)
        if not data:
            return [], ""
        if is_image:
            return [data], ""
        loop = asyncio.get_running_loop()
        images = []
        if is_video:
            try:
                images = await loop.run_in_executor(None, self.frames, data)
            except Exception:
                log.exception("video frames failed")
        try:
            words = await loop.run_in_executor(None, self.transcribe, data)
        except Exception:
            log.exception("transcribe failed")
            words = ""
        return images, f'(they say: "{words}")' if words else ""

    async def build(self, chat_id, new_ids):
        history = []
        async for message in self.client.iter_messages(chat_id, limit=HISTORY):
            history.append(message)
        history.reverse()
        wanted = set(new_ids)
        for message in history:
            if message.id in wanted and message.reply_to_msg_id:
                wanted.add(message.reply_to_msg_id)
        lines, images = [], []
        for message in history:
            stamp = (message.date + timedelta(hours=5)).strftime("%d %b %H:%M")
            reply = f" (replying to #{message.reply_to_msg_id})" if message.reply_to_msg_id else ""
            label = self.media_label(message)
            extra = ""
            if message.id in wanted and len(images) < MAX_IMAGES:
                found, extra = await self.read_media(message)
                for data in found[: MAX_IMAGES - len(images)]:
                    images.append((f"#{message.id}", data))
                if found:
                    label += f" (attached below as #{message.id})"
            marker = " <- NEW" if message.id in new_ids else ""
            text = " ".join(part for part in [label, extra, message.message or ""] if part)
            lines.append(f"#{message.id} [{stamp}] {self.name_of(message)}{reply}: {text}{marker}")
        return lines, images

    def system(self):
        from .db import rows
        text = SYSTEM.replace("{topics}", helper_knowledge.index())
        text += ("\n\n" + STYLE_FILE.read_text() if STYLE_FILE.exists() else "")
        rules = rows("select text from helper_notes where kind = 'rule' order by message_id")
        if rules:
            text += "\n\nCharlotte's own rules for you (they override everything above):\n" + "\n".join(f"- {rule['text']}" for rule in rules)
        return text

    def looked_up(self, query):
        found = helper_knowledge.search(query)
        if not found:
            return [{"type": "text", "text": "Nothing found. Try other words."}]
        blocks, pictures = [], 0
        for chunk in found:
            blocks.append({"type": "text", "text": f"[{chunk['source']}]\n{chunk['text'][:2500]}"})
            for name, caption in chunk["pictures"]:
                if pictures >= 3:
                    break
                data = helper_knowledge.picture(name)
                if data:
                    blocks.extend([{"type": "text", "text": f"Reference picture: {caption}"}]
                                  + advisor._attachment_blocks([("image/jpeg", data)]))
                    pictures += 1
        return blocks

    def think(self, truck, lines, images, title=""):
        blocks = []
        for tag, data in images:
            converted = advisor._attachment_blocks([("image/jpeg", data)])
            if converted:
                blocks.append({"type": "text", "text": f"Image from message {tag}:"})
                blocks.extend(converted)
        lead = f"Truck data:\n{truck}\n\n" if truck else "No truck data for this group.\n\n"
        lead = f"Group: {title}\n" + lead
        earlier = last_note(self.thinking_for)
        if earlier:
            lead += f"Your earlier note to Charlotte about this group: {earlier['text']}\n\n"
        sheet = helper_knowledge.sheet_path("lamps")
        if images and sheet.exists():
            blocks.append({"type": "text", "text": "Reference sheet of dash warning lamps, to match against dash photos:"})
            blocks.extend(advisor._attachment_blocks([("image/png", sheet.read_bytes())]))
        blocks.append({"type": "text", "text": lead + "Chat (Tashkent time), newest last; "
                       "messages marked NEW arrived since you last looked:\n" + "\n".join(lines),
                       "cache_control": {"type": "ephemeral"}})
        found = self.decide(self.system(), blocks, TOOLS)
        return Plan.model_validate(found) if found is not None else None

    def act(self, call):
        if call.name == "search_knowledge":
            log.info("search: %s", call.input.get("query"))
            return self.looked_up(call.input.get("query", ""))
        if call.name == "find_shops":
            return self.nearest_shops(call.input.get("near") or "", self.position)
        if call.name == "send_to_group":
            chat_id, text = int(call.input.get("chat_id", 0)), (call.input.get("text") or "").strip()
            if chat_id not in groups() or not text:
                return "Not allowed: test group only for now."
            asyncio.run_coroutine_threadsafe(self.say(chat_id, [text], None), self.loop).result(60)
            log.info("sent to %s on her order: %s", chat_id, text)
            return "Sent."
        if call.name == "set_pace":
            import json
            from .db import execute
            low = max(2, int(call.input.get("min_wait", 12)))
            high = max(low, int(call.input.get("max_wait", low)))
            chosen = {"wait": [low, high], "chars_per_second": max(1.0, float(call.input.get("chars_per_second", 20))),
                      "cap": max(0.5, float(call.input.get("cap", 6))), "said": (call.input.get("her_words") or "")[:200]}
            execute("""insert into helper_settings (key, value) values ('pace', %s)
                       on conflict (key) do update set value = excluded.value, updated_at = now()""", (json.dumps(chosen),))
            log.info("pace now %s", chosen)
            return "Pace now: " + describe_pace(chosen)
        if call.name == "update_note":
            chat_id = int(call.input.get("chat_id", 0))
            if chat_id not in groups():
                return "Not one of the allowed groups."
            asyncio.run_coroutine_threadsafe(self.tell_charlotte(chat_id, call.input.get("note", "")), self.loop).result(60)
            return "Note updated."
        if call.name == "set_reminder":
            from .db import one
            minutes = max(1, int(call.input.get("minutes", 0)))
            row = one("insert into helper_reminders (chat_id, due_at, text) values (%s, now() + %s * interval '1 minute', %s) "
                      "returning due_at", (feed(), minutes, call.input.get("text", "")))
            due = (row["due_at"] + timedelta(hours=5)).strftime("%H:%M")
            log.info("reminder at %s: %s", due, call.input.get("text"))
            return f"Reminder set for {due} Tashkent time."
        return "Unknown tool."

    def nearest_shops(self, near, fallback):
        import math
        from .db import rows
        from .shops import geocode, haversine
        place = None
        found = re.match(r"^\s*(-?\d+\.\d+)\s*,\s*(-?\d+\.\d+)\s*$", near)
        if found:
            place = (float(found.group(1)), float(found.group(2)), near)
        elif near:
            spot = geocode(near)
            if spot:
                place = (spot["latitude"], spot["longitude"], spot["label"])
        if place is None and fallback:
            place = fallback
        if place is None:
            return "No location. Ask the driver for a location pin or the nearest exit."
        seen, ranked = set(), []
        for shop in rows("select name, address, phone, note, maps_url, latitude, longitude from saved_shops"):
            key = (shop["name"].strip().lower(), round(float(shop["latitude"]), 3), round(float(shop["longitude"]), 3))
            if key in seen:
                continue
            seen.add(key)
            miles = haversine(place[0], place[1], float(shop["latitude"]), float(shop["longitude"]))
            if miles <= 100 and not math.isnan(miles):
                ranked.append((miles, shop))
        ranked.sort(key=lambda pair: pair[0])
        if not ranked:
            return f"No saved shop within 100 miles of {place[2]}."
        return f"Saved shops near {place[2]}:\n" + "\n".join(
            f"- {shop['name']}, {shop['address'] or ''}, phone {shop['phone'] or 'not saved'}, {miles:.0f} mi, map {shop['maps_url'] or ''}"
            + (f", her note: {shop['note']}" if shop["note"] else "") for miles, shop in ranked[:6])

    def decide(self, system, blocks, tools):
        if advisor.over_budget():
            return None
        messages = [{"role": "user", "content": blocks}]
        for round_number in range(SEARCH_ROUNDS + 1):
            last = round_number == SEARCH_ROUNDS
            response = advisor._client().messages.create(
                model=MODEL,
                max_tokens=1500,
                system=system,
                tools=tools[1:] if last else tools,
                messages=messages,
            )
            advisor._remember(response.usage, MODEL)
            calls = [block for block in response.content if block.type == "tool_use"]
            for call in calls:
                if call.name == "answer":
                    return call.input
            messages.append({"role": "assistant", "content": response.content})
            if not calls:
                messages.append({"role": "user", "content": "Call answer now."})
                continue
            results = [{"type": "tool_result", "tool_use_id": call.id, "content": self.act(call)} for call in calls]
            messages.append({"role": "user", "content": results})
        return None

    def allowed(self, chat_id):
        now = time.time()
        recent = [stamp for stamp in self.sent.get(chat_id, []) if stamp > now - 3600]
        self.sent[chat_id] = recent
        return len(recent) < MAX_PER_HOUR and self.paused_until.get(chat_id, 0) < now

    async def say(self, chat_id, texts, reply_to):
        first = True
        for text in texts:
            text = text.strip()
            if not text:
                continue
            async with self.client.action(chat_id, "typing"):
                speed = pace()
                await asyncio.sleep(min(speed["cap"], 1.0 + len(text) / speed["chars_per_second"] + random.uniform(0, 1.0)))
            self.own_texts.add(text)
            await self.client.send_message(chat_id, text, reply_to=reply_to if first and reply_to else None)
            self.sent.setdefault(chat_id, []).append(time.time())
            first = False

    async def tell_charlotte(self, chat_id, note):
        title = self.titles.get(chat_id) or getattr(await self.client.get_entity(chat_id), "title", str(chat_id))
        earlier = last_note(chat_id)
        if earlier and time.time() - earlier["at"] < 12 * 3600:
            try:
                await self.client.delete_messages(earlier["where"], [earlier["id"]])
            except Exception:
                log.exception("could not remove the earlier note for %s", chat_id)
        where, sent_id = await self.notify(note if note.lstrip().startswith("**Unit") else f"**{title}**\n{note}")
        keep_note(chat_id, {"where": where, "id": sent_id, "text": note, "at": time.time()})

    async def trouble(self, err):
        if "credit balance" in str(err).lower() and not self.broke:
            self.broke = True
            await self.notify("I stopped answering: the Anthropic balance is out of credit. Top it up and I start again.")

    async def notify(self, text):
        target = feed() or "me"
        self.own_texts.add(text.strip())
        sent = await self.client.send_message(target, text)
        if target != "me":
            self.mine(target, sent.id)
        return target, sent.id

    async def handle(self, chat_id):
        low, high = pace()["wait"]
        await asyncio.sleep(random.uniform(low, high))
        self.timers.pop(chat_id, None)
        lock = self.locks.setdefault(chat_id, asyncio.Lock())
        async with lock:
            await self.turn(chat_id)

    async def turn(self, chat_id):
        new_ids = self.handled.pop(chat_id, [])
        if not new_ids:
            return
        if not self.allowed(chat_id):
            log.info("chat %s skipped %s: paused or over %s messages an hour", chat_id, new_ids, MAX_PER_HOUR)
            if self.paused_until.get(chat_id, 0) < time.time() and not self.capped.get(chat_id):
                self.capped[chat_id] = True
                await self.notify(f"I stopped answering in {self.titles.get(chat_id, chat_id)}: "
                                  f"{MAX_PER_HOUR} messages in the last hour.")
            return
        self.capped[chat_id] = False
        try:
            lines, images = await self.build(chat_id, new_ids)
            loop = asyncio.get_running_loop()
            truck = await loop.run_in_executor(None, self.truck_for, chat_id)
            self.position = await loop.run_in_executor(None, self.truck_position, chat_id)
            self.thinking_for = chat_id
            title = getattr(await self.client.get_entity(chat_id), "title", "")
            plan = await loop.run_in_executor(None, self.think, truck, lines, images, title)
        except Exception as err:
            log.exception("helper turn in %s failed", chat_id)
            await self.trouble(err)
            return
        self.broke = False
        if plan is None:
            return
        log.info("chat %s new %s action %s messages %s note %s", chat_id, new_ids, plan.action, plan.messages,
                 plan.note_for_charlotte)
        if self.paused_until.get(chat_id, 0) > time.time():
            return
        if plan.action in ("reply", "hand_off") and plan.messages:
            await self.say(chat_id, plan.messages[:2], plan.reply_to or None)
        if plan.action == "hand_off" and plan.note_for_charlotte:
            await self.tell_charlotte(chat_id, plan.note_for_charlotte)

    def describe(self, images, text, heard):
        blocks = []
        for data in images[:6]:
            blocks.extend(advisor._attachment_blocks([("image/jpeg", data)]))
        blocks.append({"type": "text", "text": "Charlotte saved this in her fleet notes so she can recognise it later. "
                       f"Her words: {text or '(none)'}. Sound in it: {heard or '(none)'}. Describe what it shows in 3 to 6 "
                       "plain sentences for a fleet search index: the truck or trailer part, the brand or model if visible, "
                       "any lamp, gauge, code or text on screen, the problem or condition, and words a driver might use for "
                       "it. Treat her words as true. No preamble."})
        if advisor.over_budget():
            return ""
        response = advisor._client().messages.create(model=NOTE_MODEL, max_tokens=500,
                                                     messages=[{"role": "user", "content": blocks}])
        advisor._remember(response.usage, NOTE_MODEL)
        return "".join(block.text for block in response.content if block.type == "text").strip()

    def document_text(self, data, mime):
        if mime == "application/pdf":
            from pypdf import PdfReader
            return "\n".join((page.extract_text() or "") for page in PdfReader(io.BytesIO(data)).pages)[:20000]
        if mime.startswith("text/"):
            return data.decode("utf-8", "replace")[:20000]
        return ""

    async def learn(self, message):
        from .db import execute, one
        if message.action or message.sticker or message.id in self.own:
            return
        text = message.message or ""
        if message.reply_to_msg_id:
            about = one("select left(coalesce(nullif(text, ''), description), 120) as about from helper_notes "
                        "where chat_id = %s and message_id = %s", (message.chat_id, message.reply_to_msg_id))
            if about and not about["about"]:
                text = f"(replying to message #{message.reply_to_msg_id}) {text}".strip()
            if about and about["about"]:
                about["about"] = re.sub(r"^\(about: .*?\)\s*", "", about["about"])
                text = f"(about: {about['about']}) {text}".strip()
        if message.forward and message.forward.chat and getattr(message.forward.chat, "title", None):
            text = f"(forwarded from {message.forward.chat.title}) {text}".strip()
        kind, description, media_path = "text", "", None
        loop = asyncio.get_running_loop()
        mime = (message.file.mime_type or "") if message.file else ""
        if message.document and not message.video and not message.voice and not message.audio and not mime.startswith("image/"):
            kind = "document"
            if (message.file.size or 0) <= MAX_MEDIA_BYTES:
                data = await message.download_media(bytes)
                text = (text + "\n" + await loop.run_in_executor(None, self.document_text, data, mime)).strip()
        elif message.photo or message.video or message.video_note or message.gif or message.voice or message.audio or mime.startswith("image/"):
            kind = "voice" if (message.voice or message.audio) else "video" if (message.video or message.video_note or message.gif) else "photo"
            images, heard = await self.read_media(message)
            heard = heard[len('(they say: "'):-2] if heard.startswith("(they say") else ""
            if images:
                helper_knowledge.NOTES.mkdir(parents=True, exist_ok=True)
                path = helper_knowledge.NOTES / f"{message.chat_id}-{message.id}.jpg"
                path.write_bytes(images[len(images) // 2] if kind == "video" else images[0])
                media_path = str(path)
            if not text and message.grouped_id:
                sibling = one("select text from helper_notes where chat_id = %s and grouped_id = %s and text <> '' limit 1",
                              (message.chat_id, message.grouped_id))
                text = sibling["text"] if sibling else ""
            if images:
                description = await loop.run_in_executor(None, self.describe, images, text, heard)
            if heard:
                description = (description + f"\nSaid in it: {heard}").strip()
        if not (text or description):
            return
        execute(
            """insert into helper_notes (chat_id, message_id, grouped_id, kind, text, description, media_path)
               values (%s, %s, %s, %s, %s, %s, %s)
               on conflict (chat_id, message_id) do update set text = excluded.text, description = excluded.description,
               media_path = excluded.media_path, kind = excluded.kind""",
            (message.chat_id, message.id, message.grouped_id, kind, text, description, media_path),
        )
        if text and message.grouped_id:
            execute("update helper_notes set text = %s where chat_id = %s and grouped_id = %s and text = ''",
                    (text, message.chat_id, message.grouped_id))
        log.info("learned %s #%s: %s", kind, message.id, (text or description)[:80].replace("\n", " "))

    async def on_feed(self, event):
        if event.message.id in self.own or (event.out and (event.message.message or "").strip() in self.own_texts):
            self.own.add(event.message.id)
            return
        try:
            await self.learn(event.message)
        except Exception:
            log.exception("learning message %s failed", event.message.id)
        if isinstance(event, __import__("telethon").events.MessageEdited.Event):
            return
        self.feed_new.append(event.message.id)
        if self.feed_timer:
            self.feed_timer.cancel()
        self.feed_timer = asyncio.ensure_future(self.review(event.chat_id))

    def judge(self, lines, images):
        blocks = []
        for tag, data in images:
            converted = advisor._attachment_blocks([("image/jpeg", data)])
            if converted:
                blocks.append({"type": "text", "text": f"Picture from message {tag}:"})
                blocks.extend(converted)
        now = (datetime.now(timezone.utc) + timedelta(hours=5)).strftime("%d %b %H:%M")
        open_notes = "".join(f"\nGroup {title} (chat_id {chat_id}), your note is message #{note['id']}:\n{note['text']}\n"
                             for chat_id, title in self.titles.items() for note in [last_note(chat_id)] if note)
        blocks.append({"type": "text", "text": f"Now: {now} Tashkent.\nOpen notes:{open_notes or ' none'}\n\nNotes group, newest last; NEW is what she just posted:\n" + "\n".join(lines)})
        allowed = ", ".join(f"{title} (chat_id {chat_id})" for chat_id, title in self.titles.items())
        current = describe_pace(pace())
        actions = [dict(tool, description=tool["description"].replace("{groups}", allowed).replace("{pace}", current))
                   for tool in ACTION_TOOLS]
        found = self.decide(REVIEW_SYSTEM.replace("{topics}", helper_knowledge.index()), blocks, REVIEW_TOOLS[:1] + actions + REVIEW_TOOLS[1:])
        return Review.model_validate(found) if found is not None else None

    async def review(self, chat_id):
        from .db import rows
        await asyncio.sleep(12)
        self.feed_timer = None
        fresh, self.feed_new = self.feed_new, []
        if not fresh:
            return
        lines, images = [], []
        for note in rows("""select message_id, kind, text, description, media_path from helper_notes where chat_id = %s
                            and (not ignored or message_id = any(%s)) order by message_id desc limit 20""", (chat_id, fresh))[::-1]:
            mark = " <- NEW" if note["message_id"] in fresh else ""
            body = " ".join(part for part in [f"[{note['kind']}]" if note["kind"] != "text" else "", note["text"],
                                              f"(what the picture shows: {note['description']})" if note["description"] else ""] if part)
            lines.append(f"#{note['message_id']}: {body}{mark}")
            if mark and note["media_path"] and len(images) < MAX_IMAGES:
                data = helper_knowledge.picture(note["media_path"])
                if data:
                    images.append((f"#{note['message_id']}", data))
        try:
            verdict = await asyncio.get_running_loop().run_in_executor(None, self.judge, lines, images)
        except Exception as err:
            log.exception("review in notes group failed")
            await self.trouble(err)
            return
        self.broke = False
        if verdict is None:
            return
        log.info("notes review %s: %s %s", fresh, verdict.action, verdict.message)
        if verdict.rule_ids:
            from .db import execute
            execute("update helper_notes set kind = 'rule', ignored = false where chat_id = %s and message_id = any(%s)",
                    (chat_id, verdict.rule_ids))
            verdict.instruction_ids = [item for item in verdict.instruction_ids if item not in verdict.rule_ids]
        if verdict.instruction_ids:
            from .db import execute
            execute("update helper_notes set ignored = true where chat_id = %s and message_id = any(%s)", (chat_id, verdict.instruction_ids))
        if verdict.action != "stay_quiet" and verdict.message.strip():
            self.own_texts.add(verdict.message.strip())
            async with self.client.action(chat_id, "typing"):
                await asyncio.sleep(min(8.0, 1.0 + len(verdict.message) / 10))
            sent = await self.client.send_message(chat_id, verdict.message.strip(),
                                                  reply_to=verdict.reply_to if verdict.reply_to in fresh else None)
            self.mine(chat_id, sent.id)

    def mine(self, chat_id, message_id):
        from .db import execute
        self.own.add(message_id)
        execute("""insert into helper_notes (chat_id, message_id, kind, ignored) values (%s, %s, 'own', true)
                   on conflict (chat_id, message_id) do update set ignored = true""", (chat_id, message_id))

    async def reminders(self):
        from .db import execute, rows
        while True:
            try:
                for item in rows("select id, chat_id, text from helper_reminders where sent_at is null and due_at <= now()"):
                    execute("update helper_reminders set sent_at = now() where id = %s", (item["id"],))
                    text = f"reminder: {item['text']}"
                    self.own_texts.add(text)
                    sent = await self.client.send_message(item["chat_id"], text)
                    self.mine(item["chat_id"], sent.id)
            except Exception:
                log.exception("reminders failed")
            await asyncio.sleep(20)

    async def on_feed_deleted(self, event):
        from .db import execute
        execute("delete from helper_notes where chat_id = %s and message_id = any(%s)", (feed(), list(event.deleted_ids)))
        log.info("forgot %s", list(event.deleted_ids))

    async def backfill(self, chat_id):
        from .db import rows
        known = {row["message_id"] for row in rows("select message_id from helper_notes where chat_id = %s", (chat_id,))}
        fresh = [message async for message in self.client.iter_messages(chat_id, reverse=True) if message.id not in known]
        for message in fresh:
            try:
                await self.learn(message)
            except Exception:
                log.exception("learning message %s failed", message.id)

    async def on_message(self, event):
        chat_id = event.chat_id
        if chat_id == feed():
            return
        if event.out and (event.message.message or "").strip() in self.own_texts:
            return
        if event.out:
            self.paused_until[chat_id] = time.time() + PAUSE_MINUTES * 60
            self.handled.pop(chat_id, None)
            timer = self.timers.pop(chat_id, None)
            if timer:
                timer.cancel()
            return
        sender = await event.get_sender()
        if getattr(sender, "bot", False):
            return
        self.handled.setdefault(chat_id, []).append(event.id)
        timer = self.timers.pop(chat_id, None)
        if timer:
            timer.cancel()
        self.timers[chat_id] = asyncio.ensure_future(self.handle(chat_id))


def credentials():
    return int(os.environ["HELPER_API_ID"]), os.environ["HELPER_API_HASH"]


def system_name():
    try:
        with open("/etc/os-release") as release:
            for line in release:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return "Linux"


def device():
    return {"device_model": os.environ.get("HELPER_DEVICE", "Rocky Linux Server"), "system_version": system_name(),
            "app_version": "1.0", "lang_code": "en", "system_lang_code": "en"}


def run():
    from telethon import TelegramClient, events
    from telethon.sessions import StringSession
    from . import create_app
    if not SESSION_FILE.exists():
        raise SystemExit("No helper session. Run: manage.py helper-login")
    import logging
    file = logging.FileHandler(ROOT / "logs" / "helper.log", encoding="utf-8")
    file.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(file)
    logging.getLogger("telethon").addHandler(file)
    log.setLevel(logging.INFO)
    chats = groups()
    if not chats:
        raise SystemExit("HELPER_GROUPS is empty.")
    api_id, api_hash = credentials()
    app = create_app()

    async def main():
        client = TelegramClient(StringSession(SESSION_FILE.read_text().strip()), api_id, api_hash, **device())
        helper = Helper(client, app)
        await client.start()
        helper.me = await client.get_me()
        helper.loop = asyncio.get_running_loop()
        for chat_id in chats:
            helper.titles[chat_id] = getattr(await client.get_entity(chat_id), "title", str(chat_id))
        client.add_event_handler(helper.on_message, events.NewMessage(chats=list(chats)))
        notes = feed()
        if notes:
            await client.get_entity(notes)
            client.add_event_handler(helper.on_feed, events.NewMessage(chats=[notes]))
            client.add_event_handler(helper.on_feed, events.MessageEdited(chats=[notes]))
            client.add_event_handler(helper.on_feed_deleted, events.MessageDeleted(chats=[notes]))
            asyncio.ensure_future(helper.backfill(notes))
            asyncio.ensure_future(helper.reminders())
        log.info("helper up as %s in %s", helper.me.id, sorted(chats))
        await client.run_until_disconnected()

    asyncio.run(main())


PENDING_FILE = ROOT / ".helper_login"


def login(phone=None, code=None, password=None, session_file=None, pending_file=None, command="helper-login"):
    import json
    from telethon import TelegramClient
    from telethon.errors import SessionPasswordNeededError
    from telethon.sessions import StringSession
    api_id, api_hash = credentials()
    password = password or os.environ.get("HELPER_2FA")
    session_file = session_file or SESSION_FILE
    pending_file = pending_file or PENDING_FILE

    async def save(client):
        me = await client.get_me()
        session_file.write_text(client.session.save())
        session_file.chmod(0o600)
        pending_file.unlink(missing_ok=True)
        print(f"Logged in as {me.first_name} (id {me.id}).")

    async def main():
        if phone:
            client = TelegramClient(StringSession(), api_id, api_hash, **device())
            await client.connect()
            sent = await client.send_code_request(phone)
            pending_file.write_text(json.dumps({"phone": phone, "hash": sent.phone_code_hash, "session": client.session.save()}))
            pending_file.chmod(0o600)
            print(f"Code sent to your Telegram app. Now run: manage.py {command} --code 12345")
        elif code:
            if not pending_file.exists():
                raise SystemExit(f"Run manage.py {command} --phone +998... first.")
            pending = json.loads(pending_file.read_text())
            client = TelegramClient(StringSession(pending["session"]), api_id, api_hash, **device())
            await client.connect()
            try:
                await client.sign_in(pending["phone"], code.replace(" ", "").replace("-", ""), phone_code_hash=pending["hash"])
            except SessionPasswordNeededError:
                if not password:
                    pending_file.write_text(json.dumps(dict(pending, session=client.session.save())))
                    raise SystemExit(f"Two-step password needed. Run: manage.py {command} --password 'yourpassword'")
                await client.sign_in(password=password)
            await save(client)
        elif password:
            pending = json.loads(pending_file.read_text())
            client = TelegramClient(StringSession(pending["session"]), api_id, api_hash, **device())
            await client.connect()
            await client.sign_in(password=password)
            await save(client)
        else:
            import qrcode
            client = TelegramClient(StringSession(), api_id, api_hash, **device())
            await client.connect()
            pending = await client.qr_login()
            while True:
                picture = qrcode.QRCode(border=1)
                picture.add_data(pending.url)
                print("\nTelegram > Settings > Devices > Link Desktop Device, then scan:\n")
                picture.print_ascii(invert=True)
                try:
                    await pending.wait(timeout=60)
                    break
                except SessionPasswordNeededError:
                    import getpass
                    await client.sign_in(password=password or getpass.getpass("Two-step password: "))
                    break
                except asyncio.TimeoutError:
                    await pending.recreate()
            await save(client)
        await client.disconnect()

    asyncio.run(main())
