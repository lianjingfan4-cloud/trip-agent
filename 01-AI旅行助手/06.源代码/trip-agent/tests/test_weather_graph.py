"""Exercise the real LangGraph topology with deterministic providers."""

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

import server
from trip import domain, tools, weather
from trip.agents import Supervisor, WORKFLOW
from trip.demo import Demo, sample
from trip.gateway import GatewayError


def forecast(code):
    def query(trip):
        return {"status": "partial", "days": {trip["start_date"]: {"code": code, "rain": 0, "high": 28}}}

    return query


class ForecastTests(unittest.TestCase):
    def test_weather_factors(self):
        for values, factor, level in (
            ({"code": 95}, "雷暴", "alert"),
            ({"code": 66}, "冻雨", "alert"),
            ({"code": 86}, "大雪", "alert"),
            ({"code": 71}, "雪", "caution"),
            ({"code": 80}, "阵雨", "caution"),
            ({"code": 45}, "雾", "caution"),
            ({"wind": 40}, "大风", "caution"),
            ({"wind": 60}, "大风", "alert"),
            ({"low": 0}, "低温", "caution"),
            ({"high": 33}, "高温", "caution"),
            ({"code": 2, "rain": 50}, "降水概率较高", "caution"),
        ):
            with self.subTest(values=values):
                info = weather.analyze_day(values)
                self.assertEqual(info["level"], level)
                self.assertIn(factor, info["factors"])
        self.assertEqual(weather.analyze_day({"code": 0, "rain": 0})["level"], "normal")
        self.assertEqual(weather.analyze_day({"code": None, "rain": None})["level"], "unknown")

    @patch("trip.tools.get")
    def test_provider_cache_missing_fields_partial_and_zero(self, get):
        trip = sample()
        start = trip["start_date"]
        get.side_effect = [
            {"results": [{"latitude": 30.6, "longitude": 104.0}]},
            {
                "daily": {
                    "time": [start, trip["end_date"]],
                    "weather_code": [0, None],
                    "temperature_2m_min": [0],
                    "wind_speed_10m_max": [55, None],
                    "precipitation_probability_max": [0, 101],
                    "temperature_2m_max": [float("nan"), "异常"],
                }
            },
        ]
        with patch.dict(tools._CACHE, {}, clear=True):
            result = server.run("/api/weather/forecast", trip)
            self.assertEqual(tools.weather(trip)["status"], "partial")
        self.assertEqual(get.call_count, 2)
        self.assertIn("wind_speed_10m_max", get.call_args.kwargs["daily"])
        self.assertEqual(
            result["days"][start], {"code": 0, "high": None, "low": 0, "wind": 55, "rain": 0}
        )
        self.assertEqual(result["guidance"][start]["factors"], ["低温", "大风"])
        self.assertEqual(result["guidance"][trip["end_date"]]["level"], "unknown")
        self.assertEqual(len(result["guidance"]), 3)

    @patch("trip.tools.get", side_effect=AssertionError)
    def test_long_range_skips_provider(self, get):
        start = (domain.today() + timedelta(days=20)).isoformat()
        response = server.run(
            "/api/weather/forecast", dict(destination="杭州", start_date=start, end_date=start)
        )
        self.assertEqual(response["status"], "out_of_range")
        self.assertEqual(response["guidance"][start]["level"], "unknown")
        get.assert_not_called()

    def test_weather_backup_validation(self):
        day = Demo().days[0]
        with self.assertRaisesRegex(ValueError, "天气备选"):
            domain.clean_day(dict(day, weather_backup="a" * 241), 1, 3)
        self.assertEqual(
            domain.clean_day(dict(day, weather_backup="改去室内展览"), 1, 3)["weather_backup"],
            "改去室内展览",
        )


class GraphTests(unittest.TestCase):
    def setUp(self):
        stub = patch("trip.tools.secret", return_value="")
        stub.start()
        self.addCleanup(stub.stop)

    def test_compiled_graph_and_parallel_paths(self):
        nodes = set(WORKFLOW.get_graph().nodes)
        self.assertTrue(
            {"weather_analysis", "weather_review", "needs", "dispatch", "compose", "repair", "audit"}
            <= nodes
        )
        barrier = threading.Barrier(2, timeout=3)

        def parallel_weather(trip):
            barrier.wait()
            return forecast(61)(trip)

        roles = {}

        class Capture(Demo):
            def ask(self, role, task, state, *args):
                if role == "需求分析":
                    barrier.wait()
                roles[role] = state
                return super().ask(role, task, state, *args)

        trip = sample()
        result = Supervisor(Capture(), forecast=parallel_weather).run(trip)
        self.assertEqual(len(roles), 7)
        self.assertEqual(len(roles["行程规划"]["advice"]), 4)
        for role, state in roles.items():
            if role != "需求分析":
                self.assertTrue(state["weather_guide"][trip["start_date"]]["indoor"])
            self.assertNotIn("attempt", state)
        self.assertEqual(result["checks"]["weather_exposure"][0]["places"], ["人民公园"])
        self.assertEqual(result["weather_guide"][trip["end_date"]]["level"], "unknown")

    def test_weather_review_routes_only_planner_back_then_audits(self):
        seen = []

        class Retry(Demo):
            model = "graph-test"

            def ask(self, role, task, state, *args):
                seen.append(role)
                if role == "行程规划" and "feedback" in state:
                    self.reason = state["feedback"]["issue"]
                    self.days[0]["weather_backup"] = "用四川博物院替换人民公园，门票另核实"
                return super().ask(role, task, state, *args)

        model = Retry()
        result = Supervisor(model, forecast=forecast(95)).run(sample())
        self.assertIn("第1天", model.reason)
        self.assertIn("雷暴", model.reason)
        self.assertEqual(seen.count("需求分析"), 1)
        self.assertEqual(seen.count("景点"), 1)
        self.assertEqual(seen.count("行程规划"), 2)
        self.assertEqual(seen.count("行程审查"), 1)
        self.assertTrue(result["checks"]["weather_exposure"][0]["has_backup"])
        self.assertEqual(result["checks"]["estimated_cost"], 4180)

    def test_unresolved_storm_is_bounded(self):
        model = Demo()
        model.model = "graph-test"
        with self.assertRaisesRegex(GatewayError, "天气|雷暴"):
            Supervisor(model, forecast=forecast(95)).run(sample())

    def test_storm_on_protected_day_is_advisory(self):
        model = Demo()
        model.model = "graph-test"
        trip = sample() | {"days": deepcopy(model.days)}
        result = Supervisor(model, forecast=forecast(95)).run(
            dict(trip=trip, protected_days=[1], instruction="第二天晚点出发"), True
        )
        self.assertEqual(result["changed_days"], [2])
        self.assertEqual(result["days"][0], trip["days"][0])
        self.assertEqual(result["checks"]["weather_exposure"][0]["day"], 1)
        self.assertFalse(any(row["agent"] == "sights" for row in result["trace"]))

    def test_weather_timeout_does_not_block_plan(self):
        def timeout(_):
            raise TimeoutError

        result = Supervisor(Demo(), forecast=timeout).run(sample())
        self.assertEqual(result["weather"]["status"], "unavailable")
        self.assertTrue(all(item["level"] == "unknown" for item in result["weather_guide"].values()))
        self.assertEqual(result["checks"]["weather_exposure"], [])
        self.assertEqual(result["outdoor_places"][1], ["人民公园"])
        self.assertEqual(len(result["days"]), 3)

    def test_requests_share_no_runtime_context(self):
        barrier = threading.Barrier(2, timeout=4)

        def plan(code):
            def query(trip):
                barrier.wait()
                return forecast(code)(trip)

            logs = []
            result = Supervisor(Demo(), emit=logs.append, forecast=query).run(sample())
            self.assertEqual(result["trace"], logs)
            return next(iter(result["weather_guide"].values()))["label"]

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(plan, [95, 0])), ["雷暴", "晴"])
