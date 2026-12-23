"""Run requests against the same handlers used by the browser. No vendor access."""

import json
import os
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import facts
import server
from trip.demo import Demo, sample


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.thread = threading.Thread(target=cls.app.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown()
        cls.app.server_close()
        cls.thread.join()

    def setUp(self):
        facts._cache.clear()
        self.addCleanup(facts._cache.clear)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "memory.sqlite3"
        env = patch.dict(os.environ, TRIP_AGENT_MEMORY_DB=str(self.db))
        env.start()
        self.addCleanup(env.stop)
        with server.LOCK:
            server.RECENT.clear()
        for target, options in [
            ("server.secret", {"return_value": ""}),
            ("facts.urllib.request.urlopen", {"side_effect": OSError}),
            ("trip.tools.secret", {"return_value": ""}),
            ("trip.tools.get", {"side_effect": OSError}),
        ]:
            stub = patch(target, **options)
            stub.start()
            self.addCleanup(stub.stop)

    def call(self, method, path, payload=None, **headers):
        connection = HTTPConnection(*self.app.server_address, timeout=4)
        try:
            connection.request(
                method,
                path,
                body=json.dumps(payload) if payload is not None else None,
                headers={"Content-Type": "application/json", **headers},
            )
            response = connection.getresponse()
            return response.status, response.read().decode()
        finally:
            connection.close()

    def test_health_and_missing_key(self):
        code, result = self.call("GET", "/api/health")
        self.assertEqual(code, 200)
        self.assertFalse(json.loads(result)["ready"])
        self.assertEqual(json.loads(result)["workflow"], "langgraph")
        code, result = self.call("POST", "/api/trips/generate", {})
        self.assertEqual(code, 502)
        self.assertIn("密钥", result)

    def test_demo_then_streamed_proposal(self):
        code, result = self.call("POST", "/api/demo/generate", {})
        self.assertEqual(code, 200)
        data = json.loads(result)
        self.assertIn("人民公园", data["outdoor_places"]["1"])
        self.assertEqual(len(data["weather_guide"]), 3)
        proposal = {
            "trip": data["trip"] | {"days": data["days"]},
            "instruction": "第二天晚点出发",
            "protected_days": [1],
            "keep_cost": True,
        }
        code, result = self.call(
            "POST", "/api/demo/revise", proposal, Accept="application/x-ndjson"
        )
        packets = [json.loads(line) for line in result.splitlines()]
        self.assertEqual(packets[0]["type"], "progress")
        self.assertEqual(packets[-1]["type"], "result")
        final = packets[-1]["data"]
        self.assertEqual(final["changed_days"], [2])
        self.assertEqual(final["days"][0], data["days"][0])
        self.assertEqual(final["days"][1]["activities"][0]["time"], "10:00")
        self.assertEqual(final["checks"]["estimated_cost"], 4180)

    def test_streamed_error_is_terminal(self):
        _, result = self.call("POST", "/api/trips/generate", {}, Accept="application/x-ndjson")
        self.assertEqual(json.loads(result)["type"], "error")

    def test_sparse_preflight_preserves_409_without_calling_model_or_saving_memory(self):
        request = server.example_request(
            {
                "origin": "高密",
                "destination": "高密",
                "duration": 10,
                "party_size": 1,
                "budget": 10000,
                "custom_requirements": "我长期喜欢摄影",
            }
        )
        model = Demo()
        with patch("server.gateway", return_value=model), patch.object(model, "ask") as ask:
            for accept in ("application/json", "application/x-ndjson"):
                for path in ("/api/trips/generate", "/api/trips/example"):
                    status, body = self.call(
                        "POST", path, request, Accept=accept, **{"X-Trip-Profile": "1" * 32}
                    )
                    self.assertEqual(status, 409)
                    error = json.loads(body)
                    self.assertEqual(error["code"], "planning_coverage")
                    self.assertEqual(error["candidate_count"], 4)
                    self.assertEqual(error["recommended_days"], 2)
                    self.assertTrue(error["can_relax"])
            ask.assert_not_called()
            self.assertFalse(self.db.exists())

    def test_relaxed_trip_survives_workbench_revision_and_refresh(self):
        request = {
            "origin": "高密",
            "destination": "高密",
            "duration": 10,
            "party_size": 1,
            "budget": 10000,
            "sparse_policy": "relaxed",
        }
        status, lines = self.call(
            "POST", "/api/trips/example", request, Accept="application/x-ndjson"
        )
        self.assertEqual(status, 200)
        trip = json.loads(lines.splitlines()[-1])["data"]
        self.assertEqual(trip["calls"], 0)
        self.assertEqual(trip["sparse_policy"], "relaxed")
        self.assertEqual(len(trip["evidence"]["activities"]), 4)
        self.assertEqual(len(trip["days"]), 10)
        self.assertEqual(trip["days"][9]["activities"][0]["time"], "10:00")
        reply = {
            "trip": trip,
            "instruction": "第十天晚点出发",
            "protected_days": [1, 2],
            "keep_cost": True,
        }
        status, raw = self.call("POST", "/api/demo/revise", reply)
        self.assertEqual(status, 200)
        revised = json.loads(raw)
        self.assertEqual(revised["changed_days"], [10])
        self.assertEqual(revised["days"][:9], trip["days"][:9])
        self.assertEqual(revised["days"][9]["activities"][0]["time"], "11:00")
        self.assertEqual(revised["days"][9]["activities"][0]["kind"], "free_time")
        self.assertEqual(revised["evidence"]["budget"], trip["evidence"]["budget"])
        status, raw = self.call(
            "POST", "/api/trips/evidence", {"trip": trip | {"days": revised["days"]}}
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["evidence"]["activities"], trip["evidence"]["activities"])

    @patch("facts.world.places_for", return_value=([], "无开放数据", None))
    def test_no_source_is_not_silently_replaced_and_invalid_policy_is_rejected(self, world_lookup):
        for policy in ("strict", "relaxed"):
            status, raw = self.call(
                "POST", "/api/trips/example", {"destination": "测试城市", "sparse_policy": policy}
            )
            self.assertEqual(status, 409)
            self.assertFalse(json.loads(raw)["can_relax"])
        self.assertEqual(self.call("POST", "/api/trips/example", {"sparse_policy": True})[0], 400)

    def test_sourced_map_and_no_model_fallback(self):
        with patch("server.gateway", side_effect=AssertionError("map must not call the model")):
            activities = [{"place": facts.FREE_TIME}, {"place": "成都博物馆"}]
            status, raw = self.call(
                "POST", "/api/map/day", {"destination": "成都市", "activities": activities}
            )
            self.assertEqual(status, 200)
            result = json.loads(raw)
            self.assertEqual(len(result["points"]), 1)
            self.assertEqual(result["points"][0]["lat"], 30.6573)
            self.assertIn("人工参考", result["source"])
            for name in ("地点不存在", "四川博物院", facts.FREE_TIME):
                status, _ = self.call(
                    "POST", "/api/map/day", {"destination": "成都", "activities": [{"place": name}]}
                )
                self.assertEqual(status, 400)

    def test_origin_and_static_root(self):
        self.assertEqual(
            self.call("POST", "/api/demo/generate", {}, Origin="https://example.test")[0], 403
        )
        self.assertEqual(self.call("GET", "/server.py")[0], 404)
        self.assertEqual(self.call("GET", "/")[0], 200)
        self.assertEqual(self.call("POST", "/api/demo/generate", [1])[0], 400)

    def test_demo_map_never_uses_model(self):
        with patch("server.gateway", side_effect=AssertionError):
            status, _ = self.call(
                "POST",
                "/api/map/day",
                {"destination": "成都", "demo": True, "activities": [{"place": "临时地点"}]},
            )
            self.assertEqual(status, 400)

    def test_memory_opt_in_and_isolation(self):
        url = "/api/memory/profile"
        headers = {"X-Trip-Profile": "1" * 32}
        self.assertEqual(self.call("POST", url, {})[0], 400)
        self.assertEqual(
            self.call("POST", url, {}, Origin="https://example.org", **headers)[0], 403
        )
        self.assertEqual(self.call("POST", "/api/demo/generate", {}, **headers)[0], 200)
        with patch("server.gateway", side_effect=Demo):
            self.assertEqual(self.call("POST", "/api/trips/generate", sample())[0], 200)
        self.assertFalse(self.db.exists())
        status, body = self.call(
            "POST", "/api/memory/learn", {"version": "0", "text": "喜欢摄影"}, **headers
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["items"]["photo"]["value"], "喜欢")
        _, second = self.call("POST", url, {}, **{"X-Trip-Profile": "2" * 32})
        self.assertEqual(json.loads(second)["items"], {})
        self.assertEqual(
            self.call("POST", "/api/memory/clear", {"version": "0"}, **headers)[0], 409
        )
        self.assertEqual(self.call("GET", "/memory.sqlite3")[0], 404)

    @patch("server.gateway", side_effect=Demo)
    def test_stream_generation_preview_confirm_undo(self, _):
        headers = {"X-Trip-Profile": "3" * 32}

        def post(path, data):
            status, body = self.call("POST", "/api/memory/" + path, data, **headers)
            self.assertEqual(status, 200)
            return json.loads(body)

        trip = sample() | {"custom_requirements": "我喜欢摄影"}
        status, stream = self.call(
            "POST", "/api/trips/generate", trip, Accept="application/x-ndjson", **headers
        )
        self.assertEqual(status, 200)
        final = json.loads(stream.splitlines()[-1])
        self.assertEqual(final["type"], "result")
        self.assertNotIn(headers["X-Trip-Profile"], stream)
        generated = post("profile", {})
        self.assertEqual(list(generated["items"]), ["photo"])
        instruction = "第二天晚点出发。以后我不吃辣。"
        data = {"trip": trip | {"days": final["data"]["days"]}, "instruction": instruction}
        status, body = self.call("POST", "/api/trips/revise", data, **headers)
        self.assertEqual(status, 200)
        preview = json.loads(body)["memory_preview"]
        self.assertEqual(preview["version"], generated["version"])
        self.assertEqual(post("profile", {}), generated)
        confirmed = post("confirm", dict(version=preview["version"], text=instruction))
        self.assertEqual(confirmed["items"]["spice"]["source"], "revision")
        self.assertEqual(
            post("undo", dict(version=confirmed["version"]))["items"], generated["items"]
        )
