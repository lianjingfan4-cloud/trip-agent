import copy
import json
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import server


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
    start = datetime.now(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=4)
    end = start + timedelta(days=days - 1)
    return start.isoformat(), end.isoformat()


def generate_payload(days=2, origin="上海", destination="成都"):
    start, end = future_range(days)
    return {"origin": origin, "destination": destination, "start_date": start, "end_date": end,
            "duration": days, "party_size": 3, "budget": 5000, "preferences": "美食、博物馆",
            "custom_requirements": "少走路"}


class CopilotValidationTests(unittest.TestCase):
    def test_date_range_and_group_budget_reach_model(self):
        start = datetime.now(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=4)
        end = start + timedelta(days=1)
        payload = {"origin": "上海", "destination": "成都", "start_date": start.isoformat(), "end_date": end.isoformat(),
                   "duration": 2, "party_size": 3, "budget": 1000, "preferences": "美食、博物馆",
                   "custom_requirements": "少走路"}
        with patch.object(server, "deepseek", return_value={"days": [complete_day(1), complete_day(2, last=True)], "summary": "轻松游"}) as mocked:
            result = server.generate(payload)
        prompt = mocked.call_args.args[0][1]["content"]
        self.assertIn("3人", prompt)
        self.assertIn("少走路", prompt)
        self.assertIn(start.isoformat(), prompt)
        self.assertEqual(result["checks"]["estimated_cost"], 600)
        with self.assertRaisesRegex(ValueError, "1–10 天"):
            server.trip_dates(start.isoformat(), (start + timedelta(days=10)).isoformat())

    def test_time_conflict_is_rejected(self):
        item = day(1)
        item["activities"][1]["time"] = "09:30"
        with self.assertRaisesRegex(ValueError, "时间冲突"):
            server.clean_day(item, 1)

    def test_budget_cap_is_enforced(self):
        with self.assertRaisesRegex(ValueError, "超过预算"):
            server.check_budget([day(1, cost=120)], 100)
        with self.assertRaisesRegex(ValueError, "增加"):
            server.check_budget([day(1, cost=80)], 500, maximum=50)
        with self.assertRaisesRegex(ValueError, "超过预算"):
            server.check_budget([server.clean_day(complete_day(1), 1)], 300)

    def test_complete_plan_requires_meals_and_stay(self):
        incomplete = complete_day(1)
        del incomplete["meals"]
        with self.assertRaisesRegex(ValueError, "餐"):
            server.clean_day(incomplete, 1, complete=True, overnight=True)
        incomplete = complete_day(1)
        incomplete["lodging"] = None
        with self.assertRaisesRegex(ValueError, "住宿"):
            server.clean_day(incomplete, 1, complete=True, overnight=True)

    def test_meal_overlaps_activity_is_rejected(self):
        item = complete_day(1)
        item["meals"][0]["time"] = "09:30"
        with self.assertRaisesRegex(ValueError, "时间冲突"):
            server.clean_day(item, 1, complete=True, overnight=True)

    def test_overlapping_meals_are_rejected(self):
        item = complete_day(1)
        item["meals"].append({"meal_type": "晚餐", "time": "12:30", "place": "附近餐馆",
                              "description": "规划估算", "cost": 80})
        with self.assertRaisesRegex(ValueError, "用餐时间冲突"):
            server.clean_day(item, 1, complete=True, overnight=True)

    def test_activity_crossing_midnight_is_rejected(self):
        item = complete_day(1)
        item["activities"][1]["time"] = "23:30"
        item["activities"][1]["duration_minutes"] = 90
        with self.assertRaisesRegex(ValueError, "跨越午夜"):
            server.clean_day(item, 1, complete=True, overnight=True)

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
            server.check_budget([item], 1000)

    def test_summary_total_must_match_structured_cost(self):
        with self.assertRaisesRegex(ValueError, "不一致"):
            server.validate_summary_total("全程按2人合计约4540元规划，预留余量。", 4680)
        server.validate_summary_total("全程按2人合计约4680元规划，预留余量。", 4680)
        server.validate_summary_total("全程预算控制在5000元以内。", 4680)

    def test_wrong_travel_leg_direction_is_retried_then_rejected(self):
        first = complete_day(1)
        first["travel_legs"][0]["from"] = "北京"
        first["travel_legs"][0]["to"] = "广州"
        payload = generate_payload()
        with patch.object(server, "deepseek", return_value={"days": [first, complete_day(2, last=True)], "summary": "x"}) as mocked:
            with self.assertRaisesRegex(RuntimeError, "去程起终点应为 上海→成都"):
                server.generate(payload)
        self.assertEqual(mocked.call_count, 2)

    def test_return_leg_in_wrong_day_is_rejected(self):
        days = [complete_day(1), middle_day(2), complete_day(3, last=True)]
        days[1]["travel_legs"] = [copy.deepcopy(days[0]["travel_legs"][0])]
        with self.assertRaisesRegex(ValueError, "第 2 天不应安排去程"):
            server.check_travel_legs(days, "上海", "成都", 3)

    def test_station_names_are_accepted_for_travel_legs(self):
        first = complete_day(1)
        first["travel_legs"][0]["from"] = "上海虹桥站"
        first["travel_legs"][0]["to"] = "成都东站"
        last = complete_day(2, last=True)
        last["travel_legs"][0]["from"] = "成都东站"
        last["travel_legs"][0]["to"] = "上海虹桥站"
        days = [server.clean_day(first, 1, complete=True, overnight=True),
                server.clean_day(last, 2, complete=True, overnight=False)]
        server.check_travel_legs(days, "上海", "成都", 2)

    def test_generate_returns_structured_checks_and_unverified_notice(self):
        payload = generate_payload()
        with patch.object(server, "deepseek", return_value={"days": [complete_day(1), complete_day(2, last=True)], "summary": "轻松游"}):
            result = server.generate(payload)
        items = {item["id"]: item for item in result["checks"]["items"]}
        for check_id in ("structure", "timeline", "travel_legs", "budget"):
            self.assertEqual(items[check_id]["status"], "passed")
        self.assertEqual(items["price_verification"]["status"], "unverified")
        self.assertIn("未接入", items["price_verification"]["detail"])

    def test_malformed_json_error_is_retried(self):
        payload = generate_payload()
        with patch.object(server, "deepseek", side_effect=[
                server.ModelRetryable("DeepSeek 返回的 JSON 无法解析，请重试"),
                {"days": [complete_day(1), complete_day(2, last=True)], "summary": "重试成功"}]) as mocked:
            result = server.generate(payload)
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(result["summary"], "重试成功")

    def test_model_fatal_error_is_not_retried(self):
        payload = generate_payload()
        with patch.object(server, "deepseek", side_effect=server.ModelFatal("DeepSeek 密钥或账户不可用")) as mocked:
            with self.assertRaisesRegex(server.ModelFatal, "密钥或账户不可用"):
                server.generate(payload)
        self.assertEqual(mocked.call_count, 1)

    def test_protected_day_in_natural_language(self):
        self.assertEqual(server.protected_days_in("保留第一天，第二天晚点出发", 3), {1})
        self.assertEqual(server.protected_days_in("保留12月21日，12月22日晚点出发", 3, "2026-12-21"), {1})
        self.assertEqual(server.referenced_days("12月22日晚点出发", 3, "2026-12-21"), {2})
        self.assertEqual(server.protected_days_in("第一天保持原样，第二天晚点出发", 3), {1})
        self.assertEqual(server.protected_days_in("第一天别动，第二天晚点出发", 3), {1})
        self.assertEqual(server.protected_days_in("第二天晚点出发，其他天不变", 3), {1, 3})
        self.assertEqual(server.protected_days_in("保留第一天，第二天晚点出发，其余天不变", 3), {1, 3})

    def test_keep_cost_phrases(self):
        for instruction in ("预算不变，第二天晚点出发", "费用不增加", "花费不能增加", "总费用不变"):
            self.assertTrue(server.wants_keep_cost(instruction), instruction)
        self.assertFalse(server.wants_keep_cost("预算不要超，第二天晚点出发"))

    def test_revise_retries_and_preserves_locked_day(self):
        original = [day(1), day(2)]
        wrong = {"updates": [day(1, "10:00")], "summary": "错误修改"}
        proposed = {"updates": [day(2, "10:30")], "summary": "第二天晚点出发"}
        payload = {"trip": {"destination": "成都", "duration": 2, "budget": 500, "days": original},
                   "instruction": "保留第一天，第二天晚点出发", "protected_days": [1], "keep_cost": True}
        with patch.object(server, "deepseek", side_effect=[wrong, proposed]) as mocked:
            result = server.revise(payload)
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(result["changed_days"], [2])
        self.assertEqual(result["days"][0], server.clean_day(original[0], 1))
        self.assertTrue(result["checks"]["protected_days_unchanged"])
        self.assertTrue(result["checks"]["cost_not_increased"])
        self.assertIn("changes", result)
        self.assertEqual(result["changes"][0]["day"], 2)

    def test_revise_reports_only_actually_changed_days_and_fields(self):
        original = [complete_day(1), complete_day(2, last=True)]
        changed = copy.deepcopy(original[1])
        changed["activities"][0]["time"] = "10:00"
        payload = {"trip": {"origin": "上海", "destination": "成都", "duration": 2, "party_size": 3,
                            "budget": 5000, "complete_plan": True, "days": original},
                   "instruction": "第一天和第二天都轻松一点", "protected_days": [], "keep_cost": True}
        with patch.object(server, "deepseek", return_value={"updates": [copy.deepcopy(original[0]), changed], "summary": "第二天晚点出发"}):
            result = server.revise(payload)
        self.assertEqual(result["changed_days"], [2])
        self.assertEqual([item["day"] for item in result["changes"]], [2])
        fields = {item["field"] for item in result["changes"][0]["fields"]}
        self.assertEqual(fields, {"activities"})
        scope = next(item for item in result["checks"]["items"] if item["id"] == "scope")
        self.assertEqual(scope["status"], "passed")
        self.assertIn("受保护：无", scope["detail"])
        self.assertIn("实际变更：第 2 天", scope["detail"])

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
