from flask import Blueprint, flash, g, redirect, render_template, request

from .. import forms, pti_driver
from ..config import config
from ..audit import audit
from ..auth import login_required
from ..db import execute, insert, one, rows
from ..security import hash_password, random_token
from ..tenancy import ROLES, ROLE_LABELS, company_required, role_required

bp = Blueprint("company", __name__)


@bp.post("/company/switch")
@login_required
def switch():
    company_id = forms.integer(request.form.get("company_id"))
    allowed = any(item["id"] == company_id for item in g.companies)
    if allowed:
        execute("update sessions set company_id = %s where id = %s", (company_id, g.session["id"]))
        audit("company.switched", "company", company_id)
    return redirect(request.referrer if request.referrer and request.referrer.startswith(request.host_url) else "/")


TIMEZONES = [
    ("America/New_York", "Eastern"), ("America/Chicago", "Central"), ("America/Denver", "Mountain"),
    ("America/Phoenix", "Arizona"), ("America/Los_Angeles", "Pacific"), ("America/Anchorage", "Alaska"),
    ("Pacific/Honolulu", "Hawaii"), ("America/Toronto", "Toronto"), ("Asia/Tashkent", "Tashkent"),
]


def can_add_companies():
    session = getattr(g, "session", None)
    return bool(session and (session["platform_role"] or session.get("can_add_companies")))


@bp.get("/companies/new")
@login_required
def new_company():
    if not can_add_companies():
        return render_template("errors/forbidden.html", needed="Permission to add companies"), 403
    return render_template("company/new.html", title="Add company", active="/company", timezones=TIMEZONES)


@bp.post("/companies")
@login_required
def create_company():
    if not can_add_companies():
        return render_template("errors/forbidden.html", needed="Permission to add companies"), 403
    name = forms.required(request.form.get("name"), 160)
    if not name:
        flash("A company name is required.", "bad")
        return redirect("/companies/new")
    if one("select id from companies where lower(name) = lower(%s)", (name,)):
        flash(f"{name} already exists.", "bad")
        return redirect("/companies/new")
    timezone = forms.pick(request.form.get("timezone"), [tz for tz, _ in TIMEZONES], "America/Chicago")
    company = insert(
        """insert into companies (name, legal_name, dot_number, mc_number, contact_name, contact_phone,
             contact_email, timezone)
           values (%s, %s, %s, %s, %s, %s, %s, %s) returning *""",
        (
            name, forms.text(request.form.get("legal_name"), 160),
            forms.text(request.form.get("dot_number"), 20), forms.text(request.form.get("mc_number"), 20),
            forms.text(request.form.get("contact_name"), 120), forms.text(request.form.get("contact_phone"), 40),
            forms.text(request.form.get("contact_email"), 200), timezone,
        ),
    )
    execute(
        """insert into memberships (user_id, company_id, role)
           select id, %s, 'admin' from users
           where status = 'active' and (id = %s or can_add_companies or platform_role = 'owner')
           on conflict (user_id, company_id) do update set role = 'admin'""",
        (company["id"], g.session["user_id"]),
    )
    execute("update sessions set company_id = %s where id = %s", (company["id"], g.session["id"]))
    audit("company.created", "company", company["id"], {"name": name}, company_id=company["id"])
    flash(f"{name} added and opened. Add its trucks next, or connect Samsara under Integrations.", "ok")
    return redirect("/company")


@bp.get("/company")
@login_required
@role_required("admin")
def index():
    company = one("select * from companies where id = %s", (g.company["id"],))
    members = rows(
        """select u.id, u.name, u.email, u.status, u.telegram_chat_id, u.telegram_username, u.last_login_at, m.role
           from memberships m join users u on u.id = m.user_id
           where m.company_id = %s order by lower(u.name)""",
        (g.company["id"],),
    )
    log = rows(
        """select a.*, u.name as user_name from audit_log a left join users u on u.id = a.user_id
           where a.company_id = %s order by a.created_at desc limit 50""",
        (g.company["id"],),
    )
    return render_template("company/index.html", title="Company", active="/company",
                           company=company, members=members, log=log, roles=ROLES, role_labels=ROLE_LABELS,
                           truck_groups=pti_driver.connected(g.company["id"]), weekdays=pti_driver.WEEKDAYS)


@bp.post("/company")
@login_required
@role_required("admin")
def update():
    execute(
        """update companies set name = %s, legal_name = %s, dot_number = %s, mc_number = %s,
             contact_name = %s, contact_phone = %s, contact_email = %s, timezone = %s, updated_at = now()
           where id = %s""",
        (
            forms.required(request.form.get("name"), 160) or g.company["name"],
            forms.text(request.form.get("legal_name"), 160),
            forms.text(request.form.get("dot_number"), 20),
            forms.text(request.form.get("mc_number"), 20),
            forms.text(request.form.get("contact_name"), 120),
            forms.text(request.form.get("contact_phone"), 40),
            forms.text(request.form.get("contact_email"), 200),
            forms.text(request.form.get("timezone"), 60) or "America/Chicago",
            g.company["id"],
        ),
    )
    home = forms.text(request.form.get("home_address"), 200)
    if home != g.company.get("home_address"):
        from ..shops import geocode
        spot = geocode(home) if home else None
        if home and not spot:
            flash("Could not find the home yard address on the map.", "bad")
        execute("update companies set home_address = %s, home_latitude = %s, home_longitude = %s where id = %s",
                (home, spot and spot["latitude"], spot and spot["longitude"], g.company["id"]))
    audit("company.updated", "company", g.company["id"])
    flash("Company details saved.", "ok")
    return redirect("/company")


@bp.post("/company/followup")
@login_required
@role_required("admin")
def followup_settings():
    hour = forms.integer(request.form.get("followup_hour"))
    hour = hour if hour is not None and 0 <= hour <= 21 else 7
    enabled = forms.checkbox(request.form.get("followup_enabled"))
    execute("update companies set followup_enabled = %s, followup_hour = %s, updated_at = now() where id = %s",
            (enabled, hour, g.company["id"]))
    audit("company.followup", "company", g.company["id"], {"enabled": enabled, "hour": hour})
    flash("Follow-up turned on." if enabled else "Follow-up turned off.", "ok")
    return redirect("/company")


@bp.post("/company/followup/preview")
@login_required
@role_required("admin")
def followup_preview():
    from ..followup import run
    sent = run(force_company=g.company["id"])
    people = sent[0][1] if sent else 0
    if people:
        flash(f"Today's follow-up sent to {people} {'person' if people == 1 else 'people'} on Telegram.", "ok")
    else:
        flash("Nobody in this company has Telegram linked, so the follow-up had nowhere to go.", "bad")
    return redirect("/company")


@bp.post("/company/drivers-group")
@login_required
@role_required("admin")
def drivers_group():
    morning = forms.integer(request.form.get("pti_morning_hour"))
    evening = forms.integer(request.form.get("pti_evening_hour"))
    morning = morning if morning is not None and 0 <= morning <= 12 else 6
    evening = evening if evening is not None and 13 <= evening <= 23 else 20
    enabled = forms.checkbox(request.form.get("pti_messages_enabled"))
    days = sorted({day for day in (forms.integer(v) for v in request.form.getlist("pti_days")) if day and 1 <= day <= 7})
    execute(
        """update companies set pti_messages_enabled = %s, pti_morning_hour = %s, pti_evening_hour = %s,
             pti_days = %s, updated_at = now() where id = %s""",
        (enabled, morning, evening, days, g.company["id"]),
    )
    audit("company.driver_messages", "company", g.company["id"],
          {"enabled": enabled, "morning": morning, "evening": evening, "days": days})
    flash("Driver PTI messages saved.", "ok")
    return redirect("/company")


@bp.post("/company/drivers-group/preview")
@login_required
@role_required("admin")
def drivers_group_preview():
    kind = forms.pick(request.form.get("which"), ["morning", "evening"], "morning")
    chat = g.session["telegram_chat_id"]
    truck = pti_driver.one_truck(g.company["id"], forms.integer(request.form.get("truck_id")))
    if not chat or not truck:
        flash("Link your Telegram on your account page first." if not chat else "Pick a truck.", "bad")
        return redirect("/company")
    truck = dict(truck, telegram_chat_id=chat)
    ok = pti_driver.deliver(truck, kind)
    flash("Preview sent to your Telegram only." if ok else "Telegram did not accept the message.", "ok" if ok else "bad")
    return redirect("/company")


@bp.post("/company/members")
@login_required
@role_required("admin")
def add_member():
    email = (forms.text(request.form.get("email"), 200) or "").lower()
    name = forms.required(request.form.get("name"), 120)
    role = forms.pick(request.form.get("role"), ROLES, "viewer")
    telegram = forms.telegram_username(request.form.get("telegram"))
    if not email or "@" not in email or not name:
        flash("A name and a valid email are required.", "bad")
        return redirect("/company")
    user = one("select * from users where lower(email) = lower(%s)", (email,))
    temporary = None
    if not user:
        temporary = random_token(9)
        user = insert(
            "insert into users (email, name, password_hash) values (%s, %s, %s) returning *",
            (email, name, hash_password(temporary)),
        )
    existing = one("select id from memberships where user_id = %s and company_id = %s", (user["id"], g.company["id"]))
    if existing:
        flash(f"{name} is already a member.", "warn")
        return redirect("/company")
    execute(
        "insert into memberships (user_id, company_id, role) values (%s, %s, %s)",
        (user["id"], g.company["id"], role),
    )
    audit("member.added", "user", user["id"], {"role": role, "email": email})
    hint = ""
    if telegram:
        execute("update users set telegram_username = %s, updated_at = now() where id = %s", (telegram, user["id"]))
        if not user.get("telegram_chat_id"):
            from ..onboarding import bot_username_for
            hint = (f" Ask @{telegram} to open @{bot_username_for(user['id'])} and press Start"
                    + (": a sign-in password is sent there until they first sign in." if not user.get("last_login_at") else "."))
    if temporary:
        flash(f"{name} added. Temporary password: {temporary} — give it to them in person and have them change it.{hint}", "ok")
    else:
        flash(f"{name} added to this company as {ROLE_LABELS[role]}.{hint}", "ok")
    return redirect("/company")


@bp.post("/company/members/<int:user_id>/telegram")
@login_required
@role_required("admin")
def change_telegram(user_id):
    if not one("select 1 from memberships where user_id = %s and company_id = %s", (user_id, g.company["id"])):
        flash("Not a member of this company.", "bad")
        return redirect("/company")
    raw = (request.form.get("telegram") or "").strip()
    telegram = forms.telegram_username(raw)
    if raw and not telegram:
        flash("That is not a valid Telegram username.", "bad")
        return redirect("/company")
    execute("update users set telegram_username = %s, updated_at = now() where id = %s", (telegram, user_id))
    audit("member.telegram_changed", "user", user_id, {"telegram": telegram})
    flash(f"Telegram set to @{telegram}." if telegram else "Telegram username removed.", "ok")
    return redirect("/company")


@bp.post("/company/members/<int:user_id>/role")
@login_required
@role_required("admin")
def change_role(user_id):
    role = forms.pick(request.form.get("role"), ROLES, None)
    if not role:
        flash("Pick a valid role.", "bad")
        return redirect("/company")
    if user_id == g.session["user_id"]:
        flash("You cannot change your own role.", "bad")
        return redirect("/company")
    execute("update memberships set role = %s where user_id = %s and company_id = %s", (role, user_id, g.company["id"]))
    audit("member.role_changed", "user", user_id, {"role": role})
    flash("Role updated.", "ok")
    return redirect("/company")


@bp.post("/company/members/<int:user_id>/remove")
@login_required
@role_required("admin")
def remove_member(user_id):
    if user_id == g.session["user_id"]:
        flash("You cannot remove yourself.", "bad")
        return redirect("/company")
    execute("delete from memberships where user_id = %s and company_id = %s", (user_id, g.company["id"]))
    execute("update sessions set revoked_at = now() where user_id = %s and company_id = %s and revoked_at is null",
            (user_id, g.company["id"]))
    audit("member.removed", "user", user_id)
    flash("Member removed from this company.", "ok")
    return redirect("/company")
