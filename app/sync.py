import json
import re
from datetime import datetime, timedelta, timezone

from . import pti
from .db import execute, insert, one, rows
from .logs import get
from .samsara import MultiSamsara, SamsaraClient, SamsaraError, meters_to_miles, parse_fault_codes
from .security import decrypt, encrypt

STAT_TYPES = ["obdOdometerMeters", "gpsOdometerMeters", "faultCodes", "engineStates", "gps", "fuelPercents",
              "batteryMilliVolts", "engineCoolantTemperatureMilliC", "engineOilPressureKPa", "defLevelMilliPercent",
              "engineRpm", "tirePressure"]
HEALTH_KEYS = ["engineState", "batteryMilliVolts", "engineCoolantTemperatureMilliC", "engineOilPressureKPa",
               "defLevelMilliPercent", "engineRpm", "tirePressure"]

UNIT_PATTERN = re.compile(r"#\s*(\d+[A-Za-z]?)")
NAME_PREFIXES = re.compile(r"^[\s.:#-]*(bmg|llap|unit|truck|who)\b[\s.:#-]*", re.I)
COMPANY_PREFIX = re.compile(r"^[\s.:#-]*[a-z]+(\s+[a-z]+)?\s+(inc|llc|corp|co)\b\.?", re.I)
PAY_PATTERN = re.compile(r"\b\d+(\.\d+)?\s*(cpm|c/m|cents?|%)", re.I)
PAREN_PATTERN = re.compile(r"\([^)]*\)|\[[^\]]*\]")
SERIAL_PATTERN = re.compile(r"^[A-Z0-9]{3,}(-[A-Z0-9]{2,}){1,}$")
HONORIFICS = {"aka", "\u0430\u043a\u0430", "opa", "jr", "sr"}
NOT_NAMES = {
    "inactive", "spare", "shop", "sold", "available", "unassigned", "rental",
    "rented", "empty", "none", "new", "old", "trailer", "truck", "unit", "test",
    "oo", "o", "cd", "c", "d", "team", "solo", "driver",
    "tempo", "temp", "not working", "broken", "down",
}


def _name_words(part):
    part = re.sub(r"[^A-Za-z\u0400-\u04ff' .-]", " ", part)
    part = re.sub(r"\s+", " ", part).strip(" .-'")
    words = []
    for word in part.split():
        bare = word.strip(".-'").lower()
        if not bare or bare in HONORIFICS or bare in NOT_NAMES:
            continue
        if len(bare) < 2 and not words:
            continue
        words.append(word.strip(".-'"))
    return words


def driver_names(vehicle_name):
    if not vehicle_name:
        return []
    text = PAREN_PATTERN.sub(" ", vehicle_name)
    text = PAY_PATTERN.sub(" ", text)
    text = UNIT_PATTERN.sub(" ", text)
    for _ in range(3):
        stripped = COMPANY_PREFIX.sub("", NAME_PREFIXES.sub("", text))
        if stripped == text:
            break
        text = stripped
    if SERIAL_PATTERN.match(text.strip().upper()):
        return []
    text = re.sub(r"\bO\s*/\s*O\b", " ", text, flags=re.I)
    text = re.sub(r"[&/]| and ", "|", text)
    found = []
    for part in text.split("|"):
        words = _name_words(part)
        if not words:
            continue
        if len(words) == 1 and len(words[0]) < 3:
            continue
        pretty = " ".join(w if (w[:1].isupper() and not w.isupper()) else w.title() for w in words)
        if pretty.lower() in NOT_NAMES:
            continue
        found.append(pretty)
    return found


def name_words(name):
    return set(re.findall(r"[a-z]+", (name or "").lower()))


def fuller_driver(company_id, name):
    wanted = name_words(name)
    if not wanted:
        return None
    found = [driver for driver in rows(
        """select d.id, d.name, exists (select 1 from driver_links l where l.driver_id = d.id) as linked
           from drivers d where d.company_id = %s""",
        (company_id,),
    ) if wanted <= name_words(driver["name"])]
    linked = [driver for driver in found if driver["linked"]]
    if len(linked) == 1:
        return linked[0]
    return found[0] if len(found) == 1 else None


def import_drivers(company_id):
    links = rows(
        """select v.external_name, v.truck_id, t.driver_id, t.driver_from_name, d.name as driver_name
           from vehicle_links v join trucks t on t.id = v.truck_id
           left join drivers d on d.id = t.driver_id
           where v.company_id = %s and v.truck_id is not null""",
        (company_id,),
    )
    created = 0
    assigned = 0
    for link in links:
        names = driver_names(link["external_name"])
        if not names:
            continue
        primary = None
        for name in names:
            existing = one(
                "select id from drivers where company_id = %s and lower(name) = lower(%s)",
                (company_id, name),
            ) or fuller_driver(company_id, name)
            if existing:
                driver_id = existing["id"]
            else:
                driver = insert(
                    """insert into drivers (company_id, name, status, notes)
                       values (%s, %s, 'active', %s) returning id""",
                    (company_id, name, f"Imported from the Samsara vehicle name: {link['external_name']}"),
                )
                driver_id = driver["id"]
                created += 1
            if primary is None:
                primary = driver_id
        named_now = link["driver_from_name"] and (link["driver_name"] or "").lower() not in {n.lower() for n in names}
        if primary and (not link["driver_id"] or named_now):
            execute("update trucks set driver_id = %s, driver_from_name = true, driver_source = 'samsara', updated_at = now() where id = %s",
                    (primary, link["truck_id"]))
            assigned += 1
    return {"created": created, "assigned": assigned}


LEAD_UNIT = re.compile(r"^\s*([0-9]+[A-Za-z]?)(?=[\s(\[]|$)")


def carrier_from_name(name):
    match = re.search(r"[(\[]\s*([^)\]]+?)\s*[)\]]", name or "")
    return match.group(1).strip() if match else None


def unit_from_name(name):
    if not name:
        return None
    match = UNIT_PATTERN.search(name)
    if match:
        return match.group(1).upper()
    lead = LEAD_UNIT.match(name)
    if lead:
        return lead.group(1).upper()
    bare = name.strip()
    return bare[:40] if bare else None


def get_integration(company_id):
    return one("select * from integrations where company_id = %s and provider = 'samsara' order by account = '' desc, id limit 1",
               (company_id,))


def client_for(company_id):
    integration = get_integration(company_id)
    if not integration or not integration["credential"]:
        raise SamsaraError("Samsara is not connected for this company.")
    tokens = [decrypt(r["credential"]) for r in rows(
        """select credential from integrations where company_id = %s and provider = 'samsara' and credential is not null
           order by account = '' desc, id""", (company_id,))]
    if len(tokens) == 1:
        return SamsaraClient(tokens[0]), integration
    return MultiSamsara([SamsaraClient(token) for token in tokens]), integration


def connect(company_id, token, user_id):
    client = SamsaraClient(token)
    try:
        identity = client.whoami()
    except SamsaraError:
        identity = {}
        client.get("/fleet/vehicles", {"limit": 1})
    insert(
        """insert into integrations (company_id, provider, credential, status, created_by, updated_at)
           values (%s, 'samsara', %s, 'connected', %s, now())
           on conflict (company_id, provider, account) do update
             set credential = excluded.credential, status = 'connected', last_error = null, updated_at = now()
           returning id""",
        (company_id, encrypt(token), user_id),
    )
    return identity


def disconnect(company_id):
    execute(
        """update integrations set credential = null, status = 'disconnected', sync_cursor = null, updated_at = now()
           where company_id = %s and provider = 'samsara'""",
        (company_id,),
    )


def link_vehicles(company_id, client):
    vehicles = client.vehicles()
    seen = 0
    for vehicle in vehicles:
        external_id = str(vehicle.get("id") or "")
        if not external_id:
            continue
        seen += 1
        vin = (vehicle.get("vin") or "").strip() or None
        name = (vehicle.get("name") or "").strip() or None
        existing = one(
            "select * from vehicle_links where company_id = %s and provider = 'samsara' and external_id = %s",
            (company_id, external_id),
        )
        truck_id = existing["truck_id"] if existing else None
        if existing and existing.get("ignored"):
            continue
        if truck_id is None:
            match = None
            if vin:
                match = one(
                    "select id from trucks where company_id = %s and upper(vin) = upper(%s) limit 1",
                    (company_id, vin),
                )
            if not match and name:
                unit = unit_from_name(name)
                same = "(vin is null or %s::text is null or upper(vin) = upper(%s))"
                if unit:
                    match = one(
                        f"select id from trucks where company_id = %s and lower(unit_number) = lower(%s) and {same} limit 1",
                        (company_id, unit, vin, vin),
                    )
                if not match:
                    match = one(
                        f"select id from trucks where company_id = %s and lower(unit_number) = lower(%s) and {same} limit 1",
                        (company_id, name, vin, vin),
                    )
            truck_id = match["id"] if match else None
        insert(
            """insert into vehicle_links (company_id, truck_id, provider, external_id, external_name, external_vin, last_seen_at)
               values (%s, %s, 'samsara', %s, %s, %s, now())
               on conflict (company_id, provider, external_id) do update
                 set external_name = excluded.external_name, external_vin = excluded.external_vin,
                     last_seen_at = now(),
                     truck_id = coalesce(vehicle_links.truck_id, excluded.truck_id)
               returning id""",
            (company_id, truck_id, external_id, name, vin),
        )
    return seen


def import_vehicles(company_id, user_id):
    client, _integration = client_for(company_id)
    link_vehicles(company_id, client)
    pending = rows(
        """select * from vehicle_links where company_id = %s and provider = 'samsara' and truck_id is null""",
        (company_id,),
    )
    vehicles = {str(v.get("id")): v for v in client.vehicles()}
    created = 0
    skipped = 0
    for link in pending:
        vehicle = vehicles.get(link["external_id"], {})
        unit = unit_from_name(link["external_name"]) or link["external_id"]
        clash = one(
            "select id from trucks where company_id = %s and lower(unit_number) = lower(%s)",
            (company_id, unit),
        )
        if clash:
            execute("update vehicle_links set truck_id = %s where id = %s", (clash["id"], link["id"]))
            skipped += 1
            continue
        year = vehicle.get("year")
        try:
            year = int(year) if year else None
        except (TypeError, ValueError):
            year = None
        truck = insert(
            """insert into trucks (company_id, unit_number, vin, make, model, year, status, notes, carrier_group)
               values (%s, %s, %s, %s, %s, %s, 'active', %s, %s) returning id""",
            (
                company_id, unit, (vehicle.get("vin") or link["external_vin"] or None),
                (vehicle.get("make") or "").title() or None,
                (vehicle.get("model") or "").title() or None,
                year, f"Imported from Samsara as {link['external_name']}", carrier_from_name(link["external_name"]),
            ),
        )
        execute("update vehicle_links set truck_id = %s where id = %s", (truck["id"], link["id"]))
        created += 1
    return {"created": created, "matched": skipped}


def record_odometer(company_id, truck, miles, read_at):
    if miles is None or miles <= 0:
        return 0
    latest = one(
        "select miles from odometer_readings where truck_id = %s order by read_at desc limit 1",
        (truck["id"],),
    )
    if latest and latest["miles"] == miles:
        return 0
    execute(
        "insert into odometer_readings (company_id, truck_id, miles, read_at, source) values (%s, %s, %s, coalesce(%s, now()), 'telematics')",
        (company_id, truck["id"], miles, read_at),
    )
    if miles >= (truck["odometer"] or 0):
        execute("update trucks set odometer = %s, odometer_at = coalesce(%s, now()), updated_at = now() where id = %s",
                (miles, read_at, truck["id"]))
    return 1


def record_position(truck, gps):
    if not isinstance(gps, dict):
        return 0
    latitude = gps.get("latitude")
    longitude = gps.get("longitude")
    if latitude is None or longitude is None:
        return 0
    reverse = gps.get("reverseGeo") or {}
    heading = gps.get("headingDegrees")
    speed = gps.get("speedMilesPerHour")
    execute(
        """update trucks set latitude = %s, longitude = %s, location = %s, heading = %s, speed_mph = %s,
             located_at = coalesce(%s, now()), location_source = 'samsara', updated_at = now()
           where id = %s and (located_at is null or located_at <= coalesce(%s::timestamptz, now()))""",
        (latitude, longitude, reverse.get("formattedLocation"),
         int(heading) if heading is not None else None, speed, gps.get("time"), truck["id"], gps.get("time")),
    )
    return 1


def record_fuel(truck, block):
    if not isinstance(block, dict) or block.get("value") is None:
        return 0
    execute("update trucks set fuel_percent = %s, fuel_percent_at = coalesce(%s, now()) where id = %s",
            (block["value"], block.get("time"), truck["id"]))
    return 1


def record_health(truck, stat):
    health = {key: stat[key] for key in HEALTH_KEYS if isinstance(stat.get(key), dict)}
    execute("update trucks set health = %s, health_at = now() where id = %s", (json.dumps(health), truck["id"]))
    record_engine(truck["id"], health.get("engineState"))


def record_engine(truck_id, block):
    if not isinstance(block, dict) or not block.get("value") or not block.get("time"):
        return
    state, at = block["value"], block["time"]
    current = one("select * from engine_sessions where truck_id = %s and ended_at is null", (truck_id,))
    if current and current["state"] == state:
        return
    if current:
        execute("update engine_sessions set ended_at = greatest(started_at, %s::timestamptz) where id = %s", (at, current["id"]))
        if one("select 1 from engine_sessions where truck_id = %s and started_at >= %s::timestamptz", (truck_id, at)):
            at = one("select ended_at from engine_sessions where id = %s", (current["id"],))["ended_at"]
    execute(
        """insert into engine_sessions (company_id, truck_id, driver_id, state, started_at, latitude, longitude, location)
           select company_id, id, driver_id, %s, %s, latitude, longitude, location from trucks where id = %s""",
        (state, at, truck_id),
    )


def record_track(company_id, truck_id):
    execute(
        """insert into truck_positions (company_id, truck_id, latitude, longitude, heading, speed_mph, odometer,
             fuel_percent, recorded_at)
           select company_id, id, latitude, longitude, heading, speed_mph, odometer, fuel_percent, located_at
           from trucks where id = %s and latitude is not null and located_at is not null
           on conflict (truck_id, recorded_at) do nothing""",
        (truck_id,),
    )


def sync_faults(company_id, truck, faults):
    opened = 0
    current_keys = {fault["code_key"] for fault in faults}
    open_events = rows(
        "select * from fault_events where truck_id = %s and cleared_at is null and source = 'samsara'",
        (truck["id"],),
    )
    open_by_key = {event["code_key"]: event for event in open_events}
    for fault in faults:
        existing = open_by_key.get(fault["code_key"])
        if existing:
            execute(
                """update fault_events set last_seen_at = now(), occurrence_count = coalesce(%s, occurrence_count),
                     severity = %s, lamp = %s, description = coalesce(%s, description), raw = %s
                   where id = %s""",
                (fault["occurrence_count"], fault["severity"], fault["lamp"], fault["description"],
                 json.dumps(fault["raw"]), existing["id"]),
            )
            continue
        insert(
            """insert into fault_events (company_id, truck_id, source, protocol, code_key, spn, fmi, dtc_code,
                 description, lamp, severity, occurrence_count, raw)
               values (%s, %s, 'samsara', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id""",
            (
                company_id, truck["id"], fault["protocol"], fault["code_key"], fault["spn"], fault["fmi"],
                fault["dtc_code"], fault["description"], fault["lamp"], fault["severity"],
                fault["occurrence_count"], json.dumps(fault["raw"]),
            ),
        )
        opened += 1
    cleared = 0
    for key, event in open_by_key.items():
        if key not in current_keys:
            execute("update fault_events set cleared_at = now() where id = %s", (event["id"],))
            cleared += 1
    return opened, cleared


DVIR_DAYS = 14


def sync_defects(company_id, client):
    start = (datetime.now(timezone.utc) - timedelta(days=DVIR_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        defects = client.defects(start)
        dvirs = client.dvirs(start)
    except SamsaraError:
        return None
    by_dvir = {}
    for defect in defects:
        by_dvir.setdefault(str(defect.get("dvirId") or ""), []).append(defect)
    for dvir in dvirs:
        vehicle = dvir.get("vehicle") or {}
        link = one(
            "select truck_id from vehicle_links where company_id = %s and external_id = %s",
            (company_id, str(vehicle.get("id") or "")),
        )
        if not link or not link["truck_id"] or not dvir.get("id"):
            continue
        row = pti.store_samsara(company_id, link["truck_id"], dvir, by_dvir.get(str(dvir["id"]), []))
        if row and row["inserted"]:
            pti.alert(row["id"])
    seen = 0
    for defect in defects:
        external_id = str(defect.get("id") or "")
        if not external_id:
            continue
        vehicle = defect.get("vehicle") or defect.get("asset") or {}
        link = one(
            "select truck_id from vehicle_links where company_id = %s and external_id = %s",
            (company_id, str(vehicle.get("id") or "")),
        )
        insert(
            """insert into dvir_defects (company_id, truck_id, external_id, defect_type, comment, reported_by,
                 is_resolved, reported_at, resolved_at, raw)
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               on conflict (company_id, external_id) do update
                 set is_resolved = excluded.is_resolved, resolved_at = excluded.resolved_at,
                     comment = excluded.comment, raw = excluded.raw
               returning id""",
            (
                company_id, link["truck_id"] if link else None, external_id,
                (defect.get("defectType") or defect.get("type")),
                defect.get("comment"),
                ((defect.get("reportedBy") or {}).get("name") if isinstance(defect.get("reportedBy"), dict) else None),
                bool(defect.get("isResolved")),
                defect.get("createdAtTime") or defect.get("reportedAtTime"),
                defect.get("resolvedAtTime"),
                json.dumps(defect),
            ),
        )
        seen += 1
    return seen


def sync_company(company_id):
    run = insert(
        "insert into sync_runs (company_id, provider) values (%s, 'samsara') returning *",
        (company_id,),
    )
    counters = {"vehicles": 0, "odometer": 0, "positions": 0, "faults_opened": 0, "faults_cleared": 0, "defects": 0, "unlinked": 0}
    try:
        client, _integration = client_for(company_id)
        counters["vehicles"] = link_vehicles(company_id, client)
        counters["drivers"] = import_drivers(company_id)["assigned"]
        stats = client.vehicle_stats(STAT_TYPES)
        for stat in stats:
            external_id = str(stat.get("id") or "")
            link = one(
                """select v.truck_id, t.* from vehicle_links v
                   left join trucks t on t.id = v.truck_id
                   where v.company_id = %s and v.external_id = %s""",
                (company_id, external_id),
            )
            if not link or not link["truck_id"]:
                counters["unlinked"] += 1
                continue
            truck = {"id": link["truck_id"], "odometer": link["odometer"]}
            odometer_block = stat.get("obdOdometerMeters") or stat.get("gpsOdometerMeters") or {}
            miles = meters_to_miles(odometer_block.get("value"))
            counters["odometer"] += record_odometer(company_id, truck, miles, odometer_block.get("time"))
            counters["positions"] += record_position(truck, stat.get("gps"))
            counters["fuel"] = counters.get("fuel", 0) + record_fuel(truck, stat.get("fuelPercent") or stat.get("fuelPercents"))
            record_track(company_id, truck["id"])
            record_health(truck, stat)
            faults = parse_fault_codes(stat.get("faultCodes"))
            opened, cleared = sync_faults(company_id, truck, faults)
            counters["faults_opened"] += opened
            counters["faults_cleared"] += cleared
        defects = sync_defects(company_id, client)
        counters["defects"] = defects if defects is not None else 0
        counters["dvir_available"] = defects is not None
        execute(
            """update integrations set status = 'connected', last_sync_at = now(), last_error = null, updated_at = now()
               where company_id = %s and provider = 'samsara'""",
            (company_id,),
        )
        execute(
            """update sync_runs set finished_at = now(), status = 'ok', vehicles_seen = %s, odometer_rows = %s,
                 faults_opened = %s, faults_cleared = %s, defects_seen = %s
               where id = %s""",
            (counters["vehicles"], counters["odometer"], counters["faults_opened"],
             counters["faults_cleared"], counters["defects"], run["id"]),
        )
        counters["status"] = "ok"
        return counters
    except Exception as err:
        message = str(err)[:500]
        get("sync").warning("Samsara sync failed for company %s: %s", company_id, message,
                            exc_info=not isinstance(err, SamsaraError))
        execute(
            """update integrations set status = 'error', last_error = %s, updated_at = now()
               where company_id = %s and provider = 'samsara'""",
            (message, company_id),
        )
        execute("update sync_runs set finished_at = now(), status = 'error', error = %s where id = %s",
                (message, run["id"]))
        counters["status"] = "error"
        counters["error"] = message
        return counters


def sync_all():
    results = {}
    targets = rows(
        """select c.id, c.name from companies c
           join integrations i on i.company_id = c.id and i.provider = 'samsara'
           where c.status = 'active' and i.credential is not null""",
    )
    for company in targets:
        results[company["name"]] = sync_company(company["id"])
    return results
