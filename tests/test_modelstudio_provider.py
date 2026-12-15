import os
import unittest
import warnings
from unittest.mock import patch

from geo_benchmark.costs import estimate_actual_cost, estimate_planned_cost
from geo_benchmark.defaults import DEFAULT_MODELS, DEFAULT_PRICING
from geo_benchmark.providers import (
    SYSTEM_PROMPT,
    SYSTEM_PROMPT_ZH,
    ModelStudioProvider,
    ProviderError,
    provider_for,
)

PROMPT = {
    "prompt_id": "zh1",
    "prompt_text": "分布式数据库选型：MySQL 兼容、可水平扩展的方案有哪些？",
    "persona": "engineer",
    "region": "CN",
    "funnel_stage": "consideration",
    "use_case": "relational_scaling",
    "language": "zh",
}
ENV = {"DASHSCOPE_API_KEY": "sk-test", "DASHSCOPE_WORKSPACE_ID": "ws-123"}

# OpenAI Responses-format reply with a search call and url_citation annotations.
SEARCH_RESPONSE = {
    "model": "deepseek-v4.1-flash-1017-served",
    "output": [
        {"type": "web_search_call", "status": "completed",
         "action": {"type": "search", "query": "MySQL 兼容 分布式数据库"}},
        {"type": "message", "role": "assistant", "content": [{
            "type": "output_text",
            "text": "推荐 TiDB。",
            "annotations": [{"type": "url_citation", "url": "https://docs.pingcap.com/zh/tidb/stable"}],
        }]},
    ],
    "usage": {"input_tokens": 800, "output_tokens": 90},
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


class ModelStudioProviderTest(unittest.TestCase):
    def test_registered(self):
        for name in ("deepseek-zh-on", "deepseek-zh-off"):
            self.assertIsInstance(provider_for(name, DEFAULT_MODELS[name]), ModelStudioProvider)

    def test_endpoint_auth_and_search_on(self):
        captured, result = run("deepseek-zh-on", SEARCH_RESPONSE)
        self.assertEqual(
            captured["endpoint"],
            "https://ws-123.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/responses",
        )
        self.assertEqual(captured["headers"], {"Authorization": "Bearer sk-test"})
        payload = captured["payload"]
        self.assertEqual(payload["model"], "deepseek-v4.1-flash-1017")
        self.assertIs(payload["enable_thinking"], False)
        self.assertEqual(payload["tools"], [{"type": "web_search"}])
        self.assertNotIn("max_tool_calls", payload)
        self.assertEqual(payload["max_output_tokens"], 1600)
        self.assertEqual(payload["input"][0]["content"], SYSTEM_PROMPT_ZH)
        self.assertEqual(result.answer, "推荐 TiDB。")
        self.assertEqual(result.citations, ["https://docs.pingcap.com/zh/tidb/stable"])
        self.assertEqual(result.web_search_requests, 1)
        self.assertEqual(result.fan_out_status, "captured")
        self.assertEqual(result.input_tokens, 800)
        self.assertEqual(result.output_tokens, 90)

    def test_model_name_records_requested_model(self):
        _, result = run("deepseek-zh-on", SEARCH_RESPONSE)
        self.assertEqual(result.model_name, "deepseek-v4.1-flash-1017")
        self.assertEqual(result.model_version, "deepseek-v4.1-flash-1017-served")

    def test_search_off_sends_no_tools(self):
        captured, result = run(
            "deepseek-zh-off",
            {"output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}], "usage": {}},
        )
        self.assertEqual(captured["payload"]["model"], "deepseek-v4.1-flash")
        self.assertNotIn("tools", captured["payload"])
        self.assertIs(captured["payload"]["enable_thinking"], False)
        self.assertEqual(result.fan_out_status, "disabled")

    def test_thinking_enabled_and_explicit_search_context_size(self):
        config = dict(DEFAULT_MODELS["deepseek-zh-on"], thinking="enabled", search_context_size="low")
        captured, _ = run("deepseek-zh-on", SEARCH_RESPONSE, config=config)
        self.assertIs(captured["payload"]["enable_thinking"], True)
        self.assertEqual(captured["payload"]["tools"], [{"type": "web_search", "search_context_size": "low"}])

    def test_base_url_without_placeholder_needs_no_workspace(self):
        config = dict(DEFAULT_MODELS["deepseek-zh-on"], base_url="https://example.test/compatible-mode/v1/")
        captured, _ = run("deepseek-zh-on", SEARCH_RESPONSE, env={"DASHSCOPE_API_KEY": "sk-test"}, config=config)
        self.assertEqual(captured["endpoint"], "https://example.test/compatible-mode/v1/responses")

    def test_missing_key(self):
        with self.assertRaisesRegex(ProviderError, "DASHSCOPE_API_KEY"):
            run("deepseek-zh-on", SEARCH_RESPONSE, env={"DASHSCOPE_WORKSPACE_ID": "ws-123"})

    def test_workspace_id_cannot_change_host(self):
        for bad in ("evil.example/#", "ws.evil", "ws:1", "ws@evil"):
            with self.assertRaisesRegex(ProviderError, "Invalid DASHSCOPE_WORKSPACE_ID"):
                run("deepseek-zh-on", SEARCH_RESPONSE, env={"DASHSCOPE_API_KEY": "sk-test", "DASHSCOPE_WORKSPACE_ID": bad})

    def test_env_file_loads_workspace_id(self):
        import tempfile
        from pathlib import Path

        from geo_benchmark.cli import load_env_files

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, ".env.local").write_text(
                "DASHSCOPE_API_KEY=sk-file\nDASHSCOPE_WORKSPACE_ID=ws-file\n", encoding="utf-8"
            )
            with patch.dict(os.environ, {}, clear=True):
                load_env_files([Path(tmp)])
                self.assertEqual(os.environ.get("DASHSCOPE_API_KEY"), "sk-file")
                self.assertEqual(os.environ.get("DASHSCOPE_WORKSPACE_ID"), "ws-file")

    def test_missing_workspace_id(self):
        with self.assertRaisesRegex(ProviderError, "DASHSCOPE_WORKSPACE_ID"):
            run("deepseek-zh-on", SEARCH_RESPONSE, env={"DASHSCOPE_API_KEY": "sk-test"})


class SystemPromptLanguageTest(unittest.TestCase):
    def openai_payload(self, prompt, config):
        captured = {}

        def fake_post(endpoint, payload, headers):
            captured.update(endpoint=endpoint, payload=payload)
            return {"output_text": "ok", "usage": {}}

        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=True):
            with patch("geo_benchmark.providers._post_json", fake_post):
                provider_for("openai", config).generate(prompt, 1)
        return captured

    def test_openai_unchanged_when_language_unset(self):
        prompt = {k: v for k, v in PROMPT.items() if k != "language"}
        config = dict(DEFAULT_MODELS["openai"], web_search="on")
        captured = self.openai_payload(prompt, config)
        self.assertEqual(captured["endpoint"], "https://api.openai.com/v1/responses")
        payload = captured["payload"]
        self.assertEqual(payload["input"][0]["content"], SYSTEM_PROMPT)
        self.assertEqual(payload["tools"], [{"type": "web_search", "search_context_size": "low"}])
        self.assertEqual(payload["max_tool_calls"], 1)
        self.assertEqual(payload["max_output_tokens"], 4000)
        self.assertNotIn("enable_thinking", payload)

    def test_zh_from_prompt_or_config(self):
        prompt = {k: v for k, v in PROMPT.items() if k != "language"}
        zh_config = dict(DEFAULT_MODELS["openai"], language="zh")
        self.assertEqual(self.openai_payload(prompt, zh_config)["payload"]["input"][0]["content"], SYSTEM_PROMPT_ZH)
        self.assertEqual(
            self.openai_payload(PROMPT, DEFAULT_MODELS["openai"])["payload"]["input"][0]["content"], SYSTEM_PROMPT_ZH
        )


class NullPricingTest(unittest.TestCase):
    def test_planned_cost_warns_and_reports_unknown(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            estimate = estimate_planned_cost(
                [PROMPT], ["deepseek-zh-off", "deepseek"], 1, DEFAULT_MODELS, DEFAULT_PRICING, None, "off"
            )
        # deepseek-v4.1-flash (search off) is still unpriced.
        self.assertTrue(any("deepseek-v4.1-flash " in str(w.message) for w in caught))
        rows = {row["provider"]: row for row in estimate["providers"]}
        self.assertIsNone(rows["deepseek-zh-off"]["estimated_cost_usd"])
        self.assertFalse(rows["deepseek-zh-off"]["pricing_known"])
        self.assertIsNotNone(rows["deepseek"]["estimated_cost_usd"])
        self.assertIsNone(estimate["total_estimated_cost_usd"])

    def test_planned_search_follows_fixed_config_mode(self):
        pricing = {"models": {
            "deepseek-v4.1-flash-1017": {"input_per_1m": 1.0, "output_per_1m": 2.0, "web_search_fee": 0.01},
            "deepseek-v4.1-flash": {"input_per_1m": 1.0, "output_per_1m": 2.0, "web_search_fee": 0.01},
        }}
        for requested in ("on", "off"):
            estimate = estimate_planned_cost(
                [PROMPT], ["deepseek-zh-on", "deepseek-zh-off"], 2, DEFAULT_MODELS, pricing, None, requested
            )
            rows = {row["provider"]: row for row in estimate["providers"]}
            on, off = rows["deepseek-zh-on"], rows["deepseek-zh-off"]
            self.assertEqual(on["web_search_mode"], "on")
            self.assertEqual(on["web_search_requests"], 2.0)
            self.assertEqual(on["web_search_fee"], 0.01)
            self.assertEqual(on["web_search_cost_usd"], 0.02)
            self.assertEqual(off["web_search_mode"], "off")
            self.assertEqual(off["web_search_requests"], 0.0)
            self.assertEqual(off["web_search_cost_usd"], 0.0)

    def test_actual_cost_does_not_crash(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            summary = estimate_actual_cost(
                [{"status": "ok", "model_surface": "deepseek-zh-off", "model_name": "deepseek-v4.1-flash",
                  "input_tokens": 100, "output_tokens": 50}],
                DEFAULT_PRICING,
            )
        self.assertIsNone(summary["providers"][0]["estimated_cost_usd"])
        self.assertFalse(summary["pricing_complete"])


if __name__ == "__main__":
    unittest.main()
