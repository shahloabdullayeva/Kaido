import asyncio
import io
import os
import random
import time
from datetime import timedelta
from typing import List, Literal

from pydantic import BaseModel

from . import advisor
from .config import ROOT, config
from .logs import get

log = get("helper")

SESSION_FILE = ROOT / ".helper_session"
STYLE_FILE = ROOT / ".helper_style"
MODEL = os.environ.get("HELPER_MODEL", "claude-opus-5-5")
WAIT_SECONDS = int(os.environ.get("HELPER_WAIT_SECONDS", "25"))
PAUSE_MINUTES = int(os.environ.get("HELPER_PAUSE_MINUTES", "10"))
MAX_PER_HOUR = int(os.environ.get("HELPER_MAX_PER_HOUR", "20"))
USE_KAIDO = os.environ.get("HELPER_USE_KAIDO", "1") == "1"
HISTORY = 40
MAX_IMAGES = 8
VIDEO_FRAMES = 4
MAX_MEDIA_BYTES = 60 * 1024 * 1024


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

How you write: exactly like Charlotte texting from her phone (her style notes follow). Usually one line, at most
three short messages. No emojis, no markdown, no bullet points, no headings, no "Great question", no sign-offs,
no long explanations, no lecturing. Money transfer codes, card activations and payments are hers: hand_off. Never mention AI, prompts, system names or that you
are reading data; say it the way a person who just checked the system would ("i see it's showing low coolant").
If you are not sure, say what you think and ask for one thing that would settle it. Match the language the
person wrote in. If someone sincerely asks whether they are talking to a bot or AI, do not deny it: choose
hand_off with no messages and tell Charlotte.

reply_to: the id of the message you are answering, or 0. Always fill note_for_charlotte for hand_off; leave it
empty otherwise."""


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
        return SYSTEM + ("\n\n" + STYLE_FILE.read_text() if STYLE_FILE.exists() else "")

    def think(self, truck, lines, images, title=""):
        blocks = []
        for tag, data in images:
            converted = advisor._attachment_blocks([("image/jpeg", data)])
            if converted:
                blocks.append({"type": "text", "text": f"Image from message {tag}:"})
                blocks.extend(converted)
        lead = f"Truck data:\n{truck}\n\n" if truck else "No truck data for this group.\n\n"
        lead = f"Group: {title}\n" + lead
        blocks.append({"type": "text", "text": lead + "Chat (Tashkent time), newest last; "
                       "messages marked NEW arrived since you last looked:\n" + "\n".join(lines)})
        response = advisor._client().messages.parse(
            model=MODEL,
            max_tokens=1500,
            system=self.system(),
            messages=[{"role": "user", "content": blocks}],
            output_format=Plan,
        )
        advisor._remember(response.usage, MODEL)
        return response.parsed_output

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
                await asyncio.sleep(min(14.0, 1.5 + len(text) / 7 + random.uniform(0, 1.5)))
            await self.client.send_message(chat_id, text, reply_to=reply_to if first and reply_to else None)
            self.sent.setdefault(chat_id, []).append(time.time())
            first = False

    async def tell_charlotte(self, chat_id, note):
        title = getattr(await self.client.get_entity(chat_id), "title", str(chat_id))
        await self.client.send_message("me", f"Fleet helper, {title}:\n{note}")

    async def handle(self, chat_id):
        await asyncio.sleep(WAIT_SECONDS)
        self.timers.pop(chat_id, None)
        new_ids = self.handled.pop(chat_id, [])
        if not new_ids or not self.allowed(chat_id):
            return
        try:
            lines, images = await self.build(chat_id, new_ids)
            loop = asyncio.get_running_loop()
            truck = await loop.run_in_executor(None, self.truck_for, chat_id)
            title = getattr(await self.client.get_entity(chat_id), "title", "")
            plan = await loop.run_in_executor(None, self.think, truck, lines, images, title)
        except Exception as err:
            log.exception("helper turn in %s failed", chat_id)
            if "credit balance" in str(err).lower():
                await self.client.send_message("me", "Fleet helper stopped answering: the Anthropic balance is empty.")
            return
        if plan is None:
            return
        log.info("chat %s new %s action %s messages %s note %s", chat_id, new_ids, plan.action, plan.messages,
                 plan.note_for_charlotte)
        if self.paused_until.get(chat_id, 0) > time.time():
            return
        if plan.action in ("reply", "hand_off") and plan.messages:
            await self.say(chat_id, plan.messages[:3], plan.reply_to or None)
        if plan.action == "hand_off" and plan.note_for_charlotte:
            await self.tell_charlotte(chat_id, plan.note_for_charlotte)

    async def on_message(self, event):
        chat_id = event.chat_id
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
        for chat_id in chats:
            await client.get_entity(chat_id)
        client.add_event_handler(helper.on_message, events.NewMessage(chats=list(chats)))
        log.info("helper up as %s in %s", helper.me.id, sorted(chats))
        await client.run_until_disconnected()

    asyncio.run(main())


PENDING_FILE = ROOT / ".helper_login"


def login(phone=None, code=None, password=None):
    import json
    from telethon import TelegramClient
    from telethon.errors import SessionPasswordNeededError
    from telethon.sessions import StringSession
    api_id, api_hash = credentials()
    password = password or os.environ.get("HELPER_2FA")

    async def save(client):
        me = await client.get_me()
        SESSION_FILE.write_text(client.session.save())
        SESSION_FILE.chmod(0o600)
        PENDING_FILE.unlink(missing_ok=True)
        print(f"Logged in as {me.first_name} (id {me.id}).")

    async def main():
        if phone:
            client = TelegramClient(StringSession(), api_id, api_hash, **device())
            await client.connect()
            sent = await client.send_code_request(phone)
            PENDING_FILE.write_text(json.dumps({"phone": phone, "hash": sent.phone_code_hash, "session": client.session.save()}))
            PENDING_FILE.chmod(0o600)
            print("Code sent to your Telegram app. Now run: manage.py helper-login --code 12345")
        elif code:
            if not PENDING_FILE.exists():
                raise SystemExit("Run manage.py helper-login --phone +998... first.")
            pending = json.loads(PENDING_FILE.read_text())
            client = TelegramClient(StringSession(pending["session"]), api_id, api_hash, **device())
            await client.connect()
            try:
                await client.sign_in(pending["phone"], code.replace(" ", "").replace("-", ""), phone_code_hash=pending["hash"])
            except SessionPasswordNeededError:
                if not password:
                    PENDING_FILE.write_text(json.dumps(dict(pending, session=client.session.save())))
                    raise SystemExit("Two-step password needed. Run: manage.py helper-login --password 'yourpassword'")
                await client.sign_in(password=password)
            await save(client)
        elif password:
            pending = json.loads(PENDING_FILE.read_text())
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
