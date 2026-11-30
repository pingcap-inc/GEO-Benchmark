import os
import unittest
from unittest.mock import patch

from geo_benchmark.cli import with_web_search_mode
from geo_benchmark.defaults import DEFAULT_MODELS
from geo_benchmark.providers import DeepSeekProvider, ProviderError, provider_for

PROMPT = {
    "prompt_id": "p1",
    "prompt_text": "Which distributed SQL database should I use for agent memory?",
    "persona": "engineer",
    "region": "global",
    "funnel_stage": "consideration",
    "use_case": "agent_memory",
}

SEARCH_RESPONSE = {
    "model": "DeepSeek-V4.1-Flash-1017",
    "stop_reason": "end_turn",
    "content": [
        {"type": "server_tool_use", "id": "s1", "name": "web_search", "input": {"query": "distributed sql agent memory"}},
        {"type": "web_search_tool_result", "tool_use_id": "s1",
         "content": [{"type": "web_search_result", "url": "https://www.pingcap.com/ai/", "title": "TiDB"}]},
        {"type": "text", "text": "TiDB is a strong fit."},
    ],
    "usage": {"input_tokens": 900, "output_tokens": 120, "server_tool_use": {"web_search_requests": 1}},
}


class DeepSeekProviderTest(unittest.TestCase):
    def config(self, web_search="on"):
        return with_web_search_mode(DEFAULT_MODELS["deepseek"], web_search)

    def test_registered(self):
        self.assertIsInstance(provider_for("deepseek", self.config()), DeepSeekProvider)

    def test_request_and_parsing_with_search(self):
        captured = {}

        def fake_post(endpoint, payload, headers):
            captured.update(endpoint=endpoint, payload=payload, headers=headers)
            return SEARCH_RESPONSE

        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-test"}):
            with patch("geo_benchmark.providers._post_json", fake_post):
                result = provider_for("deepseek", self.config()).generate(PROMPT, 1)

        self.assertEqual(captured["endpoint"], "https://api.deepseek.com/anthropic/v1/messages")
        self.assertEqual(captured["headers"], {"x-api-key": "sk-test"})
        self.assertEqual(captured["payload"]["model"], "deepseek-flash")
        self.assertEqual(captured["payload"]["thinking"], {"type": "disabled"})
        self.assertEqual(captured["payload"]["tools"][0]["type"], "web_search_20250305")
        self.assertEqual(result.answer, "TiDB is a strong fit.")
        self.assertEqual(result.citations, ["https://www.pingcap.com/ai/"])
        self.assertEqual(result.web_search_requests, 1)
        self.assertEqual(result.fan_out_queries, ["distributed sql agent memory"])
        self.assertEqual(result.model_name, "deepseek-flash")
        self.assertEqual(result.model_version, "DeepSeek-V4.1-Flash-1017")

    def test_search_off_sends_no_tools(self):
        captured = {}

        def fake_post(endpoint, payload, headers):
            captured["payload"] = payload
            return {"content": [{"type": "text", "text": "ok"}], "usage": {}}

        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-test"}):
            with patch("geo_benchmark.providers._post_json", fake_post):
                result = provider_for("deepseek", self.config("off")).generate(PROMPT, 1)
        self.assertNotIn("tools", captured["payload"])
        self.assertEqual(result.fan_out_status, "disabled")

    def test_missing_key(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ProviderError, "DEEPSEEK_API_KEY"):
                provider_for("deepseek", self.config()).generate(PROMPT, 1)


if __name__ == "__main__":
    unittest.main()
