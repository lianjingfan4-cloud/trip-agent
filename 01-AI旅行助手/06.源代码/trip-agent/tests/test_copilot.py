import copy
import json
import unittest
from datetime import timedelta
from unittest.mock import patch

import server
from trip import domain
from trip.agents import Supervisor
from trip.demo import Demo
from trip.gateway import Gateway, GatewayError


class Proposals(Demo):
    """Feed the upstream validation fixtures through the compiled supervisor."""

    def __init__(self, *responses):
        super().__init__()
        self.responses = iter(responses)
        self.received = []

    def ask(self, role, task, state, *args):
        if role == "行程规划":
            self.received.append(state)
            return next(self.responses)
        return super().ask(role, task, state, *args)

    def run(self, payload, revise=False):
        return Supervisor(self, forecast=lambda trip: {"days": {}}).run(payload, revise)


def day(number, first="09:00", cost=20):
    return {
        "day": number,
        "title": f"第 {number} 天",
        "transport_cost": 20,
        "activities": [
            {"time": first, "place": f"地点 {number}A", "description": "城市漫步", "cost": cost,
             "category": "体验", "duration_minutes": 60},
            {"time": "13:00", "place": f"地点 {number}B", "description": "参观展览", "cost": 0,
             "category": "景点", "duration_minutes": 90},
        ],
    }


def complete_day(number, last=False):
    item = day(number)
    item["transport_plan"] = "地铁与步行"
    item["meals"] = [{"meal_type": "午餐", "time": "12:00", "place": "当地餐馆",
                      "description": "正餐估算", "cost": 60}]
    item["lodging"] = None if last else {"name": "经济型酒店", "area": "市中心",
        "description": "具体房源待查", "cost": 200}
    item["travel_legs"] = [{"phase": "返程" if last else "去程", "mode": "高铁",
        "from": "成都" if last else "上海", "to": "上海" if last else "成都",
        "description": "实际班次待查", "cost": 100, "duration_minutes": 180}]
    return item


def middle_day(number):
    item = complete_day(number)
    item["travel_legs"] = []
    return item


def future_range(days=2):
    start = domain.today() + timedelta(days=4)
    end = start + timedelta(days=days - 1)
    return start.isoformat(), end.isoformat()


def generate_payload(days=2, origin="上海", destination="成都"):
    start, end = future_range(days)
    return {"origin": origin, "destination": destination, "start_date": start, "end_date": end,
            "duration": days, "party_size": 3, "budget": 5000, "preferences": "美食、博物馆",
            "custom_requirements": "少走路"}


class CopilotValidationTests(unittest.TestCase):
    def setUp(self):
        # These rule tests use synthetic places. Stub retrieval, not validation;
        # real Chengdu/Gaomi evidence and rejection paths are tested separately.
        places = [{"id": f"fixture-{n}{letter}", "name": f"地点 {n}{letter}", "aliases": [],
                   "ticket": None, "source": "https://example.org/fixture", "source_label": "测试数据",
                   "checked_at": "2026-01-01T00:00:00Z"}
                  for n in range(1, 11) for letter in "AB"]
        retrieval = patch.object(server.facts, "context", return_value={"city": "测试城市", "places": places,
                                "policy": "strict", "note": "单元测试候选库"})
        retrieval.start()
        self.addCleanup(retrieval.stop)

    def test_date_range_and_group_budget_reach_model(self):
        start = domain.today() + timedelta(days=4)
        end = start + timedelta(days=1)
        payload = {"origin": "上海", "destination": "成都", "start_date": start.isoformat(), "end_date": end.isoformat(),
                   "duration": 2, "party_size": 3, "budget": 1000, "preferences": "美食、博物馆",
                   "custom_requirements": "少走路"}
        model = Proposals({"days": [complete_day(1), complete_day(2, last=True)], "summary": "轻松游"})
        result = model.run(payload)
        self.assertEqual(model.received[0]["trip"], payload)
        self.assertEqual(result["checks"]["estimated_cost"], 600)
        with self.assertRaisesRegex(ValueError, "1–10"):
            domain.read_trip(generate_payload(11))

    def test_time_conflict_is_rejected(self):
        item = complete_day(1)
        item["activities"][1]["time"] = "09:30"
        with self.assertRaisesRegex(ValueError, "时间冲突"):
            domain.clean_day(item, 1, 2)

    def test_budget_cap_is_enforced(self):
        with self.assertRaisesRegex(ValueError, "超过预算"):
            domain.check_budget([complete_day(1)], 100)
        with self.assertRaisesRegex(ValueError, "增加"):
            domain.check_budget([complete_day(1)], 500, maximum=50)
        with self.assertRaisesRegex(ValueError, "超过预算"):
            domain.check_budget([domain.clean_day(complete_day(1), 1, 2)], 300)

    def test_complete_plan_requires_meals_and_stay(self):
        incomplete = complete_day(1)
        del incomplete["meals"]
        with self.assertRaisesRegex(ValueError, "餐"):
            domain.clean_day(incomplete, 1, 2)
        incomplete = complete_day(1)
        incomplete["lodging"] = None
        with self.assertRaisesRegex(ValueError, "住宿"):
            domain.clean_day(incomplete, 1, 2)

    def test_conflicting_meal_is_moved_when_repair_enabled(self):
        item = complete_day(1)
        item["activities"][0]["duration_minutes"] = 240
        adjustments = []
        cleaned = domain.clean_day(item, 1, 2, adjustments=adjustments)
        self.assertEqual(
            adjustments, [{"day": 1, "meal_type": "午餐", "from": "12:00", "to": "14:30"}]
        )
        self.assertEqual(cleaned["meals"][0]["time"], "14:30")
        self.assertEqual(cleaned["activities"][0]["duration_minutes"], 240)
        self.assertEqual(item["meals"][0]["time"], "12:00")
        with self.assertRaisesRegex(ValueError, "时间冲突"):
            domain.clean_day(item, 1, 2)
        with self.assertRaisesRegex(ValueError, "时间冲突"):
            domain.clean_day(item, 1, 2, adjustments=[], wishes="午餐12:00")
        proposal = {"days": [item, complete_day(2, last=True)], "summary": "用餐微调"}
        result = Proposals(proposal).run(generate_payload())
        warning = next(x for x in result["checks"]["items"] if x["id"] == "meal_repair")
        self.assertEqual(warning["status"], "warning")
        self.assertIn("12:00 → 14:30", warning["detail"])

    def test_generic_placeholder_places_are_rejected(self):
        for place in (
            "城市中心公园",
            "市中心街区",
            "城市特色街区",
            "城市公园",
            "当地博物馆",
            "商业步行街",
        ):
            item = complete_day(1)
            item["activities"][0]["place"] = place
            cleaned = domain.clean_day(item, 1, 2)
            with self.assertRaisesRegex(ValueError, "泛化占位"):
                domain.check_place_quality([cleaned], {1})
        item["activities"][0]["place"] = "清河坊历史文化特色街区"
        domain.check_place_quality([item], {1})

    def test_repeated_place_on_different_days_is_rejected(self):
        first = domain.clean_day(complete_day(1), 1, 2)
        second = domain.clean_day(complete_day(2, last=True), 2, 2)
        second["activities"][0]["place"] = "地点1A"
        with self.assertRaisesRegex(ValueError, "重复"):
            domain.check_place_quality([first, second], {2})

    def test_budget_below_target_retried_then_marked_warning(self):
        payload = dict(generate_payload(), budget=1000, custom_requirements="希望用足预算")
        draft = {"days": [complete_day(1), complete_day(2, last=True)], "summary": "轻松游"}
        model = Proposals(draft, draft, draft)
        result = model.run(payload)
        self.assertEqual(len(model.received), 3)
        items = {item["id"]: item for item in result["checks"]["items"]}
        self.assertEqual(items["budget_target"]["status"], "warning")
        self.assertIn("60.0%", items["budget_target"]["detail"])
        self.assertEqual(result["checks"]["estimated_cost"], 600)
        saver = Proposals(draft)
        saver.run(dict(payload, custom_requirements="尽量省钱，不用花满预算"))
        self.assertEqual(len(saver.received), 1)

    def test_budget_within_target_band_passes_without_extra_retry(self):
        payload = dict(generate_payload(), budget=800, custom_requirements="充分利用预算")
        model = Proposals(
            {"days": [complete_day(1), complete_day(2, last=True)], "summary": "轻松游"}
        )
        result = model.run(payload)
        self.assertEqual(len(model.received), 1)
        items = {item["id"]: item for item in result["checks"]["items"]}
        self.assertEqual(items["budget_target"]["status"], "passed")
        self.assertIn("75.0%", items["budget_target"]["detail"])

    def test_meal_overlaps_activity_is_rejected(self):
        item = complete_day(1)
        item["meals"][0]["time"] = "09:30"
        with self.assertRaisesRegex(ValueError, "时间冲突"):
            domain.clean_day(item, 1, 2)

    def test_overlapping_meals_are_rejected(self):
        item = complete_day(1)
        item["meals"].append({"meal_type": "晚餐", "time": "12:30", "place": "附近餐馆",
                              "description": "规划估算", "cost": 80})
        with self.assertRaisesRegex(ValueError, "用餐时间冲突"):
            domain.clean_day(item, 1, 2)

    def test_activity_crossing_midnight_is_rejected(self):
        item = complete_day(1)
        item["activities"][1]["time"] = "23:30"
        item["activities"][1]["duration_minutes"] = 90
        with self.assertRaisesRegex(ValueError, "跨越午夜"):
            domain.clean_day(item, 1, 2)

    def test_zero_total_cost_is_rejected(self):
        item = complete_day(1)
        item["transport_cost"] = 0
        for activity in item["activities"]:
            activity["cost"] = 0
        for meal in item["meals"]:
            meal["cost"] = 0
        item["lodging"]["cost"] = 0
        for leg in item["travel_legs"]:
            leg["cost"] = 0
        with self.assertRaisesRegex(ValueError, "全部费用估算为 0"):
            domain.check_budget([item], 1000)

    def test_summary_total_must_match_structured_cost(self):
        for summary in ("全程按2人合计约4540元规划，预留余量。", "预算控制在5000元以内。", "估计¥4,679"):
            self.assertEqual(domain.summary_text(summary, 4680), "全员费用按明细合计约 4680 元。")
        self.assertEqual(domain.summary_text("慢游成都", 4680), "慢游成都")

    def test_wrong_travel_leg_direction_is_retried_then_rejected(self):
        first = complete_day(1)
        first["travel_legs"][0]["from"] = "北京"
        first["travel_legs"][0]["to"] = "广州"
        payload = generate_payload()
        draft = {"days": [first, complete_day(2, last=True)], "summary": "x"}
        model = Proposals(draft, draft)
        with self.assertRaisesRegex(GatewayError, "去程起终点应为 上海→成都"):
            model.run(payload)
        self.assertEqual(len(model.received), 2)

    def test_return_leg_in_wrong_day_is_rejected(self):
        days = [complete_day(1), middle_day(2), complete_day(3, last=True)]
        days[1]["travel_legs"] = [copy.deepcopy(days[0]["travel_legs"][0])]
        with self.assertRaisesRegex(ValueError, "第 2 天不应安排去程"):
            domain.check_travel_legs(days, "上海", "成都", 3)

    def test_station_names_are_accepted_for_travel_legs(self):
        first = complete_day(1)
        first["travel_legs"][0]["from"] = "上海虹桥站"
        first["travel_legs"][0]["to"] = "成都东站"
        last = complete_day(2, last=True)
        last["travel_legs"][0]["from"] = "成都东站"
        last["travel_legs"][0]["to"] = "上海虹桥站"
        days = [domain.clean_day(first, 1, 2),
                domain.clean_day(last, 2, 2)]
        domain.check_travel_legs(days, "上海", "成都", 2)

    def test_generate_returns_structured_checks_and_unverified_notice(self):
        payload = generate_payload()
        result = Proposals({"days": [complete_day(1), complete_day(2, last=True)], "summary": "轻松游"}).run(payload)
        items = {item["id"]: item for item in result["checks"]["items"]}
        for check_id in ("structure", "timeline", "travel_legs", "budget"):
            self.assertEqual(items[check_id]["status"], "passed")
        self.assertEqual(items["price_verification"]["status"], "unverified")
        self.assertIn("未接入", items["price_verification"]["detail"])

    @patch("trip.gateway.time.sleep")
    def test_malformed_json_error_is_retried(self, sleep):
        result = {"choices": [{"message": {"content": '{"brief":"重试成功"}'}}]}
        with patch("trip.gateway.read_json", side_effect=[{"choices": [{"message": {"content": "{"}}]}, result]) as read:
            model = Gateway("test-only")
            self.assertEqual(model.ask("需求分析", "JSON", {})["brief"], "重试成功")
        self.assertEqual(read.call_count, 2)

    def test_model_fatal_error_is_not_retried(self):
        from urllib.error import HTTPError

        for code in (400, 401, 402, 403):
            with patch("trip.gateway.read_json", side_effect=HTTPError("", code, "bad", {}, None)) as read:
                with self.assertRaisesRegex(GatewayError, str(code)):
                    Gateway("test-only").complete([])
                read.assert_called_once()

    def test_protected_day_in_natural_language(self):
        trip = generate_payload(3) | {"start_date": "2026-12-21"}
        for instruction in ("保留第一天，第二天晚点出发", "保留12月21日，12月22日晚点出发",
                            "第一天保持原样，第二天晚点出发", "第一天别动，第二天晚点出发"):
            limits = domain.scope(dict(instruction=instruction), trip)
            self.assertEqual(limits["protected_days"], [1])
            self.assertEqual(limits["allowed_days"], [2])
        for instruction in ("第二天晚点出发，其他天不变", "保留第一天，第二天晚点出发，其余天不变"):
            self.assertEqual(domain.scope(dict(instruction=instruction), trip)["protected_days"], [1, 3])

    def test_keep_cost_phrases(self):
        for instruction in ("预算不变，第二天晚点出发", "费用不增加", "花费不能增加", "总费用不变"):
            self.assertTrue(domain.scope(dict(instruction=instruction), generate_payload())["keep_cost"])
        self.assertFalse(domain.scope(dict(instruction="预算不要超，第二天晚点出发"), generate_payload())["keep_cost"])

    def test_revise_retries_and_preserves_locked_day(self):
        original = [complete_day(1), complete_day(2, last=True)]
        first, second = copy.deepcopy(original)
        first["activities"][0]["time"] = "10:00"
        second["activities"][0]["time"] = "10:30"
        model = Proposals({"updates": [first], "summary": "错误修改"}, {"updates": [second], "summary": "延后"})
        payload = {"trip": generate_payload() | {"days": original},
                   "instruction": "保留第一天，第二天晚点出发", "protected_days": [1], "keep_cost": True}
        result = model.run(payload, True)
        self.assertEqual(len(model.received), 2)
        self.assertEqual(result["changed_days"], [2])
        self.assertEqual(result["days"][0], original[0])
        self.assertTrue(result["checks"]["protected_days_unchanged"])
        self.assertTrue(result["checks"]["cost_not_increased"])
        self.assertEqual(result["changes"][0]["day"], 2)

    def test_revise_reports_only_actually_changed_days_and_fields(self):
        original = [complete_day(1), complete_day(2, last=True)]
        changed = copy.deepcopy(original[1])
        changed["activities"][0]["time"] = "10:00"
        payload = {"trip": generate_payload() | {"days": original},
                   "instruction": "第一天和第二天都轻松一点", "protected_days": [], "keep_cost": True}
        result = Proposals({"updates": [original[0], changed], "summary": "延后"}).run(payload, True)
        self.assertEqual(result["changed_days"], [2])
        self.assertEqual([item["day"] for item in result["changes"]], [2])
        self.assertEqual({x["field"] for x in result["changes"][0]["fields"]}, {"activities"})
        scope = next(item for item in result["checks"]["items"] if item["id"] == "scope")
        self.assertEqual(scope["status"], "passed")
        self.assertIn("受保护日期为无", scope["detail"])
        self.assertIn("实际变更为第 2 天", scope["detail"])

    def test_ten_day_complete_revise_payload_fits_body_limit(self):
        days = []
        for n in range(1, 11):
            day = complete_day(n, last=n == 10)
            if n not in (1, 10):
                day["travel_legs"] = []
            day["title"] = "城市深度漫游，核对开放时间和交通" * 3
            day["transport_plan"] = "地铁与步行为主，预留换乘和休息时间；费用为全员估算。" * 4
            for activity in day["activities"]:
                activity["description"] = "参观当地历史文化街区并自由安排用餐，开放时间和预约要求出行前核对。" * 4
            for meal in day["meals"]:
                meal["description"] = "当地特色餐饮，价格和营业时间以实际为准。" * 6
            if day["lodging"]:
                day["lodging"]["description"] = "建议选择地铁站周边交通便利的住宿，具体房源和房价待查询。" * 4
            for leg in day["travel_legs"]:
                leg["description"] = "建议预留充足时间，实际班次、票价和耗时以出行为准。" * 5
            days.append(day)
        payload = {"trip": {"origin": "上海", "destination": "成都", "start_date": "2026-12-30", "duration": 10,
                            "party_size": 4, "budget": 50000, "complete_plan": True, "days": days},
                   "instruction": "保留第一天，第二天晚点出发，其他天不变", "protected_days": [1], "keep_cost": True}
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.assertGreater(len(body), 24_000)
        self.assertLessEqual(len(body), server.MAX_BODY)


if __name__ == "__main__":
    unittest.main()
