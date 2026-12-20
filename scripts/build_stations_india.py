#!/usr/bin/env python3
"""Merge Pan-India railway station lists into compact backend and frontend JSON."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIST_PATH = ROOT / "data_raw" / "stations_list" / "railwayStationsList.json"
GEO_PATH = ROOT / "data_raw" / "datameet_railways" / "stations.json"
BACKEND_OUT = ROOT / "backend" / "data" / "stations_india.json"
FRONTEND_OUT = ROOT / "frontend" / "stations_india.json"


def _valid_coord(lon, lat):
    try:
        lon_f, lat_f = float(lon), float(lat)
    except (TypeError, ValueError):
        return False
    # Bounding box covering India and neighboring border stations
    return 67.0 <= lon_f <= 98.0 and 6.0 <= lat_f <= 38.0


def build():
    geo_by_code = {}
    if GEO_PATH.exists():
        with GEO_PATH.open(encoding="utf-8") as f:
            dm = json.load(f)
        for feat in dm.get("features", []):
            props = feat.get("properties") or {}
            geom = feat.get("geometry") or {}
            code = str(props.get("code") or "").strip().upper()
            coords = geom.get("coordinates")
            if not code:
                continue
            lat, lon = None, None
            if isinstance(coords, list) and len(coords) >= 2 and _valid_coord(coords[0], coords[1]):
                lon = round(float(coords[0]), 4)
                lat = round(float(coords[1]), 4)
            geo_by_code[code] = {
                "name": str(props.get("name") or "").strip().title(),
                "state": props.get("state") or None,
                "zone": props.get("zone") or None,
                "lat": lat,
                "lon": lon,
            }

    stations = {}
    if LIST_PATH.exists():
        with LIST_PATH.open(encoding="utf-8") as f:
            raw_list = json.load(f).get("stations", [])
        for row in raw_list:
            code = str(row.get("stnCode") or "").strip().upper()
            if not code:
                continue
            name = str(row.get("stnName") or "").strip()
            city = str(row.get("stnCity") or "").strip()
            geo = geo_by_code.get(code, {})
            entry = {
                "n": name or geo.get("name") or code,
                "c": city or name or code,
            }
            if geo.get("lat") is not None and geo.get("lon") is not None:
                entry["lat"] = geo["lat"]
                entry["lon"] = geo["lon"]
            if geo.get("state"):
                entry["s"] = geo["state"]
            if geo.get("zone"):
                entry["z"] = geo["zone"]
            stations[code] = entry

    # Include any datameet stations missing from the newer list
    for code, geo in geo_by_code.items():
        if code not in stations:
            entry = {"n": geo["name"] or code, "c": geo["name"] or code}
            if geo.get("lat") is not None and geo.get("lon") is not None:
                entry["lat"] = geo["lat"]
                entry["lon"] = geo["lon"]
            if geo.get("state"):
                entry["s"] = geo["state"]
            if geo.get("zone"):
                entry["z"] = geo["zone"]
            stations[code] = entry

    with_coords = sum(1 for v in stations.values() if "lat" in v and "lon" in v)

    BACKEND_OUT.parent.mkdir(parents=True, exist_ok=True)
    with BACKEND_OUT.open("w", encoding="utf-8") as f:
        json.dump(stations, f, separators=(",", ":"), ensure_ascii=False, sort_keys=True)

    # Compact frontend array: [code, name, city, lat_or_null, lon_or_null]
    fe_rows = [
        [code, v["n"], v["c"], v.get("lat"), v.get("lon")]
        for code, v in sorted(stations.items())
    ]
    FRONTEND_OUT.parent.mkdir(parents=True, exist_ok=True)
    with FRONTEND_OUT.open("w", encoding="utf-8") as f:
        json.dump(fe_rows, f, separators=(",", ":"), ensure_ascii=False)

    print(
        f"Built stations_india.json: {len(stations)} stations "
        f"({with_coords} with coordinates)"
    )
    print(f"  backend:  {BACKEND_OUT.stat().st_size / 1024:.1f} KB")
    print(f"  frontend: {FRONTEND_OUT.stat().st_size / 1024:.1f} KB")


if __name__ == "__main__":
    build()
