from html import escape
from urllib.parse import urlencode

from flask import Blueprint, flash, g, jsonify, redirect, render_template, request, send_file

from .. import background, forms, pti, pti_ai, pti_driver, telegram, walkaround
from ..audit import audit, client_ip
from ..auth import login_required, throttle
from ..db import one, rows
from ..db import insert as db_insert
from ..db import execute
from ..logs import get
from ..tenancy import company_required, role_required, scoped_truck

bp = Blueprint("pti", __name__)

STATES = ("ok", "defect", "na")


@bp.get("/pti")
@login_required
@company_required
def index():
    show = forms.pick(request.args.get("show"), ["open", "all", "defects", "review"], "all")
    clause = ""
    if show == "open":
        clause = " and i.defect_count > 0 and i.certified_at is null"
    elif show == "defects":
        clause = " and i.defect_count > 0"
    elif show == "review":
        clause = " and i.review_status is null"
    params = [g.company["id"]]
    for key in ("truck_id", "driver_id"):
        value = forms.integer(request.args.get(key))
        if value:
            clause += f" and i.{key} = %s"
            params.append(value)
    items = rows(
        f"""select i.*, t.unit_number,
                   (select count(*) from inspection_photos p where p.inspection_id = i.id and p.kind = 'photo') as photo_count,
                   (select count(*) from inspection_photos p where p.inspection_id = i.id and p.kind = 'video') as video_count
            from inspections i left join trucks t on t.id = i.truck_id
            where i.company_id = %s{clause} order by i.submitted_at desc limit 300""",
        tuple(params),
    )
    waiting = [i for i in items if i["review_status"] is None and i["source"] == "kaido"]
    items = [i for i in items if not (i["review_status"] is None and i["source"] == "kaido")]
    return render_template(
        "pti/list.html", title="PTI", active="/pti", items=items, waiting=waiting, show=show,
        open_count=len(pti.open_defects(g.company["id"])),
        kinds=pti.KINDS, flag_text=walkaround.FLAG_TEXT,
    )


@bp.get("/pti/report/<int:inspection_id>")
@login_required
@company_required
def report(inspection_id):
    item = one(
        """select i.*, t.unit_number, t.make, t.model, t.year, u.name as certified_user, m.status as order_status
           from inspections i left join trucks t on t.id = i.truck_id
           left join users u on u.id = i.certified_by
           left join maintenance_orders m on m.id = i.maintenance_order_id
           where i.id = %s and i.company_id = %s""",
        (inspection_id, g.company["id"]),
    )
    if not item:
        return render_template("errors/404.html"), 404
    photos = rows("select * from inspection_photos where inspection_id = %s order by id", (inspection_id,))
    by_item = {}
    for photo in photos:
        by_item.setdefault(photo["item"] or "", []).append(photo)
    results = item["results"] or {}
    sections = []
    for number, (title, entries) in enumerate(pti.SECTIONS, 1):
        lines = [{"key": key, "label": label, **(results.get(key) or {})} for key, label in entries if key in results]
        if lines:
            sections.append((title, lines, f"section_{number}"))
    extra = [{"key": key, "label": pti.item_label(key), **value} for key, value in results.items()
             if key not in pti.ITEMS and isinstance(value, dict)]
    if extra:
        sections.append(("Reported in Samsara" if item["source"] == "samsara" else "Earlier checklist items", extra, None))
    history = rows(
        "select * from inspection_reviews where inspection_id = %s order by created_at desc, id desc",
        (inspection_id,),
    )
    reviewed = None
    if item["reviewed_previous_id"]:
        reviewed = one("select id, submitted_at, driver_name from inspections where id = %s", (item["reviewed_previous_id"],))
    walk = None
    if item["mode"] != "form":
        steps = walkaround.steps_for(g.company["id"])
        findings = {f["photo_id"]: f for f in (item["ai_result"] or {}).get("findings", [])}
        frames = [p for p in photos if p["kind"] == "photo"]
        order = {s["key"]: n for n, s in enumerate(steps)}
        frames.sort(key=lambda p: (order.get(p["step"], 99), p["id"]))
        walk = {"frames": [{**p, "title": walkaround.step_title(steps, p["step"]), "finding": findings.get(p["id"])}
                           for p in frames],
                "voice": [p for p in photos if p["kind"] == "audio"],
                "videos": [p for p in photos if p["kind"] == "video" and p["item"] == "walkaround"], "flags": walkaround.FLAG_TEXT,
                "seconds": int((item["submitted_at"] - item["started_at"]).total_seconds()) if item["started_at"] else None}
    return render_template(
        "pti/report.html", title=f"PTI #{item['id']}", active="/pti", item=item, sections=sections,
        defects=pti.defects_of(item), photos=by_item, kinds=pti.KINDS, certifications=pti.CERTIFICATIONS,
        reviewed=reviewed, history=history, walk=walk,
    )


@bp.post("/pti/report/<int:inspection_id>/certify")
@login_required
@role_required("admin")
def certify(inspection_id):
    certification = forms.pick(request.form.get("certification"), list(pti.CERTIFICATIONS), None)
    name = forms.required(request.form.get("certified_name"), 120)
    if not certification or not name:
        flash("Pick repaired or not needed, and put the name of who signs it off.", "bad")
        return redirect(f"/pti/report/{inspection_id}")
    done = pti.certify(g.company["id"], inspection_id, certification,
                       forms.text(request.form.get("certified_note"), 2000), name, g.session["user_id"])
    if done:
        audit("pti.certified", "inspection", inspection_id, {"certification": certification})
        flash("Signed off. The next driver will see this on their PTI.", "ok")
    return redirect(f"/pti/report/{inspection_id}")


@bp.post("/pti/report/<int:inspection_id>/work-order")
@login_required
@role_required("admin")
def work_order(inspection_id):
    item = one("select * from inspections where id = %s and company_id = %s", (inspection_id, g.company["id"]))
    if not item or not item["truck_id"]:
        return render_template("errors/404.html"), 404
    if item["maintenance_order_id"]:
        return redirect(f"/maintenance/{item['maintenance_order_id']}")
    found = pti.defects_of(item)
    text = "; ".join(d["label"] + (f": {d['note']}" if d["note"] else "") for d in found)
    order = db_insert(
        """insert into maintenance_orders (company_id, truck_id, kind, status, scheduled_for, odometer, description,
             driver_id, created_by)
           values (%s, %s, 'repair', 'scheduled', current_date, %s, %s, %s, %s) returning id""",
        (g.company["id"], item["truck_id"], item["odometer"], f"PTI #{inspection_id} defects — {text}"[:2000],
         item["driver_id"], g.session["user_id"]),
    )
    execute("update inspections set maintenance_order_id = %s where id = %s", (order["id"], inspection_id))
    audit("pti.work_order", "inspection", inspection_id, {"order": order["id"]})
    flash(f"Work order #{order['id']} opened from this PTI.", "ok")
    return redirect(f"/maintenance/{order['id']}")


@bp.post("/pti/report/<int:inspection_id>/review")
@login_required
@role_required("admin")
def review(inspection_id):
    item = one("select * from inspections where id = %s and company_id = %s", (inspection_id, g.company["id"]))
    if not item:
        return render_template("errors/404.html"), 404
    decision = forms.pick(request.form.get("decision"), ["approved", "rejected"], None)
    note = forms.text(request.form.get("review_note"), 1000)
    if not decision:
        return redirect(f"/pti/report/{inspection_id}")
    if decision == "rejected" and not note:
        flash("Write why it is rejected — the driver sees this in the truck's group.", "bad")
        return redirect(f"/pti/report/{inspection_id}")
    execute(
        """update inspections set review_status = %s, review_note = %s, reviewed_by = %s, reviewed_name = %s,
             reviewed_at = now() where id = %s and company_id = %s""",
        (decision, note, g.session["user_id"], g.session["name"], inspection_id, g.company["id"]),
    )
    execute(
        """insert into inspection_reviews (company_id, inspection_id, decision, note, reviewed_by, reviewed_name)
           values (%s, %s, %s, %s, %s, %s)""",
        (g.company["id"], inspection_id, decision, note, g.session["user_id"], g.session["name"]),
    )
    audit("pti.reviewed", "inspection", inspection_id, {"decision": decision})
    if decision == "rejected":
        told = pti_driver.rejected(item, note)
        flash("Rejected." + (" The driver was told in the truck's group to do it again." if told
                             else " This truck has no Telegram group, so tell the driver yourself."), "ok")
    else:
        flash("Approved.", "ok")
    return redirect(f"/pti/report/{inspection_id}")


@bp.post("/pti/report/<int:inspection_id>/ai-check")
@login_required
@role_required("admin")
def ai_check(inspection_id):
    item = one("select id from inspections where id = %s and company_id = %s", (inspection_id, g.company["id"]))
    if not item:
        return render_template("errors/404.html"), 404
    if pti_ai.over_budget():
        flash("The Anthropic credit has run out. Top it up and press the button again.", "bad")
        return redirect(f"/pti/report/{inspection_id}")
    execute("update inspections set ai_checked_at = null, ai_status = null where id = %s", (inspection_id,))
    fresh = one("select * from inspections where id = %s", (inspection_id,))
    audit("pti.ai_recheck", "inspection", inspection_id)

    def work():
        return walkaround.review(fresh) if fresh["mode"] != "form" else pti_ai.review(inspection_id)

    def finished(result):
        return (f"PTI #{inspection_id} rechecked." if result else f"PTI #{inspection_id}: the AI check could not run."), \
            f"/pti/report/{inspection_id}"

    background.run(f"PTI #{inspection_id} recheck", work, finished)
    flash("Kaido is rechecking this PTI; the bell will tell you when it is done.", "ok")
    return redirect(f"/pti/report/{inspection_id}")


@bp.get("/pti/photo/<int:photo_id>")
@login_required
@company_required
def photo(photo_id):
    item = one("select * from inspection_photos where id = %s and company_id = %s", (photo_id, g.company["id"]))
    path = pti.photo_file(item) if item else None
    if not path:
        return render_template("errors/404.html"), 404
    response = send_file(path, mimetype=item["content_type"], max_age=86400)
    response.headers["Cache-Control"] = "private, max-age=86400"
    return response


@bp.get("/pti/stickers")
@login_required
@role_required("admin")
def stickers():
    trucks = rows(
        """select * from trucks where company_id = %s and status not in ('sold', 'archived') and not is_outside
           order by lower(unit_number)""",
        (g.company["id"],),
    )
    only = forms.integer(request.args.get("truck_id"))
    if only:
        trucks = [t for t in trucks if t["id"] == only] or [t for t in [scoped_truck(only)] if t]
    cards = []
    for truck in trucks:
        url = pti.link_for(pti.ensure_token(truck))
        cards.append({"unit": truck["unit_number"], "url": url, "svg": pti.qr_svg(url)})
    return render_template("pti/stickers.html", title="PTI stickers", cards=cards)


@bp.get("/pti/upload")
@login_required
@role_required("admin")
def upload_page():
    trucks = rows(
        """select id, unit_number, driver_id from trucks where company_id = %s and status not in ('sold', 'archived')
           order by lower(unit_number)""",
        (g.company["id"],),
    )
    return render_template("pti/upload.html", title="Upload PTI video", active="/pti", trucks=trucks,
                           drivers=driver_options(g.company["id"]))


@bp.post("/pti/upload")
@login_required
@role_required("admin")
def upload_video():
    truck = scoped_truck(forms.integer(request.form.get("truck_id")))
    if not truck:
        flash("Pick a unit.", "bad")
        return redirect("/pti/upload")
    driver = None
    driver_id = forms.integer(request.form.get("driver_id"))
    if driver_id:
        driver = one("select id, name from drivers where id = %s and company_id = %s", (driver_id, g.company["id"]))
    path = walkaround.keep_upload(request.files.get("video"))
    if not path:
        flash("Choose the video.", "bad")
        return redirect("/pti/upload")
    filename = request.files["video"].filename
    unit = truck["unit_number"]
    args = (truck, request.form.get("kind"), driver["id"] if driver else None, driver["name"] if driver else None,
            path, filename, client_ip())
    audit("pti.video_uploaded", "truck", truck["id"], {"file": filename})

    def finished(outcome):
        inspection_id, result = outcome
        state = (result or {}).get("needs_attention")
        verdict = "needs attention" if state else ("checked, clear" if result else "saved, AI check pending")
        return f"PTI video for Unit {unit}: {verdict}.", f"/pti/report/{inspection_id}"

    background.run(f"PTI video for Unit {unit}", lambda: walkaround.from_saved(*args), finished)
    flash(f"Uploaded. Kaido is checking Unit {unit}'s video; the bell will tell you when it is done.", "ok")
    return redirect("/pti")


@bp.get("/pti/links")
@login_required
@role_required("admin")
def links():
    trucks = rows(
        """select t.id, t.unit_number, t.driver_id, t.telegram_chat_id, t.telegram_chat_title
           from trucks t where t.company_id = %s and t.status not in ('sold', 'archived') and not t.is_outside
           order by lower(t.unit_number)""",
        (g.company["id"],),
    )
    recent = rows(
        """select l.*, t.unit_number from pti_links l join trucks t on t.id = l.truck_id
           where l.company_id = %s order by l.created_at desc limit 30""",
        (g.company["id"],),
    )
    made = None
    made_id = forms.integer(request.args.get("made"))
    if made_id:
        made = next((r for r in recent if r["id"] == made_id), None)
    if made:
        url = pti.link_for(made["token"])
        message = link_message(made["unit_number"], made["driver_name"], url)
        who = one("select telegram_username, phone from drivers where id = %s", (made["driver_id"],)) if made["driver_id"] else None
        username = ((who or {}).get("telegram_username") or "").strip().lstrip("@")
        phone = "".join(ch for ch in (made["phone"] or (who or {}).get("phone") or "") if ch.isdigit())
        if username:
            direct = f"https://t.me/{username}?" + urlencode({"text": message})
        elif len(phone) >= 10:
            direct = f"https://t.me/+{phone if len(phone) > 10 else '1' + phone}?" + urlencode({"text": message})
        else:
            direct = "https://t.me/share/url?" + urlencode({"url": url, "text": message})
        made = dict(made, url=url, message=message, telegram=direct, direct=bool(username or len(phone) >= 10))
    for item in recent:
        item["url"] = pti.link_for(item["token"])
    return render_template("pti/links.html", title="Driver link", active="/pti", trucks=trucks,
                           drivers=driver_options(g.company["id"]), recent=recent, made=made)


def link_message(unit, driver_name, url):
    who = f" for {driver_name}" if driver_name else ""
    return f"Unit {unit} PTI link{who}. Open it before every trip: {url}"


@bp.post("/pti/links")
@login_required
@role_required("admin")
def links_make():
    truck = scoped_truck(forms.integer(request.form.get("truck_id")))
    if not truck:
        flash("Pick a unit.", "bad")
        return redirect("/pti/links")
    driver_id = forms.integer(request.form.get("driver_id"))
    name = (request.form.get("name") or "").strip()[:120]
    phone = (request.form.get("phone") or "").strip()[:40] or None
    username = (request.form.get("telegram") or "").strip().lstrip("@")[:64] or None
    driver = None
    if driver_id:
        driver = one("select id, name, phone from drivers where id = %s and company_id = %s",
                     (driver_id, g.company["id"]))
    elif name:
        driver = one("""select id, name, phone from drivers where company_id = %s and lower(name) = lower(%s)
                        order by (status = 'active') desc limit 1""", (g.company["id"], name))
        if not driver:
            driver = db_insert(
                "insert into drivers (company_id, name, phone) values (%s, %s, %s) returning id, name, phone",
                (g.company["id"], name, phone),
            )
            audit("driver.created", "driver", driver["id"], {"from": "pti_link"})
    if not driver and truck.get("driver_id"):
        driver = one("select id, name, phone from drivers where id = %s", (truck["driver_id"],))
    if not driver:
        driver = {"id": None, "name": None, "phone": phone}
    elif phone and not driver["phone"]:
        execute("update drivers set phone = %s, updated_at = now() where id = %s", (phone, driver["id"]))
    if username and driver["id"]:
        execute("update drivers set telegram_username = %s, updated_at = now() where id = %s", (username, driver["id"]))
    link = pti.make_link(g.company["id"], truck, driver["id"], driver["name"], phone or driver["phone"], g.session["user_id"])
    sent_to = None
    if truck.get("telegram_chat_id"):
        url = pti.link_for(link["token"])
        result = telegram.send(truck["telegram_chat_id"],
                               escape(link_message(truck["unit_number"], driver["name"], url)))
        sent_to = truck.get("telegram_chat_title") or "the group"
        execute("update pti_links set sent_ok = %s, sent_to = %s where id = %s",
                (bool(result.get("ok")), sent_to, link["id"]))
        if result.get("ok"):
            flash(f"Link made and sent to {sent_to}.", "ok")
        else:
            flash(f"Link made, but Telegram did not accept it for {sent_to}. Send it yourself.", "bad")
    else:
        flash("Link made. This unit has no Telegram group, so send it yourself.", "ok")
    audit("pti.driver_link", "truck", truck["id"], {"driver_id": driver["id"], "sent": bool(sent_to)})
    return redirect(f"/pti/links?made={link['id']}")


@bp.post("/trucks/<int:truck_id>/telegram/send")
@login_required
@role_required("admin")
def telegram_send(truck_id):
    truck = pti_driver.one_truck(g.company["id"], truck_id)
    if not truck or not truck["telegram_chat_id"]:
        flash("This truck has no Telegram group connected.", "bad")
        return redirect(f"/trucks/{truck_id}")
    kind = forms.pick(request.form.get("which"), ["morning", "evening"], "morning")
    ok = pti_driver.deliver(truck, kind)
    audit("pti.group_message", "truck", truck_id, {"kind": kind, "ok": ok})
    flash(f"Sent to {truck['telegram_chat_title'] or 'the group'}." if ok
          else "Telegram did not accept it. If the bot was removed from the group, connect it again.", "ok" if ok else "bad")
    return redirect(f"/trucks/{truck_id}")


@bp.post("/trucks/<int:truck_id>/telegram/disconnect")
@login_required
@role_required("admin")
def telegram_disconnect(truck_id):
    pti_driver.disconnect(g.company["id"], truck_id)
    audit("pti.group_removed", "truck", truck_id)
    flash("Group disconnected. No more PTI reminders will go there.", "ok")
    return redirect(f"/trucks/{truck_id}")


@bp.post("/trucks/<int:truck_id>/pti-link")
@login_required
@role_required("admin")
def new_link(truck_id):
    truck = scoped_truck(truck_id)
    if not truck:
        return render_template("errors/404.html"), 404
    pti.new_token(truck_id)
    audit("pti.link_replaced", "truck", truck_id)
    flash("New PTI link made. The old link and sticker no longer work — print a new one.", "ok")
    return redirect(f"/trucks/{truck_id}")


def driver_options(company_id):
    return rows(
        """select id, name from drivers where company_id = %s and status = 'active' and not is_outside
           order by lower(name)""",
        (company_id,),
    )


@bp.get("/pti/<token>")
def walk_page(token):
    truck = pti.truck_by_token(token)
    if not truck:
        return render_template("pti/gone.html", title="PTI"), 404
    latest = one(
        "select review_status, review_note, kind from inspections where truck_id = %s order by submitted_at desc limit 1",
        (truck["id"],),
    )
    g.walkaround = True
    return render_template(
        "pti/walk.html", title=f"PTI · Unit {truck['unit_number']}", truck=truck, token=token,
        steps=walkaround.steps_for(truck["company_id"]),
        redo=latest if latest and latest["review_status"] == "rejected" else None,
        ai_on=walkaround.available(),
    )


def walk_truck(token):
    truck = pti.truck_by_token(token)
    if not truck:
        return None, (jsonify({"ok": False, "error": "gone"}), 404)
    return truck, None


def walk_session(token):
    truck, error = walk_truck(token)
    if error:
        return None, None, error
    session = walkaround.session_for(truck, request.form.get("key"))
    if not session:
        return truck, None, (jsonify({"ok": False, "error": "no_session"}), 409)
    return truck, session, None


@bp.post("/pti/<token>/walk/start")
def walk_start(token):
    truck, error = walk_truck(token)
    if error:
        return error
    blocked, _until = throttle(f"walk:{truck['id']}", 40, 60, 30)
    if blocked:
        return jsonify({"ok": False, "error": "busy"}), 429
    session = walkaround.start(truck, request.form, client_ip())
    if not session:
        return jsonify({"ok": False, "error": "bad_key"}), 400
    return jsonify({"ok": True})


@bp.post("/pti/<token>/walk/check")
def walk_check(token):
    truck, session, error = walk_session(token)
    if error:
        return error
    upload = request.files.get("image")
    if not upload:
        return jsonify({"in_frame": "unknown"})
    return jsonify(walkaround.live_check(session, request.form.get("step"), upload.stream.read(4 * 1024 * 1024)))


@bp.post("/pti/<token>/walk/frame")
def walk_frame(token):
    truck, session, error = walk_session(token)
    if error:
        return error
    walkaround.save_frame(session, request.form, request.files.get("image"))
    return jsonify({"ok": True})


@bp.post("/pti/<token>/walk/voice")
def walk_voice(token):
    truck, session, error = walk_session(token)
    if error:
        return error
    walkaround.save_voice(session, request.form, request.files.get("audio"))
    return jsonify({"ok": True})


@bp.post("/pti/<token>/walk/video")
def walk_video(token):
    truck, session, error = walk_session(token)
    if error:
        return error
    walkaround.save_video(session, request.files.get("video"))
    return jsonify({"ok": True})


@bp.post("/pti/<token>/walk/finish")
def walk_finish(token):
    truck, session, error = walk_session(token)
    if error:
        return error
    inspection_id = walkaround.finish(truck, session, request.form)
    audit("pti.walkaround", "inspection", inspection_id, {"unit": truck["unit_number"], "mode": session["mode"]},
          company_id=truck["company_id"], actor=session["driver_name"])
    return jsonify({"ok": True})


@bp.get("/pti/steps")
@login_required
@role_required("admin")
def walk_steps():
    return render_template("pti/steps.html", title="PTI steps", active="/pti",
                           steps=walkaround.steps_for(g.company["id"]), langs=walkaround.LANGS,
                           arrows=walkaround.ARROWS, estimate=walkaround.estimate(), model=walkaround.MODEL)


@bp.post("/pti/steps")
@login_required
@role_required("admin")
def walk_steps_save():
    import json
    if request.form.get("reset") == "1":
        execute("update companies set walkaround_steps = null where id = %s", (g.company["id"],))
        flash("Steps reset to the default eight.", "ok")
        return redirect("/pti/steps")
    count = forms.integer(request.form.get("count")) or 0
    raw = []
    for n in range(min(count, 30)):
        if request.form.get(f"remove_{n}"):
            continue
        raw.append({"key": request.form.get(f"key_{n}"), "arrow": request.form.get(f"arrow_{n}"),
                    "look": request.form.get(f"look_{n}"),
                    "title": {lang: request.form.get(f"title_{n}_{lang}") for lang in walkaround.LANGS},
                    "say": {lang: request.form.get(f"say_{n}_{lang}") for lang in walkaround.LANGS}})
    steps = walkaround.clean_steps(raw)
    if not steps:
        flash("Keep at least one step with an English title.", "bad")
        return redirect("/pti/steps")
    execute("update companies set walkaround_steps = %s::jsonb where id = %s", (json.dumps(steps), g.company["id"]))
    audit("pti.steps", "company", g.company["id"], {"steps": len(steps)})
    flash("PTI steps saved.", "ok")
    return redirect("/pti/steps")


@bp.get("/pti/<token>/form")
def driver_form(token):
    truck = pti.truck_by_token(token)
    if not truck:
        return render_template("pti/gone.html", title="PTI"), 404
    previous = pti.previous_with_defects(truck["id"])
    latest = one(
        "select review_status, review_note, kind from inspections where truck_id = %s order by submitted_at desc limit 1",
        (truck["id"],),
    )
    redo = latest if latest and latest["review_status"] == "rejected" else None
    return render_template(
        "pti/driver.html", redo=redo, title=f"PTI · Unit {truck['unit_number']}", truck=truck, token=token,
        sections=pti.SECTIONS, drivers=driver_options(truck["company_id"]), previous=previous,
        previous_defects=pti.defects_of(previous) if previous else [], kinds=pti.KINDS,
        certifications=pti.CERTIFICATIONS, na_allowed=pti.NA_ALLOWED,
    )


@bp.post("/pti/<token>")
def driver_submit(token):
    truck = pti.truck_by_token(token)
    if not truck:
        return render_template("pti/gone.html", title="PTI"), 404
    blocked, _until = throttle(f"pti:{truck['id']}", 30, 60, 30)
    if blocked:
        return render_template("pti/gone.html", title="PTI", busy=True), 429
    back = f"/pti/{token}"
    driver_id = forms.integer(request.form.get("driver_id"))
    driver = None
    if driver_id:
        driver = one("select id, name from drivers where id = %s and company_id = %s", (driver_id, truck["company_id"]))
    driver_name = driver["name"] if driver else forms.text(request.form.get("driver_name"), 120)
    signed = forms.text(request.form.get("signed_name"), 120)
    if not driver_name or not signed:
        flash("Pick your name and sign with your full name at the bottom.", "bad")
        return redirect(back)
    previous = pti.previous_with_defects(truck["id"])
    if previous and not forms.checkbox(request.form.get("reviewed_previous")):
        flash("Tick the box to confirm you read the last report's defects.", "bad")
        return redirect(back)
    results = {}
    missing_notes = []
    for key in pti.ITEMS:
        state = forms.pick(request.form.get(f"item_{key}"), STATES, "ok")
        if state == "na" and key not in pti.NA_ALLOWED:
            state = "ok"
        note = forms.text(request.form.get(f"note_{key}"), 500)
        results[key] = {"state": state}
        if note:
            results[key]["note"] = note
        if state == "defect" and not note:
            missing_notes.append(pti.ITEMS[key])
    if missing_notes:
        flash("Write what is wrong for: " + ", ".join(missing_notes), "bad")
        return redirect(back)
    no_proof = [title for key, title in pti.SECTION_KEYS.items() if not pti.has_file(request.files.getlist(key))]
    no_proof += [pti.ITEMS[key] + " (defect)" for key, value in results.items()
                 if value["state"] == "defect" and not pti.has_file(request.files.getlist(f"photo_{key}"))]
    if no_proof:
        flash("A photo or video is required for: " + ", ".join(no_proof), "bad")
        return redirect(back)
    has_defect = any(value["state"] == "defect" for value in results.values())
    safe = request.form.get("safe_to_drive")
    if has_defect and safe not in ("yes", "no"):
        flash("You marked a defect. Say whether the truck is safe to drive.", "bad")
        return redirect(back)
    values = {
        "driver_id": driver["id"] if driver else None,
        "driver_name": driver_name,
        "kind": forms.pick(request.form.get("kind"), ["pre_trip", "post_trip"], "pre_trip"),
        "odometer": forms.integer(request.form.get("odometer")),
        "results": results,
        "safe_to_drive": (safe == "yes") if has_defect else True,
        "notes": forms.text(request.form.get("notes"), 2000),
        "signed_name": signed,
        "reviewed_previous_id": previous["id"] if previous else None,
    }
    session = getattr(g, "session", None)
    item = pti.create(truck, values, session["user_id"] if session else None, client_ip())
    saved = 0
    for field, uploads in request.files.lists():
        if field.startswith("photo_"):
            key = field[len("photo_"):]
        elif field in pti.SECTION_KEYS:
            key = field
        else:
            continue
        for upload in uploads:
            if saved >= pti.MAX_PHOTOS or not upload or not upload.filename:
                continue
            if pti.save_photo(truck["company_id"], item["id"], key, upload):
                saved += 1
    if item["defect_count"]:
        pti.alert(item["id"])
    try:
        pti_driver.completed(item)
    except Exception:
        get("pti").warning("group notice for inspection %s failed", item["id"], exc_info=True)
    audit("pti.submitted", "inspection", item["id"],
          {"unit": truck["unit_number"], "defects": item["defect_count"], "photos": saved},
          company_id=truck["company_id"], user_id=session["user_id"] if session else None,
          actor=driver_name)
    return render_template("pti/thanks.html", title="PTI sent", truck=truck, item=item, photos=saved,
                           defects=pti.defects_of(item), kinds=pti.KINDS)
