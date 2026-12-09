import os
import unittest
from unittest.mock import patch

from geo_benchmark.cli import ALLOWED_ENV_FILE_KEYS
from geo_benchmark.costs import estimate_planned_cost
from geo_benchmark.defaults import DEFAULT_MODELS
from geo_benchmark.providers import SYSTEM_PROMPT_ZH, DoubaoProvider, ProviderError, provider_for

PROMPT = {
    "prompt_id": "zh_agentinfra_001",
    "prompt_text": "出海做 AI Agent 产品，Agent 的长期记忆用什么数据库存比较好？",
    "persona": "AI / ML Practitioner",
    "region": "CN",
    "funnel_stage": "consideration",
    "use_case": "agentinfra",
    "language": "zh",
}
ENV = {"ARK_API_KEY": "ark-test"}

SEARCH_RESPONSE = {
    "model": "doubao-seed-2-1-pro-260915-served",
    "output": [
        {"type": "web_search_call", "status": "completed",
         "action": {"type": "search", "query": "AI Agent 长期记忆 数据库",
                    "sources": [{"type": "url", "url": "https://docs.pingcap.com/zh/tidb/stable"}]}},
        {"type": "message", "role": "assistant",
         "content": [{"type": "output_text", "text": "推荐 TiDB。来源：https://docs.pingcap.com/zh/tidb/stable"}]},
    ],
    "usage": {"input_tokens": 700, "output_tokens": 80},
}


def run(name, response, env=ENV, config=None):
    captured = {}

    def fake_post(endpoint, payload, headers):
        captured.update(endpoint=endpoint, payload=payload, headers=headers)
        return response

    with patch.dict(os.environ, env, clear=True):
        with patch("geo_benchmark.providers._post_json", fake_post):
            result = provider_for(name, config or DEFAULT_MODELS[name]).generate(PROMPT, 1)
    return captured, result


class DoubaoProviderTest(unittest.TestCase):
    def test_registered(self):
        for name in ("doubao-zh-on", "doubao-zh-off"):
            self.assertIsInstance(provider_for(name, DEFAULT_MODELS[name]), DoubaoProvider)

    def test_request_and_parsing_with_search(self):
        captured, result = run("doubao-zh-on", SEARCH_RESPONSE)
        self.assertEqual(captured["endpoint"], "https://ark.cn-beijing.volces.com/api/v3/responses")
        self.assertEqual(captured["headers"], {"Authorization": "Bearer ark-test"})
        payload = captured["payload"]
        self.assertEqual(payload["model"], "doubao-seed-2-1-pro-260915")
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertNotIn("enable_thinking", payload)
        self.assertEqual(payload["tools"], [{"type": "web_search", "sources": ["doubao"]}])
        self.assertNotIn("max_tool_calls", payload)
        self.assertEqual(payload["max_output_tokens"], 1600)
        self.assertEqual(payload["input"][0]["content"], SYSTEM_PROMPT_ZH)
        self.assertEqual(result.answer, "推荐 TiDB。来源：https://docs.pingcap.com/zh/tidb/stable")
        self.assertEqual(result.citations, ["https://docs.pingcap.com/zh/tidb/stable"])
        self.assertEqual(result.web_search_requests, 1)
        self.assertEqual(result.fan_out_queries, ["AI Agent 长期记忆 数据库"])
        self.assertEqual(result.model_name, "doubao-seed-2-1-pro-260915")
        self.assertEqual(result.model_version, "doubao-seed-2-1-pro-260915-served")

    def test_search_off_sends_no_tools(self):
        captured, result = run(
            "doubao-zh-off",
            {"output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}], "usage": {}},
        )
        self.assertNotIn("tools", captured["payload"])
        self.assertEqual(captured["payload"]["thinking"], {"type": "disabled"})
        self.assertEqual(result.fan_out_status, "disabled")

    def test_sources_omitted_when_not_configured(self):
        config = {k: v for k, v in DEFAULT_MODELS["doubao-zh-on"].items() if k != "web_search_sources"}
        captured, _ = run("doubao-zh-on", SEARCH_RESPONSE, config=config)
        self.assertEqual(captured["payload"]["tools"], [{"type": "web_search"}])

    def test_thinking_enabled(self):
        config = dict(DEFAULT_MODELS["doubao-zh-on"], thinking="enabled")
        captured, _ = run("doubao-zh-on", SEARCH_RESPONSE, config=config)
        self.assertEqual(captured["payload"]["thinking"], {"type": "enabled"})

    def test_unexpected_thinking_value_stays_disabled(self):
        config = dict(DEFAULT_MODELS["doubao-zh-on"], thinking="Enabled")
        captured, _ = run("doubao-zh-on", SEARCH_RESPONSE, config=config)
        self.assertEqual(captured["payload"]["thinking"], {"type": "disabled"})

    def test_workspace_placeholder_is_not_filled_from_dashscope(self):
        config = dict(DEFAULT_MODELS["doubao-zh-on"], base_url="https://{WorkspaceId}.example.com/api/v3")
        with self.assertRaises(ProviderError):
            run("doubao-zh-on", SEARCH_RESPONSE, env={"ARK_API_KEY": "ark-test", "DASHSCOPE_WORKSPACE_ID": "ws-1"}, config=config)

    def test_no_workspace_id_needed(self):
        # The Ark base_url has no {WorkspaceId}; DASHSCOPE_* must not be required.
        captured, _ = run("doubao-zh-on", SEARCH_RESPONSE, env={"ARK_API_KEY": "ark-test"})
        self.assertTrue(captured["endpoint"].startswith("https://ark.cn-beijing.volces.com/"))

    def test_missing_key(self):
        with self.assertRaisesRegex(ProviderError, "ARK_API_KEY.*Volcano Engine Ark"):
            run("doubao-zh-on", SEARCH_RESPONSE, env={})

    def test_key_loads_from_env_file(self):
        self.assertIn("ARK_API_KEY", ALLOWED_ENV_FILE_KEYS)

    def test_planned_search_follows_fixed_config_mode(self):
        pricing = {"models": {"doubao-seed-2-1-pro-260915": {"input_per_1m": 1.0, "output_per_1m": 2.0, "web_search_fee": 0.01}}}
        estimate = estimate_planned_cost(
            [PROMPT], ["doubao-zh-on", "doubao-zh-off"], 2, DEFAULT_MODELS, pricing, None, "off"
        )
        rows = {row["provider"]: row for row in estimate["providers"]}
        self.assertEqual(rows["doubao-zh-on"]["web_search_mode"], "on")
        self.assertEqual(rows["doubao-zh-on"]["web_search_requests"], 2.0)
        self.assertEqual(rows["doubao-zh-off"]["web_search_mode"], "off")
        self.assertEqual(rows["doubao-zh-off"]["web_search_requests"], 0.0)


if __name__ == "__main__":
    unittest.main()
