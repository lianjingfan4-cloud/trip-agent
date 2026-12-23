import copy
import unittest
from unittest.mock import patch

from test_copilot import Proposals, complete_day, generate_payload

import facts
import server
from trip import domain, tools
from trip.agents import Supervisor
from trip.demo import Demo, sample
from trip.gateway import GatewayError


def activity(name, **extra):
    return {
        "time": "09:30",
        "place": name,
        "description": "测试活动",
        "category": "景点",
        "duration_minutes": 60,
        "cost": 20,
        **extra,
    }


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        facts._cache.clear()
        self.addCleanup(facts._cache.clear)
        for target in ("trip.tools.get", "trip.tools.secret"):
            mocked = patch(
                target, side_effect=OSError if target.endswith(".get") else None, return_value=""
            )
            mocked.start()
            self.addCleanup(mocked.stop)
        # All unit tests are deterministic and offline; explicit live probes are separate.
        offline = patch.object(facts.urllib.request, "urlopen", side_effect=OSError("offline"))
        offline.start()
        self.addCleanup(offline.stop)

    def test_gaomi_ten_days_stops_before_model(self):
        payload = generate_payload(10, destination="高密")
        model = Proposals()
        with patch.object(model, "ask") as ask:
            with self.assertRaises(facts.CoverageError) as error:
                model.run(payload)
        self.assertEqual(error.exception.details["candidate_count"], 4)
        self.assertEqual(error.exception.details["recommended_days"], 2)
        self.assertIn("不代表当地只有", str(error.exception))
        ask.assert_not_called()

    @patch("facts.world.places_for", return_value=([], "无开放数据", None))
    def test_no_candidates_is_not_fixed_by_relaxing(self, world_lookup):
        with self.assertRaises(facts.CoverageError) as error:
            facts.context("未收录的测试县", 10, "relaxed")
        self.assertFalse(error.exception.details["can_relax"])

    def test_aliases_are_deduplicated_across_days(self):
        days = [
            {"day": 1, "activities": [activity("武侯祠")]},
            {"day": 2, "activities": [activity("成都武侯祠博物馆")]},
        ]
        with self.assertRaisesRegex(ValueError, "跨日期重复"):
            facts.ground(days, facts.context("成都"), 2)

    def test_model_cannot_forge_place_id_for_invented_name(self):
        with self.assertRaisesRegex(ValueError, "不在当前"):
            facts.ground(
                [{"day": 1, "activities": [activity("高密梦幻大峡谷", place_id="gm-1")]}],
                facts.context("高密"),
                2,
            )
        with self.assertRaisesRegex(ValueError, "不匹配"):
            facts.ground(
                [{"day": 1, "activities": [activity("莫言旧居", place_id="gm-2")]}],
                facts.context("高密"),
                2,
            )

    def test_free_days_need_consent(self):
        days = [
            {"day": 1, "activities": [activity("自由安排（不指定景点）", kind="free_time", cost=0)]}
        ]
        with self.assertRaisesRegex(ValueError, "明确同意"):
            facts.ground(days, facts.context("高密"), 2)
        facts.ground(days, facts.context("高密", policy="relaxed"), 2)

    def test_consented_empty_day_becomes_rest_without_changing_meals(self):
        raw = complete_day(1)
        raw["activities"] = []
        raw["meals"][0]["time"] = "10:30"
        ctx = facts.context("高密", policy="relaxed")
        result = facts.normalize_free_day(raw, ctx)
        cleaned = domain.clean_day(result, 1, 2)
        self.assertEqual(cleaned["activities"][0]["kind"], "free_time")
        self.assertEqual(cleaned["activities"][0]["time"], "14:00")
        self.assertEqual(result["meals"], raw["meals"])
        self.assertEqual(raw["activities"], [])
        with self.assertRaisesRegex(ValueError, "1–6"):
            domain.clean_day(facts.normalize_free_day(raw, facts.context("高密")), 1, 2)

    def test_fixed_free_label_without_model_kind_still_requires_consent(self):
        raw = complete_day(1)
        raw["activities"] = [activity("自由安排（不指定景点）", cost=0)]
        day = domain.clean_day(raw, 1, 2)
        self.assertEqual(day["activities"][0]["kind"], "free_time")
        with self.assertRaisesRegex(ValueError, "明确同意"):
            facts.ground([day], facts.context("高密"), 1)
        facts.ground([day], facts.context("高密", policy="relaxed"), 1)

    def test_multiple_free_rows_normalize_to_one_rest_day_but_real_duplicates_reject(self):
        raw = complete_day(1)
        raw["activities"] = [
            activity("自由安排（不指定景点）", cost=0),
            activity("自由安排（不指定景点）", time="14:00", cost=0),
        ]
        ctx = facts.context("高密", policy="relaxed")
        cleaned = domain.clean_day(facts.normalize_free_day(raw, ctx), 1, 2)
        self.assertEqual(len(cleaned["activities"]), 1)
        facts.ground([cleaned], ctx, 1)
        raw["activities"] = [activity("莫言旧居"), activity("莫言旧居", time="14:00")]
        with self.assertRaisesRegex(ValueError, "重复地点"):
            domain.clean_day(facts.normalize_free_day(raw, ctx), 1, 2)

    def test_relaxed_gaomi_example_keeps_ten_days_without_repetition(self):
        result = server.example_trip(
            {
                "destination": "高密",
                "origin": "高密",
                "duration": 10,
                "party_size": 1,
                "budget": 10000,
                "sparse_policy": "relaxed",
            }
        )
        places = [
            a["place"]
            for d in result["days"]
            for a in d["activities"]
            if a.get("kind") != "free_time"
        ]
        self.assertEqual(len(places), len(set(places)))
        self.assertEqual(len(result["days"]), 10)
        self.assertEqual(len(places), 4)
        self.assertEqual(
            sum(a.get("kind") == "free_time" for d in result["days"] for a in d["activities"]), 8
        )
        self.assertTrue(all(p in {r["name"] for r in facts.DATA["高密"]} for p in places))

    def test_failed_ticket_fetch_preserves_snapshot_not_zero(self):
        panda = facts.resolve(facts.context("成都"), "熊猫基地")
        ticket = facts.ticket_fact(panda)
        self.assertEqual(ticket["unit_price"], 55)
        self.assertEqual(ticket["status"], "reference_snapshot")
        self.assertNotIn("expires_at", ticket)

    def test_city_lookup_shares_quota_filters_foreign_duplicates_and_ignores_business_cost(self):
        def provider():
            with patch("trip.tools.secret", return_value="a" * 32):
                return tools.CityTools("成都", lambda *_: None)

        city = provider()
        entries = [
            dict(id="1", name="成都市测试公园", cityname="成都市", business={"cost": "999"}),
            dict(id="1", name="测试公园西门", cityname="成都市"),
            dict(id="2", name="成都武侯祠博物馆", cityname="成都市"),
            dict(id="3", name="外地景区", cityname="东成都"),
            None,
        ]
        with patch("trip.tools.amap_get", return_value={"status": "1", "pois": entries}) as fetch:
            ctx = facts.context("成都", provider=city)
            again = provider()
            cached = facts.context("成都市", provider=again)
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(fetch.call_args.kwargs["city_limit"], "true")
            self.assertEqual(fetch.call_args.kwargs["region"], "成都")
            self.assertEqual(city.counts["search"], 1)
            self.assertEqual(again.counts["cache_hits"], 1)
        self.assertEqual(cached["places"], ctx["places"])
        self.assertEqual(len(ctx["places"]), len(facts.DATA["成都"]) + 1)
        self.assertEqual(ctx["places"][-1]["id"], "amap:1")
        self.assertIsNone(ctx["places"][-1]["ticket"])
        self.assertNotIn("999", facts.prompt(ctx))
        self.assertNotIn("a" * 32, str(ctx))
        self.assertEqual(facts.context("成都")["places"], facts.DATA["成都"])

    def test_failed_amap_does_not_poison_catalog_cache(self):
        with patch("trip.tools.secret", return_value="a" * 32):
            first, second = [tools.CityTools("高密", lambda *_: None) for _ in range(2)]
        with patch(
            "trip.tools.amap_get",
            side_effect=[
                {"status": "0", "infocode": "10001"},
                {"status": "1", "pois": [{"name": "测试展馆", "id": "4", "adname": "高密市"}]},
            ],
        ) as fetch:
            base = facts.context("高密", provider=first)
            retry = facts.context("高密", provider=second)
        self.assertIn("10001", base["note"])
        self.assertEqual(len(base["places"]), 4)
        self.assertEqual(len(retry["places"]), 5)
        self.assertEqual(fetch.call_count, 2)

    def test_supervisor_and_ledger_share_prices_and_locked_dates(self):
        def quote(place):
            return {"unit_price": 60, "status": "official_current", "url": place["ticket"]["url"]}

        trip = sample() | {"days": Demo().days}
        before = copy.deepcopy(trip)
        request = {"trip": trip, "instruction": "第二天晚点出发", "protected_days": [1, 3]}
        with patch("facts.ticket_fact", side_effect=AssertionError("must use the price snapshot")):
            result = Supervisor(
                Demo(), forecast=lambda trip: {"days": {}}, ticket_lookup=quote
            ).run(request, True)
        self.assertEqual(before, trip)
        self.assertEqual(result["days"][2], before["days"][2])
        self.assertEqual(result["days"][1]["activities"][0]["cost"], 120)
        self.assertEqual(
            result["evidence"]["budget"],
            {
                "published_ticket_total": 120,
                "estimated_remainder": 4070,
                "total": 4190,
            },
        )
        self.assertEqual(result["checks"]["estimated_cost"], 4190)
        with self.assertRaisesRegex(GatewayError, "不能增加"):
            Supervisor(Demo(), forecast=lambda trip: {"days": {}}, ticket_lookup=quote).run(
                request | {"keep_cost": True}, True
            )

    def test_official_price_overrides_ai_amount_for_whole_party(self):
        ctx = facts.context("成都")
        ticket = {"unit_price": 55, "status": "official_current"}
        days = [{"day": 1, "activities": [activity("熊猫基地", cost=999)]}]
        with patch.object(facts, "ticket_fact", return_value=ticket):
            facts.ground(days, ctx, 3)
        self.assertEqual(days[0]["activities"][0]["cost"], 165)

    def test_price_update_does_not_mutate_protected_days(self):
        days = [
            {"day": 1, "activities": [activity("熊猫基地", cost=99)]},
            {"day": 2, "activities": [activity("武侯祠", cost=88)]},
        ]
        before = copy.deepcopy(days[0])
        with patch.object(
            facts, "ticket_fact", return_value={"unit_price": 50, "status": "official_current"}
        ):
            facts.ground(days, facts.context("成都"), 2, price_days={2})
        self.assertEqual(days[0], before)
        self.assertEqual(days[1]["activities"][0]["cost"], 100)

    def test_monday_museum_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "通常闭馆"):
            facts.ground(
                [{"day": 1, "activities": [activity("成都博物馆")]}],
                facts.context("成都"),
                2,
                "2027-01-04",
            )

    def test_monday_on_locked_legacy_date_warns_without_rewriting_or_repricing(self):
        trip = sample() | {
            "start_date": "2027-01-03",
            "end_date": "2027-01-05",
            "days": Demo().days,
        }
        request = {"trip": trip, "instruction": "第一天晚点出发", "protected_days": [2, 3]}
        result = Supervisor(Demo(), forecast=lambda _: {"days": {}}).run(request, True)
        self.assertEqual(result["days"][1:], trip["days"][1:])
        item = next(c for c in result["checks"]["items"] if c["id"] == "place_evidence")
        self.assertEqual(item["status"], "unverified")
        self.assertIn("成都博物馆 通常闭馆", item["detail"])

    def test_evidence_urls_are_server_owned_and_refresh_does_not_change_prices(self):
        result = server.example_trip({})
        before = copy.deepcopy(result["days"])
        result["evidence"] = {"url": "https://evil.example"}
        refreshed = server.trip_evidence({"trip": result})
        self.assertEqual(result["days"], before)
        panda = next(r for r in refreshed["evidence"]["activities"] if r["place_id"] == "cd-panda")
        self.assertEqual(panda["ticket"]["url"], "https://www.panda.org.cn/cn/service/")
        self.assertEqual(refreshed["evidence"]["budget"]["published_ticket_total"], 0)

    def test_generated_invention_is_retried_then_rejected(self):
        days = [complete_day(1), complete_day(2, last=True)]
        days[0]["activities"] = [activity("不存在的成都天空博物馆")]
        days[1]["activities"] = [activity("武侯祠")]
        draft = {"days": days, "summary": "测试"}
        model = Proposals(draft, draft)
        with self.assertRaisesRegex(GatewayError, "候选库"):
            model.run(generate_payload())
        self.assertEqual(len(model.received), 2)

    def test_unknown_map_point_never_calls_model(self):
        with patch.object(server, "gateway") as model:
            with self.assertRaises(ValueError):
                server.run(
                    "/api/map/day",
                    {"destination": "成都", "activities": [{"place": "不存在的地点"}]},
                )
        model.assert_not_called()

    def test_official_page_parse_rejects_unrelated_numbers(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self, size):
                return "<p>电话 028-123456，学生票27元</p>".encode()

        with patch.object(facts.urllib.request, "urlopen", return_value=Response()):
            ticket = facts.ticket_fact(facts.DATA["成都"][2])
        self.assertEqual(ticket["status"], "reference_snapshot")
        self.assertEqual(ticket["unit_price"], 55)


if __name__ == "__main__":
    unittest.main()
