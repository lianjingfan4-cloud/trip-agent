import unittest
from unittest.mock import patch

import facts
from trip import constraints, domain, places, tools


def amap_row(ident="B000A123", name="西湖风景名胜区", **extra):
    row = {
        "id": ident,
        "name": name,
        "address": "龙井路1号",
        "adname": "西湖区",
        "cityname": "杭州市",
        "location": "120.121358,30.222692",
        "type": "风景名胜;风景名胜;国家级景点",
        "typecode": "110202",
        "business": {
            "rating": "4.8",
            "cost": "999",
            "tel": "0571-12345678",
            "opentime_today": "08:00-17:00",
            "opentime_week": "周一至周日 08:00-17:00",
        },
        "photos": [
            {"title": "一张", "url": "http://store.is.autonavi.com/a.jpg"},
            {"title": "二张", "url": "https://aos-comment.amap.com/b.jpg"},
            {"title": "三张", "url": "https://store.is.autonavi.com/c.jpg"},
            {"title": "四张", "url": "https://store.is.autonavi.com/d.jpg"},
            {"title": "外部", "url": "https://evil.example/x.jpg"},
        ],
        "navi": {"entr_location": "120.121000,30.222000"},
    }
    row.update(extra)
    return row


class AmapCardTests(unittest.TestCase):
    def setUp(self):
        facts._cache.clear()

    def test_photo_urls_are_upgraded_to_https_and_limited_to_amap_hosts(self):
        urls = places.photos(amap_row()["photos"])
        self.assertEqual(urls, [
            "https://store.is.autonavi.com/a.jpg",
            "https://aos-comment.amap.com/b.jpg",
            "https://store.is.autonavi.com/c.jpg",
        ])
        self.assertEqual(places.photos([{"url": "javascript:alert(1)"}, {"url": "https://evil.example/a.jpg"}, None]), [])

    def test_real_amap_fields_enrich_candidates_and_evidence(self):
        response = {"status": "1", "pois": [amap_row()]}
        with patch("trip.tools.secret", return_value="a" * 32), \
                patch("trip.tools.amap_get", return_value=response) as fetch:
            city = tools.CityTools("杭州", lambda *_: None)
            ctx = facts.context("杭州", provider=city)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.kwargs["show_fields"], "business,photos,navi")
        self.assertEqual(len(ctx["places"]), 1)
        place = ctx["places"][0]
        self.assertEqual(place["id"], "amap:B000A123")
        self.assertEqual(place["name"], "西湖风景名胜区")
        self.assertEqual(place["source"], "https://www.amap.com/place/B000A123")
        self.assertIn("高德地图", place["source_label"])
        self.assertEqual(place["category"], "国家级景点")
        self.assertEqual(place["address"], "龙井路1号")
        self.assertEqual(place["rating"], 4.8)
        self.assertEqual(place["tel"], "0571-12345678")
        self.assertIn("08:00-17:00", place["opening"])
        self.assertEqual(place["amap_hours"], "周一至周日 08:00-17:00")
        self.assertEqual(len(place["photos"]), 3)
        self.assertTrue(all(url.startswith("https://") for url in place["photos"]))
        self.assertIn("4.8/5", place["summary"])
        self.assertNotIn("999", str(place))
        self.assertEqual(place["map_url"], "https://uri.amap.com/marker?position=120.121358%2C30.222692&name=%E8%A5%BF%E6%B9%96%E9%A3%8E%E6%99%AF%E5%90%8D%E8%83%9C%E5%8C%BA")
        day = {"day": 1, "activities": [{"time": "09:30", "place": "西湖风景名胜区", "description": "游览",
                                         "category": "景点", "duration_minutes": 90, "cost": 0}]}
        record = facts.evidence([day], ctx, 2, 0)["activities"][0]
        self.assertEqual(record["rating"], 4.8)
        self.assertEqual(len(record["photos"]), 3)
        self.assertEqual(record["amap_hours"], "周一至周日 08:00-17:00")
        self.assertTrue(record["primary_url"].startswith("https://www.amap.com/place/"))
        kinds = {link["kind"] for link in record["links"]}
        self.assertTrue({"source", "map", "social_search"} <= kinds)
        map_link = next(link for link in record["links"] if link["kind"] == "map")
        self.assertTrue(map_link["url"].startswith("https://uri.amap.com/marker?"))

    def test_manual_catalog_entry_keeps_its_source_but_gains_rating_photos_and_amap_map(self):
        response = {"status": "1", "pois": [amap_row(name="武侯祠", ident="B001C07VJ2", address="武侯祠大街231号",
                                                     adname="武侯区", cityname="成都市",
                                                     location="104.047992,30.646168",
                                                     type="风景名胜;风景名胜;国家级景点")]}
        with patch("trip.tools.secret", return_value="a" * 32), \
                patch("trip.tools.amap_get", return_value=response):
            city = tools.CityTools("成都", lambda *_: None)
            ctx = facts.context("成都", provider=city)
        known = next(p for p in ctx["places"] if p["id"] == "cd-wuhou")
        self.assertTrue(known["source"].startswith("https://wuhouci.net.cn"))
        self.assertEqual(known["rating"], 4.8)
        self.assertEqual(len(known["photos"]), 3)
        self.assertTrue(known["map_url"].startswith("https://uri.amap.com/marker?position=104.047992"))

    def test_county_destination_retries_with_suffix_and_accepts_real_adname(self):
        row = amap_row(ident="B0YANGSHUO", name="遇龙河景区", address="090乡道", adname="阳朔县",
                       cityname="桂林市", location="110.303000,24.771000",
                       type="风景名胜;风景名胜;风景名胜", typecode="110200")
        with patch("trip.tools.secret", return_value="a" * 32), \
                patch("trip.tools.amap_get", side_effect=[
                    {"status": "1", "pois": []},
                    {"status": "1", "pois": [row]},
                ]) as fetch:
            city = tools.CityTools("阳朔", lambda *_: None)
            ctx = facts.context("阳朔", provider=city)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual([call.kwargs["region"] for call in fetch.call_args_list], ["阳朔", "阳朔县"])
        self.assertEqual([p["name"] for p in ctx["places"]], ["遇龙河景区"])
        self.assertEqual(ctx["city"], "阳朔")
        self.assertEqual(places.admin_key("阳朔县"), "阳朔")
        # A sourced parent scenic area accepts a descriptive sub-activity name,
        # but an invented place still fails.
        resolved = facts.resolve(ctx, "遇龙河竹筏（阳朔段）")
        self.assertEqual(resolved["name"], "遇龙河景区")
        day = {"day": 1, "activities": [{"time": "09:30", "place": "遇龙河竹筏（阳朔段）",
                                         "description": "竹筏体验", "category": "景点",
                                         "duration_minutes": 90, "cost": 0}]}
        facts.ground([day], ctx, 2)
        with self.assertRaisesRegex(ValueError, "不在当前"):
            facts.resolve(ctx, "完全不存在的景点")

    def test_model_mentioned_extra_real_place_is_verified_on_demand(self):
        first = amap_row(ident="B0YANGSHUO", name="遇龙河景区", address="090乡道", adname="阳朔县",
                         cityname="桂林市", location="110.303000,24.771000",
                         type="风景名胜;风景名胜;风景名胜", typecode="110200")
        extra = amap_row(ident="B0SHANSHUI", name="桂林阳朔文化古迹山水园", address="阳朔镇",
                         adname="阳朔县", cityname="桂林市", location="110.497016,24.774308",
                         type="风景名胜;风景名胜;风景名胜", typecode="110200")
        with patch("trip.tools.secret", return_value="a" * 32), \
                patch("trip.tools.amap_get", return_value={"status": "1", "pois": [first]}):
            city = tools.CityTools("阳朔", lambda *_: None)
            ctx = facts.context("阳朔", provider=city)
        day = {"day": 1, "activities": [{"time": "09:30", "place": "阳朔文化古迹山水园",
                                         "description": "山水园林", "category": "景点",
                                         "duration_minutes": 90, "cost": 0}]}
        with self.assertRaisesRegex(ValueError, "不在当前"):
            facts.ground([day], ctx, 2)
        with patch.object(city, "verify_place", return_value=[extra]):
            added = facts.amap_verify(ctx, city, "阳朔文化古迹山水园")
            self.assertEqual(added["name"], "桂林阳朔文化古迹山水园")
            self.assertIn("阳朔文化古迹山水园", added["aliases"])
            self.assertEqual(facts.resolve(ctx, "阳朔文化古迹山水园")["id"], "amap:B0SHANSHUI")
            facts.ground([day], ctx, 2, verify=lambda name: facts.amap_verify(ctx, city, name))
        self.assertEqual(len(ctx["places"]), 2)
        # A fabricated name gets no fuzzy match and no AMap verification match.
        with patch.object(city, "verify_place", return_value=[first]):
            self.assertIsNone(facts.amap_verify(ctx, city, "阳朔天空之城玻璃栈道"))
        with self.assertRaisesRegex(ValueError, "不在当前"):
            facts.ground(
                [{"day": 1, "activities": [{"time": "09:30", "place": "阳朔天空之城玻璃栈道",
                                           "description": "虚构", "category": "景点",
                                           "duration_minutes": 60, "cost": 0}]}],
                ctx, 2, verify=lambda name: facts.amap_verify(ctx, city, name),
            )

    def test_long_trip_fetches_second_amap_page_and_tells_planner_candidate_budget(self):
        def rows(prefix, page):
            return [
                amap_row(ident=f"B{page}{index:03d}", name=f"测试景点{page}-{index}",
                         adname="桂林市", cityname="桂林市",
                         location=f"{110 + index / 1000:.3f},{25 + index / 1000:.3f}")
                for index in range(25)
            ]

        def fake_get(kind, url, **params):
            suffix = params.get("page_num", 1)
            return {"status": "1", "pois": rows("p", suffix)}

        with patch("trip.tools.secret", return_value="a" * 32), \
                patch("trip.tools.amap_get", side_effect=fake_get) as fetch:
            city = tools.CityTools("桂林", lambda *_: None)
            ctx = facts.context("桂林", 7, provider=city)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(fetch.call_args_list[1].kwargs["page_num"], 2)
        self.assertEqual(len(ctx["places"]), 50)
        prompt = facts.prompt(ctx)
        self.assertIn("共7天", prompt)
        self.assertIn("共50处", prompt)
        self.assertIn("不得超过50项", prompt)

    def test_duplicate_retry_feedback_requires_replacing_with_unused_candidate(self):
        draft = {"days": [{"day": n, "meals": []} for n in range(1, 4)]}
        state = {"trip": {"duration": 3, "budget": 5000, "custom_requirements": ""}}
        feedback = constraints.feedback(draft, state, "跨日期重复景点：桂林博物馆（第3天和第7天）")
        self.assertIn("每个景点只能出现一次", feedback)
        self.assertIn("替换为候选库中尚未使用的其他地点", feedback)

    def test_short_real_place_can_verify_against_longer_amap_cave_name(self):
        row = amap_row(ident="B0QIXING", name="七星公园七星岩洞", address="七星公园内", adname="七星区",
                       cityname="桂林市", location="110.311587,25.275195",
                       type="风景名胜;风景名胜相关;旅游景点", typecode="110200")
        museum = amap_row(ident="B0MUSEUM", name="桂林博物馆", address="平桂西路", adname="临桂区",
                          cityname="桂林市", location="110.100000,25.250000",
                          type="科教文化服务;博物馆;博物馆", typecode="140100")
        with patch("trip.tools.secret", return_value="a" * 32):
            city = tools.CityTools("桂林", lambda *_: None)
        ctx = {"city": "桂林", "places": [], "note": "", "policy": "strict"}
        with patch.object(city, "verify_place", return_value=[row, museum]):
            added = facts.amap_verify(ctx, city, "七星岩")
            self.assertEqual(added["name"], "七星公园七星岩洞")
            self.assertIn("七星岩", added["aliases"])
            self.assertEqual(facts.resolve(ctx, "七星岩")["id"], "amap:B0QIXING")
            # A city museum is a legitimate attraction: "博物馆" can resolve
            # to a sourced real museum instead of being blanket-rejected.
            museum_added = facts.amap_verify(ctx, city, "博物馆")
            self.assertEqual(museum_added["name"], "桂林博物馆")
            self.assertEqual(facts.resolve(ctx, "博物馆")["id"], "amap:B0MUSEUM")
            # Only empty location placeholders are rejected before verification.
            self.assertIsNone(facts.amap_verify(ctx, city, "市中心"))
            self.assertIsNone(facts.amap_verify(ctx, city, "风情小镇"))

    def test_exact_candidate_name_wins_over_child_alias_and_museum_is_not_filler(self):
        parent = amap_row(ident="BCHUANSHAN", name="穿山景区", adname="七星区", cityname="桂林市",
                          location="110.33,25.26")
        child = amap_row(ident="BCHUANSHAN2", name="穿山景区-穿山公园湖心岛", adname="七星区",
                         cityname="桂林市", location="110.331,25.261")
        ctx = {"city": "桂林", "places": [], "note": "", "policy": "strict"}
        with patch("trip.tools.secret", return_value="a" * 32), \
                patch("trip.tools.amap_get", return_value={"status": "1", "pois": [parent, child]}):
            city = tools.CityTools("桂林", lambda *_: None)
            ctx = facts.context("桂林", provider=city)
        self.assertEqual(facts.resolve(ctx, "穿山景区")["id"], "amap:BCHUANSHAN")
        day = {"day": 1, "activities": [{"place": "博物馆"}, {"place": "风情小镇"}]}
        with self.assertRaisesRegex(ValueError, "泛化占位"):
            domain.check_place_quality([day], {1})
        # A real museum name (or AMap-resolved bare 博物馆) is a legitimate stop.
        day["activities"][1]["place"] = "桂林博物馆"
        domain.check_place_quality([day], {1})


if __name__ == "__main__":
    unittest.main()
