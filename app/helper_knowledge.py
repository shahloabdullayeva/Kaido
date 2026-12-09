import io
import math
import re
from collections import Counter
from pathlib import Path

from .config import ROOT

LEARN = ROOT / "app" / "learn"
PICTURES = ROOT / "app" / "static" / "learn"
CACHE = ROOT / "models" / "helper"
NOTES = ROOT / "uploads" / "helper"
IMAGE = re.compile(r"^!\[(.+?)\]\((.+?)\)$")
SVG = re.compile(r"^@svg (\S+) \| (.+)$")
LAMP = re.compile(r"\{\{lamp:([a-z0-9-]+)\}\}")
WORD = re.compile(r"[a-z0-9]+")
STOP = set("a an the and or of to in on for is are was it this that with be at by as from if not no do does can".split())

_chunks = None


def words(text):
    found = []
    for word in WORD.findall((text or "").lower()):
        if word in STOP:
            continue
        if len(word) > 4 and word.endswith("s"):
            word = word[:-1]
        found.append(word)
    return found


def learn_chunks():
    global _chunks
    if _chunks is not None:
        return _chunks
    chunks = []
    for path in sorted(LEARN.glob("*.md")):
        lines = path.read_text(encoding="utf-8").splitlines()
        title = lines[0].lstrip("# ").strip() if lines else path.stem
        heading, body, pictures = title, [], []

        def close():
            text = "\n".join(body).strip()
            if text:
                chunks.append({"source": f"Learn: {title} / {heading}" if heading != title else f"Learn: {title}",
                               "text": text, "pictures": list(pictures)})

        for line in lines[1:]:
            if line.startswith("## ") or line.startswith("::: issue "):
                close()
                heading = line[3:].strip() if line.startswith("## ") else line[10:].split("|")[0].strip()
                body, pictures = ([line] if line.startswith(":::") else []), []
                continue
            image = IMAGE.match(line) or SVG.match(line)
            if image:
                name, caption = (image.group(2), image.group(1)) if line.startswith("!") else (image.group(1), image.group(2))
                pictures.append((name, caption))
                body.append(f"[picture: {caption}]")
                continue
            body.append(LAMP.sub(r"[\1 lamp]", line))
        close()
    _chunks = chunks
    return chunks


def note_chunks():
    from .db import rows
    return [{"source": f"Charlotte's note #{note['id']}", "text": "\n".join(part for part in [note["text"], note["description"]] if part),
             "pictures": [(note["media_path"], note["text"][:120] or "her picture")] if note["media_path"] else [],
             "note": True}
            for note in rows("select id, text, description, media_path from helper_notes where not ignored order by id")]


def search(query, limit=6):
    pool = learn_chunks() + note_chunks()
    asked = words(query)
    if not asked or not pool:
        return []
    docs = [Counter(words(chunk["source"] + " " + chunk["text"])) for chunk in pool]
    average = sum(sum(doc.values()) for doc in docs) / len(docs)
    seen_in = Counter(word for doc in docs for word in set(doc))
    scored = []
    for chunk, doc in zip(pool, docs):
        size = sum(doc.values()) or 1
        score = 0.0
        for word in set(asked):
            if word not in doc:
                continue
            idf = math.log(1 + (len(docs) - seen_in[word] + 0.5) / (seen_in[word] + 0.5))
            score += idf * doc[word] * 2.2 / (doc[word] + 1.2 * (0.25 + 0.75 * size / average))
        if chunk.get("note"):
            score *= 1.5
        if score > 0:
            scored.append((score, chunk))
    scored.sort(key=lambda pair: -pair[0])
    return [chunk for _, chunk in scored[:limit]]


def picture(name):
    path = Path(name) if name.startswith("/") else PICTURES / name
    if path.suffix == ".svg":
        path = CACHE / (name.replace("/", "-")[:-4] + ".png")
    if not path.exists():
        return None
    try:
        from PIL import Image
        image = Image.open(path)
        image.seek(0)
        image = image.convert("RGB")
        image.thumbnail((1200, 1200))
        out = io.BytesIO()
        image.save(out, "JPEG", quality=85)
        return out.getvalue()
    except Exception:
        return None


def lamp_names():
    names = {}
    for line in (LEARN / "v01-dash-lamps.md").read_text(encoding="utf-8").splitlines():
        found = LAMP.search(line)
        if found and line.startswith("|"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            names[found.group(1)] = cells[1] if len(cells) > 1 else found.group(1)
    return names


def sheet_path(kind):
    return CACHE / f"sheet-{kind}.png"


def prepare():
    from html import escape
    from playwright.sync_api import sync_playwright
    CACHE.mkdir(parents=True, exist_ok=True)
    svgs = sorted(PICTURES.rglob("*.svg"))
    names = lamp_names()
    with sync_playwright() as play:
        browser = play.chromium.launch()
        page = browser.new_page(viewport={"width": 900, "height": 600}, device_scale_factor=1.5)
        for svg in svgs:
            relative = svg.relative_to(PICTURES).as_posix()
            page.set_content(f'<body style="margin:0;background:#fff"><img id="x" src="data:image/svg+xml;base64,'
                             f'{__import__("base64").b64encode(svg.read_bytes()).decode()}" style="max-width:880px"></body>')
            page.locator("#x").screenshot(path=str(CACHE / (relative.replace("/", "-")[:-4] + ".png")))
        for kind, folder, label in (("lamps", "lamps", lambda stem: names.get(stem, stem)),
                                    ("wear", "wear", lambda stem: stem.replace("-", " "))):
            cells = "".join(
                f'<div style="display:inline-block;width:150px;margin:6px;text-align:center;vertical-align:top;font:13px sans-serif">'
                f'<img src="data:image/svg+xml;base64,{__import__("base64").b64encode(path.read_bytes()).decode()}" '
                f'style="height:{60 if kind == "lamps" else 110}px"><br>{escape(label(path.stem))}</div>'
                for path in sorted((PICTURES / folder).glob("*.svg")))
            page.set_content(f'<body style="margin:0;background:#222;color:#eee;width:880px"><div id="x">{cells}</div></body>'
                             if kind == "lamps" else f'<body style="margin:0;background:#fff;width:880px"><div id="x">{cells}</div></body>')
            page.locator("#x").screenshot(path=str(sheet_path(kind)))
        browser.close()
    return len(svgs)


def index():
    titles = []
    for path in sorted(LEARN.glob("*.md")):
        first = path.read_text(encoding="utf-8").split("\n", 1)[0].lstrip("# ").strip()
        titles.append(first)
    return ", ".join(titles)
