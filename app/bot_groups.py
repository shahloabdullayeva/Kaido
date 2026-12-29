import time
import re
from html import escape

from .config import config
from .db import execute, one, rows
from .logs import get
from .telegram import send

log = get("bot-groups")

LIVE = ("member", "administrator", "creator", "restricted")


FUEL_ONLY_UNITS = {"8433": 161, "9433": 161}


def fuel_only_truck(title):
    for number in re.findall(r"\d+", title or ""):
        if number in FUEL_ONLY_UNITS:
            return FUEL_ONLY_UNITS[number]
    return None


def fuel_only_title(title):
    return fuel_only_truck(title) is not None


def owner_title(title):
    return bool(re.search(r"\bO\s*/\s*O\b", title or "", re.I))


def driver_title(title):
    return bool(re.search(r"\bC\s*/\s*D\b", title or "", re.I)) and not owner_title(title)


def seen(chat, status=None, added_by=None):
    if not chat.get("id") or chat.get("type") not in ("group", "supergroup"):
        return
    execute(
        """insert into bot_groups (chat_id, title, kind, is_forum, status, added_by, fuel_only, muted)
           values (%s, %s, %s, %s, coalesce(%s, 'member'), %s, %s, %s)
           on conflict (chat_id) do update set title = coalesce(excluded.title, bot_groups.title),
             kind = excluded.kind, is_forum = excluded.is_forum,
             status = coalesce(%s, bot_groups.status), added_by = coalesce(excluded.added_by, bot_groups.added_by),
             muted = bot_groups.muted or %s, seen_at = now()""",
        (chat["id"], chat.get("title"), chat.get("type"), bool(chat.get("is_forum")), status, added_by,
         fuel_only_title(chat.get("title")) or driver_title(chat.get("title")),
         owner_title(chat.get("title")) or (config.MUTE_NEW_GROUPS and not driver_title(chat.get("title"))), status,
         owner_title(chat.get("title"))),
    )


def moved(old_id, new_id):
    execute("update bot_groups set chat_id = %s where chat_id = %s and not exists (select 1 from bot_groups where chat_id = %s)",
            (new_id, old_id, new_id))
    execute("update alert_groups set chat_id = %s where chat_id = %s", (new_id, old_id))


CHECKED = {}


def is_forum(chat_id):
    row = one("select is_forum from bot_groups where chat_id = %s", (chat_id,))
    if row is None:
        return True
    if row["is_forum"]:
        return True
    now = time.monotonic()
    if now - CHECKED.get(chat_id, -600) < 600:
        return False
    CHECKED[chat_id] = now
    from .telegram import call
    chat = call("getChat", {"chat_id": chat_id}).get("result") or {}
    if not chat.get("is_forum"):
        return False
    execute("update bot_groups set is_forum = true where chat_id = %s", (chat_id,))
    from . import alert_group
    if alert_group.chat_of_any(chat_id):
        alert_group.ensure_topics(chat_id)
    return True


def linked(chat_id):
    return bool(one("select 1 from trucks where telegram_chat_id = %s", (chat_id,))
                or one("select 1 from alert_groups where chat_id = %s", (chat_id,)))


def words(text):
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split()


def unit_key(value):
    return "".join(ch for ch in (value or "").split(" ")[0].lower() if ch.isalnum()).lstrip("0")


def admin_companies(user_id):
    return rows(
        """select c.* from companies c where c.status = 'active' and (
             exists (select 1 from memberships m where m.company_id = c.id and m.user_id = %s and m.role = 'admin')
             or exists (select 1 from users u where u.id = %s and u.platform_role is not null))
           order by c.id""",
        (user_id, user_id),
    )


def truck_matches(title, company_ids):
    tokens = words(title)
    keys = {t.lstrip("0") for t in tokens if any(ch.isdigit() for ch in t) and len(t.lstrip("0")) >= 2}
    trucks = rows(
        """select t.id, t.unit_number, t.company_id, t.telegram_chat_id, c.name as company_name, d.name as driver_name,
                  exists (select 1 from vehicle_links v where v.truck_id = t.id and v.provider = 'samsara') as samsara
           from trucks t join companies c on c.id = t.company_id left join drivers d on d.id = t.driver_id
           where t.company_id = any(%s) and t.status not in ('sold', 'archived') and coalesce(t.is_outside, false) = false""",
        (company_ids,),
    )
    found = [t for t in trucks if keys and unit_key(t["unit_number"]) in keys]
    if not found:
        names = set(tokens)
        found = [t for t in trucks if t["driver_name"] and len(words(t["driver_name"])) >= 2
                 and all(part in names for part in words(t["driver_name"])[:2])]
    if len(found) > 1:
        on_samsara = [t for t in found if t["samsara"]]
        found = on_samsara or found
    return found


def company_named(title, companies):
    tokens = set(words(title))
    hits = []
    for company in companies:
        if not company["alerts_group"]:
            continue
        name = [w for w in words(company["name"]) if w not in ("llc", "inc", "transportation", "logistics", "trucking", "transport")]
        if name and len(name[0]) >= 3 and name[0] in tokens:
            hits.append(company)
    return hits


def samsara_line(truck_id):
    truck = one("select fuel_percent, location, located_at from trucks where id = %s", (truck_id,))
    if not truck or truck["located_at"] is None:
        return "Samsara: no position yet."
    parts = []
    if truck["fuel_percent"] is not None:
        parts.append(f"tank {float(truck['fuel_percent']):.0f}%")
    if truck["location"]:
        parts.append(truck["location"][:60])
    return "Samsara: " + ", ".join(parts) if parts else "Samsara: reporting."


def connect_truck(chat, truck, announce=True):
    execute("update trucks set telegram_chat_id = null, telegram_chat_title = null where telegram_chat_id = %s and id <> %s",
            (chat["id"], truck["id"]))
    execute("""update trucks set telegram_chat_id = %s, telegram_chat_title = %s, telegram_link_code = null, updated_at = now()
               where id = %s""", (chat["id"], chat.get("title"), truck["id"]))
    if announce:
        from .fuel import unit_label
        send(chat["id"], f"Connected to Unit {escape(unit_label(truck['unit_number']))} ({escape(truck['company_name'])}).\n"
                         f"{escape(samsara_line(truck['id']))}\nDriver: send /unit once.")
    log.info("group %s linked to truck %s", chat["id"], truck["id"])
    return truck


def connect_alerts(chat, companies, user_id):
    for company in companies:
        execute("""insert into alert_groups (company_id, chat_id, linked_by) values (%s, %s, %s)
                   on conflict (company_id) do update set chat_id = excluded.chat_id, linked_by = excluded.linked_by,
                     linked_at = now()""", (company["id"], chat["id"], user_id))
    from .alert_group import ensure_topics
    if chat.get("is_forum"):
        ensure_topics(chat["id"])
    names = ", ".join(escape(c["name"]) for c in companies)
    send(chat["id"], f"Alerts for {names} now come here.")
    log.info("group %s linked as alerts for %s", chat["id"], [c["id"] for c in companies])
    return companies


def auto_link(chat, sender):
    if not chat.get("id") or linked(chat["id"]):
        return None
    from .alert_group import kaido_user
    user = kaido_user(sender or {})
    if not user:
        return quiet_link(chat)
    companies = admin_companies(user["id"])
    if not companies:
        return None
    pinned = fuel_only_truck(chat.get("title"))
    if pinned:
        truck = one("select * from trucks where id = %s and telegram_chat_id is null", (pinned,))
        if truck and truck["company_id"] in [c["id"] for c in companies]:
            return connect_truck(chat, truck, announce=False)
    trucks = truck_matches(chat.get("title"), [c["id"] for c in companies])
    free = [t for t in trucks if not t["telegram_chat_id"]]
    if len(trucks) == 1 and (free or trucks[0]["telegram_chat_id"] == chat["id"]):
        return connect_truck(chat, trucks[0])
    if len(free) == 1:
        return connect_truck(chat, free[0])
    named = company_named(chat.get("title"), companies)
    if named and not trucks:
        return connect_alerts(chat, named, user["id"])
    return None


def quiet_link(chat):
    companies = rows("select id from companies where status = 'active'")
    pinned = fuel_only_truck(chat.get("title"))
    if pinned:
        truck = one("select * from trucks where id = %s and telegram_chat_id is null", (pinned,))
        return connect_truck(chat, truck, announce=False) if truck else None
    trucks = truck_matches(chat.get("title"), [c["id"] for c in companies])
    if len(trucks) == 1 and not trucks[0]["telegram_chat_id"]:
        return connect_truck(chat, trucks[0], announce=False)
    return None


def every_group(company_id, include_unlinked=True):
    found = rows(
        """select b.*, t.id as truck_id, t.unit_number, tc.name as truck_company,
                  (select string_agg(c.name, ', ' order by c.name) from alert_groups a join companies c on c.id = a.company_id
                    where a.chat_id = b.chat_id) as alerts_for
           from bot_groups b
           left join trucks t on t.telegram_chat_id = b.chat_id
           left join companies tc on tc.id = t.company_id
           where b.status = any(%s)
             and (t.company_id = %s
                  or exists (select 1 from alert_groups a where a.chat_id = b.chat_id and a.company_id = %s)
                  or (%s and t.id is null and not exists (select 1 from alert_groups a where a.chat_id = b.chat_id)))
           order by (t.id is null and not exists (select 1 from alert_groups a where a.chat_id = b.chat_id)) desc,
                    lower(coalesce(b.title, ''))""",
        (list(LIVE), company_id, company_id, include_unlinked),
    )
    return [group for group in found if group["truck_id"] or group["alerts_for"]
            or truck_matches(group.get("title"), [company_id])]


def unlinked():
    return rows(
        """select b.* from bot_groups b where b.status = any(%s)
             and not exists (select 1 from trucks t where t.telegram_chat_id = b.chat_id)
             and not exists (select 1 from alert_groups g where g.chat_id = b.chat_id)
           order by b.seen_at desc""",
        (list(LIVE),),
    )
