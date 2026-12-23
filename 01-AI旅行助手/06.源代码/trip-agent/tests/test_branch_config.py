"""The same planning graph must work with either branch default, without real credentials."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from trip import gateway
from trip.agents import Supervisor
from trip.demo import Demo, sample
from trip.gateway import Gateway, GatewayError


class BranchConfigTests(unittest.TestCase):
    def test_branch_setting_and_environment_override(self):
        with patch.dict(os.environ, {}, clear=True):
            default = gateway.selected_provider()
            self.assertIn(default, ("modelflare", "deepseek"))
            self.assertEqual(
                (gateway.ROOT / "provider.env").read_text(encoding="utf-8").strip(),
                "TRIP_AGENT_PROVIDER=" + default,
            )
            for provider in ("deepseek", "modelflare"):
                os.environ["TRIP_AGENT_PROVIDER"] = provider
                self.assertEqual(gateway.selected_provider(), provider)
            os.environ["TRIP_AGENT_PROVIDER"] = "typo"
            with self.assertRaisesRegex(ValueError, "TRIP_AGENT_PROVIDER"):
                gateway.selected_provider()

    def test_credentials_are_separate_and_legacy_path_is_supported(self):
        with (
            tempfile.TemporaryDirectory() as home,
            patch.dict(os.environ, {}, clear=True),
            patch("pathlib.Path.home", return_value=Path(home)),
        ):
            directory = Path(home) / ".trip-agent"
            directory.mkdir()
            active = gateway.PROVIDER
            other = next(name for name in gateway.ENDPOINTS if name != active)
            other_key = directory / (other + ".key")
            other_key.write_text("other-credential", encoding="utf-8")
            self.assertFalse(gateway.secret())
            os.environ["TRIP_AGENT_KEY_FILE"] = str(other_key)
            self.assertFalse(gateway.secret())
            legacy = Path(home) / "custom.key"
            legacy.write_text("my-legacy-file", encoding="utf-8")
            os.environ["TRIP_AGENT_KEY_FILE"] = str(legacy)
            self.assertEqual(gateway.secret(), "my-legacy-file")
            self.assertEqual(gateway.secret(other), "other-credential")
            explicit = directory / (active + ".key")
            explicit.write_text("own-credential", encoding="utf-8")
            os.environ[gateway.KEY_FILES[active]] = str(explicit)
            self.assertEqual(gateway.secret(), "own-credential")
            explicit.unlink()
            self.assertFalse(gateway.secret())  # No silent failover to a different key.

    def test_invalid_or_cross_provider_base_is_not_contacted(self):
        with patch.object(gateway, "read_json") as read:
            for provider, base in [
                ("modelflare", "https://api.deepseek.com"),
                ("deepseek", "https://modelflare.dev/v1"),
                ("deepseek", "https://api.deepseek.com/chat/completions"),
                ("deepseek", "https://user@example.org"),
                ("modelflare", "https://example.org:invalid/v1"),
            ]:
                with self.subTest(provider=provider, base=base), self.assertRaises(GatewayError):
                    Gateway("testing", provider=provider, base=base)
            read.assert_not_called()

    @patch("trip.tools.secret", return_value="")
    @patch("trip.fares.secret", return_value="")
    def test_model_protocol_for_generation_and_revision(self, *_):
        for provider, name, model, url in [
            ("deepseek", "DeepSeek", "deepseek-flash", "https://api.deepseek.com/chat/completions"),
            (
                "modelflare",
                "Modelflare",
                "gpt-6.2-sol",
                "https://modelflare.dev/v1/chat/completions",
            ),
        ]:
            with self.subTest(provider=provider):
                self.assert_planning_roundtrip(provider, name, model, url)

    def assert_planning_roundtrip(self, provider, name, model, url):
        demo = Demo()

        def respond(request, timeout):
            body = json.loads(request.data)
            self.assertEqual(request.full_url, url)
            self.assertEqual(request.get_header("Authorization"), "Bearer local-test")
            self.assertEqual(body["model"], model)
            self.assertEqual(body["response_format"], {"type": "json_object"})
            self.assertFalse(body["stream"])
            if provider == "deepseek":
                self.assertEqual(body["thinking"], {"type": "disabled"})
                self.assertEqual(body["max_tokens"], 32000)
                self.assertLessEqual(timeout, 45)
            else:
                self.assertNotIn("thinking", body)
                self.assertNotIn("max_tokens", body)
            messages = body["messages"]
            role = messages[0]["content"].split("的", 1)[1].split("。", 1)[0]
            context = json.loads(messages[1]["content"])
            result = demo.ask(role, "", context)
            return {"choices": [{"message": {"content": json.dumps(result)}}]}

        def run(data, revise=False):
            g = Gateway(
                "local-test",
                provider=provider,
                model=model,
                base=url.removesuffix("/chat/completions"),
            )
            self.assertEqual(g.name, name)
            team = Supervisor(g, forecast=lambda _: {"status": "out_of_range", "days": {}})
            return team.run(data, revise=revise)

        with (
            patch.object(gateway, "read_json", side_effect=respond),
            patch.dict(
                os.environ, {"TRIP_AGENT_THINKING": "disabled", "TRIP_AGENT_MODEL_TIMEOUT": ""}
            ),
        ):
            payload = sample()
            result = run(payload)
            self.assertEqual(result["model"], model)
            self.assertEqual(result["calls"], 7)
            revision = run(
                dict(
                    trip=payload | {"days": result["days"]},
                    instruction="第二天晚点出发",
                    protected_days=[1, 3],
                    keep_cost=True,
                ),
                revise=True,
            )
            self.assertEqual(revision["changed_days"], [2])
            self.assertEqual(revision["days"][::2], result["days"][::2])
            self.assertNotIn("local-test", str(revision))

    def test_deepseek_tool_and_usage_are_private(self):
        responses = [
            {
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "reasoning_content": "opaque-marker",
                            "tool_calls": [
                                {
                                    "id": "id1",
                                    "type": "function",
                                    "function": {"name": "place", "arguments": "{}"},
                                }
                            ],
                        }
                    }
                ]
            },
            {
                "choices": [{"message": {"content": '{"ok":true}'}}],
                "usage": {
                    "prompt_tokens": 80,
                    "completion_tokens": 20,
                    "prompt_cache_hit_tokens": 35,
                },
            },
        ]
        with (
            patch.dict(os.environ, TRIP_AGENT_THINKING="enabled"),
            patch.object(gateway, "read_json", side_effect=responses) as send,
        ):
            g = Gateway("local-test", provider="deepseek", base="https://api.deepseek.com")
            result = g.ask(
                "景点", "返回 JSON", {}, [{"function": {"name": "place"}}], lambda *_: {}
            )
        first, second = [json.loads(call.args[0].data) for call in send.call_args_list]
        self.assertEqual(first["thinking"]["type"], "enabled")
        self.assertEqual(first["tool_choice"], "auto")
        self.assertNotIn("response_format", first)
        self.assertEqual(second["messages"][-2]["reasoning_content"], "opaque-marker")
        self.assertEqual(second["messages"][-1]["tool_call_id"], "id1")
        self.assertNotIn("opaque-marker", str(result))
        self.assertEqual(g.usage["cached_tokens"], 35)

    def test_auth_failure_never_calls_another_provider(self):
        for provider, endpoint in gateway.ENDPOINTS.items():
            with patch.object(
                gateway, "read_json", side_effect=HTTPError("", 401, "hidden", {}, None)
            ) as call:
                model = Gateway("local-test", provider=provider, base=endpoint.base)
                with self.assertRaisesRegex(GatewayError, endpoint.name + " HTTP 401") as error:
                    model.complete([])
                call.assert_called_once()
                self.assertNotIn("hidden", str(error.exception))
