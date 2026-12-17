import base64
import contextlib
import io
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from geo_benchmark.cli import check_env, collect, confirm_live_run, prepare, provider_concurrency
from geo_benchmark.costs import estimate_planned_cost
from geo_benchmark.defaults import DEFAULT_MODELS, DEFAULT_PRICING
from geo_benchmark.io_utils import read_json, read_jsonl
from geo_benchmark.providers import (
    ChatGPTConsumerProvider,
    ProviderError,
    provider_for,
    retry_delay,
    run_with_retries,
)

CREDS = {"DATAFORSEO_LOGIN": "user@example.test", "DATAFORSEO_PASSWORD": "secret"}
PROMPT = {
    "prompt_id": "p1",
    "prompt_text": "What's the best distributed SQL database for agent memory?",
    "persona": "engineer",
    "region": "global",
}


def scraper_response(task_code=20000, top_code=20000, answer="TiDB is a strong fit.", **result_overrides):
    result = {
        "keyword": PROMPT["prompt_text"],
        "model": "gpt-5-3",
        "markdown": answer,
        "search_results": [{"type": "chatgpt_search_result", "url": "https://example.com/unused"}],
        "sources": [
            {"type": "chat_gpt_source", "url": "https://www.pingcap.com/ai/"},
            {"type": "chat_gpt_source", "url": "https://www.pingcap.com/ai/"},
            {"type": "chat_gpt_source", "url": "https://docs.pingcap.com/tidb/stable"},
        ],
        "fan_out_queries": ["distributed sql agent memory", "tidb agent memory"],
    }
    result.update(result_overrides)
    return {
        "status_code": top_code,
        "status_message": "Ok." if top_code == 20000 else "error",
        "tasks": [
            {
                "status_code": task_code,
                "status_message": "Ok." if task_code == 20000 else "task error",
                "cost": 0.004,
                "result": [result] if task_code == 20000 else None,
            }
        ],
    }


def config(**overrides):
    cfg = dict(DEFAULT_MODELS["chatgpt_consumer"])
    cfg.update(overrides)
    return cfg


class ChatGPTConsumerProviderTest(unittest.TestCase):
    def test_registered(self):
        self.assertIsInstance(provider_for("chatgpt_consumer", config()), ChatGPTConsumerProvider)

    def test_request_shape_and_parsing(self):
        captured = {}

        def fake_post(endpoint, payload, headers, timeout=90):
            captured.update(endpoint=endpoint, payload=payload, headers=headers, timeout=timeout)
            return scraper_response()

        with patch.dict(os.environ, CREDS), patch("geo_benchmark.providers._post_json", fake_post):
            result = provider_for("chatgpt_consumer", config()).generate(PROMPT, 1)

        self.assertEqual(
            captured["endpoint"],
            "https://api.dataforseo.com/v3/ai_optimization/chat_gpt/llm_scraper/live/advanced",
        )
        # Exactly one task, the prompt as a user would type it, no preamble.
        self.assertEqual(
            captured["payload"],
            [{"keyword": PROMPT["prompt_text"], "location_code": 2840, "language_code": "en"}],
        )
        expected_auth = "Basic " + base64.b64encode(b"user@example.test:secret").decode()
        self.assertEqual(captured["headers"], {"Authorization": expected_auth})
        self.assertGreaterEqual(captured["timeout"], 120)

        self.assertEqual(result.answer, "TiDB is a strong fit.")
        # Cited sources only, deduplicated; retrieved-but-unused results excluded.
        self.assertEqual(result.citations, ["https://www.pingcap.com/ai/", "https://docs.pingcap.com/tidb/stable"])
        self.assertEqual(result.fan_out_queries, ["distributed sql agent memory", "tidb agent memory"])
        self.assertEqual(result.fan_out_status, "captured")
        self.assertEqual(result.web_search_requests, 1)
        self.assertEqual(result.model_name, "chatgpt-consumer")
        self.assertEqual(result.model_version, "gpt-5-3")

    def test_force_web_search_and_location_are_configurable(self):
        captured = {}

        def fake_post(endpoint, payload, headers, timeout=90):
            captured["payload"] = payload
            return scraper_response()

        cfg = config(force_web_search=True, location_code=2356, language_code="hi")
        with patch.dict(os.environ, CREDS), patch("geo_benchmark.providers._post_json", fake_post):
            provider_for("chatgpt_consumer", cfg).generate(PROMPT, 1)
        self.assertEqual(
            captured["payload"],
            [{"keyword": PROMPT["prompt_text"], "location_code": 2356, "language_code": "hi", "force_web_search": True}],
        )

    def test_answer_without_search(self):
        response = scraper_response(search_results=[], sources=[], fan_out_queries=None)
        with patch.dict(os.environ, CREDS), patch("geo_benchmark.providers._post_json", return_value=response):
            result = provider_for("chatgpt_consumer", config()).generate(PROMPT, 1)
        self.assertEqual(result.citations, [])
        self.assertEqual(result.web_search_requests, 0)
        self.assertEqual(result.fan_out_status, "no_search")

    def test_missing_credentials(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ProviderError, "DATAFORSEO_LOGIN") as ctx:
                provider_for("chatgpt_consumer", config()).generate(PROMPT, 1)
        self.assertFalse(ctx.exception.retryable)

    def test_status_codes(self):
        cases = [
            (scraper_response(task_code=50401), True),   # live task timed out
            (scraper_response(task_code=40107), True),   # model response timeout
            (scraper_response(top_code=40202), True),    # rate limit
            (scraper_response(task_code=40209), True),   # too many simultaneous
            (scraper_response(top_code=40100), False),   # not authorized
            (scraper_response(top_code=40210), False),   # insufficient funds
            (scraper_response(task_code=40501), False),  # invalid field
            (scraper_response(answer=""), True),         # empty answer
        ]
        for response, retryable in cases:
            with self.subTest(response=response["status_code"], task=response["tasks"][0]["status_code"]):
                with patch.dict(os.environ, CREDS), patch("geo_benchmark.providers._post_json", return_value=response):
                    with self.assertRaises(ProviderError) as ctx:
                        provider_for("chatgpt_consumer", config()).generate(PROMPT, 1)
                self.assertEqual(ctx.exception.retryable, retryable)

    def test_retries_with_backoff_then_succeeds(self):
        responses = [
            ProviderError("request timed out", retryable=True),
            scraper_response(task_code=50401),
            scraper_response(),
        ]

        def fake_post(*args, **kwargs):
            item = responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        sleeps = []
        with patch.dict(os.environ, CREDS), patch("geo_benchmark.providers._post_json", fake_post), patch(
            "geo_benchmark.providers.time.sleep", sleeps.append
        ):
            result = run_with_retries(provider_for("chatgpt_consumer", config()), PROMPT, 1, retries=3)
        self.assertEqual(result.answer, "TiDB is a strong fit.")
        self.assertEqual(len(sleeps), 2)
        self.assertTrue(2 <= sleeps[0] <= 3 and 4 <= sleeps[1] <= 6, sleeps)

    def test_backoff_cap_and_jitter(self):
        self.assertEqual(retry_delay({}, 6), 10)  # existing providers unchanged
        delay = retry_delay(config(), 10)
        self.assertTrue(60 <= delay <= 90, delay)

    def test_does_not_retry_permanent_errors(self):
        calls = []

        def fake_post(*args, **kwargs):
            calls.append(1)
            return scraper_response(top_code=40210)

        with patch.dict(os.environ, CREDS), patch("geo_benchmark.providers._post_json", fake_post):
            with self.assertRaises(ProviderError):
                run_with_retries(provider_for("chatgpt_consumer", config()), PROMPT, 1, retries=3)
        self.assertEqual(len(calls), 1)


class ChatGPTConsumerPipelineTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        with contextlib.redirect_stdout(io.StringIO()):
            prepare(self.root, "2026-09", 12, 0.3, force=False)

    def tearDown(self):
        self._tmp.cleanup()

    def test_concurrency_default_override_and_cap(self):
        self.assertEqual(provider_concurrency(config(), None), 10)
        self.assertEqual(provider_concurrency(config(), 4), 4)
        self.assertEqual(provider_concurrency(config(), 100), 30)
        self.assertEqual(provider_concurrency(DEFAULT_MODELS["openai"], None), 1)

    def test_concurrent_collect_writes_each_answer_once(self):
        lock = threading.Lock()
        active = {"now": 0, "peak": 0}

        def fake_post(endpoint, payload, headers, timeout=90):
            with lock:
                active["now"] += 1
                active["peak"] = max(active["peak"], active["now"])
            time.sleep(0.02)
            with lock:
                active["now"] -= 1
            return scraper_response(answer=f"Answer for {payload[0]['keyword']}")

        with patch.dict(os.environ, CREDS), patch("geo_benchmark.providers._post_json", fake_post), contextlib.redirect_stdout(io.StringIO()):
            collect(self.root, "2026-09", ["chatgpt_consumer"], 2, None, False, web_search_mode="on")
            # A second pass finds nothing missing and makes no calls.
            with patch("geo_benchmark.providers._post_json", side_effect=AssertionError("no calls")):
                collect(self.root, "2026-09", ["chatgpt_consumer"], 2, None, False, web_search_mode="on")

        rows = read_jsonl(self.root / "runs" / "2026-09" / "raw_answers.jsonl")
        prompts = read_json(self.root / "prompts" / "2026-09" / "prompts.json")
        self.assertEqual(len(rows), len(prompts) * 2)
        self.assertEqual(len({row["answer_id"] for row in rows}), len(rows))
        self.assertTrue(all(row["status"] == "ok" for row in rows))
        self.assertTrue(all(row["raw_answer"] == f"Answer for {row['prompt_text']}" for row in rows))
        self.assertTrue(all(row["model_name"] == "chatgpt-consumer" for row in rows))
        self.assertGreater(active["peak"], 1)
        self.assertLessEqual(active["peak"], 10)

    def test_collect_records_errors_without_stopping(self):
        def fake_post(endpoint, payload, headers, timeout=90):
            if "agent" in payload[0]["keyword"].lower():
                return scraper_response(top_code=40501)
            return scraper_response()

        with patch.dict(os.environ, CREDS), patch("geo_benchmark.providers._post_json", fake_post), contextlib.redirect_stdout(io.StringIO()):
            collect(self.root, "2026-09", ["chatgpt_consumer"], 1, 0, False, web_search_mode="on", concurrency=3)
        rows = read_jsonl(self.root / "runs" / "2026-09" / "raw_answers.jsonl")
        prompts = read_json(self.root / "prompts" / "2026-09" / "prompts.json")
        self.assertEqual(len(rows), len(prompts))
        for row in rows:
            if row["status"] == "error":
                self.assertIn("40501", row["error"])
                self.assertFalse(row["retryable"])

    def test_planned_cost_is_per_call(self):
        prompts = [{"prompt_text": f"prompt {i}"} for i in range(230)]
        estimate = estimate_planned_cost(prompts, ["chatgpt_consumer"], 1, DEFAULT_MODELS, DEFAULT_PRICING, None, "on")
        self.assertTrue(estimate["pricing_complete"])
        self.assertAlmostEqual(estimate["total_estimated_cost_usd"], 0.92)
        row = estimate["providers"][0]
        self.assertEqual(row["requests"], 230)
        self.assertEqual(row["request_fee"], 0.004)
        self.assertEqual(row["web_search_cost_usd"], 0.0)

    def test_paid_gate_and_check_env_use_both_credentials(self):
        planned = estimate_planned_cost(
            [{"prompt_text": "q"}], ["chatgpt_consumer"], 1, DEFAULT_MODELS, DEFAULT_PRICING, None, "on"
        )
        out = io.StringIO()
        with patch("sys.stdin.isatty", return_value=False), contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit):
                confirm_live_run(self.root, ["chatgpt_consumer"], planned, assume_yes=False)
        self.assertIn("chatgpt_consumer", out.getvalue())
        self.assertIn("$0.004", out.getvalue())

        out = io.StringIO()
        with patch.dict(os.environ, {"DATAFORSEO_LOGIN": "x"}, clear=True), contextlib.redirect_stdout(out):
            check_env(self.root, ["chatgpt_consumer"])
        self.assertEqual(
            out.getvalue().strip(),
            "chatgpt_consumer: DATAFORSEO_LOGIN=True DATAFORSEO_PASSWORD=False",
        )


if __name__ == "__main__":
    unittest.main()
