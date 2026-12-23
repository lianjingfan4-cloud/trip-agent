"""Isolated provider, quota and HTTP capacity tests. No external services are used."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import server
from trip import tools
from trip.domain import today
from trip.gateway import Gateway, GatewayError, valid_amap_key


def response(message="{}", finish="stop"):
    return {
        "choices": [{"message": {"content": message}, "finish_reason": finish}],
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 15,
            "prompt_tokens_details": {"cached_tokens": 25},
        },
    }


class GatewayTests(unittest.TestCase):
    @patch("trip.gateway.time.sleep")
    def test_transient_failures_retry_once_and_count_usage(self, sleep):
        for failure in [
            TimeoutError("private url"),
            HTTPError("", 408, "private url", {}, None),
            HTTPError("", 429, "private url", {}, None),
            HTTPError("", 502, "private url", {}, None),
            response("not a JSON object"),
            response("{}", finish="length"),
        ]:
            with (
                self.subTest(failure=type(failure)),
                patch("trip.gateway.read_json", side_effect=[failure, response()]),
            ):
                g = Gateway("test-only")
                self.assertEqual(g.ask("交通", "任务", {}), {})
                reported = 2 if isinstance(failure, dict) else 1
                self.assertEqual(g.calls, 2)
                self.assertEqual(
                    g.usage,
                    dict(
                        input_tokens=100 * reported,
                        output_tokens=15 * reported,
                        cached_tokens=25 * reported,
                        reported_calls=reported,
                        retries=1,
                    ),
                )

    @patch("trip.gateway.time.sleep")
    def test_persistent_timeout_is_safe_and_bounded(self, sleep):
        with patch("trip.gateway.read_json", side_effect=TimeoutError("private url")) as fetch:
            g = Gateway("test-only")
            with self.assertRaises(GatewayError) as raised:
                g.complete([])
            self.assertNotIn("private url", str(raised.exception))
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(g.usage["reported_calls"], 0)
            sleep.assert_called_once()

    @patch("trip.gateway.read_json", return_value=response())
    def test_global_budget_and_parallel_counter(self, read):
        g = Gateway("test-only")

        def job(_):
            try:
                g.complete([])
                return 1
            except GatewayError:
                return 0

        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(pool.map(job, range(22))), 16)
        self.assertEqual(read.call_count, 16)
        self.assertEqual(g.usage["input_tokens"], 1600)
        self.assertEqual(g.usage["cached_tokens"], 400)
        expired = Gateway("test-only")
        expired.deadline = 0
        with self.assertRaisesRegex(GatewayError, "上限"):
            expired.complete([])
        self.assertEqual(expired.calls, 0)


def poi(name, **business):
    return {
        "name": name,
        "adname": "青羊区",
        "address": "示例路",
        "location": "104,30",
        "business": business,
    }


def results(*places):
    return {"status": "1", "pois": list(places)}


class CityTests(unittest.TestCase):
    def setUp(self):
        self.report = Mock()
        with patch("trip.tools.secret", return_value="a" * 32):
            self.city = tools.CityTools("成都", self.report)

    def test_key_format_and_local_example(self):
        for value in ["", "abc", " " * 32, "a" * 33, "雪" * 32]:
            self.assertFalse(valid_amap_key(value))
        with patch("trip.tools.secret", return_value="not-a-valid-key") as key:
            self.assertFalse(tools.CityTools("成都", self.report, enabled=False).schemas("sights"))
            key.assert_not_called()
            city = tools.CityTools("成都", self.report)
            self.assertIn("格式", city.issue)
            self.assertFalse(city.schemas("sights"))
        self.assertEqual(self.city.schemas("needs"), [])
        with self.assertRaisesRegex(ValueError, "无权"):
            self.city.call("food", "walk_between", {})

    @patch("trip.tools.amap_get")
    def test_v5_exact_poi_hours_and_single_flight(self, fetch):
        fetch.return_value = results(
            poi("成都博物馆", opentime_today="09:00–17:00", opentime_week="周二至周日 09:00–18:00")
        )

        def lookup(_):
            return self.city.call("sights", "find_places", {"keyword": "成都博物馆"})

        with ThreadPoolExecutor(4) as pool:
            responses = list(pool.map(lookup, range(4)))
        fetch.assert_called_once()
        self.assertIn("/v5/place/text", fetch.call_args.args[1])
        self.assertEqual(fetch.call_args.kwargs["region"], "成都")
        self.assertEqual(fetch.call_args.kwargs["show_fields"], "business")
        self.assertTrue(all(r["source"] == "高德地图" for r in responses))
        self.assertEqual(set(responses[0]["places"][0]), {"name", "adname", "address"})
        self.assertEqual(self.city.counts, {"search": 1, "walk": 0, "cache_hits": 3})
        current = self.city.hours("成都博物馆", today().isoformat())
        later = self.city.hours("成都博物馆", (today() + timedelta(days=3)).isoformat())
        self.assertIn("17:00", current["hours"])
        self.assertNotIn("17:00", later["hours"])
        self.assertIn("周二", later["hours"])
        self.assertEqual(later["status"], "reference")
        self.assertEqual(fetch.call_count, 1)

    @patch("trip.tools.amap_get")
    def test_no_partial_match_no_guessing_and_limited_lookups(self, fetch):
        fetch.return_value = results(poi("成都博物馆", opentime_today="08:00"))
        date = (today() + timedelta(days=1)).isoformat()
        self.assertIsNone(self.city.hours("成都博物馆东门", today().isoformat()))
        self.assertIsNone(self.city.hours("成都博物馆", date))
        for name in ("茶楼", "博物馆甲", "博物馆乙", "博物馆丙", "博物馆丁"):
            self.assertIsNone(self.city.hours(name, date))
        self.assertEqual(fetch.call_count, 3)

    @patch("trip.tools.amap_get")
    def test_walk_and_shared_lookup_caps(self, fetch):
        def provider(kind, url, **args):
            if kind == "search":
                return results(poi(args["keywords"]) | {"location": f"10{args['keywords']},30"})
            self.assertIn("/v5/direction/walking", url)
            return {
                "status": "1",
                "route": {"paths": [{"distance": "1500", "cost": {"duration": "900"}}]},
            }

        fetch.side_effect = provider

        def walk(a, b):
            return self.city.call("transport", "walk_between", dict(start=a, end=b))

        first = walk("1", "2")
        self.assertEqual((first["meters"], first["seconds"]), (1500, 900))
        self.assertEqual(first, walk("1", "2"))
        self.assertEqual(self.city.counts, dict(search=2, walk=1, cache_hits=3))
        walk("2", "3")
        self.assertEqual(walk("3", "4")["status"], "unavailable")
        for keyword in ("5", "6", "7", "8"):
            last = self.city.call("food", "find_places", dict(keyword=keyword))
        self.assertEqual(last["status"], "unavailable")
        self.assertEqual(self.city.counts["search"], 6)
        self.assertEqual(self.city.counts["walk"], 2)
        self.assertEqual(fetch.call_count, 8)

    @patch("trip.tools.amap_get")
    def test_auth_or_transport_failure_stops_repeated_spend(self, fetch):
        fetch.return_value = {"status": "0", "infocode": "10001", "info": "sensitive error"}
        for name in ("成都博物馆", "熊猫基地"):
            result = self.city.call("sights", "find_places", {"keyword": name})
            self.assertEqual(result, {"status": "unavailable", "source": "高德地图"})
        self.assertIn("10001", self.city.issue)
        self.assertNotIn("sensitive", self.city.issue)
        self.assertNotIn(self.city.key, str(self.report.call_args_list))
        fetch.assert_called_once()

    @patch.dict("trip.tools._AMAP_NEXT", clear=True)
    @patch("trip.tools.time.monotonic", return_value=10.0)
    @patch("trip.tools.time.sleep")
    @patch("trip.tools.get", return_value={})
    def test_rate_limit_is_process_wide_per_service(self, get, sleep, clock):
        for kind in ["search", "search", "walk", "search"]:
            tools.amap_get(kind, "test")
        self.assertEqual(get.call_count, 4)
        self.assertEqual(sleep.call_count, 2)
        self.assertAlmostEqual(sleep.call_args_list[0].args[0], 0.35)
        self.assertAlmostEqual(sleep.call_args_list[1].args[0], 0.70)


class CapacityTests(unittest.TestCase):
    @patch.dict("server.RECENT", clear=True)
    @patch("server.time.monotonic", return_value=1000)
    def test_independent_limits_and_expiry(self, clock):
        def try_request(endpoint, client="A"):
            slot, code = server.reserve("/api/" + endpoint, client)
            if slot:
                slot.release()
            return code

        for _ in range(server.LIMITS["generate"]):
            self.assertEqual(try_request("trips/generate"), 200)
        self.assertEqual(try_request("trips/generate"), 429)
        self.assertEqual(try_request("trips/generate", "B"), 200)
        self.assertEqual(try_request("trips/revise"), 200)
        self.assertEqual(try_request("weather/forecast"), 200)
        clock.return_value += 60
        self.assertEqual(try_request("trips/generate"), 200)
        self.assertEqual(len(server.RECENT), 1)

    @patch.dict("server.RECENT", clear=True)
    def test_busy_planners_do_not_starve_weather(self):
        for path in ("/api/trips/generate", "/api/trips/revise"):
            slot, code = server.reserve(path, "planner")
            self.assertEqual(code, 200)
            self.addCleanup(slot.release)
        self.assertEqual(server.reserve("/api/trips/generate", "waiting"), (None, 503))
        auxiliary, code = server.reserve("/api/weather/forecast", "waiting")
        self.assertEqual(code, 200)
        self.addCleanup(auxiliary.release)
        self.assertNotIn(("waiting", "generate"), server.RECENT)
