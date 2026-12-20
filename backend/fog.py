"""Live fog & visibility lookup for Indian Railway stations via Open-Meteo."""

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent / "data"
STATIONS_PATH = DATA_DIR / "stations_india.json"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
CACHE_TTL_SEC = 600  # 10 minutes
_WEATHER_CACHE = {}

WMO_LABELS = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Freezing fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    71: "Slight snow",
    80: "Rain showers",
    95: "Thunderstorm",
}


@lru_cache(maxsize=1)
def load_stations():
    """Load the Pan-India station lookup dictionary keyed by uppercase station code."""
    if not STATIONS_PATH.exists():
        return {}
    with STATIONS_PATH.open(encoding="utf-8") as f:
        return json.load(f)


def resolve_station(query):
    """Resolve a station code or name to (code, metadata) or (None, None)."""
    if not query or not isinstance(query, str):
        return None, None
    stations = load_stations()
    raw = " ".join(query.strip().split())
    if not raw:
        return None, None
    upper = raw.upper()
    if upper in stations:
        return upper, stations[upper]
    low = raw.casefold()
    # Exact name match first
    for code, meta in stations.items():
        if str(meta.get("n", "")).casefold() == low:
            return code, meta
    # Exact city match next
    for code, meta in stations.items():
        if str(meta.get("c", "")).casefold() == low:
            return code, meta
    return None, None


def search_stations(query, limit=20):
    """Search stations by code prefix, name, or city."""
    stations = load_stations()
    q = " ".join(str(query or "").strip().casefold().split())
    if not q:
        defaults = ("NDLS", "CNB", "LKO", "BCT", "MMCT", "HWH", "MAS", "SBC", "PNBE", "AGC", "BSB", "JP")
        return [
            {"code": c, **stations[c]}
            for c in defaults
            if c in stations
        ][:limit]
    exact = []
    prefix = []
    contains = []
    for code, meta in stations.items():
        code_l = code.casefold()
        name_l = str(meta.get("n", "")).casefold()
        city_l = str(meta.get("c", "")).casefold()
        item = {"code": code, **meta}
        if code_l == q:
            exact.append(item)
        elif code_l.startswith(q) or name_l.startswith(q) or city_l.startswith(q):
            prefix.append(item)
        elif q in name_l or q in city_l:
            contains.append(item)
        if len(exact) + len(prefix) >= limit and not contains:
            continue
    return (exact + prefix + contains)[:limit]


def classify_fog(vis_km, weather_code=None):
    """Map visibility (km) and WMO code to a plain-English fog level."""
    if vis_km is None:
        return "unknown"
    if vis_km < 0.2:
        return "dense_fog"
    if vis_km < 1.0 or weather_code in (45, 48):
        return "fog"
    if vis_km < 4.0:
        return "haze"
    return "clear"


def fetch_station_fog(station_query, timeout_sec=5, _now_fn=time.time):
    """Fetch live visibility and fog metadata for a station from Open-Meteo.

    Returns a dict with ``ok: True`` and ``vis_km`` on success, or ``ok: False``
    with an ``error`` message on lookup/network failure.
    """
    code, meta = resolve_station(station_query)
    if not code or not meta:
        return {"ok": False, "error": f"Unknown station: {station_query}"}
    lat, lon = meta.get("lat"), meta.get("lon")
    if lat is None or lon is None:
        return {
            "ok": False,
            "station": code,
            "name": meta.get("n", code),
            "error": f"No coordinates available for station {code}",
        }

    now = _now_fn()
    cached = _WEATHER_CACHE.get(code)
    if cached and (now - cached["fetched_at"]) < CACHE_TTL_SEC:
        return {**cached["data"], "cached": True}

    params = urllib.parse.urlencode({
        "latitude": lat,
        "longitude": lon,
        "current": "visibility,weather_code,temperature_2m,relative_humidity_2m",
        "timezone": "Asia/Kolkata",
    })
    url = f"{OPEN_METEO_URL}?{params}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "FogMode/1.0 (+https://github.com/kunalkumar3008/fog-mode)"
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        logger.warning("Open-Meteo fetch failed for %s: %s", code, exc)
        return {
            "ok": False,
            "station": code,
            "name": meta.get("n", code),
            "error": "Live weather feed temporarily unavailable",
        }

    cur = payload.get("current") or {}
    vis_m = cur.get("visibility")
    vis_km = round(float(vis_m) / 1000.0, 2) if vis_m is not None else None
    wcode = cur.get("weather_code")
    wcode_int = int(wcode) if wcode is not None else None

    result = {
        "ok": True,
        "station": code,
        "name": meta.get("n", code),
        "city": meta.get("c", meta.get("n", code)),
        "lat": lat,
        "lon": lon,
        "vis_km": vis_km,
        "visibility_m": float(vis_m) if vis_m is not None else None,
        "weather_code": wcode_int,
        "condition": WMO_LABELS.get(wcode_int, f"WMO {wcode_int}" if wcode_int is not None else "Unknown"),
        "fog_level": classify_fog(vis_km, wcode_int),
        "temp_c": cur.get("temperature_2m"),
        "humidity_pct": cur.get("relative_humidity_2m"),
        "observed_at": cur.get("time"),
        "source": "open-meteo",
        "cached": False,
    }
    _WEATHER_CACHE[code] = {"fetched_at": now, "data": result}
    return result
