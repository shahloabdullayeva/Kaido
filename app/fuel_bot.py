import json
import re
from datetime import datetime, timedelta, timezone
from html import escape

from . import brand_prices, fuel
from .db import execute, insert, one, rows
from .logs import get
from . import telegram as tg
from .telegram import answer


def as_fuel(method):
    def wrapped(*args, **kwargs):
        token = tg.FUEL.set(True)
        try:
            return method(*args, **kwargs)
        finally:
            tg.FUEL.reset(token)
    return wrapped


send = as_fuel(tg.send)
call = as_fuel(tg.call)
edit = as_fuel(tg.edit)

log = get("fuel-bot")

FRESH_MINUTES = 90
REPEAT_HOURS = 4
URGENT_PERCENT = 15
URGENT_REPEAT_MINUTES = 90
SNOOZE_MINUTES = 90
EXPIRE_HOURS = 12
SHOWN = 3
AGE_PENALTY_PER_DAY = 0.004
KEPT = 6
AHEAD_DEGREES = 45
NEAR_MILES = 5
ROAD_SIDE_MILES = 6
ROAD_SIDE_SHARE = 0.3
RECENT_MINUTES = 25
MIN_RADIUS = 50
MIN_STOP_MILES = 30
COLD_F = -15
CONFIRM_MINUTES = 20
CONFIRM_SPAN_MINUTES = 10
CONFIRM_READINGS = 3
MOVING_MPH = 5
NUMBERS = ["1.", "2.", "3.", "4.", "5.", "6."]
SKIP_REASONS = [
    ("busy", "Already fueling"),
    ("far", "Off my route"),
    ("park", "No parking there"),
    ("brand", "Don't like this brand"),
    ("price", "Found cheaper"),
    ("later", "Remind me later"),
]
SKIP_TEXT = dict(SKIP_REASONS)
PERCENTS = [40, 45, 50, 55, 60]
PREF_BRANDS = ["Pilot", "Flying J", "Love's", "One9"]
GENERIC_NAMES = {"gas pumps", "fuel station", "gas station", "fuel", "diesel", "truck lanes", "diesel lanes",
                 "truck fuel", "fuel pumps", "truck stop", "travel center"}
COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
SAME_SPOT_MILES = 0.35
PRIORITY_BRANDS = {"Pilot", "Flying J", "Love's"}
PRIORITY_BONUS = 0.05
EXPENSIVE_OVER_MEDIAN = 0.35
EXPENSIVE_FALLBACK = {"CA", "WA", "OR", "PA", "NY", "NJ", "CT", "MD", "IL"}
AHEAD_CHECK_MILES = (120, 220)
PREFILL_PERCENT = 65
TRACK_HOURS = 2

TRUCK_SQL = """select t.*, d.name as driver_name, d.telegram_username, d.telegram_user_id,
                      c.fuel_alert_percent, c.fuel_search_miles, c.fuel_reserve_percent, c.fuel_default_mpg,
                      c.fuel_assistant_enabled, c.name as company_name
               from trucks t join companies c on c.id = t.company_id
               left join drivers d on d.id = t.driver_id"""


def prefs_for(truck):
    if not truck.get("driver_id"):
        return {"brands_liked": [], "brands_avoided": [], "stations_avoided": [], "needs": [], "alert_percent": None,
                "learned": {}}
    found = one("select * from driver_fuel_prefs where driver_id = %s", (truck["driver_id"],))
    if found:
        return found
    return insert(
        """insert into driver_fuel_prefs (driver_id, company_id) values (%s, %s)
           on conflict (driver_id) do update set updated_at = driver_fuel_prefs.updated_at returning *""",
        (truck["driver_id"], truck["company_id"]),
    )


def learn(truck, kind, key, amount=1):
    if not truck.get("driver_id"):
        return 0
    prefs = prefs_for(truck)
    learned = prefs["learned"] or {}
    bucket = learned.setdefault(kind, {})
    bucket[key] = bucket.get(key, 0) + amount
    execute("update driver_fuel_prefs set learned = %s, updated_at = now() where driver_id = %s",
            (json.dumps(learned), truck["driver_id"]))
    return bucket[key]


def usual_brands(truck):
    if not truck.get("driver_id"):
        return set()
    found = rows(
        """select s.brand, count(*) as n from fuel_transactions f join fuel_stations s on s.id = f.station_id
           where f.driver_id = %s and f.fuel_type = 'diesel' and s.brand is not null
             and f.purchased_at > now() - interval '90 days' group by s.brand""",
        (truck["driver_id"],),
    )
    total = sum(r["n"] for r in found)
    return {r["brand"] for r in found if r["n"] >= 3 and total and r["n"] / total >= 0.3}


def mpg_of(truck):
    return fuel.truck_mpg(truck["id"]) or float(truck.get("mpg") or truck["fuel_default_mpg"] or 6.5)


def range_of(truck, mpg):
    if truck.get("fuel_percent") is None:
        return None
    usable = max(0.0, float(truck["fuel_percent"]) - float(truck["fuel_reserve_percent"] or 10)) / 100
    return int(usable * float(truck["tank_gallons"] or 200) * mpg)


def expensive_states():
    found = rows("""select state, avg_price from state_diesel_daily
                    where day = (select max(day) from state_diesel_daily) and day > current_date - 7""")
    if len(found) < 10:
        return {state: 0.5 for state in EXPENSIVE_FALLBACK}
    prices = sorted(float(r["avg_price"]) for r in found)
    median = prices[len(prices) // 2]
    return {r["state"]: round(float(r["avg_price"]) - median, 3) for r in found
            if float(r["avg_price"]) - median >= EXPENSIVE_OVER_MEDIAN}


def state_of(truck):
    found = re.search(r",\s*([A-Z]{2})(?:,\s*\d{5})?\s*$", truck.get("location") or "")
    return found.group(1) if found else None


def road_bearing(truck):
    if truck.get("latitude") is None:
        return None
    recent = rows(
        """select latitude, longitude from truck_positions where truck_id = %s and latitude is not null
             and recorded_at > now() - make_interval(mins => %s) order by recorded_at limit 1""",
        (truck["id"], RECENT_MINUTES),
    )
    if recent and fuel.haversine(recent[0]["latitude"], recent[0]["longitude"], truck["latitude"], truck["longitude"]) >= 5:
        return fuel.bearing(recent[0]["latitude"], recent[0]["longitude"], truck["latitude"], truck["longitude"])
    return travel_bearing(truck)


def on_the_road(heading, truck, station):
    import math
    direction = fuel.bearing(truck["latitude"], truck["longitude"], station["latitude"], station["longitude"])
    angle = fuel.angle_between(heading, direction)
    if angle > AHEAD_DEGREES:
        return False
    along = station["miles"] * math.cos(math.radians(angle))
    side = station["miles"] * math.sin(math.radians(angle))
    return side <= max(ROAD_SIDE_MILES, along * ROAD_SIDE_SHARE)


def travel_bearing(truck):
    track = rows(
        """select latitude, longitude from truck_positions where truck_id = %s and latitude is not null
             and recorded_at > now() - make_interval(hours => %s) order by recorded_at""",
        (truck["id"], TRACK_HOURS),
    )
    if len(track) >= 2 and truck.get("latitude") is not None:
        first = track[0]
        if fuel.haversine(first["latitude"], first["longitude"], truck["latitude"], truck["longitude"]) >= 15:
            return fuel.bearing(first["latitude"], first["longitude"], truck["latitude"], truck["longitude"])
    if truck.get("heading") is not None and float(truck.get("speed_mph") or 0) >= 10:
        return float(truck["heading"])
    return None


def project(latitude, longitude, bearing_deg, miles):
    import math
    lat = math.radians(float(latitude))
    lon = math.radians(float(longitude))
    angle = math.radians(bearing_deg)
    distance = miles / 3958.8
    lat2 = math.asin(math.sin(lat) * math.cos(distance) + math.cos(lat) * math.sin(distance) * math.cos(angle))
    lon2 = lon + math.atan2(math.sin(angle) * math.sin(distance) * math.cos(lat),
                            math.cos(distance) - math.sin(lat) * math.sin(lat2))
    return math.degrees(lat2), math.degrees(lon2)


def state_near(latitude, longitude):
    near = fuel.nearby_stations(latitude, longitude, 40)
    states = [s["state"] for s in near if s.get("state")]
    return max(set(states[:8]), key=states[:8].count) if states else None


def expensive_ahead(truck):
    heading = travel_bearing(truck)
    if heading is None:
        return None
    pricey = expensive_states()
    here = state_of(truck)
    if here in pricey:
        return None
    for miles in AHEAD_CHECK_MILES:
        lat, lon = project(truck["latitude"], truck["longitude"], heading, miles)
        state = state_near(lat, lon)
        if state and state in pricey and state != here:
            return state
    return None


def skipped_stations(truck):
    last = one("select max(started_at) at from fuel_refuels where truck_id = %s", (truck["id"],))
    since = (last or {}).get("at") or datetime.now(timezone.utc) - timedelta(hours=24)
    since = max(since, datetime.now(timezone.utc) - timedelta(days=3))
    skipped, spots = set(), []
    for offer in rows("""select options, shown, status, skip_reason, chosen_station_id from fuel_offers
                         where truck_id = %s and message_id is not null and created_at > %s""", (truck["id"], since)):
        options = offer["options"] or []
        upto = int(offer["shown"] or 0)
        if offer["status"] == "skipped" and offer["skip_reason"] not in (None, "next"):
            upto = max(upto, 1)
        if offer["status"] == "skipped" and offer["skip_reason"] == "next":
            upto = len(options)
        for option in options[:upto]:
            if option.get("station_id") != offer["chosen_station_id"]:
                skipped.add(option.get("station_id"))
                if option.get("latitude") is not None:
                    spots.append((option["latitude"], option["longitude"]))
    return skipped, spots


def suggestions(truck, prefs=None, limit=KEPT, automatic=False):
    prefs = prefs or prefs_for(truck)
    skipped, skipped_spots = skipped_stations(truck)
    mpg = mpg_of(truck)
    reach = range_of(truck, mpg)
    radius = min(int(truck["fuel_search_miles"] or 150), reach / fuel.ROAD_FACTOR) if reach is not None else int(truck["fuel_search_miles"] or 150)
    radius = max(radius, MIN_RADIUS)
    if automatic:
        radius = max(radius, MIN_STOP_MILES / fuel.ROAD_FACTOR + 25)
    stations = fuel.nearby_stations(truck["latitude"], truck["longitude"], radius)
    heading = road_bearing(truck)
    moving = heading is not None
    pricey = expensive_states()
    here = state_of(truck)
    avoided_brands = set(prefs["brands_avoided"] or [])
    avoided_stations = set(prefs["stations_avoided"] or [])
    liked = set(prefs["brands_liked"] or []) | usual_brands(truck)
    needs = set(prefs["needs"] or [])
    picked = []
    for station in stations:
        if station["brand"] not in fuel.SUGGEST_BRANDS | fuel.FALLBACK_BRANDS:
            continue
        if station["id"] in skipped or any(
                fuel.haversine(float(station["latitude"]), float(station["longitude"]), lat, lon) < SAME_SPOT_MILES
                for lat, lon in skipped_spots):
            continue
        if station["id"] in avoided_stations or (station["brand"] and station["brand"] in avoided_brands):
            continue
        amenities = station["amenities"] or {}
        if any(amenities.get(need) is False for need in needs):
            continue
        if station["source"] == "transaction" and (station["located_by"] or "").startswith("osm:"):
            continue
        if station["located_by"] == "city":
            continue
        if automatic and (not moving or station["miles"] * fuel.ROAD_FACTOR < MIN_STOP_MILES):
            continue
        ahead = True
        if moving and station["miles"] > NEAR_MILES:
            ahead = on_the_road(heading, truck, station)
        if not ahead:
            continue
        station["road_miles"] = round(station["miles"] * fuel.ROAD_FACTOR)
        direction = fuel.bearing(truck["latitude"], truck["longitude"], station["latitude"], station["longitude"])
        station["compass"] = COMPASS[int((direction + 22.5) // 45) % 8]
        station["behind"] = moving and station["miles"] > 1 and fuel.angle_between(heading, direction) > 100
        picked.append(station)
    prices = fuel.latest_prices(truck["company_id"], [s["id"] for s in picked])
    fresh_after = datetime.now(timezone.utc) - timedelta(days=fuel.PRICE_FRESH_DAYS)
    stale = [s["id"] for s in picked if s["id"] not in prices or prices[s["id"]]["observed_at"] < fresh_after]
    prices.update(brand_prices.website_prices(truck["company_id"], stale))
    tank = float(truck["tank_gallons"] or 200)
    pct = float(truck["fuel_percent"] or 30)
    options = []
    for station in picked:
        price = prices.get(station["id"])
        fill = max(20.0, tank * (1 - pct / 100) + station["road_miles"] / mpg)
        score = float(price["net_ppu"]) if price else 99.0
        if price and price["source"] != "website":
            age = (datetime.now(timezone.utc) - price["observed_at"]).days
            score += AGE_PENALTY_PER_DAY * max(0, age - 1)
        score += station["road_miles"] * 0.0004
        if station["behind"] and price:
            score += station["road_miles"] * 2 / mpg * float(price["net_ppu"]) / fill + 0.04
        if station["brand"] in liked:
            score -= 0.03
        if station["brand"] in PRIORITY_BRANDS:
            score -= PRIORITY_BONUS
        if station["state"] in pricey and here not in pricey:
            score += 1.0 + pricey[station["state"]]
        elif station["state"] in pricey:
            score += pricey[station["state"]]
        if needs and not all((station["amenities"] or {}).get(n) for n in needs):
            score += 0.05
        if not price and station["brand"] not in fuel.TRUCK_STOP_BRANDS:
            continue
        options.append({
            "station_id": station["id"], "name": display_name(station), "brand": station["brand"],
            "compass": station["compass"], "behind": station["behind"],
            "city": station["city"], "state": station["state"], "miles": station["road_miles"],
            "address": station.get("address"),
            "latitude": float(station["latitude"]), "longitude": float(station["longitude"]),
            "net": float(price["net_ppu"]) if price else None,
            "retail": float(price["retail_ppu"]) if price and price["retail_ppu"] else None,
            "price_at": price["observed_at"].isoformat() if price else None,
            "price_source": price["source"] if price else None,
            "estimated_discount": price.get("estimated_discount") if price else None,
            "amenities": station["amenities"] or {}, "fill": round(fill), "score": round(score, 4),
            "liked": station["brand"] in liked,
        })
    options.sort(key=lambda o: o["score"])
    unique = []
    for option in options:
        if not any(fuel.haversine(option["latitude"], option["longitude"], kept["latitude"], kept["longitude"]) < SAME_SPOT_MILES
                   or same_store(option, kept) for kept in unique):
            unique.append(option)
    options = unique
    if any(o["brand"] in fuel.SUGGEST_BRANDS for o in options):
        options = [o for o in options if o["brand"] in fuel.SUGGEST_BRANDS]
    priced = [o for o in options if o["net"] is not None]
    unpriced = [o for o in options if o["net"] is None]
    chosen = priced[:limit]
    if len(chosen) < SHOWN:
        chosen += sorted(unpriced, key=lambda o: o["miles"])[:SHOWN - len(chosen)]
    reference = None
    if priced:
        nearest = min(priced, key=lambda o: o["miles"])
        reference = nearest["net"]
        worst = max(o["net"] for o in priced)
        for option in chosen:
            if option["net"] is not None:
                option["saves"] = round((reference - option["net"]) * option["fill"], 2)
                option["vs_worst"] = round((worst - option["net"]) * option["fill"], 2)
    return {"options": chosen, "mpg": mpg, "range": reach, "radius": round(radius), "reference": reference}


def store_number(option):
    found = re.search(r"#\s*(\d+)|\b(\d{3,5})\b", option["name"] or "")
    return found and (found.group(1) or found.group(2))


def same_store(one_option, other):
    number = store_number(one_option)
    return bool(number and one_option["brand"] and one_option["brand"] == other["brand"] and number == store_number(other)
                and fuel.haversine(one_option["latitude"], one_option["longitude"], other["latitude"], other["longitude"]) < 30)


def display_name(station):
    name = " ".join((station["name"] or "").split())
    brand = station["brand"]
    if not brand:
        return name or "Fuel stop"
    if name.lower() in GENERIC_NAMES or not name:
        return brand
    if brand.lower().replace("'", "") not in name.lower().replace("'", ""):
        return f"{brand} · {name}"
    return name


def option_lines(index, option):
    where = ", ".join(p for p in [option.get("city"), option.get("state")] if p)
    head = f"{NUMBERS[index]} <b>{escape(option['name'])}</b>" + (f", {escape(where)}" if where else "")
    head += f" · {option['miles']} mi"
    price = f"${option['net']:.2f}" if option["net"] is not None else "price unknown"
    if option.get("saves") and option["saves"] >= 5:
        price += f" · saves ${option['saves']:.0f}"
    return [head, f"{price} · <a href=\"{fuel.maps_link(option)}\">Map</a>"]


def info_line(option):
    amenities = option.get("amenities") or {}
    have = [fuel.NEEDS[key] for key in ("parking", "showers", "scale", "def", "food", "repair") if amenities.get(key)]
    return ", ".join(have)


def card(truck, offer, options, index=0, before=None):
    pct = offer["fuel_percent"]
    top = f"<b>Fuel location</b> · Unit {escape(fuel.unit_label(truck['unit_number']))}"
    if pct is not None:
        top += f" · Tank {float(pct):.0f}%"
    who = mention(truck)
    lines = [top + (f" {who}" if who else "")]
    if before:
        lines.append(f"Fill up before {escape(before)}.")
    if index >= len(options):
        lines.append("No more stops in range. Fuel at the next big truck stop.")
        return "\n".join(lines)
    option = options[index]
    lines.append(f"<b>{escape(option['name'])}</b>")
    where = ", ".join(p for p in [option.get("address"), option.get("city"), option.get("state")] if p)
    if where:
        lines.append(escape(where))
    facts = [f"{option['miles']} mi"]
    if option["net"] is not None:
        facts.append(f"${option['net']:.2f}/gal")
    facts.append(f"fill {option['fill']} gal")
    lines.append(" · ".join(facts))
    extra = info_line(option)
    if extra:
        lines.append(escape(extra))
    cold = cold_line(option)
    if cold:
        lines.append(cold)
    lines.append(f"<a href=\"{fuel.maps_link(option)}\">Map</a>")
    return "\n".join(lines)


def cold_line(option):
    from . import weather
    low = weather.low_f(option.get("latitude"), option.get("longitude"))
    if low is None or low > COLD_F:
        return ""
    return f"Cold: low {low:.0f}°F. Add diesel treat (anti-gel) when you fuel."


def keyboard(offer_id, options, index=0):
    if index >= len(options):
        return {"inline_keyboard": []}
    return {"inline_keyboard": [[{"text": "Going here", "callback_data": f"fa:{offer_id}:{index}"},
                                 {"text": "Skip", "callback_data": f"fs:{offer_id}:{index}"}]]}


def short(option):
    name = option["name"] if len(option["name"]) <= 14 else (option["brand"] or option["name"])
    price = f" ${option['net']:.2f}" if option["net"] is not None else ""
    return f"{name[:16]}{price} · {option['miles']} mi"


def mention(truck):
    if truck.get("telegram_username"):
        return "@" + escape(truck["telegram_username"])
    if truck.get("telegram_user_id"):
        return f"<a href=\"tg://user?id={int(truck['telegram_user_id'])}\">{escape(truck.get('driver_name') or 'driver')}</a>"
    return ""


def offer_for(truck, reason, deliver=True, before=None):
    prefs = prefs_for(truck)
    found = suggestions(truck, prefs, automatic=reason == "low")
    if before:
        for option in found["options"]:
            option["before"] = before
    offer = insert(
        """insert into fuel_offers (company_id, truck_id, driver_id, reason, fuel_percent, range_miles,
             latitude, longitude, options, status)
           values (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'ready') returning *""",
        (truck["company_id"], truck["id"], truck["driver_id"], reason,
         truck["fuel_percent"], found["range"], truck["latitude"], truck["longitude"], json.dumps(found["options"])),
    )
    if not deliver or not truck.get("telegram_chat_id"):
        return offer["id"], False
    return offer["id"], deliver_offer(offer, truck)


def stop_address(option):
    return ", ".join(p for p in [option.get("address"), option.get("city"), option.get("state")] if p)


def post_stop(chat_id, truck, offer, options, index):
    before = options[0].get("before") if options else None
    pin = {}
    if index < len(options) and options[index].get("latitude") is not None:
        option = options[index]
        pin = call("sendVenue", {"chat_id": chat_id, "latitude": option["latitude"], "longitude": option["longitude"],
                                 "title": option["name"][:60], "address": stop_address(option) or "Fuel stop"})
    extra = {"reply_markup": keyboard(offer["id"], options, index)}
    pin_id = (pin.get("result") or {}).get("message_id") if pin.get("ok") else None
    if pin_id:
        extra["reply_to_message_id"] = pin_id
    result = send(chat_id, card(truck, offer, options, index, before), **extra)
    return result, pin_id


def deliver_offer(offer, truck):
    if not truck.get("telegram_chat_id"):
        return False
    options = offer["options"] or []
    index = int(offer.get("shown") or 0)
    if index >= len(options):
        execute("update fuel_offers set status = 'expired' where id = %s", (offer["id"],))
        return False
    result, pin_id = post_stop(truck["telegram_chat_id"], truck, offer, options, index)
    execute("""update fuel_offers set chat_id = %s, message_id = %s, pin_message_id = %s, status = %s, created_at = now()
               where id = %s""",
            (truck["telegram_chat_id"], result.get("message_id"), pin_id,
             "sent" if result.get("ok") else "failed", offer["id"]))
    return bool(result.get("ok"))


def on_hold(truck):
    hold = truck.get("fuel_hold_percent")
    if hold is None:
        return False
    if truck["fuel_percent"] is not None and float(truck["fuel_percent"]) >= float(hold) + REFUEL_RISE:
        execute("update trucks set fuel_hold_percent = null where id = %s", (truck["id"],))
        return False
    return True


def confirmed_low(truck, threshold):
    readings = rows(
        """select fuel_percent, recorded_at from truck_positions where truck_id = %s and fuel_percent is not null
             and speed_mph > %s and recorded_at > now() - make_interval(mins => %s) order by recorded_at""",
        (truck["id"], MOVING_MPH, CONFIRM_MINUTES),
    )
    if float(truck.get("speed_mph") or 0) <= MOVING_MPH or len(readings) < CONFIRM_READINGS:
        return False
    if float(readings[-1]["fuel_percent"]) > float(readings[0]["fuel_percent"]):
        return False
    if (readings[-1]["recorded_at"] - readings[0]["recorded_at"]) < timedelta(minutes=CONFIRM_SPAN_MINUTES):
        return False
    return all(float(r["fuel_percent"]) <= threshold for r in readings)


def should_offer(truck, prefs):
    if truck["fuel_percent"] is None:
        return False
    threshold = max(40, prefs.get("alert_percent") or truck["fuel_alert_percent"] or 40)
    pct = float(truck["fuel_percent"])
    if pct > threshold or not confirmed_low(truck, threshold):
        return False
    last = one("select * from fuel_offers where truck_id = %s and reason = 'low' order by created_at desc limit 1",
               (truck["id"],))
    if not last:
        return True
    age = datetime.now(timezone.utc) - last["created_at"]
    if last["skip_reason"] == "later":
        return age > timedelta(minutes=SNOOZE_MINUTES)
    if last["skip_reason"] == "busy" or last["status"] == "fueled":
        refilled = last["fuel_percent"] is None or pct > float(last["fuel_percent"]) + 10
        return refilled or age > timedelta(hours=REPEAT_HOURS * 2)
    if pct <= URGENT_PERCENT and age > timedelta(minutes=URGENT_REPEAT_MINUTES):
        return True
    if last["fuel_percent"] is not None and pct > float(last["fuel_percent"]) + 15:
        return True
    return age > timedelta(hours=REPEAT_HOURS)


def prefill_state(truck):
    if truck["fuel_percent"] is None or float(truck["fuel_percent"]) > PREFILL_PERCENT:
        return None
    if one("""select 1 from fuel_offers where truck_id = %s and created_at > now() - make_interval(hours => %s)""",
           (truck["id"], REPEAT_HOURS * 2)):
        return None
    return expensive_ahead(truck)


def ready_trucks(force=False):
    return rows(
        TRUCK_SQL + """ where c.status = 'active' and t.status = 'active'
                         and t.latitude is not null and t.fuel_percent is not null
                         and t.fuel_percent_at > now() - make_interval(mins => %s)
                         and t.located_at > now() - make_interval(mins => %s)""",
        (FRESH_MINUTES, FRESH_MINUTES),
    )


def match_refuels():
    matched = 0
    for event in fuel.detect_refuels():
        if one("select 1 from fuel_offers where truck_id = %s and refuel_at = %s", (event["truck_id"], event["at"])):
            continue
        offer = one(
            """select * from fuel_offers o where truck_id = %s and status in ('ready', 'sent', 'accepted', 'skipped')
                 and created_at between %s and %s
                 and created_at > coalesce((select max(refuel_at) from fuel_offers where truck_id = o.truck_id), '-infinity')
               order by created_at desc limit 1""",
            (event["truck_id"], event["at"] - timedelta(hours=EXPIRE_HOURS), event["at"]),
        )
        if not offer:
            continue
        options = offer["options"] or []
        near = [o for o in options if min(fuel.haversine(lat, lon, o["latitude"], o["longitude"]) for lat, lon in event["points"])
                <= STATION_NEAR_MILES]
        chosen_ok = offer["chosen_station_id"] and any(o["station_id"] == offer["chosen_station_id"] for o in near)
        execute("update fuel_offers set status = 'fueled', followed = %s, refuel_at = %s where id = %s",
                (bool(chosen_ok or (near and not offer["chosen_station_id"])), event["at"], offer["id"]))
        matched += 1
    return matched


def match_transactions():
    matched = 0
    todo = rows(
        """select f.* from fuel_transactions f where f.offer_id is null and f.fuel_type = 'diesel'
             and f.net_ppu is not null and f.purchased_at > now() - interval '45 days'"""
    )
    for entry in todo:
        offer = one(
            """select * from fuel_offers where truck_id = %s and transaction_id is null and status <> 'failed'
                 and created_at between %s and %s order by created_at desc limit 1""",
            (entry["truck_id"], entry["purchased_at"] - timedelta(hours=18), entry["purchased_at"]),
        )
        if not offer:
            continue
        options = offer["options"] or []
        followed = None
        if entry["station_id"]:
            used = fuel.resolve_station(one("select * from fuel_stations where id = %s", (entry["station_id"],)))
            ids = {used["id"], entry["station_id"]}
            followed = (offer["chosen_station_id"] in ids) if offer["chosen_station_id"] else any(o["station_id"] in ids for o in options)
        priced = [o for o in options if o.get("net") is not None]
        saved = None
        if priced:
            nearest = min(priced, key=lambda o: o["miles"])
            saved = round((nearest["net"] - float(entry["net_ppu"])) * float(entry["gallons"]), 2)
        execute("update fuel_transactions set offer_id = %s where id = %s", (offer["id"], entry["id"]))
        execute("update fuel_offers set transaction_id = %s, followed = coalesce(%s, followed), saved_usd = %s, status = 'fueled' where id = %s",
                (entry["id"], followed, saved, offer["id"]))
        matched += 1
    return matched


def running(truck):
    session = one("select state from engine_sessions where truck_id = %s and ended_at is null order by started_at desc limit 1",
                  (truck["id"],))
    if session:
        return session["state"] in ("On", "Idle")
    return float(truck.get("speed_mph") or 0) > 5


def run(force=False):
    from . import trips
    sent = []
    for truck in ready_trucks(force):
        prefs = prefs_for(truck)
        if trips.covers(truck) or on_hold(truck):
            continue
        if not force and not running(truck):
            continue
        deliver = bool(truck["telegram_chat_id"]) and (force or truck["fuel_assistant_enabled"])
        if (deliver and tg.config.TEST_GROUPS and not tg.config.FUEL_AUTOSEND
                and int(truck["telegram_chat_id"]) not in tg.config.TEST_GROUPS):
            deliver = False
        if should_offer(truck, prefs):
            offer_id, ok = offer_for(truck, "low", deliver)
            sent.append((truck["unit_number"], offer_id, ok))
            continue
        state = prefill_state(truck)
        if state:
            offer_id, ok = offer_for(truck, "low", deliver, before=state)
            sent.append((truck["unit_number"], offer_id, ok))
    execute("""update fuel_offers set status = 'expired' where status in ('sent', 'ready')
               and created_at < now() - make_interval(hours => %s)""", (EXPIRE_HOURS,))
    fuel.enrich()
    fuel.analyse()
    return {"offers": sent, "refuels": match_refuels(), "receipts": match_transactions(), "fueled": refuel_notices()}


REFUEL_RISE = 15
REFUEL_LOOKBACK_HOURS = 3
SETTLE_MINUTES = 10
STATION_NEAR_MILES = 1.0
PLAN_MATCH_MILES = 2
OFF_TRIP_MILES = 15


def best_station(near):
    if not near:
        return None
    close = [s for s in near if s["miles"] <= near[0]["miles"] + 0.3]
    return sorted(close, key=lambda s: ("#" not in (s["name"] or ""), s["source"] != "brand", s["miles"]))[0]


def fill_place(points):
    for point in points:
        station = best_station(fuel.nearby_stations(point["latitude"], point["longitude"], STATION_NEAR_MILES))
        if station:
            return point, station
    return points[0], None


def check_plan(trip, spot, station):
    from . import trips as trip_plans
    points, miles = trip_plans.route_of(trip)
    _, off = trip_plans.locate(points, miles, float(spot["latitude"]), float(spot["longitude"]))
    if off > OFF_TRIP_MILES:
        return None, None
    stops = trip["plan"]["fuel_stops"]
    for stop in stops:
        if station and stop.get("station_id") == station["id"]:
            return True, stop
        if fuel.haversine(spot["latitude"], spot["longitude"], stop["latitude"], stop["longitude"]) <= PLAN_MATCH_MILES:
            return True, stop
    current = ((trip["plan"] or {}).get("live") or {}).get("current", 0)
    return False, stops[current] if current < len(stops) else None


def active_trip(truck_id):
    return one(
        """select * from trips where truck_id = %s and status in ('sent', 'accepted') and chat_id is not null
             and created_at > now() - interval '8 days' order by id desc limit 1""",
        (truck_id,),
    )


def settled(track, low_index):
    last = track[-1]
    if float(last["speed_mph"] or 0) > 5:
        return True
    cutoff = last["recorded_at"] - timedelta(minutes=SETTLE_MINUTES)
    before = [i for i in range(low_index + 1, len(track)) if track[i]["recorded_at"] <= cutoff]
    if not before:
        return False
    level = float(last["fuel_percent"])
    return all(abs(float(p["fuel_percent"]) - level) < 3 for p in track[before[-1]:])


def refuel_notices():
    sent = []
    trucks = rows(
        TRUCK_SQL + """ where t.telegram_chat_id is not null and t.fuel_percent is not null
                         and t.fuel_percent_at > now() - interval '1 hour' and c.status = 'active'"""
    )
    for truck in trucks:
        trip = active_trip(truck["id"])
        if not truck["fuel_assistant_enabled"] and not trip:
            continue
        track = rows(
            """select fuel_percent, latitude, longitude, speed_mph, recorded_at from truck_positions
               where truck_id = %s and fuel_percent is not null and recorded_at > now() - make_interval(hours => %s)
               order by recorded_at""",
            (truck["id"], REFUEL_LOOKBACK_HOURS),
        )
        if len(track) < 2:
            continue
        low_index = min(range(len(track)), key=lambda i: float(track[i]["fuel_percent"]))
        low, last = track[low_index], track[-1]
        rise = float(last["fuel_percent"]) - float(low["fuel_percent"])
        if rise < REFUEL_RISE or low_index == len(track) - 1:
            continue
        if not settled(track, low_index):
            continue
        if one("select id from fuel_refuels where truck_id = %s and started_at > %s - interval '2 hours'",
               (truck["id"], low["recorded_at"])):
            continue
        after = [p for p in track[low_index + 1:] if float(p["fuel_percent"]) - float(low["fuel_percent"]) >= 5]
        rise_point = after[0] if after else last
        window = track[max(0, low_index - 1):track.index(rise_point) + 1]
        stopped = [p for p in window if float(p["speed_mph"] or 0) <= 5]
        spot, station = fill_place(stopped + [low, rise_point])
        gallons = round(rise / 100 * float(truck["tank_gallons"] or 200))
        planned = None
        planned_stop = None
        if trip:
            planned, planned_stop = check_plan(trip, spot, station)
        lines = [f"<b>Fueled</b> · Unit {escape(fuel.unit_label(truck['unit_number']))}"]
        if station:
            lines.append(escape(station["name"]))
            where = ", ".join(p for p in [station.get("address"), station["city"], station["state"]] if p)
            if where:
                lines.append(escape(where))
        else:
            lines.append("Station not known")
        lines.append(f"{float(low['fuel_percent']):.0f}% to {float(last['fuel_percent']):.0f}%")
        if planned is True:
            lines.append("Planned stop. Good.")
        elif planned is False and planned_stop:
            where = ", ".join(p for p in [planned_stop.get("city"), planned_stop.get("state")] if p)
            lines.append(f"Not the planned stop. Plan was {escape(planned_stop['name'])}" + (f", {escape(where)}." if where else "."))
        result = send(truck["telegram_chat_id"], "\n".join(lines))
        insert(
            """insert into fuel_refuels (company_id, truck_id, started_at, from_percent, to_percent, gallons, latitude, longitude,
                 station_id, trip_id, planned, message_id)
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               on conflict (truck_id, started_at) do nothing returning id""",
            (truck["company_id"], truck["id"], low["recorded_at"], low["fuel_percent"], last["fuel_percent"], gallons,
             spot["latitude"], spot["longitude"], station["id"] if station else None, trip["id"] if trip else None,
             planned, result.get("message_id")),
        )
        sent.append((truck["unit_number"], gallons, bool(result.get("ok"))))
    return sent


def load_offer(offer_id):
    offer = one("select * from fuel_offers where id = %s", (offer_id,))
    if not offer:
        return None, None
    truck = one(TRUCK_SQL + " where t.id = %s", (offer["truck_id"],))
    return offer, truck


def handle_callback(query):
    data = query.get("data") or ""
    message = query.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    message_id = message.get("message_id")
    user = query.get("from") or {}
    parts = data.split(":")
    kind = parts[0]
    if kind == "fp":
        return prefs_callback(query, parts, chat_id, message_id)
    try:
        offer_id = int(parts[1])
    except (IndexError, ValueError):
        answer(query["id"])
        return True
    offer, truck = load_offer(offer_id)
    if not offer or offer["chat_id"] != chat_id:
        answer(query["id"], "This suggestion is no longer active.")
        return True
    options = offer["options"] or []
    if kind == "fs":
        index = int(parts[2]) if len(parts) > 2 else int(offer.get("shown") or 0)
        skipped = options[index] if index < len(options) else None
        if skipped and skipped.get("brand"):
            learn(truck, "brand_skips", skipped["brand"])
        call("deleteMessage", {"chat_id": chat_id, "message_id": message_id})
        if offer.get("pin_message_id"):
            call("deleteMessage", {"chat_id": chat_id, "message_id": offer["pin_message_id"]})
        following = index + 1
        execute("""update fuel_offers set shown = %s, pin_message_id = null, skip_reason = 'next', answered_by = %s,
                     answered_at = now() where id = %s""",
                (following, user.get("id"), offer_id))
        if following >= len(options):
            execute("update fuel_offers set status = 'skipped' where id = %s", (offer_id,))
            answer(query["id"])
            return True
        result, pin_id = post_stop(chat_id, truck, offer, options, following)
        if result.get("ok"):
            execute("update fuel_offers set message_id = %s, pin_message_id = %s, status = %s where id = %s",
                    (result.get("message_id"), pin_id, "sent" if following < len(options) else "skipped", offer_id))
        answer(query["id"])
        return True
    if kind == "fa":
        index = int(parts[2]) if len(parts) > 2 else 0
        if index >= len(options):
            answer(query["id"])
            return True
        option = options[index]
        execute(
            """update fuel_offers set status = 'accepted', chosen_station_id = %s, answered_by = %s, answered_at = now()
               where id = %s""",
            (option["station_id"], user.get("id"), offer_id),
        )
        if option.get("brand"):
            learn(truck, "accepted", option["brand"])
        who = escape(user.get("first_name") or user.get("username") or "Driver")
        lines = [f"<b>Unit {escape(fuel.unit_label(truck['unit_number']))}</b> · {who} is going to:",
                 f"<b>{escape(option['name'])}</b>"]
        where = ", ".join(p for p in [option.get("address"), option.get("city"), option.get("state")] if p)
        if where:
            lines.append(escape(where))
        lines.append(f"<a href=\"{fuel.maps_link(option)}\">Map</a>")
        edit(chat_id, message_id, "\n".join(lines))
        if not offer.get("pin_message_id"):
            call("sendVenue", {"chat_id": chat_id, "latitude": option["latitude"], "longitude": option["longitude"],
                               "title": option["name"][:60],
                               "address": where or "Fuel stop",
                               "reply_to_message_id": message_id})
        answer(query["id"], "Saved. Tap the location to navigate.")
        return True
    if kind == "fr":
        code = parts[2] if len(parts) > 2 else "other"
        execute(
            """update fuel_offers set status = 'skipped', skip_reason = %s, answered_by = %s, answered_at = now()
               where id = %s""",
            (code, user.get("id"), offer_id),
        )
        extra = ""
        top = options[0] if options else None
        if code == "brand" and top and top.get("brand") and truck.get("driver_id"):
            count = learn(truck, "brand_skips", top["brand"])
            if count >= 2:
                execute(
                    """update driver_fuel_prefs set brands_avoided = array(select distinct unnest(brands_avoided || %s::text[])),
                         updated_at = now() where driver_id = %s""",
                    ([top["brand"]], truck["driver_id"]),
                )
                extra = f"\nGot it — no more {escape(top['brand'])} suggestions. Change it any time with /fuelprefs."
            else:
                extra = f"\nNoted. Skip {escape(top['brand'])} once more and Kaido will stop suggesting it."
        if code == "park" and top and truck.get("driver_id"):
            learn(truck, "no_parking", str(top["station_id"]))
        if code == "far" and top:
            learn(truck, "off_route", str(top["station_id"]))
        tail = "I'll check again in about 90 minutes." if code == "later" else "OK, no suggestion this time."
        edit(chat_id, message_id, f"<b>Unit {escape(fuel.unit_label(truck['unit_number']))}</b> — skipped: {SKIP_TEXT.get(code, code)}.\n{tail}{extra}")
        answer(query["id"], "Thanks — noted.")
        return True
    answer(query["id"])
    return True


def prefs_text(truck, prefs):
    threshold = prefs.get("alert_percent") or truck["fuel_alert_percent"]
    lines = [f"<b>Fuel preferences — Unit {escape(fuel.unit_label(truck['unit_number']))}</b>"
             + (f" ({escape(fuel.person(truck['driver_name']))})" if truck.get("driver_name") else "")]
    lines.append(f"Remind me at: <b>{threshold}%</b> tank")
    lines.append("Must have: " + (", ".join(fuel.NEEDS[n] for n in prefs["needs"] if n in fuel.NEEDS) or "nothing special"))
    lines.append("Favourite brands: " + (", ".join(prefs["brands_liked"]) or "—"))
    lines.append("Never suggest: " + (", ".join(prefs["brands_avoided"]) or "—"))
    usual = usual_brands(truck)
    if usual:
        lines.append("Kaido noticed you usually fuel at: " + ", ".join(sorted(usual)))
    lines += ["", "Tap to change. Tapping a brand cycles: favourite, then never, then normal."]
    return "\n".join(lines)


def prefs_keyboard(truck, prefs):
    threshold = prefs.get("alert_percent") or truck["fuel_alert_percent"]
    tid = truck["id"]
    rows_out = [[{"text": f"Remind at {threshold}% (tap to change)", "callback_data": f"fp:{tid}:pct"}]]
    needs = []
    for key in ("parking", "showers", "scale", "def", "food", "repair"):
        on = key in (prefs["needs"] or [])
        needs.append({"text": ("[x] " if on else "[ ] ") + fuel.NEEDS[key], "callback_data": f"fp:{tid}:n:{key}"})
    rows_out += [needs[:3], needs[3:]]
    brands = []
    for brand in PREF_BRANDS:
        mark = "Fav: " if brand in (prefs["brands_liked"] or []) else "Never: " if brand in (prefs["brands_avoided"] or []) else ""
        brands.append({"text": mark + brand, "callback_data": f"fp:{tid}:b:{PREF_BRANDS.index(brand)}"})
    rows_out += [brands[:3], brands[3:]]
    return {"inline_keyboard": rows_out}


def prefs_callback(query, parts, chat_id, message_id):
    try:
        truck_id = int(parts[1])
    except (IndexError, ValueError):
        answer(query["id"])
        return True
    truck = one(TRUCK_SQL + " where t.id = %s and t.telegram_chat_id = %s", (truck_id, chat_id))
    if not truck or not truck["driver_id"]:
        answer(query["id"], "This truck has no driver set yet. Send /unit first.")
        return True
    prefs = prefs_for(truck)
    action = parts[2] if len(parts) > 2 else ""
    if action == "pct":
        current = prefs["alert_percent"] or truck["fuel_alert_percent"]
        later = [p for p in PERCENTS if p > current]
        execute("update driver_fuel_prefs set alert_percent = %s, updated_at = now() where driver_id = %s",
                (later[0] if later else PERCENTS[0], truck["driver_id"]))
    elif action == "n" and len(parts) > 3 and parts[3] in fuel.NEEDS:
        needs = set(prefs["needs"] or [])
        needs ^= {parts[3]}
        execute("update driver_fuel_prefs set needs = %s, updated_at = now() where driver_id = %s",
                (sorted(needs), truck["driver_id"]))
    elif action == "b" and len(parts) > 3:
        brand = PREF_BRANDS[int(parts[3]) % len(PREF_BRANDS)]
        liked = set(prefs["brands_liked"] or [])
        avoided = set(prefs["brands_avoided"] or [])
        if brand in liked:
            liked.discard(brand)
            avoided.add(brand)
        elif brand in avoided:
            avoided.discard(brand)
        else:
            liked.add(brand)
        execute("update driver_fuel_prefs set brands_liked = %s, brands_avoided = %s, updated_at = now() where driver_id = %s",
                (sorted(liked), sorted(avoided), truck["driver_id"]))
    prefs = prefs_for(truck)
    edit(chat_id, message_id, prefs_text(truck, prefs), reply_markup=prefs_keyboard(truck, prefs))
    answer(query["id"], "Saved.")
    return True


def group_truck(chat_id, message):
    trucks = rows(TRUCK_SQL + " where t.telegram_chat_id = %s and t.status not in ('sold', 'archived') order by t.id", (chat_id,))
    if len(trucks) <= 1:
        return trucks[0] if trucks else None
    sender = (message.get("from") or {}).get("id")
    mine = [t for t in trucks if t["telegram_user_id"] == sender]
    return mine[0] if len(mine) == 1 else None


def handle_command(command, chat_id, message):
    if command not in ("/fuel", "/fuelprefs", "/fuelweek"):
        return False
    truck = group_truck(chat_id, message)
    if not truck:
        send(chat_id, "This group is not connected to one truck. Ask the office for the /truck code, then send /unit.")
        return True
    if command == "/fuelprefs":
        if not truck["driver_id"]:
            send(chat_id, "No driver is set for this truck yet. Send /unit first.")
            return True
        prefs = prefs_for(truck)
        send(chat_id, prefs_text(truck, prefs), reply_markup=prefs_keyboard(truck, prefs))
        return True
    if command == "/fuelweek":
        from . import fuel_report
        fuel_report.send_driver(truck, force=True)
        return True
    if truck["latitude"] is None:
        send(chat_id, "Kaido doesn't have this truck's location yet, so it can't pick a stop.")
        return True
    offer_for(truck, "asked")
    return True
