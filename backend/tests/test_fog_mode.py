from pathlib import Path
"""Comprehensive unittest regression suite for Fog Mode v2.

Covers mathematical correctness (including analytical Gaussian limit),
mixture-shock & correlation behavior, overnight wrap-around, monotonic
hysteresis, durable SNS alert outbox retries, DynamoDB pagination & conflict
handling, HTTP security headers, and replay fixture contracts.
"""

import json
import pathlib
import random
import sys
import time
import types
import unittest

BACKEND_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from backtest_utils import jittered_train_delay  # noqa: E402
from backup import rank_backups  # noqa: E402
from risk import (  # noqa: E402
    DEFAULT_BASE_D1_SD,
    analytical_gaussian_limit,
    calibrated_risk_kwargs,
    connection_gap_min,
    departure_time_bucket,
    d2_prior_quantiles_for_departure,
    feed_health,
    fog_factor,
    p_miss,
    wilson_interval,
)
from sim import load, simulate  # noqa: E402
from states import AMBER, HYST, ORDER, RED, THRESHOLDS, classify, next_state  # noqa: E402


def _install_aws_stubs():
    if "boto3" in sys.modules:
        return

    class FakeClientError(Exception):
        def __init__(self, code="ConditionalCheckFailedException"):
            super().__init__(code)
            self.response = {"Error": {"Code": code}}

    class FakeExpr:
        def __init__(self, kind, field, value=None):
            self.kind = kind
            self.field = field
            self.value = value

        def __or__(self, other):
            return FakeExpr("or", None, (self, other))

    class FakeAttr:
        def __init__(self, name):
            self.name = name

        def eq(self, value):
            return FakeExpr("eq", self.name, value)

        def gt(self, value):
            return FakeExpr("gt", self.name, value)

        def not_exists(self):
            return FakeExpr("not_exists", self.name)

    class FakeKey:
        def __init__(self, name):
            self.name = name

        def eq(self, value):
            return (self.name, value)

    class FakeTable:
        def __init__(self):
            self.items = {}
            self.pings = []
            self.fail_get_for = set()
            self.force_conflict_once = False
            self.scan_page_size = None

        def put_item(self, Item):
            if "observed_at" in Item:
                self.pings.append(dict(Item))
            else:
                self.items[Item["trip_id"]] = dict(Item)

        def get_item(self, Key, ConsistentRead=False):
            tid = Key["trip_id"]
            if tid in self.fail_get_for:
                raise RuntimeError("simulated DB failure")
            item = self.items.get(tid)
            return {"Item": dict(item)} if item is not None else {}

        def query(self, KeyConditionExpression, ScanIndexForward=False, Limit=1, ConsistentRead=False):
            _, tid = KeyConditionExpression
            matches = [p for p in self.pings if p["trip_id"] == tid]
            matches.sort(key=lambda r: r["observed_at"], reverse=not ScanIndexForward)
            return {"Items": [dict(m) for m in matches[:Limit]]}

        def update_item(self, Key, UpdateExpression, ConditionExpression=None, ExpressionAttributeValues=None):
            tid = Key["trip_id"]
            item = self.items.get(tid)
            if item is None:
                raise FakeClientError("ConditionalCheckFailedException")

            if self.force_conflict_once and ConditionExpression is not None:
                self.force_conflict_once = False
                raise FakeClientError("ConditionalCheckFailedException")

            def matches(expr):
                if expr.kind == "eq":
                    return item.get(expr.field) == expr.value
                if expr.kind == "not_exists":
                    return expr.field not in item
                if expr.kind == "or":
                    return matches(expr.value[0]) or matches(expr.value[1])
                return True

            if ConditionExpression is not None and not matches(ConditionExpression):
                raise FakeClientError("ConditionalCheckFailedException")

            if ":s" in ExpressionAttributeValues:
                item["last_state"] = ExpressionAttributeValues[":s"]
            if ":e" in ExpressionAttributeValues:
                item["last_eval"] = ExpressionAttributeValues[":e"]
            if ":p" in ExpressionAttributeValues:
                item["pending_alert"] = ExpressionAttributeValues[":p"]
            if ":ps" in ExpressionAttributeValues:
                item["pending_alert_state"] = ExpressionAttributeValues[":ps"]
            if ":aid" in ExpressionAttributeValues:
                item["pending_alert_id"] = ExpressionAttributeValues[":aid"]
            if ":pc" in ExpressionAttributeValues:
                item["pending_alert_created_at_ms"] = ExpressionAttributeValues[":pc"]
            if "REMOVE pending_alert_state" in UpdateExpression:
                for field in ("pending_alert_state", "pending_alert_id", "pending_alert_created_at_ms"):
                    item.pop(field, None)

        def scan(self, ProjectionExpression=None, FilterExpression=None, ExclusiveStartKey=None):
            now_epoch = FilterExpression.value if FilterExpression is not None else 0
            eligible = sorted(
                tid for tid, item in self.items.items()
                if item.get("ttl", 0) > now_epoch
            )
            start = 0
            if ExclusiveStartKey is not None:
                start = eligible.index(ExclusiveStartKey["trip_id"]) + 1
            if self.scan_page_size is not None:
                chunk = eligible[start:start + self.scan_page_size]
                resp = {"Items": [{"trip_id": tid} for tid in chunk]}
                if start + self.scan_page_size < len(eligible):
                    resp["LastEvaluatedKey"] = {"trip_id": chunk[-1]}
                return resp
            return {"Items": [{"trip_id": tid} for tid in eligible[start:]]}

    class FakeSNS:
        def __init__(self):
            self.published = []
            self.should_fail = False

        def publish(self, **kwargs):
            if self.should_fail:
                raise RuntimeError("simulated SNS outage")
            self.published.append(kwargs)
            return {"MessageId": "fake-id"}

    class FakeResource:
        def __init__(self):
            self.tables = {}

        def Table(self, name):
            return self.tables.setdefault(name, FakeTable())

    boto3_mod = types.ModuleType("boto3")
    boto3_mod.resource = lambda service: FakeResource()
    boto3_mod.client = lambda service: FakeSNS()

    ddb_mod = types.ModuleType("boto3.dynamodb")
    cond_mod = types.ModuleType("boto3.dynamodb.conditions")
    cond_mod.Attr = FakeAttr
    cond_mod.Key = FakeKey

    botocore_mod = types.ModuleType("botocore")
    exc_mod = types.ModuleType("botocore.exceptions")
    exc_mod.ClientError = FakeClientError

    sys.modules["boto3"] = boto3_mod
    sys.modules["boto3.dynamodb"] = ddb_mod
    sys.modules["boto3.dynamodb.conditions"] = cond_mod
    sys.modules["botocore"] = botocore_mod
    sys.modules["botocore.exceptions"] = exc_mod


_install_aws_stubs()
import handler  # noqa: E402


class TestRiskModel(unittest.TestCase):
    def test_empirical_d2_quantile_prior_replaces_gaussian_leg2_noise(self):
        quantiles = [0.0] * 50 + [8.0] * 30 + [35.0] * 15 + [120.0] * 6
        quantiles.append(240.0)
        result = p_miss(
            310, 340, 20, d2=0, tx_median=8, stale=0,
            d2_prior_quantiles=quantiles, n=4000, rng=random.Random(45),
        )
        self.assertEqual(result["components"]["d2_prior_source"], "empirical_quantiles")
        self.assertEqual(result["components"]["d2_sd_min"], 0.0)
        self.assertEqual(result["components"]["d2_prior_median_min"], 8.0)
        self.assertEqual(result["components"]["d2_prior_p90_min"], 35.0)

    def test_fast_probability_path_matches_full_diagnostics_path(self):
        args = dict(
            arr1=310, dep2=340, d1=18, d2=0, tx_median=8, stale=25,
            vis_km=1.2, n=1200, d2_prior_quantiles=d2_prior_quantiles_for_departure(10 * 60),
        )
        full = p_miss(**args, rng=random.Random(7721), include_diagnostics=True)
        fast = p_miss(**args, rng=random.Random(7721), include_diagnostics=False)
        self.assertEqual(full["p_miss"], fast["p_miss"])
        self.assertIsNotNone(full["sensitivity_p_miss"])
        self.assertIsNone(fast["sensitivity_p_miss"])
        self.assertIsNotNone(full["slack_p50"])
        self.assertIsNone(fast["slack_p50"])

    def test_empirical_d2_prior_validation(self):
        for invalid in ([1], [2, 1], [0, -1], [0, float("nan")], [0, 1e9], [False, 1]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                p_miss(310, 340, 10, d2_prior_quantiles=invalid, n=10)

    def test_departure_time_bucket_and_bundled_prior(self):
        self.assertEqual(departure_time_bucket(0), "00-03")
        self.assertEqual(departure_time_bucket(8 * 60 + 59), "08-11")
        self.assertEqual(departure_time_bucket(23 * 60 + 59), "20-23")
        prior = d2_prior_quantiles_for_departure(10 * 60)
        self.assertIsNotNone(prior)
        self.assertGreaterEqual(len(prior), 2)
        self.assertEqual(prior, sorted(prior))

    def test_empirical_d2_prior_increases_risk_for_short_connection(self):
        quantiles = d2_prior_quantiles_for_departure(10 * 60)
        empirical = p_miss(
            310, 330, 10, tx_median=8, stale=0, n=5000,
            rng=random.Random(902), d2_prior_quantiles=quantiles,
            **calibrated_risk_kwargs(),
        )
        legacy = p_miss(
            310, 330, 10, tx_median=8, stale=0, n=5000,
            rng=random.Random(902),
        )
        # A later leg-2 departure gives the passenger more slack, reducing
        # the predicted miss probability relative to an on-time leg-2 assumption.
        self.assertLess(empirical["p_miss"], legacy["p_miss"])

    def test_runtime_priors_match_temporal_calibration_artifact(self):
        params = calibrated_risk_kwargs()
        artifact = json.loads((BACKEND_DIR / "data" / "calibrated_priors_sep2024.json").read_text())
        fitted = artifact["fitted_clear_weather_priors"]
        self.assertAlmostEqual(params["drift_rate"], fitted["mean_drift_rate_min_per_min"])
        self.assertAlmostEqual(params["stale_sd_rate"], fitted["robust_stale_sd_rate"])
        self.assertAlmostEqual(params["stall_prob_max"], min(0.60, 2 * fitted["empirical_stall_prob_ge_15m"]))
        self.assertAlmostEqual(params["stall_mean_min"], fitted["empirical_stall_mean_min"])

    def test_analytical_gaussian_limit_convergence(self):
        # With zero stall, zero correlation shock, fresh observation, and high d1/d2,
        # MC p_miss should agree closely with the closed-form Gaussian CDF.
        res = p_miss(
            arr1=310, dep2=340, d1=22, d2=20, tx_median=20, stale=0, vis_km=2.0,
            n=20000, rng=random.Random(1234),
            stall_prob_max=0.0, corr_shock_sd=0.0,
        )
        exact = analytical_gaussian_limit(30, 22, 20, 20, DEFAULT_BASE_D1_SD, 4.0)
        self.assertAlmostEqual(res["p_miss"], exact, delta=0.025)

    def test_wilson_interval_validation_and_bounds(self):
        lo, hi = wilson_interval(0, 100)
        self.assertEqual(lo, 0.0)
        self.assertGreater(hi, 0.0)
        lo, hi = wilson_interval(50, 100)
        self.assertTrue(lo <= 0.5 <= hi)
        with self.assertRaises(ValueError):
            wilson_interval(-1, 10)
        with self.assertRaises(ValueError):
            wilson_interval(1, 0)
        with self.assertRaises(ValueError):
            wilson_interval(True, 10)

    def test_feed_health_continuous_and_decoupled_from_sd(self):
        self.assertEqual(feed_health(0), 1.0)
        self.assertEqual(feed_health(10), 1.0)
        self.assertAlmostEqual(feed_health(30), 0.7)
        self.assertAlmostEqual(feed_health(60), 0.4)
        self.assertAlmostEqual(feed_health(120), 0.4)
        # Even at stale=30, changing health alone must not alter sd1.
        r1 = p_miss(310, 340, 10, tx_median=7, stale=30, vis_km=0.4, health=1.0, n=100, rng=random.Random(1))
        r2 = p_miss(310, 340, 10, tx_median=7, stale=30, vis_km=0.4, health=0.4, n=100, rng=random.Random(1))
        self.assertEqual(r1["components"]["delay_sd_min"], r2["components"]["delay_sd_min"])

    def test_mixture_stall_shock_increases_with_staleness_and_fog(self):
        clear = p_miss(310, 340, 10, stale=20, vis_km=2.0, n=500, rng=random.Random(9))
        foggy = p_miss(310, 340, 10, stale=20, vis_km=0.2, n=500, rng=random.Random(9))
        self.assertGreater(foggy["components"]["stall_prob"], clear["components"]["stall_prob"])
        self.assertGreater(foggy["components"]["corr_shock_sd_min"], clear["components"]["corr_shock_sd_min"])
        self.assertLessEqual(foggy["sensitivity_p_miss"][0], foggy["sensitivity_p_miss"][1])

    def test_overnight_connection_gap(self):
        self.assertEqual(connection_gap_min(1430, 25, allow_overnight=True), 35)
        with self.assertRaises(ValueError):
            connection_gap_min(1430, 25, allow_overnight=False)
        res = p_miss(1430, 25, 10, allow_overnight=True, n=200, rng=random.Random(3))
        self.assertEqual(res["components"]["gap_min"], 35.0)

    def test_p_miss_rejects_invalid_and_overflowing_inputs(self):
        for kwargs in [
            {"arr1": -1, "dep2": 340, "d1": 0},
            {"arr1": 340, "dep2": 340, "d1": 0},
            {"arr1": 310, "dep2": 340, "d1": -1},
            {"arr1": 310, "dep2": 340, "d1": 0, "tx_median": 0},
            {"arr1": 310, "dep2": 340, "d1": 0, "tx_median": 1e9},
            {"arr1": 310, "dep2": 340, "d1": 0, "stale": 1e9},
            {"arr1": 310, "dep2": 340, "d1": 0, "mobility": "sprint"},
            {"arr1": 310, "dep2": 340, "d1": 0, "n": 0},
            {"arr1": 310, "dep2": 340, "d1": 0, "stall_prob_max": 1.5},
        ]:
            with self.assertRaises(ValueError):
                p_miss(**kwargs)

    def test_fog_factor_bounds(self):
        self.assertEqual(fog_factor(None), 1.0)
        self.assertEqual(fog_factor(2.0), 1.0)
        self.assertEqual(fog_factor(0.0), 2.0)
        self.assertEqual(fog_factor(10.0), 1.0)

    def test_jittered_train_delay_non_negative(self):
        rng = random.Random(123)
        for seed in range(100):
            rng.seed(seed)
            self.assertGreaterEqual(jittered_train_delay(0.0, rng), 0.0)


class TestStatesHysteresis(unittest.TestCase):
    def test_monotonic_hysteresis_regression(self):
        self.assertEqual(next_state("LIKELY_MISS", 0.49), ("AT_RISK", False))
        self.assertEqual(next_state("AT_RISK", 0.49), ("AT_RISK", False))
        self.assertEqual(next_state("LIKELY_MISS", 0.44), ("SAFE", False))
        self.assertEqual(next_state("AT_RISK", 0.44), ("SAFE", False))
        for step in range(0, 101):
            p = step / 100.0
            s_safe = ORDER[next_state("SAFE", p)[0]]
            s_risk = ORDER[next_state("AT_RISK", p)[0]]
            s_miss = ORDER[next_state("LIKELY_MISS", p)[0]]
            self.assertLessEqual(s_safe, s_risk)
            self.assertLessEqual(s_risk, s_miss)

    def test_upward_alerts_only(self):
        self.assertEqual(next_state("SAFE", AMBER + 0.01), ("AT_RISK", True))
        self.assertEqual(next_state("AT_RISK", RED + 0.01), ("LIKELY_MISS", True))
        self.assertEqual(next_state("AT_RISK", AMBER + 0.01), ("AT_RISK", False))
        self.assertEqual(classify(0.0), "SAFE")
        self.assertEqual(THRESHOLDS, {"amber": AMBER, "red": RED, "hyst": HYST})


class TestBackupAndSim(unittest.TestCase):
    def test_rank_backups_skips_impossible_and_malformed_candidates(self):
        corr = {
            "walk": {"3-2": 6, "3-5": 9},
            "backups": [
                {"train": "Too Early", "dep": 300, "arr": 420, "dep_pf": 2},
                {"train": "Malformed", "dep": "bad", "arr": 500, "dep_pf": 2},
                {"train": "Valid", "dep": 390, "arr": 520, "dep_pf": 2},
            ],
        }
        res = rank_backups(corr, arr1=310, d1=10, stale=0, vis=1.0, health=1.0, arr_pf=3, now=290, mobility="normal", n=100, rng=random.Random(5))
        self.assertEqual([b["train"] for b in res], ["Valid"])

    def test_simulate_includes_thresholds_and_mixture_components(self):
        corr = load("corridor.json")
        scen = load("winter_fog.json")
        rows = simulate(scen["trip"], scen["events"], corr, scen["t0"], scen["t1"], chaos_from=300, n=200)
        self.assertGreater(len(rows), 0)
        self.assertEqual(rows[0]["thresholds"], THRESHOLDS)
        self.assertIn("stall_prob", rows[0]["components"])
        self.assertIn("corr_shock_sd_min", rows[0]["components"])


class TestHandlerIntegration(unittest.TestCase):
    def setUp(self):
        handler.TRIPS.items.clear()
        handler.TRIPS.pings.clear()
        handler.TRIPS.fail_get_for.clear()
        handler.TRIPS.force_conflict_once = False
        handler.TRIPS.scan_page_size = None
        handler.PINGS.items.clear()
        handler.PINGS.pings.clear()
        handler.sns.published.clear()
        handler.sns.should_fail = False
        handler.ALERTS_ENABLED = False

    def _event(self, method, path, body=None):
        return {
            "requestContext": {"http": {"method": method}},
            "rawPath": path,
            "body": json.dumps(body) if body is not None else "",
        }

    def test_cnb_departure_prior_is_station_scoped(self):
        self.assertTrue(handler.supports_cnb_departure_prior({"transfer": "Kanpur Central"}))
        self.assertTrue(handler.supports_cnb_departure_prior({"transfer": "CNB"}))
        self.assertFalse(handler.supports_cnb_departure_prior({"transfer": "Varanasi"}))
        self.assertFalse(handler.supports_cnb_departure_prior({}))

    def test_security_headers_present(self):
        res = handler.lambda_handler(self._event("GET", "/nonexistent"), None)
        self.assertEqual(res["headers"]["X-Content-Type-Options"], "nosniff")
        self.assertEqual(res["headers"]["Cache-Control"], "no-store")
        self.assertEqual(res["headers"]["Referrer-Policy"], "no-referrer")

    def test_get_trip_rejects_empty_and_nested_ids(self):
        self.assertEqual(handler.lambda_handler(self._event("GET", "/trip/"), None)["statusCode"], 400)
        self.assertEqual(handler.lambda_handler(self._event("GET", "/trip/foo/bar"), None)["statusCode"], 400)

    def test_create_trip_trims_stations_and_supports_overnight(self):
        create = handler.lambda_handler(
            self._event("POST", "/trip", {
                "origin": "  New Delhi ", "transfer": " Kanpur Central  ", "dest": " Lucknow ",
                "arr1": 1430, "dep2": 25, "arr_pf": 3, "dep_pf": 4, "allow_overnight": True,
            }),
            None,
        )
        self.assertEqual(create["statusCode"], 201)
        tid = json.loads(create["body"])["trip_id"]
        self.assertEqual(handler.TRIPS.items[tid]["origin"], "New Delhi")
        ping = handler.lambda_handler(
            self._event("POST", "/ping", {"trip_id": tid, "delay": 45, "vis": 0.2, "pf": 8}),
            None,
        )
        self.assertEqual(ping["statusCode"], 200)
        self.assertEqual(json.loads(ping["body"])["state"], "LIKELY_MISS")

    def test_durable_alert_outbox_retries_after_sns_failure(self):
        handler.ALERTS_ENABLED = True
        handler.TOPIC = "arn:aws:sns:ap-south-1:123456789012:FogAlerts"
        handler.sns.should_fail = True
        create = handler.lambda_handler(
            self._event("POST", "/trip", {"arr1": 310, "dep2": 340, "arr_pf": 3, "dep_pf": 4}),
            None,
        )
        tid = json.loads(create["body"])["trip_id"]
        ping = handler.lambda_handler(
            self._event("POST", "/ping", {"trip_id": tid, "delay": 50}),
            None,
        )
        self.assertEqual(json.loads(ping["body"])["alert_delivery"], "failed")
        self.assertTrue(handler.TRIPS.items[tid]["pending_alert"])

        # SNS recovers -> next scheduled sweep retries and clears pending_alert.
        handler.sns.should_fail = False
        sweep = handler.lambda_handler({"source": "aws.scheduler"}, None)
        self.assertTrue(sweep["ok"])
        self.assertEqual(len(handler.sns.published), 1)
        self.assertFalse(handler.TRIPS.items[tid]["pending_alert"])

    def test_scheduled_sweep_handles_pagination_and_corrupt_trip(self):
        for _ in range(3):
            handler.lambda_handler(
                self._event("POST", "/trip", {"arr1": 310, "dep2": 340, "arr_pf": 3, "dep_pf": 4}),
                None,
            )
        tid_bad = "zzz-corrupt"
        handler.TRIPS.items[tid_bad] = {"trip_id": tid_bad, "ttl": int(time.time()) + 3600}
        handler.TRIPS.fail_get_for.add(tid_bad)
        handler.TRIPS.scan_page_size = 2
        sweep = handler.lambda_handler({"source": "aws.scheduler"}, None)
        self.assertEqual(sweep, {"ok": True, "evaluated": 3, "failed": 1})

    def test_concurrent_update_conflict_returns_latest_eval(self):
        create = handler.lambda_handler(
            self._event("POST", "/trip", {"arr1": 310, "dep2": 340, "arr_pf": 3, "dep_pf": 4}),
            None,
        )
        tid = json.loads(create["body"])["trip_id"]
        handler.TRIPS.items[tid]["last_eval"] = {"state": "AT_RISK", "p_miss": 0.58}
        handler.TRIPS.force_conflict_once = True
        handler.PINGS.put_item(Item={
            "trip_id": tid,
            "observed_at": "2026-12-17T05:00:00.000+05:30#0000000000001#abcd1234",
            "obs_min": 300, "obs_ts_ms": int(time.time() * 1000),
            "delay": 5, "ttl": int(time.time()) + 3600,
        })
        res = handler.lambda_handler(self._event("GET", f"/trip/{tid}"), None)
        self.assertEqual(res["statusCode"], 200)
        self.assertEqual(json.loads(res["body"])["state"], "AT_RISK")

    def test_expired_ping_ignored(self):
        create = handler.lambda_handler(
            self._event("POST", "/trip", {"arr1": 310, "dep2": 340, "arr_pf": 3, "dep_pf": 4}),
            None,
        )
        tid = json.loads(create["body"])["trip_id"]
        handler.PINGS.put_item(Item={
            "trip_id": tid,
            "observed_at": "2026-12-17T05:00:00.000+05:30#0000000000001#abcd1234",
            "obs_min": 300, "delay": 40, "ttl": int(time.time()) - 10,
        })
        self.assertEqual(handler.lambda_handler(self._event("GET", f"/trip/{tid}"), None)["statusCode"], 404)

    def test_legacy_trip_without_last_state_evaluates(self):
        tid = "legacy-no-state"
        handler.TRIPS.items[tid] = {
            "trip_id": tid, "arr1": 310, "dep2": 340, "arr_pf": 3, "dep_pf": 4,
            "ttl": int(time.time()) + 3600,
        }
        handler.PINGS.put_item(Item={
            "trip_id": tid,
            "observed_at": "2026-12-17T05:00:00.000+05:30#0000000000001#abcd1234",
            "obs_min": 300, "obs_ts_ms": int(time.time() * 1000),
            "delay": 5, "ttl": int(time.time()) + 3600,
        })
        res = handler.lambda_handler(self._event("GET", f"/trip/{tid}"), None)
        self.assertEqual(res["statusCode"], 200)
        self.assertEqual(handler.TRIPS.items[tid]["last_state"], "SAFE")

    def test_replay_endpoint_returns_thresholds(self):
        res = handler.lambda_handler(self._event("POST", "/replay", {"chaos_from": 300}), None)
        self.assertEqual(res["statusCode"], 200)
        body = json.loads(res["body"])
        self.assertEqual(body["mode"], "simulated_replay")
        self.assertEqual(body["thresholds"], THRESHOLDS)
        self.assertEqual(len(body["rows"]), 51)


    def test_asymmetric_corridor_shock_does_not_cancel(self):
        no_corr = p_miss(
            arr1=300, dep2=325, d1=12, d2=0, tx_median=8, stale=0, vis_km=0.2,
            corr_shock_sd=0.0, n=5000, rng=random.Random(99),
        )["p_miss"]
        asym_corr = p_miss(
            arr1=300, dep2=325, d1=12, d2=0, tx_median=8, stale=0, vis_km=0.2,
            corr_shock_sd=10.0, corr_beta1=1.0, corr_beta2=0.45, n=5000, rng=random.Random(99),
        )["p_miss"]
        sym_corr = p_miss(
            arr1=300, dep2=325, d1=12, d2=0, tx_median=8, stale=0, vis_km=0.2,
            corr_shock_sd=10.0, corr_beta1=1.0, corr_beta2=1.0, n=5000, rng=random.Random(99),
        )["p_miss"]
        self.assertGreater(asym_corr, no_corr + 0.05)
        self.assertGreater(asym_corr, sym_corr + 0.05)

    def test_atomic_outbox_commits_pending_alert_before_sns_call(self):
        handler.ALERTS_ENABLED = True
        handler.TOPIC = "arn:aws:sns:ap-south-1:123456789012:FogAlerts"
        create = handler.lambda_handler(
            self._event("POST", "/trip", {"arr1": 310, "dep2": 340, "arr_pf": 3, "dep_pf": 4}),
            None,
        )
        tid = json.loads(create["body"])["trip_id"]

        orig_publish = handler.sns.publish
        def crash_publish(**kwargs):
            assert handler.TRIPS.items[tid]["pending_alert"] is True
            assert handler.TRIPS.items[tid]["pending_alert_state"] == "LIKELY_MISS"
            raise RuntimeError("Simulated Lambda crash before SNS completed")
        handler.sns.publish = crash_publish
        try:
            ping = handler.lambda_handler(
                self._event("POST", "/ping", {"trip_id": tid, "delay": 50}),
                None,
            )
            self.assertEqual(json.loads(ping["body"])["alert_delivery"], "failed")
            self.assertTrue(handler.TRIPS.items[tid]["pending_alert"])
        finally:
            handler.sns.publish = orig_publish

        sweep = handler.lambda_handler({"source": "aws.scheduler"}, None)
        self.assertTrue(sweep["ok"])
        self.assertEqual(len(handler.sns.published), 1)
        self.assertFalse(handler.TRIPS.items[tid]["pending_alert"])
        self.assertNotIn("pending_alert_state", handler.TRIPS.items[tid])

    def test_stale_outbox_ack_cannot_clear_newer_pending_alert(self):
        handler.ALERTS_ENABLED = True
        handler.TOPIC = "arn:aws:sns:ap-south-1:123456789012:FogAlerts"
        create = handler.lambda_handler(
            self._event("POST", "/trip", {"arr1": 310, "dep2": 340, "arr_pf": 3, "dep_pf": 4}),
            None,
        )
        tid = json.loads(create["body"])["trip_id"]
        handler.TRIPS.items[tid]["pending_alert"] = True
        handler.TRIPS.items[tid]["pending_alert_id"] = "newer-alert-id"
        handler.TRIPS.items[tid]["pending_alert_state"] = "LIKELY_MISS"

        # A stale ack carrying an older alert_id must be ignored and keep the newer alert intact.
        acked = handler._ack_pending_alert(tid, "older-alert-id", cleared=True)
        self.assertFalse(acked)
        self.assertTrue(handler.TRIPS.items[tid]["pending_alert"])
        self.assertEqual(handler.TRIPS.items[tid]["pending_alert_id"], "newer-alert-id")

        # Matching alert_id clears cleanly.
        acked_new = handler._ack_pending_alert(tid, "newer-alert-id", cleared=True)
        self.assertTrue(acked_new)
        self.assertFalse(handler.TRIPS.items[tid]["pending_alert"])
        self.assertNotIn("pending_alert_id", handler.TRIPS.items[tid])

    def test_at_least_once_alert_id_included_in_sns_message(self):
        handler.ALERTS_ENABLED = True
        handler.TOPIC = "arn:aws:sns:ap-south-1:123456789012:FogAlerts"
        create = handler.lambda_handler(
            self._event("POST", "/trip", {"arr1": 310, "dep2": 340, "arr_pf": 3, "dep_pf": 4}),
            None,
        )
        tid = json.loads(create["body"])["trip_id"]
        ping = handler.lambda_handler(
            self._event("POST", "/ping", {"trip_id": tid, "delay": 50}),
            None,
        )
        body = json.loads(ping["body"])
        self.assertEqual(body["alert_delivery"], "sent")
        self.assertTrue(body.get("alert_id"))
        self.assertEqual(len(handler.sns.published), 1)
        self.assertIn(f"[alert_id={body['alert_id']}]", handler.sns.published[0]["Message"])

    def test_horizon_extrapolated_flag_and_midnight_stale(self):
        short_res = p_miss(arr1=310, dep2=340, d1=10, stale=20, vis_km=1.0, n=200, rng=random.Random(1))
        long_res = p_miss(arr1=310, dep2=340, d1=10, stale=75, vis_km=1.0, n=200, rng=random.Random(1))
        self.assertFalse(short_res["components"]["horizon_extrapolated"])
        self.assertTrue(long_res["components"]["horizon_extrapolated"])
        overnight_gap = p_miss(
            arr1=1430, dep2=25, d1=10, stale=30, allow_overnight=True, n=200, rng=random.Random(1)
        )
        self.assertEqual(overnight_gap["components"]["gap_min"], 35.0)

    def test_calibration_artifact_has_provenance_hashes_and_horizon_holdout(self):
        art_path = Path(__file__).resolve().parent.parent / "data" / "calibrated_priors_sep2024.json"
        art = json.loads(art_path.read_text())
        hashes = art.get("provenance", {}).get("source_sha256", {})
        for key in ("routes_csv", "delays_csv"):
            digest = hashes.get(key, "")
            self.assertEqual(len(digest), 64, f"Missing/invalid SHA-256 for {key}")
            int(digest, 16)  # valid hex
        self.assertIn("horizon_stratified_transitions", art)
        self.assertIn("holdout_by_stale_horizon", art)
        hor_eval = art["holdout_cnb_evaluation"]["sep2024_horizon_adaptive_with_empirical_d2"]
        self.assertEqual(len(hor_eval["grouped_date_brier_ci95"]), 2)
        self.assertLess(hor_eval["brier_score"], art["holdout_cnb_evaluation"]["naive_binary"]["brier_score"])

    def test_horizon_adaptive_priors_consume_bucket_stats(self):
        pooled = p_miss(
            arr1=310, dep2=340, d1=10, stale=75, vis_km=None,
            use_horizon_priors=False, n=500, rng=random.Random(7),
        )
        adaptive = p_miss(
            arr1=310, dep2=340, d1=10, stale=75, vis_km=None,
            use_horizon_priors=True, n=500, rng=random.Random(7),
        )
        self.assertEqual(adaptive["components"]["horizon_bucket"], "60m+_extrapolated")
        self.assertFalse(pooled["components"]["horizon_priors_applied"])
        self.assertTrue(adaptive["components"]["horizon_priors_applied"])
        self.assertLess(adaptive["components"]["drift_min"], pooled["components"]["drift_min"])

    def test_load_horizon_priors_is_cached(self):
        from risk import load_horizon_priors
        load_horizon_priors.cache_clear()
        first = load_horizon_priors()
        info_after_first = load_horizon_priors.cache_info()
        second = load_horizon_priors()
        info_after_second = load_horizon_priors.cache_info()
        self.assertIs(first, second)
        self.assertEqual(info_after_first.misses, 1)
        self.assertEqual(info_after_second.hits, info_after_first.hits + 1)

    def test_handler_uses_horizon_adaptive_priors_for_stale_bucket(self):
        from risk import load_horizon_priors
        art = load_horizon_priors()
        expected_long = round(float(art["60m+_extrapolated"]["robust_sd_rate"]), 4)
        expected_short = round(float(art["10-20m"]["robust_sd_rate"]), 4)

        create = handler.lambda_handler(
            self._event("POST", "/trip", {"arr1": 310, "dep2": 340, "arr_pf": 3, "dep_pf": 4}),
            None,
        )
        tid = json.loads(create["body"])["trip_id"]

        now_s = int(time.time())
        now_ms = now_s * 1000
        # Seed aged ping (75 minutes ago -> 60m+_extrapolated bucket) directly in PINGS
        handler.PINGS.put_item(Item=handler.dec({
            "trip_id": tid, "observed_at": "1000000000001#1",
            "obs_min": 0, "obs_ts_ms": now_ms - 75 * 60000, "ingested_at_ms": now_ms - 75 * 60000,
            "delay": 10, "pf": 3, "vis": 1.0, "source": "test", "ttl": now_s + 3600,
        }))
        risk_long = handler.evaluate(tid)
        comp_long = risk_long["components"]
        self.assertTrue(comp_long["horizon_priors_applied"])
        self.assertEqual(comp_long["horizon_bucket"], "60m+_extrapolated")
        self.assertEqual(comp_long["stale_sd_rate"], expected_long)
        self.assertTrue(comp_long["horizon_extrapolated"])

        # Seed newer ping (15 minutes ago -> 10-20m bucket)
        handler.PINGS.put_item(Item=handler.dec({
            "trip_id": tid, "observed_at": "1000000000002#2",
            "obs_min": 60, "obs_ts_ms": now_ms - 15 * 60000, "ingested_at_ms": now_ms - 15 * 60000,
            "delay": 10, "pf": 3, "vis": 1.0, "source": "test", "ttl": now_s + 3600,
        }))
        risk_short = handler.evaluate(tid)
        comp_short = risk_short["components"]
        self.assertTrue(comp_short["horizon_priors_applied"])
        self.assertEqual(comp_short["horizon_bucket"], "10-20m")
        self.assertEqual(comp_short["stale_sd_rate"], expected_short)
        self.assertFalse(comp_short["horizon_extrapolated"])

if __name__ == "__main__":
    unittest.main()
