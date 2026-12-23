import unittest
from unittest.mock import patch

import facts
import world


def osmos(type_, id_, lat, lon, **tags):
    element = {"type": type_, "id": id_, "tags": tags}
    if type_ == "node":
        element.update({"lat": lat, "lon": lon})
    else:
        element["center"] = {"lat": lat, "lon": lon}
    return element


class WorldProviderTests(unittest.TestCase):
    def setUp(self):
        facts._cache.clear()
        world._cache.clear()
        world._dbpedia_cache.clear()

    def test_geocode_prefers_city_over_ambiguous_hamlet(self):
        features = [
            {"properties": {"osm_key": "place", "osm_value": "region", "type": "county", "name": "Jiujiang",
                            "country": "China", "country_code": "CN"}, "geometry": {"coordinates": [115.38, 29.38]}},
            {"properties": {"osm_key": "place", "osm_value": "hamlet", "type": "district", "name": "九江",
                            "country": "China", "country_code": "CN"}, "geometry": {"coordinates": [106.53, 24.46]}},
            {"properties": {"osm_key": "place", "osm_value": "city", "type": "district", "name": "Jiujiang",
                            "country": "China", "country_code": "CN"}, "geometry": {"coordinates": [115.9475, 29.6654]}},
        ]
        with patch.object(world, "_get_json", return_value={"features": features}):
            result = world.geocode("九江")
        self.assertAlmostEqual(result["lat"], 29.6654)
        self.assertAlmostEqual(result["lon"], 115.9475)

    def test_malformed_coordinates_and_international_city_names(self):
        features = [
            None,
            {
                "properties": {"osm_key": "place", "osm_value": "city"},
                "geometry": {"coordinates": [0, float("nan")]},
            },
        ]
        with patch.object(world, "_get_json", return_value={"features": features}):
            self.assertIsNone(world.geocode("Tokyo"))
        self.assertNotEqual(world._fold("서울"), world._fold("부산"))

    def test_photon_fallback_and_map_keep_verified_ids_and_coordinates(self):
        from trip import maps

        geo = dict(name="Tokyo", country="Japan", lat=35.68, lon=139.76, country_code="JP")
        tags = dict(
            osm_key="tourism",
            osm_value="museum",
            osm_id=456,
            osm_type="W",
            countrycode="JP",
            name="City Museum",
        )
        row = dict(geometry=dict(coordinates=[139.76, 35.68]), properties=tags)
        rows = [
            row,
            dict(row, properties=dict(tags, osm_id=777, countrycode="DE")),
            dict(
                row,
                properties=dict(tags, osm_id=123, name="Remote Museum"),
                geometry=dict(coordinates=[0, 0]),
            ),
        ]
        with (
            patch.object(world, "geocode", return_value=geo),
            patch.object(world, "_fetch_osm", return_value=[]),
            patch.object(world, "_get_json", return_value={"features": rows}) as request,
            patch.object(world, "_dbpedia_lookup", return_value=None),
        ):
            catalog = facts.context("东京", 1)
            request.assert_called_once()
            self.assertIn("photon.komoot.io/reverse", request.call_args.args[0])
        self.assertEqual([p["id"] for p in catalog["places"]], ["osm:way/456"])
        self.assertEqual(world.cached_geo("东京"), geo)
        item = {"place": "City Museum", "place_id": "osm:way/456", "coordinates": [0, 0]}
        with (
            patch.object(world, "_get_json", side_effect=AssertionError),
            patch("trip.tools.amap_get", side_effect=AssertionError),
        ):
            route = maps.route(dict(destination="东京", activities=[item], demo=True))
            self.assertEqual(route["system"], "WGS84")
            self.assertEqual(route["points"][0]["lat"], 35.68)
            self.assertEqual(route["source"], "OpenStreetMap")
            with self.assertRaisesRegex(ValueError, "地点已变化"):
                maps.route(
                    dict(
                        destination="东京",
                        activities=[dict(item, place_id="osm:way/88")],
                        demo=True,
                    )
                )

    def test_geocode_maps_chinese_exonyms_before_querying(self):
        features = [
            {"properties": {"osm_key": "place", "osm_value": "city", "type": "city", "name": "Tokyo",
                            "country": "Japan", "country_code": "JP"}, "geometry": {"coordinates": [139.7639, 35.6769]}},
        ]
        with patch.object(world, "_get_json", return_value={"features": features}) as mocked:
            result = world.geocode("东京")
        self.assertEqual(result["name"], "Tokyo")
        self.assertIn("q=Tokyo", mocked.call_args.args[0])
        self.assertNotIn("q=%E4%B8%9C%E4%BA%AC", mocked.call_args.args[0])

    def test_dbpedia_generic_summary_is_rejected_but_specific_matches(self):
        docs = [
            {"label": ["Science Museum"], "comment": ["A science museum is a museum devoted to science."],
             "resource": ["http://dbpedia.org/resource/Science_museum"]},
        ]
        with patch.object(world, "_get_json", return_value={"docs": docs}):
            self.assertIsNone(world._dbpedia_lookup("Science Museum", "Tokyo", "Japan"))
        docs = [
            {"label": ["Sensō-ji"], "comment": ["<B>Sensō-ji</B> is an ancient Buddhist temple in Asakusa, Tokyo."],
             "resource": ["http://dbpedia.org/resource/Sensō-ji"]},
        ]
        with patch.object(world, "_get_json", return_value={"docs": docs}):
            result = world._dbpedia_lookup("Sensō-ji", "Tokyo", "Japan")
        self.assertIn("Asakusa, Tokyo", result["summary"])
        self.assertIn("dbpedia.org/page/", result["dbpedia_url"])

    def test_places_are_real_filtered_and_have_outbound_links(self):
        raw = [
            osmos("node", 1, 35.714, 139.796, name="淺草寺", **{"name:en": "Sensō-ji", "name:zh": "淺草寺"},
                  tourism="attraction", wikidata="Q615183", wikipedia="ja:浅草寺",
                  description="浅草寺是东京都内历史悠久的寺院", website="https://www.senso-ji.jp/",
                  opening_hours="Mo-Su 06:00-17:00", fee="no", **{"addr:city": "台東区"}),
            osmos("way", 2, 35.718, 139.776, name="東京国立博物館", **{"name:en": "Tokyo National Museum"},
                  tourism="museum", wikidata="Q653433", wikipedia="ja:東京国立博物館",
                  opening_hours="Tu-Su 09:30-17:00"),
            osmos("node", 3, 35.70, 139.77, name="无关的纪念像", tourism="attraction", historic="memorial"),
            {"type": "way", "id": 4, "tags": {"name": "没有坐标博物馆", "tourism": "museum"}},
        ]
        geo = {"name": "Tokyo", "country": "Japan", "country_code": "JP", "lat": 35.6769, "lon": 139.7639}
        overview = {"label": "Tokyo", "summary": "Tokyo is the capital of Japan.", "url": "https://dbpedia.org/page/Tokyo",
                    "dbpedia_url": "https://dbpedia.org/page/Tokyo",
                    "wikipedia_url": "https://en.wikipedia.org/wiki/Tokyo", "source": "DBpedia", "checked_at": "2026-12-23T10:00:00+00:00",
                    "xhs_url": "https://www.xiaohongshu.com/search_result?keyword=Tokyo"}

        def lookup(query, city="", country=""):
            return overview if query == "Tokyo" else None

        with patch.object(world, "geocode", return_value=geo), patch.object(world, "_fetch_osm", return_value=raw), \
                patch.object(world, "_dbpedia_lookup", side_effect=lookup):
            places, note, got_overview = world.places_for("Tokyo")
        names = {p["name"] for p in places}
        self.assertEqual(names, {"淺草寺", "Tokyo National Museum"})
        self.assertEqual(len(places), 2)
        self.assertEqual(got_overview["label"], "Tokyo")
        self.assertIn("OpenStreetMap", note)
        senso = next(p for p in places if p["name"] == "淺草寺")
        self.assertEqual(senso["coordinates"], [35.714, 139.796])
        self.assertIn("浅草寺是东京都内", senso["summary"])
        self.assertEqual(senso["category"], "地标/景点")
        self.assertEqual(senso["fee_note"], "OSM 标注免费（以现场为准）")
        links = world.links_for(senso, "Tokyo")
        labels = {item["label"]: item["url"] for item in links}
        self.assertEqual(labels["地点来源"], "https://www.openstreetmap.org/node/1")
        self.assertEqual(labels["维基百科"], "https://ja.wikipedia.org/wiki/%E6%B5%85%E8%8D%89%E5%AF%BA")
        self.assertEqual(labels["官网/页面"], "https://www.senso-ji.jp/")
        self.assertIn("openstreetmap.org/?mlat=", labels["地图定位"])
        self.assertTrue(labels["小红书搜索"].startswith("https://www.xiaohongshu.com/search_result?keyword="))
        self.assertTrue(any(item["kind"] == "social_search" for item in links))

    def test_facts_context_and_evidence_include_world_overview_and_links(self):
        place = {
            "id": "osm:node/1", "name": "淺草寺", "aliases": ["Sensō-ji"], "source": "https://www.openstreetmap.org/node/1",
            "source_label": "OpenStreetMap 地点要素", "checked_at": "2026-12-23T10:00:00+00:00", "ticket": None,
            "opening": "OSM 开放时间：Mo-Su 06:00-17:00", "coordinates": [35.714, 139.796],
            "summary": "浅草寺是东京都内历史悠久的寺院", "category": "地标/景点", "address": "台東区",
            "fee_note": "OSM 标注免费（以现场为准）", "website": "https://www.senso-ji.jp/",
            "wikipedia_url": "https://ja.wikipedia.org/wiki/%E6%B5%85%E8%8D%89%E5%AF%BA", "wikidata_url": "",
            "dbpedia_url": "", "xhs_url": "https://www.xiaohongshu.com/search_result?keyword=test",
        }
        overview = {"label": "Tokyo", "summary": "Tokyo is the capital of Japan.", "url": "https://dbpedia.org/page/Tokyo",
                    "wikipedia_url": "https://en.wikipedia.org/wiki/Tokyo", "source": "DBpedia", "checked_at": "2026-12-23T10:00:00+00:00",
                    "xhs_url": "https://www.xiaohongshu.com/search_result?keyword=Tokyo"}
        with patch.dict("os.environ", {"TRIP_AGENT_AMAP_KEY_FILE": ""}), \
                patch.object(facts.world, "places_for", return_value=([place], "OpenStreetMap 候选", overview)):
            ctx = facts.context("Tokyo", 1)
        day = {"day": 1, "activities": [{"time": "09:30", "place": "淺草寺", "description": "参观", "category": "景点",
                                         "duration_minutes": 90, "cost": 20}]}
        facts.ground([day], ctx, 2)
        evidence = facts.evidence([day], ctx, 2, 20)
        self.assertEqual(evidence["overview"]["label"], "Tokyo")
        record = evidence["activities"][0]
        self.assertEqual(record["name"], "淺草寺")
        self.assertEqual(record["primary_url"], "https://www.openstreetmap.org/node/1")
        self.assertIn("浅草寺是东京都内", record["summary"])
        self.assertEqual({item["kind"] for item in record["links"]}, {"source", "official", "encyclopedia", "map", "social_search"})
        self.assertIsNone(record["ticket"])


if __name__ == "__main__":
    unittest.main()
