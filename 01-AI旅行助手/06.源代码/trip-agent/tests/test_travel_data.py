"""Public data contracts. No network, keys or model calls in this suite."""

import unittest
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import facts
import server
from trip import constraints, domain, fares, itinerary, maps, places, tools
from trip.agents import Supervisor
from trip.demo import Demo, sample


def trip():
    return dict(sample(), destination="杭州", custom_requirements="坐高铁往返，喜欢杭帮菜")


def jisu(**fields):
    return dict(
        dict(
            trainno="G10",
            station="上海虹桥",
            endstation="杭州东",
            departuretime="09:00",
            arrivaltime="09:48",
            priceed="81.50",
            numed="2",
        ),
        **fields,
    )


def shop(ident="eat1", name="杭帮菜馆", code="050100", loc="120.155,30.2", **extras):
    row = dict(
        id=ident,
        name=name,
        location=loc,
        address="湖滨路",
        cityname="杭州市",
        adname="上城区",
        typecode=code,
        business=dict(rating="4.5", cost="40", opentime_week="周一至周日 07:00-21:00"),
    )
    return dict(row, **extras)


def mock_city():
    with patch("trip.tools.secret", return_value="x" * 32):
        return tools.CityTools("杭州", Mock())


class FareTests(unittest.TestCase):
    def setUp(self):
        self.q = fares.query_for(trip(), "去程", "rail")

    def test_credentials_are_independent(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from trip.gateway import secret

        with TemporaryDirectory() as directory:
            f = Path(directory) / "supplier.key"
            f.write_text("jisu-demo", encoding="ascii")
            with patch.dict(
                "os.environ",
                {
                    "TRIP_AGENT_JISU_KEY_FILE": str(f),
                    "TRIP_AGENT_JUHE_KEY_FILE": str(f) + ".none",
                    "TRIP_AGENT_FLIGHT_KEY_FILE": str(f) + ".none",
                },
            ):
                self.assertEqual(secret("jisu"), "jisu-demo")
                self.assertFalse(secret("flight"))
                self.assertFalse(secret("juhe"))
                self.assertFalse(secret("other"))

    def test_direct_rail_time_price_inventory_and_direction(self):
        bad = [jisu(numed=n) for n in ("1", "无", "候补", "--", "0", None)]
        bad += [
            jisu(priceed="NaN", numed="无"),
            jisu(departuretime="23:00"),
            jisu(trainno="T1"),
            jisu(station="苏州"),
            jisu(endstation="成都"),
            jisu(date="2001-01-01"),
        ]
        fetch = Mock(return_value=dict(status="0", result=[*bad, jisu()]))
        rows = fares._direct("jisu", "test", self.q, fetch)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["number"], "G10")
        self.assertEqual(fetch.call_args.args[1]["date"], self.q["date"])
        self.assertEqual(
            fares.select(dict(rows=rows, provider="jisu", status="quoted"), self.q)["total"], 163
        )

    def test_per_direction_modes_seats_and_locked_manual_prices(self):
        text = "去程坐高铁一等座，返程高铁二等座"
        for phase, seat in [("去程", "一等座"), ("返程", "二等座")]:
            self.assertEqual(fares.query_for(trip(), phase, "rail", text)["seat"], seat)
        self.assertEqual(fares.requested("不坐飞机，坐高铁"), "rail")
        self.assertEqual(fares.requested("不坐高铁，乘飞机"), "flight")
        team = SimpleNamespace(city=mock_city(), model=SimpleNamespace(model="test"))
        book = fares.FareBook(
            team, dict(trip=dict(trip(), custom_requirements="去程乘飞机，返程坐高铁"))
        )
        with patch.object(book, "quote", side_effect=lambda phase, kind: kind):
            self.assertEqual(book.preview(), {"去程": "flight", "返程": "rail"})
        book = fares.FareBook(
            team,
            dict(
                trip=trip(),
                revision=dict(allowed_days=[1, 3], instruction="去程票价不变，返程改飞机"),
            ),
        )
        with patch.object(book, "quote", side_effect=lambda phase, kind: kind):
            self.assertEqual(book.preview(), {"返程": "flight"})

    def test_conflicting_times_not_quoted_and_reference_omits_timetable(self):
        rows = fares._direct(
            "jisu", "x", self.q, Mock(return_value=dict(status=0, result=[jisu()]))
        )
        day = dict(activities=[dict(time="10:00", duration_minutes=90)], meals=[])
        data = dict(provider="jisu", rows=rows, status="quoted")
        self.assertEqual(fares.select(data, self.q, day)["reason"], "time_conflict")
        quote = fares.select(dict(data, provider="amap", status="reference"), self.q, day)
        self.assertEqual(quote["total"], 163)
        for field in ("number", "start", "end", "available"):
            self.assertNotIn(field, quote)

    @patch("trip.fares.secret", return_value="")
    @patch("trip.fares._post", side_effect=AssertionError)
    def test_missing_air_key_retains_budget_and_avoids_network(self, *_):
        team = SimpleNamespace(city=mock_city(), model=SimpleNamespace(model="test"))
        day = dict(
            day=1, activities=[], meals=[], travel_legs=[dict(mode="飞机", phase="去程", cost=860)]
        )
        book = fares.FareBook(
            team, dict(trip=dict(trip(), destination="北京", custom_requirements="乘飞机"))
        )
        book.apply([day], {1})
        self.assertEqual(day["travel_legs"][0]["cost"], 860)
        self.assertEqual(day["travel_legs"][0]["fare"]["reason"], "no_key")
        self.assertEqual(book.stats["requests"], 0)
        self.assertEqual(team.city.counts["search"], 0)

    def test_missing_ticket_price_joins_only_matching_train_and_station(self):
        fetch = Mock(
            side_effect=[
                dict(status=0, result=[jisu(priceed="--")]),
                dict(status=0, result=[jisu(station="上海南", priceed=1), jisu(priceed=78)]),
            ]
        )
        rows = fares._direct("jisu", "internal", self.q, fetch)
        self.assertEqual([row["high"] for row in rows], [78])
        self.assertEqual(fetch.call_count, 2)
        self.assertIn("station2s", fetch.call_args.args[0])

    def test_juhe_seat_selection_and_rounded_party_budget(self):
        q = fares.query_for(dict(trip(), party_size=3), "去程", "rail", "一等座")
        item = dict(
            train_no="G9",
            departure_station="上海虹桥",
            arrival_station="杭州东",
            departure_time="10:00",
            arrival_time="10:45",
            enable_booking="Y",
            prices=[
                dict(seat_name="二等座", num="有", price=60),
                dict(seat_name="一等座", num="有", price=111.5),
            ],
        )
        fetch = Mock(return_value=dict(error_code=0, result=[item, dict(item, enable_booking="N")]))
        rows = fares._direct("juhe", "test", q, fetch)
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            fares.select(dict(rows=rows, provider="juhe", status="quoted"), q)["total"], 335
        )

    def test_flight_reference_only_direct_route_on_correct_date(self):
        q = fares.query_for(dict(trip(), destination="北京"), "去程", "flight")
        item = dict(
            departureDate=q["date"],
            arrivalDate=q["date"],
            departure="PVG",
            arrival="PEK",
            flightNo="MU1234",
            departureTime="09:00",
            arrivalTime="11:30",
            ticketPrice=520,
        )
        fetch = Mock(
            return_value=dict(
                error_code=0,
                result=dict(
                    flightInfo=[
                        item,
                        dict(item, arrival="CAN"),
                        dict(item, flightNo="CA0123/CA0124"),
                        dict(item, arrivalDate="2024-05-01"),
                    ]
                ),
            )
        )
        rows = fares._flights("secret", q, fetch)
        self.assertEqual([r["high"] for r in rows], [520])
        self.assertEqual(fetch.call_args.args[1]["maxSegments"], 1)
        self.assertNotIn("secret", str(rows))

    def test_amap_uses_direct_rail_only_and_preserves_inconsistent_prices(self):
        rail = dict(
            trip="G9",
            departure_stop=dict(name="上海虹桥", time="0912"),
            arrival_stop=dict(name="杭州东", time="1000"),
            spaces=[
                dict(code="火车无座", cost="9"),
                dict(code="火车二等座", cost="78.0"),
                dict(code="13", cost="87"),
                dict(code="火车商务座", cost="300"),
            ],
        )
        city = mock_city()
        with patch.object(
            city,
            "_fetch",
            side_effect=[
                dict(
                    geocodes=[
                        dict(formatted_address="上海虹桥站", city="上海市", location="121,31")
                    ]
                ),
                dict(
                    geocodes=[dict(formatted_address="杭州东站", city="杭州市", location="120,30")]
                ),
                dict(
                    route=dict(
                        transits=[
                            dict(cost=500, segments=[dict(railway=rail), dict(railway=rail)]),
                            dict(cost=400, segments=[dict(railway=dict(rail, trip="T77"))]),
                            dict(cost=90, segments=[dict(railway={}), dict(railway=rail)]),
                        ]
                    )
                ),
            ],
        ):
            rows = fares._amap(self.q, city)
        self.assertEqual(len(rows), 1)
        result = dict(status="reference", provider="amap", rows=rows)
        q = fares.select(
            result, self.q, dict(activities=[dict(time="09:30", duration_minutes=30)], meals=[])
        )
        self.assertEqual((q["low"], q["high"], q["total"]), (78, 87, 174))
        self.assertNotIn("number", q)
        self.assertEqual(q["reason"], "time_conflict")

    @patch("trip.fares.secret", return_value="")
    @patch("trip.fares._post")
    def test_no_key_wrong_route_published_prices_and_date_window(self, post, _):
        far = (domain.today() + timedelta(days=30)).isoformat()
        q = dict(self.q, date=far)
        city = mock_city()
        result = fares._fetch(q, city, {})
        self.assertEqual(result["reason"], "out_of_range")
        self.assertEqual(fares.select(result, q)["total"], 174)
        self.assertEqual(fares._fetch(dict(q, origin="天津"), city, {})["status"], "unknown")
        self.assertEqual(
            fares._fetch(dict(q, from_station="上海南"), city, {})["status"], "unknown"
        )
        self.assertNotIn("transit", city.counts)
        post.assert_not_called()

    @patch("trip.fares.secret", return_value="private")
    @patch("trip.fares._post", side_effect=TimeoutError("private"))
    def test_outage_bounded_and_secrets_redacted(self, post, _):
        provider = tools.CityTools("杭州", Mock(), enabled=False)
        team = SimpleNamespace(city=provider, model=SimpleNamespace(model="test"))
        book = fares.FareBook(team, dict(trip=trip()))
        result = book.preview()
        self.assertNotIn("private", str(result))
        self.assertEqual(result["返程"]["provider"], "published")
        self.assertEqual(book.preview(), result)
        self.assertEqual(book.stats["requests"], 2)
        self.assertEqual(post.call_count, 2)
        book = fares.FareBook(
            team, dict(trip=trip(), revision=dict(allowed_days=[2], instruction="改成高铁"))
        )
        self.assertEqual(book.preview(), {})
        self.assertEqual(post.call_count, 2)


class PlacesTests(unittest.TestCase):
    def test_unambiguous_clock_normalization_keeps_strict_bounds(self):
        d = Demo().days[0]
        d["meals"] = [
            dict(meal_type="早餐", place="出发前", description="简餐", cost=30, time="６：３０")
        ]
        self.assertEqual(domain.clean_day(d, 1, 3)["meals"][0]["time"], "06:30")
        for invalid in ("25:00", "6:3", "7:66", "出发前"):
            d["meals"][0]["time"] = invalid
            with self.assertRaisesRegex(ValueError, "HH:MM"):
                domain.clean_day(d, 1, 3)

    def test_repeated_locked_visits_fail_before_any_model_call(self):
        days = Demo().days
        days[0]["activities"][0]["place"] = "杭州西湖风景名胜区-湖滨公园"
        days[2]["activities"][0]["place"] = "杭州西湖风景名胜区-涌金公园"
        request = "第二天上午去杭州西湖风景名胜区-湖滨公园，下午去杭州西湖风景名胜区-涌金公园"
        model = Mock(model="test")
        with self.assertRaisesRegex(ValueError, "第1天.*第3天"):
            Supervisor(model).run(
                dict(trip=trip() | dict(days=days), protected_days=[1, 3], instruction=request),
                True,
            )
        model.ask.assert_not_called()
        constraints.check_locked_visits(
            days, dict(allowed_days=[2], instruction="不要去杭州西湖风景名胜区-湖滨公园")
        )
        constraints.check_locked_visits(days, dict(allowed_days=[1, 2, 3], instruction=request))

    def test_cuisine_is_meal_and_day_scoped(self):
        meal = dict(meal_type="午餐", place="湖滨", description="本地美食")
        wish = "第二天午餐吃杭帮菜，晚餐吃面馆"
        self.assertEqual(itinerary.required_cuisine(meal, wish, 2), "杭帮菜")
        self.assertEqual(itinerary.required_cuisine(meal, wish, 1), "")
        self.assertEqual(itinerary._food_query(meal, "杭州本地美食", "杭州"), "杭帮菜")
        self.assertIsNone(
            places.hours_at("周一至周日 08:00-17:00 10-01至10-07 06:00-21:00", "2026-12-30", 480)
        )
        self.assertIsNone(places.hours_at("25:00-30:00", "2026-12-30", 480))

    def test_combined_meal_cost_prefers_correct_cuisine_under_total_limit(self):
        ctx = object.__new__(itinerary.Itinerary)
        ctx.trip = dict(trip(), budget=200)
        ctx.old = None
        ctx.hotels = {}
        ctx.timing = False
        ctx.selected = set()
        ctx.revision = {}
        ctx.instruction = "中午吃杭帮菜"
        ctx.wishes = ctx.instruction
        ctx.city = Mock()
        ctx.team = SimpleNamespace(catalog=dict(places=[]))
        ctx.unmatched = []
        center = places.poi(shop("a", "街区", "110000"), "杭州", "sights", "now")

        def choice(name, price):
            row = shop("f" + str(price), name, business=dict(cost=price, rating="4.8"))
            return places.poi(row, "杭州", "food", "now")

        ctx.city.around.side_effect = [
            [choice("面馆", 15), choice("老街杭帮菜", 68)],
            [choice("汤面", 20)],
        ]
        day = dict(
            day=2,
            lodging=None,
            transport_cost=0,
            travel_legs=[],
            activities=[],
            meals=[
                dict(place="附近", description="本地菜", cost=90, time="12:00", meal_type="午餐"),
                dict(place="附近", description="简餐", cost=110, time="18:00", meal_type="晚餐"),
            ],
        )
        ctx.days = [day]
        ctx._meals(day, [({"time": "10:30"}, center)], "2026-12-30", False)
        self.assertEqual(day["meals"][0]["place"], "老街杭帮菜")
        self.assertEqual(domain.total([day]), 176)

    def test_walk_note_clears_inconsistent_claim_only(self):
        msg = "酒店至景点预留45分钟。未实时核验高德路线，出发前请按导航确认。"
        self.assertEqual(
            itinerary.transport_note(msg), "酒店至景点预留45分钟。出发前请按导航确认。"
        )
        self.assertEqual(itinerary.transport_note("车次未核验。"), "车次未核验。")

    def test_coords_and_fields(self):
        for s in ("", None, ["120", "30"], "nan,nan", "123,111", "30.2,120.8", "-2,34", "76.2,98"):
            self.assertIsNone(places.coord(s))
        self.assertFalse(places.poi(shop(cityname="上海市"), "杭州", "food", "now"))
        self.assertIsNone(places.poi(shop(code="150000"), "杭州", "food", "now"))
        self.assertIsNone(places.poi(shop(ident=""), "杭州", "food", "now"))
        p = places.poi(shop(code="100100"), "杭州", "hotel", "now")
        self.assertNotIn("per_person", p)
        self.assertNotIn("cost", p)
        self.assertEqual(p["rating"], 4.5)
        self.assertEqual(places.coord("120.1222229,30"), "120.122223,30.000000")
        self.assertIsNone(places.amount(float("inf")))

    def test_restaurant_covers_whole_meal_and_respects_diet(self):
        p = places.poi(shop(), "杭州", "food", "now")
        args = dict(
            anchor=p,
            onward=None,
            keyword="杭帮菜",
            wishes="不吃辣",
            cost=80,
            budget=100,
            start=720,
            date="2026-12-30",
            cautious=False,
        )
        self.assertGreater(itinerary.food_score(p, **args), 50)
        for change in (dict(start=20 * 60 + 30), dict(budget=60), dict(wishes="我是纯素食者")):
            self.assertIsNone(itinerary.food_score(p, **(args | change)))
        self.assertIsNone(itinerary.food_score(dict(p, name="麻辣火锅"), **args))
        self.assertFalse(
            places.hours_at("周一至周五 11:30-13:00；周末 12:00-14:00", "2026-12-30", 750)
        )
        self.assertTrue(places.hours_at("周一至周日 11:00-14:00 17:00-21:00", "2026-12-30", 1080))
        self.assertIsNone(places.hours_at("", "2026-12-30", 1080))

    @patch("trip.tools.amap_get")
    def test_search_scope_filter_reuse_and_quota(self, fetch):
        city = mock_city()
        fetch.return_value = dict(
            status="1",
            pois=[
                shop(),
                shop(),
                shop(code="150000"),
                shop(ident="2", cityname="南昌市"),
                shop(ident="x", loc="127,30"),
            ],
        )
        first = city.around("120.154,30.200", "food", "杭帮菜")
        self.assertEqual([p["id"] for p in first], ["eat1"])
        self.assertEqual(fetch.call_args.kwargs["types"], "050000")
        self.assertIn("business", fetch.call_args.kwargs["show_fields"])
        self.assertEqual(city.around("120.154,30.200", "food", "杭帮菜"), first)
        self.assertEqual(city.point("杭帮菜馆", "food", "eat1"), first[0])
        self.assertEqual(fetch.call_count, 1)
        self.assertIsNone(city.point("别的店", "food", "eat1"))

    def test_hours_fallback_and_bounded_walk_criteria(self):
        city = mock_city()
        with patch(
            "trip.tools.amap_get",
            return_value=dict(
                status="1",
                route={
                    "paths": [
                        dict(
                            cost={"duration": "420"},
                            distance="560",
                            steps=[{"polyline": "120,30;120.001,30;invalid;120.002,30"}],
                        )
                    ]
                },
            ),
        ):
            path = city.walk("120,30", "120.002,30")
            self.assertEqual(path["path"][0], [30.0, 120.0])
            self.assertEqual(path["seconds"], 420)
            self.assertIsNone(city.walk("120,202", "120,30"))

    def test_timing_repair_never_overrides_explicit_lunch(self):
        ctx = object.__new__(itinerary.Itinerary)
        ctx.timing = False
        ctx.city = Mock()
        ctx.city.walk.return_value = dict(meters=210, seconds=180)
        for request, expect in [("10:30后游览，中午吃杭帮菜", "12:35"), ("午餐固定12:30", "12:30")]:
            ctx.wishes = request
            ctx.notes = []
            day = {"day": 2}
            m = dict(
                place="店", meal_type="午餐", time="12:30", poi={"hours": "周一至周日 08:00-20:00"}
            )
            ctx._walks(
                day,
                [
                    (
                        dict(place="湖滨", time="10:30", duration_minutes=120),
                        dict(location="120,30"),
                    ),
                    (m, dict(location="120.002,30")),
                ],
                "2026-12-30",
            )
            self.assertEqual(m["time"], expect)
            self.assertEqual(bool(ctx.notes), expect == "12:30")

    def test_model_snapshots_rejected_and_existing_snapshots_survive(self):
        day = Demo().days[0]
        day["meals"][0]["poi"] = dict(id="p1", name="餐厅", url="https://bad.test", role="food")
        day["travel_legs"][0]["fare"] = dict(provider="juhe", total=100, url="https://bad.test")
        clean = domain.clean_day(day, 1, 3)
        self.assertNotIn("poi", clean["meals"][0])
        self.assertNotIn("fare", clean["travel_legs"][0])
        result = domain.normalize([day, *Demo().days[1:]], 3)[0]
        self.assertNotIn("url", str(result))
        self.assertEqual(result["meals"][0]["poi"]["id"], "p1")
        self.assertEqual(result["travel_legs"][0]["fare"]["total"], 100)


@patch("trip.tools.secret", return_value="x" * 32)
@patch("trip.fares.secret", return_value="")
class OnlineFlowTests(unittest.TestCase):
    def setUp(self):
        for cache in (tools._ROUTES, tools._POINTS, facts._cache):
            stub = patch.dict(cache, {}, clear=True)
            stub.start()
            self.addCleanup(stub.stop)

    @staticmethod
    def fetch(kind, url, **kwargs):
        if kind == "geocode":
            return dict(status="1", geocodes=[])
        if kind == "walk":
            return dict(
                status="1",
                route={
                    "paths": [
                        dict(
                            distance="180",
                            cost={"duration": "150"},
                            steps=[dict(polyline=kwargs["origin"] + ";" + kwargs["destination"])],
                        )
                    ]
                },
            )
        if "around" in url:
            if kwargs["types"] == "100000":
                return dict(status="1", pois=[shop("h1", "湖畔酒店", "100100")])
            return dict(status="1", pois=[shop("f1")])
        if "detail" in url:
            return dict(status="1", pois=[shop("f1")])
        return dict(
            status="1",
            pois=[shop(str(i), "公园" + str(i), "110000", f"120.15{i},30.200") for i in range(7)],
        )

    @patch("trip.tools.amap_get")
    @patch("trip.maps._backdrop", return_value="data:image/png;base64,xyz")
    def test_hangzhou_real_contract_mixed_stops_and_stale_id(self, backdrop, fetch, *_):
        fetch.side_effect = self.fetch
        req = dict(
            destination="杭州",
            activities=[
                dict(place="公园1", location="120.9,32.9"),
                dict(place="杭帮菜馆", role="food", place_id="f1"),
                dict(place="公园4"),
            ],
        )
        with patch("server.gateway", side_effect=AssertionError):
            result = server.run("/api/map/day", req)
            self.assertEqual(result["system"], "GCJ-02")
            self.assertEqual(result["kind"], "walking")
            self.assertEqual(len(result["points"]), 3)
            self.assertEqual(result["points"][0]["lon"], 120.151)
            self.assertEqual(result["distance_km"], 0.36)
            self.assertEqual(result["duration_min"], 5)
            self.assertEqual(len(result["segments"]), 2)
            self.assertNotIn("x" * 32, str(result))
            self.assertEqual(server.run("/api/map/day", req), result)
            backdrop.assert_called_once()
            invalid = deepcopy(req)
            invalid["activities"][1]["place_id"] = "other"
            result = maps.route(invalid)
            self.assertEqual(result["skipped"], ["杭帮菜馆"])
            self.assertEqual(result["kind"], "sequence")
            invalid["activities"][1]["role"] = "fake"
            with self.assertRaises(ValueError):
                maps.route(invalid)

    @patch("trip.tools.amap_get")
    @patch("trip.maps._backdrop", side_effect=OSError)
    def test_missing_basemap_and_road_fallback(self, _, fetch, *rest):
        def fake(kind, *args, **kw):
            if kind == "walk":
                raise TimeoutError
            return self.fetch(kind, *args, **kw)

        fetch.side_effect = fake
        result = maps.route(
            dict(destination="杭州", activities=[dict(place="公园2"), dict(place="公园3")])
        )
        self.assertIsNone(result["backdrop"])
        self.assertEqual(result["kind"], "sequence")
        self.assertIsNone(result["distance_km"])
        self.assertEqual(len(result["points"]), 2)

    @patch("trip.tools.amap_get")
    def test_graph_binds_final_places_and_protects_unchanged_days(self, fetch, *rest):
        fetch.side_effect = self.fetch

        class TestModel(Demo):
            model = "test"

            def ask(self, role, task, state, *args):
                if role == "行程规划":
                    if "revision" in state:
                        d = deepcopy(state["current_days"][0])
                        d["title"] = "新安排"
                        return dict(summary="修改", updates=[d])
                    days = deepcopy(self.days)
                    for i, day in enumerate(days):
                        day["activities"] = [
                            dict(
                                place="公园" + str(i),
                                time="15:00",
                                duration_minutes=45,
                                description="散步",
                                category="公园",
                                cost=0,
                            )
                        ]
                        day["meals"] = [
                            dict(
                                meal_type="午餐",
                                time="12:00",
                                place="景区附近",
                                description="杭帮菜",
                                cost=100,
                            )
                        ]
                        for leg in day["travel_legs"]:
                            leg.update(mode="高铁", cost=771)
                            leg["from"] = "上海" if not i else "杭州"
                            leg["to"] = "杭州" if not i else "上海"
                    return dict(summary="杭州游", days=days)
                if role == "需求分析":
                    return dict(brief="杭州", specialists=["food"])
                return super().ask(role, task, state, *args)

        def run(data, edit=False):
            return Supervisor(TestModel(), forecast=lambda _: {"days": {}}).run(data, edit)

        plan = run(trip())
        days = plan["days"]
        self.assertEqual(days[0]["lodging"]["name"], "湖畔酒店")
        self.assertEqual(days[0]["lodging"]["poi"], days[1]["lodging"]["poi"])
        self.assertEqual(days[1]["meals"][0]["place"], "杭帮菜馆")
        self.assertEqual(days[1]["meals"][0]["cost"], 80)
        self.assertEqual(days[0]["travel_legs"][0]["cost"], 174)
        self.assertEqual(plan["checks"]["estimated_cost"], domain.total(days))
        self.assertNotIn("x" * 32, str(plan))
        edit = run(
            dict(
                trip=trip() | dict(days=days),
                instruction="只修改第二天，住宿不变",
                protected_days=[1, 3],
            ),
            True,
        )
        self.assertEqual(edit["changed_days"], [2])
        for i in (0, 2):
            self.assertEqual(days[i], edit["days"][i])
        self.assertEqual(days[1]["lodging"], edit["days"][1]["lodging"])
