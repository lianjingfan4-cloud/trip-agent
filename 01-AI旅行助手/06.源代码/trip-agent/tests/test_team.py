import json
import os
import threading
import unittest
import urllib.error
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from trip import domain, gateway, tools
from trip.agents import Supervisor
from trip.demo import Demo, sample
from trip.gateway import BadAnswer, Gateway, GatewayError, secret


def wet(trip):
    return {"status": "ok", "days": {trip["start_date"]: {"rain": 90, "code": 61}}}


def message(**values):
    return {"choices": [{"message": values, "finish_reason": "stop"}]}


class TravelRules(unittest.TestCase):
    def setUp(self):
        self.trip, self.days = sample(), Demo().days

    def test_input_ranges(self):
        for changes in [
            dict(duration=11),
            dict(duration=2),
            dict(party_size=True),
            dict(budget=0),
            dict(origin=" "),
            dict(start_date="2024-02-31"),
            dict(destination=123),
            dict(start_date=(domain.today() - timedelta(days=1)).isoformat()),
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                domain.read_trip(self.trip | changes)

    def test_meals_lodging_and_roundtrip(self):
        for key, bad in [
            ("meals", []),
            ("lodging", None),
            ("travel_legs", []),
            ("transport_cost", -1),
        ]:
            days = deepcopy(self.days)
            days[0][key] = bad
            with self.subTest(key=key), self.assertRaises(ValueError):
                domain.review(dict(days=days, summary="无效"), {"trip": self.trip})
        self.days[-1]["travel_legs"][0]["to"] = "北京"
        with self.assertRaisesRegex(ValueError, "起止城市"):
            domain.review(dict(days=self.days, summary="无效"), {"trip": self.trip})

    def test_activity_time_and_duplicates(self):
        day = self.days[0]
        for change in [
            dict(time="25:30"),
            dict(time="14:32"),
            dict(place="人民公园"),
            dict(cost=True),
            dict(duration_minutes=0),
            dict(time="23:59"),
        ]:
            invalid = deepcopy(day)
            invalid["activities"][1].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                domain.clean_day(invalid, 1, 3)

    def test_budget_and_previous_cap(self):
        self.assertEqual(domain.total(self.days), 4180)
        with self.assertRaisesRegex(ValueError, "超过预算"):
            domain.review(
                dict(days=self.days, summary="超出"), {"trip": self.trip | {"budget": 4179}}
            )
        limits = domain.scope(dict(instruction="第二天晚出发，费用不能增加"), self.trip)
        state = dict(trip=self.trip, current_days=self.days, revision=limits)
        with self.assertRaisesRegex(ValueError, "不能增加"):
            domain.review({"updates": [self.days[1] | {"transport_cost": 80}]}, state)

    def test_date_and_lock_scope(self):
        second = domain.parse_date(self.trip["start_date"]) + timedelta(days=1)
        limits = domain.scope(
            {
                "instruction": f"保留第一天，{second.month}月{second.day}日晚出发",
                "protected_days": [3],
            },
            self.trip,
        )
        self.assertEqual(limits["allowed_days"], [2])
        self.assertEqual(limits["protected_days"], [1, 3])
        cap = domain.scope({"instruction": "第二天晚出发且费用保持不变"}, self.trip)
        self.assertTrue(cap["keep_cost"])
        self.assertEqual(cap["allowed_days"], [2])
        for invalid in (
            {"instruction": "第四天晚点出发"},
            {"instruction": "第二天晚点出发", "protected_days": [2]},
            {"instruction": "随意调整", "protected_days": [1, 2, 3]},
        ):
            with self.assertRaises(ValueError):
                domain.scope(invalid, self.trip)

    def test_scope_enforced_even_when_model_disobeys(self):
        limits = domain.scope(dict(instruction="保留第一天，第二天晚出发"), self.trip)
        state = dict(trip=self.trip, current_days=self.days, revision=limits)
        for invalid in [[self.days[0]], [self.days[2]], [self.days[1]] * 2, [self.days[1]]]:
            with self.assertRaises(ValueError):
                domain.review(dict(updates=invalid, summary="越界"), state)

    def test_single_day_no_stay_and_same_city(self):
        trip = self.trip | dict(duration=1, end_date=self.trip["start_date"], origin="成都")
        day = self.days[2] | dict(day=1, travel_legs=[])
        answer = domain.review(dict(days=[day], summary="同城"), {"trip": trip})
        self.assertEqual(answer["checks"]["estimated_cost"], 320)


class Collaboration(unittest.TestCase):
    @patch("trip.tools.secret", return_value="a" * 32)
    @patch("trip.gateway.read_json")
    @patch("trip.tools.get", return_value={"status": "1", "pois": [{"name": "人民公园"}]})
    def test_parallel_team_and_tool_roundtrip(self, get, read, _):
        """Exercise real request formatting and all role handoffs without making a paid call."""
        trip = sample()
        gate = threading.Barrier(4, timeout=5)
        events = []

        def answer(request, timeout):
            body = json.loads(request.data)
            self.assertEqual(body["model"], "gpt-6.2-sol")
            self.assertEqual(request.full_url, "https://modelflare.dev/v1/chat/completions")
            self.assertEqual(request.get_header("Authorization"), "Bearer test-only")
            logs = body["messages"]
            role = logs[0]["content"].split("的", 1)[1].split("。", 1)[0]
            context = json.loads(logs[1]["content"])
            self.assertEqual(context["trip"]["party_size"], 2)
            self.assertEqual(context["trip"]["preferences"], trip["preferences"])
            if role == "需求分析":
                result = dict(brief="上海至成都", specialists=["sights"])
            elif role in ("景点", "美食", "住宿", "交通"):
                if len(logs) == 2:
                    gate.wait()
                self.assertEqual(context["indoor_priority_dates"], [trip["start_date"]])
                if role == "景点":
                    if len(logs) == 2:
                        self.assertNotIn("day_weather", str(body["tools"]))
                        self.assertIn("find_places", str(body["tools"]))
                        self.assertEqual(context["weather_guide"][trip["start_date"]]["rain"], 90)
                        return message(
                            tool_calls=[
                                {
                                    "id": "a1",
                                    "type": "function",
                                    "function": {
                                        "name": "find_places",
                                        "arguments": '{"keyword":"公园"}',
                                    },
                                }
                            ]
                        )
                    self.assertEqual(logs[-1]["role"], "tool")
                    self.assertEqual(logs[-1]["tool_call_id"], "a1")
                    self.assertEqual(
                        json.loads(logs[-1]["content"])["places"][0]["name"], "人民公园"
                    )
                result = dict(advice=role + "建议")
            elif role == "行程规划":
                self.assertEqual(len(context["advice"]), 4)
                self.assertEqual(context["advice"]["hotel"], "住宿建议")
                self.assertEqual(context["weather_guide"][trip["start_date"]]["rain"], 90)
                self.assertNotIn("weather", context)
                result = dict(summary="生成完成", days=Demo().days)
            else:
                self.assertEqual(role, "行程审查")
                self.assertEqual(context["proposal"]["checks"]["estimated_cost"], 4180)
                result = dict(ok=True, note="可行")
            return message(content=json.dumps(result))

        read.side_effect = answer
        model = Gateway(
            "test-only",
            base="https://modelflare.dev/v1",
            model="gpt-6.2-sol",
            provider="modelflare",
        )
        result = Supervisor(model, events.append, wet).run(trip)
        self.assertEqual(result["calls"], 8)
        self.assertEqual(events, result["trace"])
        self.assertNotIn("test-only", str(result))
        self.assertTrue(any(e["status"] == "tool" for e in events))

    @patch("trip.tools.secret", return_value="")
    def test_routing_memory_and_retry(self, _):
        trip = sample() | dict(days=Demo().days)
        original = deepcopy(trip)
        seen = []

        def ask(role, task, state, *args):
            seen.append(role)
            if role == "需求分析":
                self.assertEqual(len(state["revision"]["conversation"]), 6)
                self.assertEqual(state["revision"]["conversation"][-1]["text"], "7")
                return dict(brief="第二天晚出发", specialists=["transport"])
            if role == "交通":
                return dict(advice="乘地铁")
            if role == "行程规划":
                if "feedback" not in state:
                    return dict(updates=[trip["days"][0]], summary="非法")
                self.assertIn("受保护", state["feedback"]["issue"])
                self.assertIn("updates", state["feedback"]["previous_draft"])
                day = deepcopy(trip["days"][1])
                day["activities"][0]["time"] = "10:00"
                day["activities"][0]["duration_minutes"] = 120
                return dict(updates=[day], summary="延后")
            return dict(ok=True, note="通过")

        model = Mock(model="test", calls=5)
        model.ask.side_effect = ask
        request = dict(
            trip=trip,
            instruction="保留第一天，第二天晚出发",
            conversation=[dict(role="user", text=str(i)) for i in range(8)],
        )
        result = Supervisor(model, forecast=wet).run(request, revise=True)
        self.assertEqual(seen, ["需求分析", "交通", "行程规划", "行程规划", "行程审查"])
        self.assertEqual(result["changed_days"], [2])
        self.assertEqual(trip, original)
        self.assertEqual(result["days"][0], original["days"][0])

    def test_semantic_review_retry_is_bounded(self):
        class Reject(Demo):
            rejected = 0

            def ask(self, role, *args):
                if role == "行程审查":
                    self.rejected += 1
                    return dict(ok=False, note="调整衔接")
                return super().ask(role, *args)

        model = Reject()
        with self.assertRaisesRegex(GatewayError, "调整衔接"):
            Supervisor(model, forecast=wet).run(sample())
        self.assertEqual(model.rejected, 2)

    def test_demo_does_not_use_gateway(self):
        with patch("trip.gateway.read_json", side_effect=AssertionError):
            result = Supervisor(Demo(), forecast=wet).run(sample())
            self.assertEqual(result["calls"], 0)
            self.assertEqual(result["checks"]["estimated_cost"], 4180)


class ProviderTests(unittest.TestCase):
    def test_setup_does_not_overwrite_without_confirmation(self):
        from configure_key import save_key

        with TemporaryDirectory() as folder, patch("pathlib.Path.home", return_value=Path(folder)):
            path = save_key("modelflare", "test-only")
            self.assertEqual(path.read_text().strip(), "test-only")
            with patch("builtins.input", return_value="no"):
                self.assertIsNone(save_key("modelflare", "new"))
            self.assertEqual(path.read_text().strip(), "test-only")
            with self.assertRaises(ValueError):
                save_key("modelflare", "two lines")

    @patch("trip.tools.get")
    @patch("trip.tools.secret", return_value="a" * 32)
    def test_transport_tool_uses_search_results(self, _, get):
        city = tools.CityTools("成都", Mock())
        get.side_effect = [
            {"status": "1", "pois": [{"name": "甲", "location": "103,31"}]},
            {"status": "1", "pois": [{"name": "乙", "location": "104,31"}]},
            {"route": {"paths": [{"distance": "420", "cost": {"duration": "300"}}]}},
        ]
        result = city.call("transport", "walk_between", dict(start="甲", end="乙"))
        self.assertEqual(result["meters"], 420)
        self.assertEqual(result["seconds"], 300)
        self.assertEqual(get.call_args.kwargs["origin"], "103,31")

    def test_key_reading_and_repository_exclusion(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, {}):
            # Exercise the legacy path without reading a developer's provider-specific key.
            os.environ.pop(gateway.KEY_FILES[gateway.PROVIDER], None)
            path = Path(folder, "sample.key")
            os.environ["TRIP_AGENT_KEY_FILE"] = str(path)
            self.assertFalse(secret())
            path.write_text("test-only\n", encoding="utf-8")
            self.assertEqual(secret(), "test-only")
            path.write_text("two\nlines", encoding="utf-8")
            self.assertFalse(secret())
            os.environ["TRIP_AGENT_KEY_FILE"] = str(Path("web/favicon.svg").resolve())
            self.assertFalse(secret())

    def test_non_https_and_missing_key(self):
        with self.assertRaises(GatewayError):
            Gateway("")
        with self.assertRaises(GatewayError):
            Gateway("test-only", base="http://example.test/v1")

    @patch("trip.gateway.read_json")
    def test_gateway_errors_exclude_credentials(self, read):
        read.side_effect = urllib.error.HTTPError(
            "https://example.test", 401, "test-only", {}, None
        )
        with self.assertRaises(GatewayError) as raised:
            Gateway("test-only").complete([])
        self.assertNotIn("test-only", str(raised.exception))
        self.assertIn("401", str(raised.exception))

    def test_arbitrary_tool_rejected(self):
        model = Gateway("test-only")
        model.complete = Mock(
            return_value={"tool_calls": [{"id": "n", "function": {"name": "unknown"}}]}
        )
        execute = Mock()
        with self.assertRaises(BadAnswer):
            model.ask("测试", "JSON", {}, [tools.function("day_weather", "天气")], execute)
        execute.assert_not_called()

    @patch("trip.tools.get")
    @patch("trip.tools.secret", return_value="a" * 32)
    def test_amap_allowed_arguments_and_fallback(self, _, get):
        city = tools.CityTools("成都", Mock())
        get.return_value = {
            "status": "1",
            "pois": [{"name": "酒店", "address": "街道", "location": "1,2"}],
        }
        data = city.call("hotel", "find_places", {"keyword": "地铁站", "city": "其他城市"})
        self.assertEqual(data["places"][0]["name"], "酒店")
        self.assertEqual(get.call_args.kwargs["region"], "成都")
        self.assertEqual(get.call_args.kwargs["city_limit"], "true")
        self.assertNotIn("a" * 32, str(data))
        with self.assertRaises(ValueError):
            city.call("food", "walk_between", {})
        get.side_effect = OSError("unavailable")
        self.assertEqual(city.call("hotel", "find_places", {"keyword": "地铁站"}), data)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(
            city.call("hotel", "find_places", {"keyword": "民宿"})["status"], "unavailable"
        )

    @patch("trip.tools.get", side_effect=OSError)
    def test_weather_and_map_outages(self, get):
        with patch.dict(tools._CACHE, {}, clear=True):
            self.assertEqual(tools.weather(sample())["status"], "unavailable")
        result = tools.route(
            {"destination": "成都", "activities": Demo().days[0]["activities"]}
        )
        self.assertEqual(result["kind"], "sequence")
        self.assertEqual(len(result["points"]), 2)
