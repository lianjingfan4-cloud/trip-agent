"""Regression cases found while testing both branches and difficult itineraries."""

import unittest
from datetime import timedelta
from unittest.mock import Mock, patch

from trip import constraints, domain, fares, itinerary
from trip.agents import Supervisor
from trip.demo import Demo, sample


class EdgeCases(unittest.TestCase):
    @patch.dict("os.environ", TRIP_AGENT_BUDGET_POLICY="target")
    def test_legacy_budget_policy_cannot_override_saving_or_local_edits(self):
        state = {"trip": sample()}
        self.assertTrue(constraints.spend_target_requested(state))
        self.assertFalse(constraints.spend_target_requested(state, online=False))
        self.assertFalse(constraints.spend_target_requested(dict(state, revision={})))
        for instruction in ["尽量省钱", "不必用足预算", "能省则省", "不要用满预算"]:
            state["trip"]["custom_requirements"] = instruction
            self.assertFalse(constraints.spend_target_requested(state))

    @patch.dict("os.environ", TRIP_AGENT_BUDGET_POLICY="adaptive")
    def test_unrelated_negative_does_not_cancel_a_budget_goal(self):
        state = {"trip": sample()}
        self.assertFalse(constraints.spend_target_requested(state))
        state["trip"]["custom_requirements"] = "不要早起。请用足预算"
        self.assertTrue(constraints.spend_target_requested(state))

    def test_multiple_bounds_and_invalid_types_fail_before_any_paid_call(self):
        model = Mock(model="offline")
        for change in [
            dict(duration=11),
            dict(duration=0),
            dict(budget=99),
            dict(budget=100001),
            dict(budget=float("nan")),
            dict(party_size=True),
            dict(party_size=13),
            dict(start_date="9999-12-31"),
            dict(start_date="2027-02-29"),
            dict(start_date=(domain.today() + timedelta(days=366)).isoformat()),
            dict(end_date=sample()["start_date"]),
            dict(custom_requirements="文" * 301),
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                Supervisor(model).run(sample() | change)
        model.ask.assert_not_called()

    def test_max_inputs_and_city_alias(self):
        start = domain.today() + timedelta(days=365)
        request = sample() | dict(
            origin="成都市",
            destination="成都",
            party_size=12,
            budget=100000,
            duration=10,
            start_date=start.isoformat(),
            end_date=(start + timedelta(days=9)).isoformat(),
        )
        trip = domain.read_trip(request)
        self.assertEqual((trip["party_size"], trip["duration"], trip["budget"]), (12, 10, 100000))
        self.assertEqual(trip["origin"], trip["destination"])
        domain.check_travel_legs([{"travel_legs": []}], trip["origin"], trip["destination"], 1)

    def test_cross_year_scopes_and_out_of_range_day_never_broaden(self):
        trip = sample() | dict(start_date="2026-12-31", duration=3)
        for text in ("2027年 1 月 1 日晚起", "１月１日晚起", "第２天晚起"):
            limits = domain.scope({"instruction": text + "，其余不变"}, trip)
            self.assertEqual(limits["allowed_days"], [2])
            self.assertEqual(limits["protected_days"], [1, 3])
        for text in (
            "第十一天改时间",
            "第零天省钱",
            "第０天修改",
            "2026年1月1日晚起",
            "2027-01-03早起",
            "把第二天锁住，第二天晚出发",
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                domain.scope({"instruction": text}, trip)

    def test_old_main_unknown_duration_is_readable_but_new_quotes_must_be_positive(self):
        days = Demo().days
        days[0]["travel_legs"][0]["duration_minutes"] = 0
        normalized = domain.normalize(days, len(days))
        self.assertEqual(normalized[0]["travel_legs"][0]["duration_minutes"], 0)
        with self.assertRaisesRegex(ValueError, "交通时长"):
            domain.clean_day(days[0], 1, len(days))

    def test_booking_limits_are_calculated_from_meals_and_visits_not_amap_departures(self):
        day = dict(
            day=1,
            activities=[dict(time="10:00", duration_minutes=90)],
            meals=[
                dict(time="06:00", place="上海出发前"),
                dict(time="12:30", place="杭州餐厅"),
                dict(time="18:00", place="返程途中"),
            ],
        )
        outbound = dict(phase="去程", mode="高铁", duration_minutes=60)
        inbound = dict(outbound, phase="返程")
        self.assertIn("最晚 09:15 抵达", fares.connection_note(day, outbound))
        self.assertIn("最早 14:15 出发", fares.connection_note(day, inbound))
        self.assertIn("15:10", fares.connection_note(day, dict(inbound, mode="飞机")))
        self.assertFalse(fares.connection_note(day, dict(outbound, fare={"start": "08:00"})))
        self.assertTrue(fares._fits({"start": "07:45", "end": "09:15"}, "去程", day))
        self.assertFalse(fares._fits({"start": "07:45", "end": "09:16"}, "去程", day))
        self.assertFalse(fares._fits({"start": "14:14", "end": "15:14"}, "返程", day))
        self.assertTrue(fares._fits({"start": "14:15", "end": "15:15"}, "返程", day))
        for at, leg in [("00:15", outbound), ("22:30", inbound)]:
            day["activities"][0]["time"] = at
            with self.assertRaisesRegex(ValueError, "接驳"):
                fares.connection_note(day, leg)

    def test_no_misleading_cuisine_after_local_restaurant_matching(self):
        wishes = "成都当地美食，不辣"
        meal = dict(
            meal_type="午餐",
            place="人民公园附近",
            description="选择清淡川菜或成都小吃，点餐说明不放辣。",
        )
        self.assertEqual(itinerary._food_query(meal, wishes, "成都"), "小吃")
        fast_food = dict(name="快餐店", cuisine="西式快餐", location="104.02,30.65")
        args = dict(
            anchor=fast_food,
            onward=None,
            keyword="中餐厅",
            wishes=wishes,
            cost=18,
            budget=100,
            start=720,
            date="2026-12-23",
            cautious=False,
        )
        self.assertIsNone(itinerary.food_score(fast_food, **args))
        local = dict(fast_food, name="谭豆花", cuisine="中餐")
        self.assertIsNotNone(itinerary.food_score(local, **args))
        note = itinerary.matched_description(meal, local, wishes)
        self.assertNotIn("川菜", note)
        self.assertIn("不放辣", note)
        self.assertNotIn("西式快餐", note)

    @patch("trip.tools.get", side_effect=OSError)
    @patch("trip.tools.secret", return_value="")
    def test_offline_max_length_with_consent_and_no_model(self, *_):
        import server

        request = dict(
            origin="高密市",
            destination="高密",
            party_size=12,
            duration=10,
            budget=100000,
            sparse_policy="relaxed",
        )
        with patch("trip.gateway.read_json", side_effect=AssertionError):
            trip = server.example_trip(request)
        self.assertEqual(trip["calls"], 0)
        self.assertEqual(len(trip["days"]), 10)
        self.assertTrue(all(not day["travel_legs"] for day in trip["days"]))
        self.assertEqual(sum(bool(d["lodging"]) for d in trip["days"]), 9)
        self.assertEqual(trip["weather"]["status"], "unavailable")
        self.assertTrue(trip["checks"]["within_budget"])
