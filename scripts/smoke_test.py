#!/usr/bin/env python3
"""Smoke-test a deployed Fog Mode HTTP API using only the Python standard library.

Usage: python scripts/smoke_test.py https://<api-id>.execute-api.<region>.amazonaws.com/Prod
The script creates one low-risk 48-hour TTL trip; it does not delete resources.
"""

import json
import sys
import urllib.error
import urllib.request

TIMEOUT_SECONDS = 20


def request_json(base_url, path, method="GET", payload=None):
    url = base_url.rstrip("/") + path
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            raw = response.read().decode("utf-8")
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as error:
        raw = error.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            body = {"raw": raw[:500]}
        return error.code, body


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    if len(sys.argv) != 2 or not sys.argv[1].startswith("https://"):
        print("Usage: python scripts/smoke_test.py https://<api-id>.execute-api.<region>.amazonaws.com/<stage>", file=sys.stderr)
        return 2

    base_url = sys.argv[1].strip().rstrip("/")
    trip_payload = {
        "arr1": 600,
        "dep2": 720,
        "arr_pf": 3,
        "dep_pf": 4,
        "origin": "New Delhi",
        "transfer": "Kanpur Central",
        "dest": "Lucknow",
        "mobility": "normal",
    }

    status, created = request_json(base_url, "/trip", "POST", trip_payload)
    require(status == 201 and isinstance(created.get("trip_id"), str),
            f"POST /trip failed: HTTP {status} {created}")
    trip_id = created["trip_id"]

    status, pinged = request_json(base_url, "/ping", "POST", {
        "trip_id": trip_id, "delay": 0, "vis": 2.0, "pf": 3, "source": "smoke_test",
    })
    require(status == 200 and isinstance(pinged.get("p_miss"), (int, float)),
            f"POST /ping failed: HTTP {status} {pinged}")

    status, fetched = request_json(base_url, f"/trip/{trip_id}")
    require(status == 200 and isinstance(fetched.get("p_miss"), (int, float)),
            f"GET /trip/{{id}} failed: HTTP {status} {fetched}")

    status, replay = request_json(base_url, "/replay", "POST", {"chaos_from": 300})
    require(status == 200 and replay.get("mode") == "simulated_replay"
            and isinstance(replay.get("rows"), list) and replay["rows"],
            f"POST /replay failed: HTTP {status} {replay}")

    status, invalid = request_json(base_url, "/trip", "POST", {})
    require(status == 400, f"Invalid-input check expected HTTP 400, received {status}: {invalid}")

    print(json.dumps({
        "result": "PASS",
        "api_base": base_url,
        "trip_id": trip_id,
        "trip_create_status": 201,
        "ping_status": 200,
        "trip_read_status": 200,
        "replay_status": 200,
        "replay_rows": len(replay["rows"]),
        "invalid_input_status": 400,
        "p_miss": round(float(fetched["p_miss"]), 4),
        "note": "One low-risk smoke-test trip was created and will expire via DynamoDB TTL.",
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
