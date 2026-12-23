import os
import unittest
from unittest.mock import MagicMock, patch

from infra.llm import (
    _build_completion_kwargs,
    _model_extra_body,
    _resolve_temperature,
    is_reasoning_model,
    is_trusted_llm_base_url,
    make_llm_client,
    parse_json_payload,
    resolve_api_key_for_base_url,
    resolve_tier_endpoint,
)


class LlmRoutingTests(unittest.TestCase):
    def test_trusted_base_urls_block_ssrf_and_http(self):
        self.assertTrue(is_trusted_llm_base_url("https://api.deepseek.com"))
        self.assertTrue(is_trusted_llm_base_url("https://api.deepseek.com/v1"))
        self.assertTrue(is_trusted_llm_base_url("https://api.openai.com/v1"))
        self.assertTrue(is_trusted_llm_base_url("https://openrouter.ai/api/v1"))
        for bad in (
            "http://api.deepseek.com",
            "https://evil.example.org/v1",
            "https://127.0.0.1:8080/v1",
            "https://user:secret@api.deepseek.com",
            "",
        ):
            self.assertFalse(is_trusted_llm_base_url(bad), bad)
            with self.assertRaises(ValueError):
                make_llm_client(bad, "test-key")

    def test_fast_vs_reasoning_tier_resolution(self):
        with patch.dict(
            os.environ,
            {
                "DEEPSEEK_API_KEY": "ds-key",
                "OPENAI_API_KEY": "oa-key",
            },
            clear=True,
        ):
            self.assertEqual(
                resolve_tier_endpoint("fast"),
                ("deepseek-flash", "https://api.deepseek.com", "ds-key"),
            )
            self.assertEqual(
                resolve_tier_endpoint("reasoning"),
                ("deepseek-reasoner", "https://api.deepseek.com", "ds-key"),
            )

        with patch.dict(
            os.environ,
            {
                "DEEPSEEK_API_KEY": "ds-key",
                "OPENAI_API_KEY": "oa-key",
                "AHA_REASONING_MODEL": "o3-mini",
                "AHA_REASONING_BASE_URL": "https://api.openai.com/v1",
            },
            clear=True,
        ):
            self.assertEqual(
                resolve_tier_endpoint("reasoning"),
                ("o3-mini", "https://api.openai.com/v1", "oa-key"),
            )
            self.assertEqual(resolve_api_key_for_base_url("https://api.openai.com/v1", "ds-key"), "oa-key")
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "ds-key"}, clear=True):
            self.assertEqual(resolve_api_key_for_base_url("https://api.openai.com/v1", "ds-key"), "")

    def test_reasoning_models_preserve_thinking_and_omit_temperature(self):
        self.assertFalse(is_reasoning_model("deepseek-flash"))
        self.assertTrue(is_reasoning_model("deepseek-reasoner"))
        self.assertTrue(is_reasoning_model("o3-mini"))

        fast_kwargs = _build_completion_kwargs(
            messages=[{"role": "user", "content": "hi"}],
            model="deepseek-flash",
            temperature=_resolve_temperature("deepseek-flash", 0.1),
            extra_body=_model_extra_body("deepseek-flash"),
        )
        self.assertEqual(fast_kwargs["temperature"], 0.1)
        self.assertEqual(fast_kwargs["extra_body"], {"thinking": {"type": "disabled"}})
        self.assertEqual(fast_kwargs["response_format"], {"type": "json_object"})

        reasoning_kwargs = _build_completion_kwargs(
            messages=[{"role": "user", "content": "hi"}],
            model="deepseek-reasoner",
            temperature=_resolve_temperature("deepseek-reasoner", 0.1),
            extra_body=_model_extra_body("deepseek-reasoner"),
        )
        self.assertNotIn("temperature", reasoning_kwargs)
        self.assertNotIn("extra_body", reasoning_kwargs)
        self.assertNotIn("response_format", reasoning_kwargs)

    def test_parse_json_payload_handles_think_blocks_and_code_fences(self):
        raw = '<think>逐条核对官方条款与有效期...</think>\n```json\n{"rows": [{"id": 1, "recommend": true}]}\n```'
        self.assertEqual(parse_json_payload(raw), {"rows": [{"id": 1, "recommend": True}]})
        with self.assertRaises(ValueError):
            parse_json_payload("<think>only thoughts</think>   ")

    def test_deal_analyst_ask_routes_deep_to_reasoning_with_fast_fallback(self):
        import sys

        mock_evidence = MagicMock()
        with patch.dict(sys.modules, {"requests": MagicMock(), "stages.deal_evidence": mock_evidence}):
            import importlib
            import stages.deal_analyst as da

            importlib.reload(da)
            calls = []

            def fake_invoke(prompt: str, tier: str):
                calls.append(tier)
                if tier == "reasoning":
                    raise RuntimeError("transient 503")
                return [{"id": 1}]

            with patch.object(da, "_invoke_tier", side_effect=fake_invoke):
                self.assertEqual(da.ask("screen-payload", deep=False), [{"id": 1}])
                self.assertEqual(calls, ["fast"])
                calls.clear()
                self.assertEqual(da.ask("deep-payload", deep=True), [{"id": 1}])
                self.assertEqual(calls, ["reasoning", "fast"])


if __name__ == "__main__":
    unittest.main()
