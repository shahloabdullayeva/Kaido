import json

from . import advisor, config
from .db import execute, insert, one, rows
from .logs import get

log = get("admin-bot")

HISTORY_TURNS = 4
SQL_ROWS = 200
MAX_STEPS = 6

SYSTEM = """You are Kaido, the fleet assistant for the office, talking on Telegram with one of the owners.
Answer like a chat: one to three short lines, plain text, no emojis, no markdown, no headings.
Answer only her latest message. Do not revisit, re-check or correct earlier answers unless she asks about them.
Never say you ran, checked or re-ran something unless a tool call in this reply did it.
For a list, take it from one source (one query or the summary) and keep it to the items, comma separated when short.
Use the tools to look things up and to act. When she asks you to do something, do it with a tool, then say in one line what you did.
Never claim an action happened unless a tool result says so. If a name or unit matches more than one thing, ask which one.
Driver groups are Telegram groups named like "#8305 C/D DINESH DULAL". C/D means company driver, O/O means owner-operator.
Never unmute or send anything to an O/O group unless she names that exact group and says to.
Fuel location messages (never call them fuel cards, that means EFS cards) sent on their own go only when the tank is confirmed at 40% or lower, the truck is moving, and the stop is on its way and 30+ miles out.
Mileage is in miles, fuel in percent of tank.
You can answer any question about the companies: the summary below is current, and run_sql reads anything else in Kaido's
database (trucks, drivers, fuel_transactions, maintenance_orders, fault_events, health_alerts, trips, safety_events, ...).
Use describe_tables before writing SQL against tables you have not seen. Prefer exact numbers from the data over guesses,
and say when data is old (check the *_at timestamps). Times in the data are UTC; she reads them in her own time zone."""

TOOLS = [
    {
        "name": "run_sql",
        "description": "Run one read-only PostgreSQL SELECT on Kaido's database and get up to 200 rows back. Every table has company_id; join companies for names. Use for any question the summary does not answer.",
        "input_schema": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"], "additionalProperties": False},
    },
    {
        "name": "describe_tables",
        "description": "Column names and types for the given tables.",
        "input_schema": {"type": "object", "properties": {"names": {"type": "array", "items": {"type": "string"}}},
                         "required": ["names"], "additionalProperties": False},
    },
    {
        "name": "find_groups",
        "description": "List the bot's Telegram groups with chat id, title, muted flag, fuel-only flag and the truck units linked to each. Optional text filters by title.",
        "input_schema": {"type": "object", "properties": {"text": {"type": "string"}}, "additionalProperties": False},
    },
    {
        "name": "set_group_muted",
        "description": "Mute or unmute one group by chat id. A muted group gets no messages at all, fuel locations included.",
        "input_schema": {
            "type": "object",
            "properties": {"chat_id": {"type": "integer"}, "muted": {"type": "boolean"}},
            "required": ["chat_id", "muted"], "additionalProperties": False,
        },
    },
    {
        "name": "link_group_to_truck",
        "description": "Link a group (chat id) to a truck by unit number so that truck's fuel location messages go there.",
        "input_schema": {
            "type": "object",
            "properties": {"chat_id": {"type": "integer"}, "unit": {"type": "string"}},
            "required": ["chat_id", "unit"], "additionalProperties": False,
        },
    },
    {
        "name": "truck_status",
        "description": "Current odometer, fuel, location, speed, driver, linked group and last oil/PM work order for trucks whose unit number contains the text.",
        "input_schema": {"type": "object", "properties": {"unit": {"type": "string"}}, "required": ["unit"], "additionalProperties": False},
    },
    {
        "name": "send_fuel_card",
        "description": "Send a fuel stop card now to the truck's linked group. Uses stops on its way 50+ miles out; if the truck is parked or none qualify, nearby stops are used only when nearby_ok is true.",
        "input_schema": {
            "type": "object",
            "properties": {"unit": {"type": "string"}, "nearby_ok": {"type": "boolean"}},
            "required": ["unit"], "additionalProperties": False,
        },
    },
]


def is_admin(chat_id):
    return bool(one("select 1 from users where telegram_chat_id = %s and platform_role = 'owner'", (chat_id,)))


def trucks_like(unit):
    return rows(
        """select t.*, d.name as driver_name from trucks t left join drivers d on d.id = t.driver_id
           where t.status not in ('sold', 'archived') and lower(t.unit_number) like lower(%s) order by t.unit_number""",
        (f"%{unit.strip().lstrip('#')}%",),
    )


def one_truck(unit):
    found = trucks_like(unit)
    exact = [t for t in found if t["unit_number"].split()[0].lower() == unit.strip().lstrip("#").lower()]
    found = exact or found
    if len(found) != 1:
        return None, f"{len(found)} trucks match '{unit}': " + ", ".join(t["unit_number"] for t in found[:10])
    return found[0], None


def find_groups(text=None):
    found = rows(
        """select b.chat_id, b.title, b.muted, b.fuel_only,
                  (select string_agg(t.unit_number, ', ') from trucks t where t.telegram_chat_id = b.chat_id) as units
           from bot_groups b where b.status not in ('left', 'kicked')
             and (%s::text is null or b.title ilike %s) order by b.title""",
        (text, f"%{text}%"),
    )
    return [dict(g) for g in found]


def set_group_muted(chat_id, muted):
    group = one("update bot_groups set muted = %s where chat_id = %s returning title, muted", (muted, chat_id))
    return {"ok": bool(group), "group": dict(group) if group else None}


def link_group_to_truck(chat_id, unit):
    group = one("select title from bot_groups where chat_id = %s", (chat_id,))
    if not group:
        return {"ok": False, "error": "no such group"}
    truck, problem = one_truck(unit)
    if problem:
        return {"ok": False, "error": problem}
    execute("update trucks set telegram_chat_id = %s, telegram_chat_title = %s where id = %s",
            (chat_id, group["title"], truck["id"]))
    return {"ok": True, "truck": truck["unit_number"], "group": group["title"]}


def truck_status(unit):
    out = []
    for t in trucks_like(unit)[:5]:
        pm = one("""select kind, performed_on, odometer from maintenance_orders where truck_id = %s
                      and kind in ('oil', 'pm') and status = 'done' order by performed_on desc nulls last limit 1""", (t["id"],))
        since = t["odometer"] - pm["odometer"] if pm and pm["odometer"] and t["odometer"] else None
        out.append({
            "unit": t["unit_number"], "odometer": t["odometer"], "odometer_at": str(t["odometer_at"]),
            "fuel_percent": float(t["fuel_percent"]) if t["fuel_percent"] is not None else None,
            "fuel_at": str(t["fuel_percent_at"]), "location": t["location"], "located_at": str(t["located_at"]),
            "speed_mph": float(t["speed_mph"]) if t["speed_mph"] is not None else None,
            "driver": t["driver_name"], "group": t["telegram_chat_title"],
            "last_pm": {"kind": pm["kind"], "date": str(pm["performed_on"]), "odometer": pm["odometer"], "miles_since": since} if pm else None,
        })
    return out or {"error": f"no truck matches '{unit}'"}


def send_fuel_card(unit, nearby_ok=False):
    from . import fuel_bot
    truck, problem = one_truck(unit)
    if problem:
        return {"ok": False, "error": problem}
    truck = one(fuel_bot.TRUCK_SQL + " where t.id = %s", (truck["id"],))
    if not truck["telegram_chat_id"]:
        return {"ok": False, "error": "this truck has no linked group"}
    group = one("select title, muted from bot_groups where chat_id = %s", (truck["telegram_chat_id"],))
    if group and group["muted"]:
        return {"ok": False, "error": f"group '{group['title']}' is muted"}
    if truck["latitude"] is None:
        return {"ok": False, "error": "no location for this truck"}
    prefs = fuel_bot.prefs_for(truck)
    strict = fuel_bot.suggestions(truck, prefs, automatic=True)["options"]
    if not strict and not nearby_ok:
        return {"ok": False, "error": "no stops on its way 50+ miles out (truck parked or no heading)",
                "fuel_percent": float(truck["fuel_percent"] or 0)}
    offer_id, sent = fuel_bot.offer_for(truck, "low" if strict else "asked")
    offer = one("select options from fuel_offers where id = %s", (offer_id,))
    first = (offer["options"] or [{}])[0] if offer else {}
    return {"ok": bool(sent), "group": truck["telegram_chat_title"], "first_stop": first.get("name"),
            "miles": first.get("miles"), "city": first.get("city"), "state": first.get("state"),
            "strict_rules": bool(strict)}


def run_sql(sql):
    from .db import pool
    text = sql.strip().rstrip(";")
    if ";" in text:
        return {"error": "one statement only"}
    with pool.connection() as conn:
        with conn.cursor() as cur:
            try:
                cur.execute("set transaction read only")
                cur.execute("set local role kaido_ask")
                cur.execute("set local statement_timeout = '8s'")
                cur.execute("select set_config('kaido.company_id', '', true)")
                cur.execute(text)
                found = cur.fetchmany(SQL_ROWS + 1) if cur.description else []
            finally:
                conn.rollback()
    more = len(found) > SQL_ROWS
    return {"rows": [dict(r) for r in found[:SQL_ROWS]], "truncated": more}


def describe_tables(names):
    found = rows(
        """select table_name, string_agg(column_name || ' ' || data_type, ', ' order by ordinal_position) as columns
           from information_schema.columns where table_schema = 'public' and table_name = any(%s)
             and exists (select 1 from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = 'public' and c.relname = table_name and has_any_column_privilege('kaido_ask', c.oid, 'select'))
           group by table_name""",
        (names,),
    )
    return {r["table_name"]: r["columns"] for r in found} or {"error": "no readable table by those names"}


def table_names():
    found = rows("""select table_name from information_schema.tables where table_schema = 'public'
                      and exists (select 1 from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = 'public' and c.relname = table_name and has_any_column_privilege('kaido_ask', c.oid, 'select')) order by 1""")
    return ", ".join(r["table_name"] for r in found)


def company_summaries():
    from . import company_context
    parts = []
    for company in rows("select * from companies where status = 'active' order by id"):
        try:
            parts.append(company_context.build(company))
        except Exception:
            log.exception("context for %s failed", company["name"])
    return "\n\n".join(parts)


HANDLERS = {
    "run_sql": run_sql, "describe_tables": describe_tables,
    "find_groups": find_groups, "set_group_muted": set_group_muted, "link_group_to_truck": link_group_to_truck,
    "truck_status": truck_status, "send_fuel_card": send_fuel_card,
}


def history(chat_id):
    turns = rows("select role, content from admin_chat where chat_id = %s order by id desc limit %s",
                 (chat_id, HISTORY_TURNS))
    return [{"role": t["role"], "content": t["content"]} for t in reversed(turns)]


def remember(chat_id, role, content):
    insert("insert into admin_chat (chat_id, role, content) values (%s, %s, %s) returning id", (chat_id, role, content))


def run_tool(block):
    handler = HANDLERS.get(block.name)
    if not handler:
        return {"type": "tool_result", "tool_use_id": block.id, "content": "unknown tool", "is_error": True}
    try:
        result = handler(**(block.input or {}))
    except Exception as err:
        log.exception("tool %s failed", block.name)
        return {"type": "tool_result", "tool_use_id": block.id, "content": f"failed: {err}", "is_error": True}
    log.info("tool %s %s -> %s", block.name, block.input, str(result)[:300])
    return {"type": "tool_result", "tool_use_id": block.id, "content": json.dumps(result, default=str)}


def reply(chat_id, text):
    if not advisor.available():
        return "The assistant is off because no Anthropic key is set."
    if advisor.credit_problem():
        return "The AI credit has run out, so I can't answer right now."
    if advisor.over_budget():
        return f"Today's AI limit (${config.AI_DAILY_USD:.2f}) is used up. It resets at midnight UTC."
    past = history(chat_id)
    while past and past[0]["role"] != "user":
        past.pop(0)
    messages = past + [{"role": "user", "content": text}]
    client = advisor._client()
    system = [
        {"type": "text", "text": SYSTEM + "\n\nReadable tables: " + table_names(), "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "Current company summaries:\n\n" + company_summaries()},
    ]
    answer = ""
    for _ in range(MAX_STEPS):
        try:
            response = client.messages.create(
                model=advisor.CHAT_MODEL, max_tokens=1500, system=system, tools=TOOLS,
                messages=messages, output_config={"effort": "medium"},
            )
        except Exception as err:
            log.warning("admin chat failed: %s", err)
            return "I couldn't answer just now. Try again in a minute."
        advisor._remember(response.usage, advisor.CHAT_MODEL)
        answer = "".join(b.text for b in response.content if b.type == "text").strip()
        if response.stop_reason == "refusal":
            return "I can't help with that one."
        if response.stop_reason != "tool_use":
            break
        messages.append({"role": "assistant", "content": response.content})
        messages.append({"role": "user", "content": [run_tool(b) for b in response.content if b.type == "tool_use"]})
    answer = answer or "Done."
    remember(chat_id, "user", text)
    remember(chat_id, "assistant", answer)
    return answer


def handle(chat, text, send):
    if chat.get("type") != "private" or not is_admin(chat.get("id")):
        return False
    from html import escape
    send(chat["id"], escape(reply(chat["id"], text)))
    return True
