"""AWS Lambda HTTP API handler for Fog Mode."""

import base64
import binascii
import hashlib
import json
import logging
import math
import os
import random
from pathlib import Path
import time
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from risk import calibrated_risk_kwargs, d2_prior_quantiles_for_departure, feed_health, p_miss, pan_india_station_prior, pan_india_station_tod_prior
from states import THRESHOLDS, next_state
from backup import rank_backups
from sim import simulate, load
from fog import fetch_station_fog, search_stations, resolve_station


logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

ddb = boto3.resource("dynamodb")
TRIPS = ddb.Table(os.environ.get("TRIPS", "FogTrips"))
PINGS = ddb.Table(os.environ.get("PINGS", "FogPings"))
sns = boto3.client("sns")
TOPIC = os.environ.get("TOPIC")
ALERTS_ENABLED = os.environ.get("ENABLE_ALERTS", "false").strip().lower() == "true"
IST = timezone(timedelta(hours=5, minutes=30))
CORR = load("corridor.json")
MAX_BODY_BYTES = 16 * 1024
MAX_DELAY_MINUTES = 7 * 24 * 60


def _log_event(event_type, **fields):
    """Emit structured JSON logs for CloudWatch Logs Insights."""
    logger.info(json.dumps({"event": event_type, **fields}, default=str))


def _enc(value):
    return float(value) if isinstance(value, Decimal) else str(value)


def clean(value):
    """Convert DynamoDB Decimal values into ordinary JSON numbers."""
    return json.loads(json.dumps(value, default=_enc))


def dec(value):
    """Convert JSON floating-point values into DynamoDB-safe Decimals."""
    return json.loads(json.dumps(value), parse_float=Decimal)


def resp(code, body):
    return {
        "statusCode": code,
        "headers": {
            "Content-Type": "application/json",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
        },
        "body": json.dumps(body, default=_enc),
    }


def now_min():
    current = datetime.now(IST)
    return current.hour * 60 + current.minute


def clock(minutes):
    minutes = int(minutes) % (24 * 60)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _finite_number(value):
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, Decimal):
        return value.is_finite()
    return isinstance(value, float) and math.isfinite(value)


def _whole_number(value):
    if not _finite_number(value):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, Decimal):
        return value == value.to_integral_value()
    return value.is_integer()


def _read_body(event):
    raw = event.get("body")
    if raw in (None, ""):
        return {}
    if not isinstance(raw, str):
        raise ValueError("Request body must be a UTF-8 JSON string")
    if len(raw) > ((MAX_BODY_BYTES + 2) // 3) * 4 + 8:
        raise ValueError("Request body exceeds the 16 KB limit")
    if event.get("isBase64Encoded"):
        try:
            raw = base64.b64decode(raw, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, TypeError):
            raise ValueError("Request body must be valid base64-encoded UTF-8")
    if len(raw.encode("utf-8")) > MAX_BODY_BYTES:
        raise ValueError("Request body exceeds the 16 KB limit")
    try:
        body = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        raise ValueError("Request body must contain valid JSON")
    if not isinstance(body, dict):
        raise ValueError("Request body must be a JSON object")
    return body


def notify(trip, state, result, backups, alert_id=None):
    """Publish an at-least-once upward-transition SNS alert when enabled.

    Includes ``alert_id`` for operator/client deduplication. Returns one of:
    ``"sent"``, ``"disabled"``, or ``"failed"``.
    """
    if not ALERTS_ENABLED or not TOPIC:
        return "disabled"
    best = backups[0] if backups else None
    message = (
        f"Fog Mode: connection at {trip.get('transfer', '?')} is "
        f"{state.replace('_', ' ')} (P(miss) {result['p_miss']:.0%})."
    )
    if best:
        message += (
            f" Best backup: {best['train']} departs {clock(best['dep'])} "
            f"({best['p_make']:.0%} chance to make it)."
        )
    if alert_id:
        message += f" [alert_id={alert_id}]"
    try:
        sns.publish(TopicArn=TOPIC, Subject=f"Fog Mode alert: {state}", Message=message)
        _log_event("alert_sent", trip_id=trip.get("trip_id"), state=state, alert_id=alert_id)
        return "sent"
    except Exception:
        logger.exception("SNS publish failed for trip %s", trip.get("trip_id"))
        _log_event("alert_failed", trip_id=trip.get("trip_id"), state=state, alert_id=alert_id)
        return "failed"


def _ack_pending_alert(trip_id, alert_id, cleared, last_eval=None):
    """Conditionally acknowledge the exact pending_alert_id being delivered.

    If a concurrent escalation replaced ``pending_alert_id`` while publishing
    was in flight, ConditionalCheckFailedException is caught and the newer
    pending alert is left untouched.
    """
    expr = "SET pending_alert=:p"
    values = {":p": bool(not cleared)}
    if last_eval is not None:
        expr += ", last_eval=:e"
        values[":e"] = last_eval
    if cleared:
        expr += " REMOVE pending_alert_state, pending_alert_id, pending_alert_created_at_ms"
    kwargs = {
        "Key": {"trip_id": trip_id},
        "UpdateExpression": expr,
        "ExpressionAttributeValues": dec(values),
    }
    if alert_id is not None:
        kwargs["ConditionExpression"] = Attr("pending_alert_id").eq(alert_id)
    try:
        TRIPS.update_item(**kwargs)
        return True
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
        _log_event("stale_alert_ack_ignored", trip_id=trip_id, alert_id=alert_id)
        return False


def supports_sample_corridor(trip, corridor=CORR):
    aliases = corridor.get("supported_route", {})
    for field in ("origin", "transfer", "dest"):
        supplied = " ".join(str(trip.get(field, "")).casefold().split())
        accepted = {" ".join(str(value).casefold().split()) for value in aliases.get(field, [])}
        if not supplied or supplied not in accepted:
            return False
    return True



_CODE_ALIASES = {"MMCT": "BCT", "PRYJ": "ALD", "DDU": "MGS", "VGLJ": "JHS", "CSMT": "CSTM", "BSBS": "MUV"}
_PAN_INDIA_BACKUPS = None


def _load_pan_india_backups():
    global _PAN_INDIA_BACKUPS
    if _PAN_INDIA_BACKUPS is not None:
        return _PAN_INDIA_BACKUPS
    p = Path(__file__).resolve().parent / "data" / "pan_india_backups.json"
    if not p.exists():
        _PAN_INDIA_BACKUPS = {}
        return _PAN_INDIA_BACKUPS
    try:
        _PAN_INDIA_BACKUPS = json.loads(p.read_text(encoding="utf-8")).get("pairs") or {}
    except (OSError, ValueError):
        _PAN_INDIA_BACKUPS = {}
    return _PAN_INDIA_BACKUPS


def _pan_india_corridor_for_trip(trip):
    tx_code, _ = resolve_station(trip.get("transfer"))
    dst_code, _ = resolve_station(trip.get("dest"))
    if not tx_code or not dst_code:
        return None, None
    pairs = _load_pan_india_backups()
    tx_cands = [tx_code, _CODE_ALIASES.get(tx_code)]
    dst_cands = [dst_code, _CODE_ALIASES.get(dst_code)]
    for t in tx_cands:
        if not t:
            continue
        for d in dst_cands:
            if not d:
                continue
            key = f"{t}-{d}"
            rows = pairs.get(key)
            if rows:
                default_dep_pf = int(trip.get("dep_pf") if trip.get("dep_pf") is not None else 4)
                backups = [
                    {
                        "train": r[0],
                        "dep": int(r[1]),
                        "arr": int(r[2]),
                        "dep_pf": default_dep_pf,
                        **({"dur": int(r[3])} if len(r) > 3 and r[3] is not None else {}),
                    }
                    for r in rows
                ]
                return {"walk": CORR.get("walk", {}), "backups": backups}, key
    return None, f"{tx_code}-{dst_code}"


def supports_cnb_departure_prior(trip, corridor=CORR):
    """Apply the calibrated leg-2 prior only to trips transferring at CNB."""
    supplied = " ".join(str(trip.get("transfer", "")).casefold().split())
    accepted = {
        " ".join(str(value).casefold().split())
        for value in corridor.get("supported_route", {}).get("transfer", [])
    }
    return bool(supplied and supplied in accepted)


def _observation_rng(trip_id, ping):
    marker = (
        ping.get("obs_ts_ms", ""),
        ping.get("observed_at", ""),
        ping.get("obs_min", ""),
    )
    seed_material = f"{trip_id}:{marker}".encode("utf-8")
    seed = int.from_bytes(hashlib.sha256(seed_material).digest()[:8], "big")
    return random.Random(seed)


def _is_expired(record, now_epoch=None):
    ttl = record.get("ttl")
    if ttl is None:
        return False
    current = int(time.time()) if now_epoch is None else now_epoch
    try:
        return int(ttl) <= current
    except (TypeError, ValueError, OverflowError):
        return True


def _extract_trip_id(path):
    if not isinstance(path, str):
        return None
    stripped = path.strip("/")
    parts = stripped.split("/")
    if len(parts) != 2 or parts[0] != "trip":
        return None
    trip_id = parts[1]
    if not (1 <= len(trip_id) <= 64):
        return None
    return trip_id


def evaluate(trip_id):
    if not isinstance(trip_id, str) or not (1 <= len(trip_id) <= 64):
        return None

    item = TRIPS.get_item(Key={"trip_id": trip_id}, ConsistentRead=True).get("Item")
    if not item or _is_expired(item):
        return None

    query = PINGS.query(
        KeyConditionExpression=Key("trip_id").eq(trip_id),
        ScanIndexForward=False,
        Limit=1,
        ConsistentRead=True,
    )
    if not query.get("Items"):
        return None

    trip, ping = clean(item), clean(query["Items"][0])
    if _is_expired(ping):
        return None

    if "obs_ts_ms" in ping:
        stale = max(0.0, (time.time() * 1000 - ping["obs_ts_ms"]) / 60000.0)
    else:
        stale = float((now_min() - ping["obs_min"]) % (24 * 60))

    health = feed_health(stale)
    platform = ping.get("pf") if ping.get("pf") is not None else trip["arr_pf"]
    mobility = trip.get("mobility", "normal")
    allow_overnight = bool(trip.get("allow_overnight", False))
    transfer_median = CORR["walk"].get(f'{platform}-{trip["dep_pf"]}', 10)
    eval_now = now_min()

    rng = _observation_rng(trip_id, ping)
    tx_code, _tx_meta = resolve_station(trip.get("transfer"))
    if supports_cnb_departure_prior(trip):
        d2_quantiles = d2_prior_quantiles_for_departure(trip["dep2"])
        cal_source = "cnb_sep2024_holdout"
        pan_stat = pan_india_station_prior("CNB")
    else:
        pan_stat = pan_india_station_tod_prior(tx_code, trip["dep2"])
        d2_quantiles = pan_stat["quantiles"] if pan_stat else None
        cal_source = pan_stat.get("source", "pan_india_tod_winter_2025_26") if pan_stat else "fallback_uncalibrated_station"
    result = p_miss(
        trip["arr1"], trip["dep2"], ping["delay"],
        d2_prior_quantiles=d2_quantiles,
        tx_median=transfer_median,
        stale=stale,
        vis_km=ping.get("vis"),
        health=health,
        mobility=mobility,
        rng=rng,
        allow_overnight=allow_overnight,
        use_horizon_priors=True,
        **calibrated_risk_kwargs(),
    )
    prev_state = trip.get("last_state", "SAFE")
    had_pending_alert = bool(trip.get("pending_alert", False))
    new_state, should_alert = next_state(prev_state, result["p_miss"])
    backup_corridor, backup_pair_key = _pan_india_corridor_for_trip(trip)
    backup_scope_ok = backup_corridor is not None
    backups = (
        rank_backups(
            backup_corridor, trip["arr1"], ping["delay"], stale,
            ping.get("vis"), health, platform, eval_now, mobility,
            rng=rng,
            prior_station="CNB" if supports_cnb_departure_prior(trip) else tx_code,
            use_trip_window=True,
        )
        if new_state != "SAFE" and backup_corridor is not None else []
    )

    backup_note = None
    if new_state != "SAFE":
        if backup_corridor is None:
            backup_note = (
                f"No direct backup trains indexed for {backup_pair_key or 'this corridor'} "
                f"(1,812 major hub pairs are indexed from DataMeet schedules)."
            )
        elif not backups:
            backup_note = (
                f"No indexed departures on {backup_pair_key} fall within 6 hours after current IST time "
                f"({clock(eval_now)}) and scheduled arrival ({clock(trip['arr1'])})."
            )

    output = {
        "state": new_state,
        "p_miss": result["p_miss"],
        "p_miss_ci95": result["p_miss_ci95"],
        "mc_se": result["mc_se"],
        "sensitivity_p_miss": result["sensitivity_p_miss"],
        "components": result["components"],
        "thresholds": THRESHOLDS,
        "samples": result["samples"],
        "stale_min": round(stale, 2),
        "health": health,
        "slack_p50": round(result["slack_p50"], 1),
        "backups": backups,
        "backup_note": backup_note,
        "alert_delivery": "none",
        "calibration_source": cal_source,
        "station_prior_n": pan_stat["n"] if pan_stat else None,
        "station_prior_p50_min": pan_stat["p50"] if pan_stat else None,
        "station_prior_p90_min": pan_stat["p90"] if pan_stat else None,
        "station_prior_bucket": pan_stat.get("bucket") if pan_stat else None,
        "vis_source": ping.get("vis_source", "manual" if ping.get("vis") is not None else "none"),
    }

    # Crash-safe outbox with immutable alert_id: commit pending_alert atomically
    # WITH the state transition so neither a Lambda crash nor an overlapping
    # stale publisher can lose or wrongly clear a newer alert.
    need_notify = bool(should_alert or (had_pending_alert and new_state != "SAFE"))
    alert_id = None
    update_values = {":s": new_state, ":e": output, ":p": need_notify}
    if need_notify:
        existing_id = trip.get("pending_alert_id") if (had_pending_alert and not should_alert) else None
        alert_id = existing_id or uuid.uuid4().hex
        created_ms = int(trip.get("pending_alert_created_at_ms") or int(time.time() * 1000))
        output["alert_id"] = alert_id
        update_expr = (
            "SET last_state=:s, last_eval=:e, pending_alert=:p, "
            "pending_alert_state=:ps, pending_alert_id=:aid, pending_alert_created_at_ms=:pc"
        )
        update_values[":ps"] = new_state
        update_values[":aid"] = alert_id
        update_values[":pc"] = created_ms
    else:
        update_expr = (
            "SET last_state=:s, last_eval=:e, pending_alert=:p "
            "REMOVE pending_alert_state, pending_alert_id, pending_alert_created_at_ms"
        )

    condition = Attr("last_state").eq(prev_state)
    if prev_state == "SAFE":
        condition = condition | Attr("last_state").not_exists()

    try:
        TRIPS.update_item(
            Key={"trip_id": trip_id},
            UpdateExpression=update_expr,
            ConditionExpression=condition,
            ExpressionAttributeValues=dec(update_values),
        )
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
        latest = TRIPS.get_item(
            Key={"trip_id": trip_id}, ConsistentRead=True
        ).get("Item") or {}
        return clean(latest.get("last_eval", output))

    if need_notify:
        delivery = notify(trip, new_state, result, backups, alert_id=alert_id)
        output["alert_delivery"] = delivery
        if delivery in ("sent", "disabled"):
            _ack_pending_alert(trip_id, alert_id, cleared=True, last_eval=output)
        else:
            # pending_alert=True is already committed atomically above; update last_eval best-effort.
            _ack_pending_alert(trip_id, alert_id, cleared=False, last_eval=output)

    _log_event(
        "trip_evaluated",
        trip_id=trip_id,
        prev_state=prev_state,
        new_state=new_state,
        p_miss=round(result["p_miss"], 4),
        stale_min=round(stale, 1),
        alert_delivery=output["alert_delivery"],
    )
    return output


def _validate_trip(body):
    required = ("arr1", "dep2", "arr_pf", "dep_pf")
    missing = [field for field in required if field not in body]
    if missing:
        return f"Missing required field(s): {', '.join(missing)}"

    for field in ("arr1", "dep2", "arr_pf", "dep_pf"):
        if not _finite_number(body[field]):
            return f"{field} must be a finite number"
        if not _whole_number(body[field]):
            return f"{field} must be a whole number"

    allow_overnight = body.get("allow_overnight", False)
    if not isinstance(allow_overnight, bool):
        return "allow_overnight must be a boolean"

    if not (0 <= body["arr1"] < 1440 and 0 <= body["dep2"] < 1440):
        return "arr1 and dep2 must be minutes within one service day (0 to 1439)"
    if body["dep2"] == body["arr1"] or (not allow_overnight and body["dep2"] < body["arr1"]):
        return "dep2 must be later than arr1 (or set allow_overnight=true for midnight wrap-around)"
    if not (1 <= body["arr_pf"] <= 500 and 1 <= body["dep_pf"] <= 500):
        return "Platform numbers must be whole numbers between 1 and 500"
    if body.get("mobility", "normal") not in ("normal", "luggage", "wheelchair"):
        return "mobility must be normal, luggage, or wheelchair"
    for field in ("origin", "transfer", "dest"):
        if field in body and (
            not isinstance(body[field], str) or not body[field].strip() or len(body[field]) > 50
        ):
            return f"{field} must be a non-empty string of at most 50 characters"
    return None


def _validate_ping(body):
    if not isinstance(body.get("trip_id"), str) or not body["trip_id"].strip() or len(body["trip_id"]) > 64:
        return "trip_id must be a non-empty string of at most 64 characters"
    if "delay" not in body or not _finite_number(body["delay"]):
        return "delay must be a finite number"
    if body["delay"] < 0:
        return "delay cannot be negative"
    if body["delay"] > MAX_DELAY_MINUTES:
        return f"delay cannot exceed {MAX_DELAY_MINUTES} minutes (7 days)"
    if body.get("vis") is not None:
        if not _finite_number(body["vis"]) or not 0 <= body["vis"] <= 100:
            return "vis must be a finite number between 0 and 100 km"
    if body.get("pf") is not None:
        if not (_whole_number(body["pf"]) and 1 <= body["pf"] <= 500):
            return "pf must be a whole platform number between 1 and 500"
    if body.get("source") is not None and (
        not isinstance(body["source"], str) or len(body["source"]) > 40
    ):
        return "source must be a string of at most 40 characters"
    if body.get("observed_at_ms") is not None:
        observed_at_ms = body["observed_at_ms"]
        if not _whole_number(observed_at_ms):
            return "observed_at_ms must be a whole epoch-millisecond timestamp"
        age_ms = int(time.time() * 1000) - int(observed_at_ms)
        if age_ms < -5 * 60 * 1000:
            return "observed_at_ms cannot be more than 5 minutes in the future"
        if age_ms > 48 * 60 * 60 * 1000:
            return "observed_at_ms cannot be older than 48 hours"
    return None


def _scheduled_sweep():
    evaluated = 0
    failed = 0
    page = TRIPS.scan(
        ProjectionExpression="trip_id",
        FilterExpression=Attr("ttl").gt(int(time.time())),
    )
    while True:
        for item in page.get("Items", []):
            trip_id = item.get("trip_id")
            try:
                evaluate(trip_id)
                evaluated += 1
            except Exception:
                failed += 1
                logger.exception("Scheduled evaluation failed for trip %s", trip_id)
        last_key = page.get("LastEvaluatedKey")
        if not last_key:
            break
        page = TRIPS.scan(
            ProjectionExpression="trip_id",
            FilterExpression=Attr("ttl").gt(int(time.time())),
            ExclusiveStartKey=last_key,
        )
    _log_event("scheduled_sweep_complete", evaluated=evaluated, failed=failed)
    return {"ok": True, "evaluated": evaluated, "failed": failed}


def lambda_handler(event, context):
    if event.get("source") in {"aws.events", "aws.scheduler"}:
        return _scheduled_sweep()

    request_context = event.get("requestContext") or {}
    http_context = request_context.get("http") or {}
    method = (http_context.get("method") or event.get("httpMethod", "")).upper()
    path = event.get("rawPath") or event.get("path", "")

    if method == "OPTIONS":
        return resp(200, {"ok": True})

    body = {}
    if method in {"POST", "PUT", "PATCH"}:
        try:
            body = _read_body(event)
        except ValueError as error:
            return resp(400, {"error": str(error)})

    if method == "POST" and path == "/trip":
        validation_error = _validate_trip(body)
        if validation_error:
            return resp(400, {"error": validation_error})

        trip_id = uuid.uuid4().hex
        keys = ("arr1", "dep2", "arr_pf", "dep_pf", "mobility", "origin", "transfer", "dest", "allow_overnight")
        item = {
            "trip_id": trip_id,
            "last_state": "SAFE",
            "pending_alert": False,
            "ttl": int(time.time()) + 48 * 60 * 60,
        }
        item.update({key: body[key] for key in keys if key in body})
        for field in ("origin", "transfer", "dest"):
            if field in item and isinstance(item[field], str):
                raw_station = item[field].strip()
                resolved_code, _ = resolve_station(raw_station)
                if not resolved_code:
                    return resp(400, {"error": f"Unknown station {raw_station!r}. Please select a valid Indian Railways station name or code."})
                item[field] = resolved_code
        for key in ("arr1", "dep2", "arr_pf", "dep_pf"):
            item[key] = int(item[key])
        TRIPS.put_item(Item=dec(item))
        _log_event("trip_created", trip_id=trip_id)
        return resp(201, {"trip_id": trip_id})

    if method == "POST" and path == "/ping":
        validation_error = _validate_ping(body)
        if validation_error:
            return resp(400, {"error": validation_error})

        trip_id = str(body["trip_id"]).strip()
        trip_item = TRIPS.get_item(Key={"trip_id": trip_id}, ConsistentRead=True).get("Item")
        if not trip_item:
            return resp(404, {"error": "unknown trip_id"})

        live_vis = body.get("vis")
        live_vis_source = "manual" if live_vis is not None else "none"
        if live_vis is None and body.get("live_fog"):
            wx = fetch_station_fog(trip_item.get("transfer"))
            if wx.get("ok") and wx.get("vis_km") is not None:
                live_vis = wx["vis_km"]
                live_vis_source = "open-meteo"

        ingested_at_ms = int(time.time() * 1000)
        observed_at_ms = int(body.get("observed_at_ms", ingested_at_ms))
        observed_dt = datetime.fromtimestamp(observed_at_ms / 1000, tz=IST)
        observed_at_key = (
            f"{observed_dt.isoformat(timespec='milliseconds')}#"
            f"{ingested_at_ms:013d}#{uuid.uuid4().hex[:8]}"
        )
        observed_min = observed_dt.hour * 60 + observed_dt.minute
        PINGS.put_item(
            Item=dec({
                "trip_id": trip_id,
                "observed_at": observed_at_key,
                "obs_min": observed_min,
                "obs_ts_ms": observed_at_ms,
                "ingested_at_ms": ingested_at_ms,
                "delay": body["delay"],
                "vis": live_vis,
                "vis_source": live_vis_source,
                "pf": int(body["pf"]) if body.get("pf") is not None else None,
                "source": body.get("source", "manual"),
                "ttl": int(time.time()) + 86400,
            })
        )
        result = evaluate(trip_id)
        return resp(200, result or {"error": "trip could not be evaluated"})

    if method == "GET" and path.startswith("/trip/"):
        trip_id = _extract_trip_id(path)
        if not trip_id:
            return resp(400, {"error": "invalid trip_id path"})
        result = evaluate(trip_id)
        return resp(200, result) if result else resp(404, {"error": "trip or observation not found"})

    if method == "POST" and path == "/replay":
        scenario = load("winter_fog.json")
        chaos_from = body.get("chaos_from")
        if chaos_from is not None:
            if (not _finite_number(chaos_from)
                    or not float(chaos_from).is_integer()
                    or not scenario["t0"] <= chaos_from <= scenario["t1"]):
                return resp(400, {"error": "chaos_from must be a whole minute within the replay window"})

        rows = simulate(
            scenario["trip"], scenario["events"], CORR,
            scenario["t0"], scenario["t1"], chaos_from=chaos_from,
        )
        return resp(200, {"rows": rows, "mode": "simulated_replay", "thresholds": THRESHOLDS})

    if method == "GET" and path == "/weather":
        qs = event.get("queryStringParameters") or {}
        station_q = (qs.get("station") or "").strip()
        if not station_q:
            return resp(400, {"error": "Missing required query parameter: station"})
        wx = fetch_station_fog(station_q)
        return resp(200, wx) if wx.get("ok") else resp(404, wx)

    if method == "GET" and path == "/stations":
        qs = event.get("queryStringParameters") or {}
        q = (qs.get("q") or "").strip()
        try:
            limit = max(1, min(50, int(qs.get("limit", 20))))
        except (TypeError, ValueError):
            limit = 20
        return resp(200, {"stations": search_stations(q, limit=limit)})

    return resp(404, {"error": "not found"})
