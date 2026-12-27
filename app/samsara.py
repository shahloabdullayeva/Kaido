import time

import requests

from .config import config

METERS_PER_MILE = 1609.344


class SamsaraError(Exception):
    pass


class SamsaraClient:
    def __init__(self, token, base_url=None, timeout=30):
        if not token:
            raise SamsaraError("No API token configured")
        self.token = token
        self.base_url = (base_url or config.SAMSARA_BASE_URL).rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        })

    def get(self, path, params=None, attempt=1):
        url = f"{self.base_url}{path}"
        try:
            response = self.session.get(url, params=params or {}, timeout=self.timeout)
        except requests.RequestException as err:
            raise SamsaraError(f"Could not reach Samsara: {err}") from err
        if response.status_code == 429 and attempt <= 3:
            wait = int(response.headers.get("Retry-After", "2"))
            time.sleep(min(wait, 10))
            return self.get(path, params, attempt + 1)
        if response.status_code == 401:
            raise SamsaraError("Samsara rejected the token (401). Check the token and its scopes.")
        if response.status_code == 403:
            raise SamsaraError("Token lacks the scope for this data (403). Add the read scopes and try again.")
        if response.status_code >= 500 and attempt <= 3:
            time.sleep(attempt)
            return self.get(path, params, attempt + 1)
        if not response.ok:
            raise SamsaraError(f"Samsara returned {response.status_code}: {response.text[:200]}")
        try:
            return response.json()
        except ValueError as err:
            raise SamsaraError("Samsara returned a response that was not JSON") from err

    def paginate(self, path, params=None, limit_pages=40):
        params = dict(params or {})
        params.setdefault("limit", 512)
        collected = []
        pages = 0
        while pages < limit_pages:
            payload = self.get(path, params)
            collected.extend(payload.get("data") or [])
            pagination = payload.get("pagination") or {}
            if not pagination.get("hasNextPage"):
                break
            params["after"] = pagination.get("endCursor")
            pages += 1
        return collected

    def whoami(self):
        return self.get("/me")

    def vehicles(self):
        return self.paginate("/fleet/vehicles")

    def vehicle_stats(self, types, chunk=4):
        merged = {}
        for start in range(0, len(types), chunk):
            group = types[start:start + chunk]
            for row in self.licensed_stats(group):
                key = str(row.get("id") or "")
                if not key:
                    continue
                merged.setdefault(key, {}).update(row)
        return list(merged.values())

    def licensed_stats(self, group, params=None):
        try:
            return self.paginate("/fleet/vehicles/stats", dict(params or {}, types=",".join(group)))
        except SamsaraError as err:
            if "licenses" not in str(err):
                raise
        found = []
        for single in group:
            try:
                found += self.paginate("/fleet/vehicles/stats", dict(params or {}, types=single))
            except SamsaraError as err:
                if "licenses" not in str(err):
                    raise
        return found

    def stats_feed(self, types, after=None):
        params = {"types": ",".join(types)}
        if after:
            params["after"] = after
        payload = self.get("/fleet/vehicles/stats/feed", params)
        pagination = payload.get("pagination") or {}
        return payload.get("data") or [], pagination.get("endCursor")

    def defects(self, start_time):
        return self.paginate("/defects/stream", {"startTime": start_time, "limit": 200}, limit_pages=10)

    def dvirs(self, start_time):
        return self.paginate("/dvirs/stream", {"startTime": start_time, "limit": 200}, limit_pages=10)


def meters_to_miles(meters):
    if meters is None:
        return None
    return int(round(float(meters) / METERS_PER_MILE))


def lamp_summary(lights):
    if not lights:
        return None, "unknown"
    lit = [name for name, key in (
        ("stop", "stopIsOn"), ("warning", "warningIsOn"),
        ("protect", "protectIsOn"), ("emissions", "emissionsIsOn"),
    ) if lights.get(key)]
    if not lit:
        return None, "low"
    if "stop" in lit:
        return "+".join(lit), "high"
    if "warning" in lit or "protect" in lit:
        return "+".join(lit), "medium"
    return "+".join(lit), "low"


def parse_fault_codes(payload):
    if not payload:
        return []
    faults = []
    j1939 = payload.get("j1939") or {}
    lamp, lamp_severity = lamp_summary(j1939.get("checkEngineLights"))
    for code in j1939.get("diagnosticTroubleCodes") or []:
        spn = code.get("spnId")
        fmi = code.get("fmiId")
        description = " / ".join(part for part in [code.get("spnDescription"), code.get("fmiDescription")] if part)
        faults.append({
            "protocol": "j1939",
            "code_key": f"j1939:{spn}:{fmi}",
            "spn": spn,
            "fmi": fmi,
            "dtc_code": None,
            "description": description or f"SPN {spn} FMI {fmi}",
            "lamp": lamp,
            "severity": lamp_severity,
            "occurrence_count": code.get("occurrenceCount"),
            "raw": code,
        })
    obdii = payload.get("obdii") or {}
    mil_on = bool(obdii.get("checkEngineLightIsOn"))
    buckets = (
        ("confirmedDtcs", "high" if mil_on else "medium"),
        ("pendingDtcs", "low"),
        ("permanentDtcs", "medium"),
    )
    for key, severity in buckets:
        for code in obdii.get(key) or []:
            short = code.get("dtcShortCode") or str(code.get("dtcId") or "unknown")
            faults.append({
                "protocol": "obdii",
                "code_key": f"obdii:{key[:-4]}:{short}",
                "spn": None,
                "fmi": None,
                "dtc_code": short,
                "description": code.get("dtcDescription") or short,
                "lamp": "check engine" if mil_on else None,
                "severity": severity,
                "occurrence_count": None,
                "raw": code,
            })
    return faults


class MultiSamsara:
    def __init__(self, clients):
        self.clients = clients
        self.listed = None
        self.owner = {}

    def vehicles(self):
        if self.listed is None:
            names = set()
            by_vin = {}
            listed = []
            for index, client in enumerate(self.clients):
                vehicles = self.attempt(index, client.vehicles) or []
                fresh = self.gps_times(index, client) if index else {}
                for vehicle in vehicles:
                    vin = (vehicle.get("vin") or "").strip().upper()
                    name = " ".join((vehicle.get("name") or "").lower().split())
                    if index and not vin and name in names:
                        continue
                    if not index and name:
                        names.add(name)
                    if vin and vin in by_vin and by_vin[vin][0] != index:
                        kept_index, kept = by_vin[vin]
                        if fresh.get(str(vehicle.get("id")), "") <= self.gps_time(kept_index, kept):
                            continue
                        listed.remove(kept)
                        self.owner.pop(str(kept.get("id")), None)
                    if vin and (vin not in by_vin or by_vin[vin][0] != index):
                        by_vin[vin] = (index, vehicle)
                    self.owner[str(vehicle.get("id"))] = client
                    listed.append(vehicle)
            self.listed = listed
        return self.listed

    def gps_times(self, index, client):
        if not hasattr(self, "fresh"):
            self.fresh = {}
        if index not in self.fresh:
            rows = self.attempt(index, client.paginate, "/fleet/vehicles/stats", {"types": "gps"}) or []
            self.fresh[index] = {str(r.get("id")): (r.get("gps") or {}).get("time") or "" for r in rows}
        return self.fresh[index]

    def gps_time(self, index, vehicle):
        return self.gps_times(index, self.clients[index]).get(str(vehicle.get("id")), "")

    def attempt(self, index, method, *args, **kwargs):
        try:
            return method(*args, **kwargs)
        except SamsaraError:
            if index == 0:
                raise
            return None

    def whoami(self):
        return self.clients[0].whoami()

    def gather(self, name, *args, **kwargs):
        merged = []
        for index, client in enumerate(self.clients):
            merged.extend(self.attempt(index, getattr(client, name), *args, **kwargs) or [])
        return merged

    def vehicle_stats(self, types, chunk=4):
        self.vehicles()
        return [row for row in self.gather("vehicle_stats", types, chunk) if str(row.get("id")) in self.owner]

    def defects(self, start_time):
        return self.gather("defects", start_time)

    def dvirs(self, start_time):
        return self.gather("dvirs", start_time)

    def paginate(self, path, params=None, limit_pages=40):
        params = dict(params or {})
        key = next((k for k in ("assetIds", "vehicleIds") if params.get(k)), None)
        if not key:
            return self.gather("paginate", path, params, limit_pages)
        self.vehicles()
        ids = params[key] if isinstance(params[key], list) else str(params[key]).split(",")
        merged = []
        for index, client in enumerate(self.clients):
            mine = [i for i in ids if self.owner.get(str(i)) is client]
            if mine:
                part = dict(params, **{key: ",".join(mine)})
                merged.extend(self.attempt(index, client.paginate, path, part, limit_pages) or [])
        return merged

    def get(self, path, params=None):
        merged = None
        for index, client in enumerate(self.clients):
            payload = self.attempt(index, client.get, path, params)
            if payload is None:
                continue
            if merged is None:
                merged = payload
                continue
            data, extra = merged.get("data"), payload.get("data")
            if isinstance(data, list) and isinstance(extra, list):
                data.extend(extra)
            elif isinstance(data, dict) and isinstance(extra, dict):
                for name, value in extra.items():
                    if isinstance(data.get(name), list) and isinstance(value, list):
                        data[name].extend(value)
        return merged
