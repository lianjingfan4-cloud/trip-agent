"""Faults observed in the multi-agent runs, exercised without network calls or secrets."""

import threading
import unittest
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from trip import constraints, domain, venues, weather
from trip.agents import Supervisor
from trip.demo import Demo, sample
from trip.gateway import GatewayError
from trip.memory import MemoryManager
from trip.memory.profile import retrieve
from trip.workflow import scoped

INSTRUCTION = (
    "只调整第二天。把第一项游览推迟到10:30或更晚，保留熊猫基地，全天最多两项游览。"
    "保留第一天和第三天，住宿不变，全程费用不能增加。"
)


def request(instruction=INSTRUCTION):
    return dict(trip=sample() | {"days": Demo().days}, instruction=instruction)


def second_day(trip):
    return (domain.parse_date(trip["start_date"]) + timedelta(days=1)).isoformat()


def storm(trip):
    return {"days": {second_day(trip): {"code": 95, "rain": 95, "high": 13, "wind": 8}}}


def edit():
    day = Demo().days[1]
    day["activities"] = day["activities"][:2]
    day["activities"][0].update(time="10:30", duration_minutes=90)
    day["activities"][1]["time"] = "15:30"
    day["lodging"]["name"] = "不应应用的新住宿"
    day["weather_backup"] = "雷暴时改去室内的四川博物院，替换熊猫基地，预计少花110元。"
    return {"updates": [day], "summary": "保留熊猫基地，全程合计约 4770 元。"}


class Pipeline(Demo):
    model = "offline-test"

    def __init__(self, *drafts):
        super().__init__()
        self.drafts = iter(drafts)
        self.messages = []

    def ask(self, role, task, state, *args):
        self.messages.append((role, task, deepcopy(state)))
        if role == "行程规划":
            return next(self.drafts)
        return super().ask(role, task, state, *args)


@patch("trip.tools.secret", lambda *a: "")
class RegressionTests(unittest.TestCase):
    def test_backup_can_explicitly_keep_a_different_museum_later(self):
        for text in (
            "改为四川博物院，与下午成都博物馆分别安排",
            "改为四川博物院，成都博物馆仍按原时段游览",
            "四川博物院替代熊猫基地，午餐及成都博物馆安排照旧",
        ):
            self.assertFalse(weather.repeat_venue("成都博物馆", text))
            self.assertTrue(weather.repeat_venue("四川博物院", text))

    def test_diet_notes_list_only_the_unmentioned_preferences(self):
        meals = [
            dict(
                place="餐厅",
                meal_type="早餐",
                description="点素菜与米饭，向餐厅确认不含荤油且完全不辣。",
            ),
            dict(
                place="餐厅",
                meal_type="午餐",
                description="全素家常菜，向餐厅确认不含荤油、辣椒及辣味底料。",
            ),
            dict(place="餐厅", meal_type="晚餐", description="素食套餐，需核实调料。"),
        ]
        proposal = dict(days=[dict(day=1, meals=meals)], changed_days=[1], checks={"items": []})
        constraints.diet_reminder(proposal, {"饮食": "素食", "辣度": "不吃辣"})
        note = proposal["checks"]["items"][0]["detail"]
        self.assertIn("晚餐（不吃辣）", note)
        self.assertNotIn("早餐", note)
        self.assertNotIn("午餐", note)

    def test_guide_respects_days_same_city_and_budget(self):
        for n in range(1, 11):
            for origin in ("上海", "成都"):
                trip = sample() | dict(origin=origin, duration=n)
                guide = constraints.budget_guide(trip)
                self.assertEqual(guide["ticket_per_direction"] == 0, origin == "成都")
                self.assertEqual(guide["lodging_per_night"] == 0, n == 1)
                suggested = 2 * guide["ticket_per_direction"] + (n - 1) * guide["lodging_per_night"]
                suggested += n * sum(v for k, v in guide.items() if k.endswith("per_day"))
                self.assertLessEqual(suggested, trip["budget"] * 0.95)

    def test_backup_with_existing_museum_reports_overlap(self):
        proposal = edit()
        day = proposal["updates"][0]
        day["activities"][1]["place"] = "四川博物院"
        result = Supervisor(Pipeline(proposal), forecast=storm).run(request(), True)
        self.assertIn("backup_overlap", [x["id"] for x in result["checks"]["items"]])
        self.assertEqual(
            result["checks"]["weather_alternatives"][0]["also_scheduled"], ["四川博物院"]
        )

    def test_generation_does_not_serially_wait_for_needs(self):
        started = threading.Barrier(2, timeout=5)

        class Concurrent(Pipeline):
            def ask(self, role, task, state, *args):
                if role in ("需求分析", "美食"):
                    started.wait()
                if role == "需求分析":
                    return {"brief": "出发日轻松一些"}
                return super().ask(role, task, state, *args)

        model = Concurrent(dict(days=Demo().days, summary="初稿"))
        result = Supervisor(model, forecast=lambda _: {"days": {}}).run(sample())
        planner = next(ctx for role, _, ctx in model.messages if role == "行程规划")
        self.assertEqual(planner["brief"], "出发日轻松一些")
        self.assertEqual(len(planner["advice"]), 4)
        self.assertEqual(len(result["days"]), 3)

    def test_actual_clock_intervals_are_passed_to_review(self):
        draft = Demo().days
        last = draft[-1]
        last["transport_plan"] = "13:30出发到机场预留90分钟，预计17:30起飞"
        last["travel_legs"][0]["description"] = "预计17:30—20:30飞行"
        model = Pipeline(dict(days=draft, summary="初稿"))
        Supervisor(model, forecast=lambda _: {"days": {}}).run(sample())
        review = next(ctx for role, _, ctx in model.messages if role == "行程审查")
        checks = review["proposal"]["checks"]
        self.assertIn(
            dict(day=3, start="13:30", end="17:30", minutes=240), checks["transfer_intervals"]
        )
        self.assertEqual(len(checks["gaps"][3]), len(last["activities"]) + len(last["meals"]) - 1)
        day = dict(
            activities=[
                dict(time="09:00", place="武侯祠", duration_minutes=120),
                dict(time="11:45", place="锦里", duration_minutes=60),
            ],
            meals=[dict(time="13:30", place="附近", meal_type="午餐")],
        )
        self.assertEqual([i["minutes"] for i in constraints.agenda_gaps(day)], [45, 45])

    def test_backup_on_activity_survives_normalization_and_is_validated(self):
        original = edit()
        day = original["updates"][0]
        backup = day.pop("weather_backup")
        day["activities"][0]["weather_backup"] = backup
        model = Pipeline(original)
        result = Supervisor(model, forecast=storm).run(request(), True)
        self.assertIn(backup, result["days"][1]["weather_backup"])
        self.assertNotIn("weather_backup", result["days"][1]["activities"][0])
        self.assertIn("熊猫", result["checks"]["weather_alternatives"][0]["backup"])
        self.assertEqual(len(model.messages), 2)
        day["activities"][0]["weather_backup"] = {"malformed": True}
        with self.assertRaisesRegex(ValueError, "天气备选"):
            domain.clean_day(day, 2, 3)

    def test_repair_collects_independent_budget_and_meal_errors(self):
        trip = sample() | dict(custom_requirements="三餐均计入全程预算", budget=3900)
        issue = constraints.feedback({"days": Demo().days}, {"trip": trip}, "超预算")
        self.assertIn("补全早午晚三餐", issue)
        self.assertIn("超出280元", issue)
        self.assertFalse(constraints.full_board(trip, {"instruction": "取消早餐"}))
        self.assertFalse(constraints.full_board(trip | {"custom_requirements": "预算不含三餐"}, {}))

    def test_repair_generation_accepts_only_unambiguous_complete_day_patches(self):
        first = {"summary": "初稿", "days": Demo().days}
        first["days"][1]["weather_backup"] = "字" * 249
        patch_day = Demo().days[1]
        patch_day["weather_backup"] = "雷暴时用室内科技馆替换熊猫基地"
        model = Pipeline(first, {"updates": [patch_day], "summary": "修复"})
        result = Supervisor(model, forecast=storm).run(sample())
        self.assertEqual(result["days"][1], patch_day)
        self.assertNotEqual(first["days"][1], patch_day)
        planners = [x for x in model.messages if x[0] == "行程规划"]
        self.assertEqual(len(planners), 2)
        for _, prompt, _ in planners:
            self.assertIn('"days"', prompt)
            self.assertNotIn('"updates"', prompt)
            self.assertIn("240字", prompt)
        for bad in ([patch_day, patch_day], [dict(patch_day, day=4)], [], [None]):
            with self.assertRaises(ValueError):
                domain.restore_generation({"updates": bad}, first, 3)
        with self.assertRaises(ValueError):
            domain.restore_generation({"updates": [patch_day]}, {"days": [patch_day]}, 3)

    def test_partial_repair_still_checks_unedited_days(self):
        bad = Demo().days
        bad[2]["meals"][0]["time"] = "返程途中"
        model = Pipeline(dict(days=bad, summary="初稿"), edit())
        with self.assertRaisesRegex(GatewayError, "HH:MM"):
            Supervisor(model, forecast=storm).run(sample())

    def test_targeted_revision_two_roles_and_locks(self):
        inputs = request()
        model = Pipeline(edit())
        weather_source = Mock(side_effect=storm)
        result = Supervisor(model, forecast=weather_source).run(inputs, True)
        weather_source.assert_called_once()
        self.assertEqual([r for r, *_ in model.messages], ["行程规划", "行程审查"])
        _, prompt, ctx = model.messages[0]
        self.assertIn('"updates"', prompt)
        self.assertNotIn('"days"', prompt)
        self.assertEqual([d["day"] for d in ctx["current_days"]], [2])
        self.assertEqual(ctx["weather_guide"][second_day(inputs["trip"])]["rain"], 95)
        self.assertEqual(len(ctx["weather_guide"]), 1)
        self.assertEqual(ctx["unchanged_cost"], domain.total([model.days[0], model.days[2]]))
        self.assertEqual(result["days"][0], model.days[0])
        self.assertEqual(result["days"][2], model.days[2])
        self.assertEqual(result["days"][1]["lodging"], model.days[1]["lodging"])
        self.assertEqual(result["summary"], "全员费用按明细合计约 4180 元。")
        self.assertEqual(result["checks"]["weather_exposure"][0]["day"], 2)
        self.assertEqual(result["checks"]["weather_alternatives"][0]["day"], 2)
        self.assertIn("weather_backup", [item["field"] for item in result["changes"][0]["fields"]])
        self.assertEqual(result["checks"]["estimated_cost"], 4180)

    def test_more_than_time_change_routes_to_needs(self):
        for instruction in (
            "第二天换一家餐厅",
            "第二天晚点出发，再去博物馆",
            "第二天根据天气换景点",
            "第二天改去上海",
        ):
            data = request(instruction)
            state = dict(trip=data["trip"], revision=domain.scope(data, data["trip"]))
            self.assertFalse(constraints.time_revision(state))
        original = request()
        limits = domain.scope(original, original["trip"])
        limits["conversation"] = [{"role": "user", "text": "上次修改"}]
        self.assertFalse(constraints.time_revision(dict(trip=original["trip"], revision=limits)))

    def test_bad_time_missing_stop_and_count_are_returned_to_planner(self):
        for issue in ("time", "pinned", "limit"):
            invalid = edit()
            day = invalid["updates"][0]
            if issue == "time":
                day["activities"][0]["time"] = "10:00"
            elif issue == "pinned":
                day["activities"][0]["place"] = "四川博物院"
            else:
                day["activities"].append(
                    dict(day["activities"][0], time="17:30", place="春熙路", duration_minutes=60)
                )
            model = Pipeline(invalid, edit())
            result = Supervisor(model, forecast=storm).run(request(), True)
            self.assertEqual([r for r, *_ in model.messages], ["行程规划", "行程规划", "行程审查"])
            self.assertEqual(result["days"][1]["activities"][0]["time"], "10:30")

    def test_weather_and_closures_have_separate_sources_of_truth(self):
        for place in ("成都大熊猫繁育研究基地", "熊猫基地", "动物园"):
            self.assertTrue(weather.exposed({"place": place, "category": "室内"}))
        self.assertFalse(weather.exposed({"place": "熊猫博物馆", "category": "馆藏"}))
        day = edit()["updates"][0]
        day["activities"][0]["place"] = "四川科技馆"
        day["weather_backup"] = "雷暴解除后才可改去熊猫基地"
        days = [Demo().days[0], day, Demo().days[2]]
        guide = weather.guidance(sample(), storm(sample()))
        proposal = dict(days=days, changed_days=[2])
        self.assertEqual(
            weather.review(proposal, dict(weather_guide=guide), weather.outdoor_places(days)), []
        )
        self.assertEqual(weather.alternatives(days, guide)[0]["day"], 2)

    def test_outdoor_without_real_alternative_triggers_repair(self):
        bad = edit()
        bad["updates"][0]["weather_backup"] = "记得带雨具"
        model = Pipeline(bad, edit())
        result = Supervisor(model, forecast=storm).run(request(), True)
        self.assertTrue(
            any(x["status"] == "warning" and "室内备选" in x["message"] for x in result["trace"])
        )

    def test_time_conflict_and_explicit_three_meals(self):
        model = Pipeline(
            dict(days=Demo().days, summary="初稿"), dict(days=Demo().days, summary="复稿")
        )
        with self.assertRaisesRegex(GatewayError, "三餐"):
            Supervisor(model, forecast=storm).run(
                sample() | {"custom_requirements": "往返交通、两晚住宿和三餐均计入预算"}
            )

    def test_no_weather_tool_and_failure_of_optional_advice(self):
        class Incomplete(Pipeline):
            def ask(self, role, task, state, *args):
                if role == "景点":
                    self.weather_input = state["weather_guide"]
                    self.schemas = args[0]
                    return {}
                return super().ask(role, task, state, *args)

        model = Incomplete(dict(days=Demo().days, summary="测试"))
        result = Supervisor(model, forecast=lambda _: {"days": {}}).run(sample())
        self.assertEqual(model.schemas, [])
        self.assertEqual(len(model.weather_input), 3)
        self.assertTrue(
            any(x["agent"] == "sights" and x["status"] == "warning" for x in result["trace"])
        )

    def test_closure_is_blocked_for_generation_but_warned_on_protected_days(self):
        trip = sample() | {"start_date": "2026-12-29", "end_date": "2026-12-31"}
        first = Demo().days
        first[2]["activities"][0]["place"] = "成都金沙遗址博物馆"
        model = Pipeline(dict(days=first, summary="初稿"), dict(days=Demo().days, summary="修复"))
        with patch("trip.domain.today", return_value=domain.parse_date("2026-12-23")):
            result = Supervisor(model, forecast=lambda _: {"days": {}}).run(trip)
        self.assertTrue(
            any("闭馆" in x["message"] for x in result["trace"] if x["status"] == "warning")
        )
        self.assertEqual(result["days"][2]["activities"][0]["place"], "武侯祠")
        model = Pipeline(edit())
        data = request() | {"trip": trip | {"days": first}}
        result = Supervisor(model, forecast=storm).run(data, True)
        self.assertEqual(result["days"][2], first[2])
        self.assertEqual(result["checks"]["venue_references"][0]["status"], "closed")
        self.assertFalse(
            venues.notices(trip | dict(start_date="2027-05-01", end_date="2027-05-03"))
        )

    def test_memory_hotel_cost_is_not_an_override(self):
        items = {"hotel": {"value": "四星级酒店"}}
        trip = sample() | dict(custom_requirements="往返交通、两晚住宿和三餐均计入两人预算。")
        self.assertEqual(retrieve(items, trip, ""), {"hotel": "四星级酒店"})
        for override in ("这次住民宿", "住三星酒店", "酒店档次不限", "住宿不变", "换成经济型酒店"):
            self.assertEqual(retrieve(items, trip, override), {})
        with TemporaryDirectory() as tmp:
            file = Path(tmp, "m.db")
            MemoryManager(file, "1" * 32).manage(
                "learn", dict(text="我吃素，不吃辣，喜欢摄影，平时偏好四星级酒店。", version="0")
            )
            model = Pipeline(edit())
            data = request()
            result = Supervisor(model, forecast=storm, memory=MemoryManager(file, "1" * 32)).run(
                data, True
            )
            self.assertEqual(
                model.messages[0][2]["user_profile"],
                {"摄影": "喜欢", "辣度": "不吃辣", "饮食": "素食"},
            )
            self.assertIn("diet", [item["id"] for item in result["checks"]["items"]])
            self.assertNotIn("user_profile", result)

    def test_tools_receive_minimal_day_context(self):
        data = request()
        trip = data["trip"].copy()
        days = trip.pop("days")
        state = dict(
            trip=trip,
            current_days=days,
            previous_total=domain.total(days),
            revision=domain.scope(data, trip),
            weather=storm(trip),
            weather_guide=weather.guidance(trip, storm(trip)),
            indoor_priority_dates=[second_day(trip)],
        )
        context = scoped(state, "food")
        self.assertNotIn("conversation", context["revision"])
        self.assertEqual(len(context["current_days"]), 1)
        self.assertNotIn("lodging", context["current_days"][0])
        self.assertNotIn("transport_plan", context["current_days"][0])
        self.assertIn("conversation", state["revision"])
