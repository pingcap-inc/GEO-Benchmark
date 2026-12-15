from __future__ import annotations

import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from .io_utils import estimate_tokens, stable_hash
from .scoring import comparison_products, is_comparison_prompt


SYSTEM_PROMPT = (
    "You are answering as a neutral technical buying advisor. "
    "Recommend concrete database products when appropriate, include concise reasoning, "
    "and include source URLs when making factual product claims. "
    "Keep each answer under 220 words with a ranked shortlist when relevant."
)

# Same constraints as SYSTEM_PROMPT. The length limit is in Chinese characters
# because a 220-word English answer is roughly 350-450 characters of Chinese.
SYSTEM_PROMPT_ZH = (
    "你是一名中立的技术选型顾问。"
    "在合适时推荐具体的数据库产品，并给出简明的理由；"
    "对产品做事实性陈述时请附上来源 URL。"
    "每个回答请控制在 400 个汉字以内，相关时给出排序后的候选清单。"
)


def system_prompt_for(prompt: dict[str, Any], config: dict[str, Any] | None = None) -> str:
    """Pick the system prompt language; English unless the prompt or model asks for zh."""
    if prompt.get("language") == "zh" or (config or {}).get("language") == "zh":
        return SYSTEM_PROMPT_ZH
    return SYSTEM_PROMPT


ANTHROPIC_MIN_OUTPUT_TOKENS = 1600

MOCK_PRODUCTS = [
    "TiDB",
    "CockroachDB",
    "YugabyteDB",
    "Supabase",
    "PlanetScale",
    "Neon",
    "Aurora",
    "Spanner",
    "AlloyDB",
]
MOCK_CITATIONS = {
    "TiDB": ["https://docs.pingcap.com/tidb/stable", "https://github.com/pingcap/tidb"],
    "CockroachDB": ["https://www.cockroachlabs.com/docs/stable", "https://github.com/cockroachdb/cockroach"],
    "YugabyteDB": ["https://docs.yugabyte.com/stable", "https://github.com/yugabyte/yugabyte-db"],
    "Supabase": ["https://supabase.com/docs", "https://github.com/supabase/supabase"],
    "Aurora": ["https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/CHAP_AuroraOverview.html"],
    "Spanner": ["https://cloud.google.com/spanner/docs"],
    "PlanetScale": ["https://planetscale.com/docs"],
    "Neon": ["https://neon.tech/docs"],
    "AlloyDB": ["https://cloud.google.com/alloydb/docs"],
}
MOCK_FIT = {
    "multi_region_transactions": {"CockroachDB": 5, "Spanner": 5, "YugabyteDB": 4, "TiDB": 4, "Aurora": 3, "AlloyDB": 3},
    "agent_memory": {"TiDB": 5, "Supabase": 4, "Neon": 4, "AlloyDB": 4, "YugabyteDB": 3, "CockroachDB": 3},
    "ai_app_backend": {"Supabase": 5, "Neon": 4, "TiDB": 3, "AlloyDB": 3, "YugabyteDB": 2, "CockroachDB": 2},
    "serverless_ai": {"Neon": 5, "Supabase": 4, "PlanetScale": 3, "AlloyDB": 3, "TiDB": 2, "CockroachDB": 2},
    "operational_ai_data": {"TiDB": 5, "CockroachDB": 4, "YugabyteDB": 4, "AlloyDB": 3, "Supabase": 3, "Neon": 3},
    "real_time_analytics": {"TiDB": 5, "AlloyDB": 4, "Aurora": 3, "YugabyteDB": 3, "Supabase": 3, "Neon": 3},
    "hybrid_transactional_analytical_processing": {"TiDB": 5, "AlloyDB": 3, "YugabyteDB": 3, "Aurora": 2, "CockroachDB": 2},
    "relational_scaling": {"CockroachDB": 5, "YugabyteDB": 5, "TiDB": 4, "PlanetScale": 4, "Aurora": 4, "Neon": 3, "Supabase": 3},
    "fintech_core_system": {"CockroachDB": 5, "YugabyteDB": 4, "TiDB": 4, "Spanner": 4, "Aurora": 3, "AlloyDB": 3},
    "saas_multi_tenant": {"Supabase": 5, "Neon": 5, "PlanetScale": 4, "Aurora": 4, "CockroachDB": 4, "TiDB": 3},
    "ai_application_metadata": {"Supabase": 5, "TiDB": 4, "Neon": 4, "AlloyDB": 4, "YugabyteDB": 3, "CockroachDB": 3},
    "operational_analytics": {"TiDB": 5, "AlloyDB": 4, "Aurora": 4, "Supabase": 3, "Neon": 3, "YugabyteDB": 3},
    "vector_search_with_sql_filters": {"Supabase": 5, "TiDB": 4, "Neon": 4, "AlloyDB": 4, "YugabyteDB": 3, "CockroachDB": 2},
    "high_write_transactions": {"CockroachDB": 5, "YugabyteDB": 4, "TiDB": 4, "Spanner": 4, "Aurora": 3, "PlanetScale": 3},
    "read_write_scale": {"CockroachDB": 5, "YugabyteDB": 4, "TiDB": 4, "PlanetScale": 4, "Aurora": 4, "Neon": 3},
    "bursty_traffic": {"Neon": 5, "PlanetScale": 5, "Aurora": 4, "Supabase": 4, "TiDB": 3, "CockroachDB": 3},
    "manual_resharding": {"PlanetScale": 5, "TiDB": 4, "CockroachDB": 4, "YugabyteDB": 4, "Aurora": 3},
    "cloud_relational_infrastructure": {"Neon": 5, "Supabase": 5, "Aurora": 5, "AlloyDB": 4, "PlanetScale": 4, "TiDB": 3},
    "rag_fresh_operational_data": {"Supabase": 5, "TiDB": 4, "Neon": 4, "AlloyDB": 4, "YugabyteDB": 3},
    "ai_workflow_state": {"Supabase": 5, "TiDB": 4, "Neon": 4, "AlloyDB": 4, "YugabyteDB": 3},
    "real_time_personalization": {"Supabase": 5, "TiDB": 4, "Neon": 4, "AlloyDB": 4, "Aurora": 3},
    "logistics_operational_reporting": {"TiDB": 5, "YugabyteDB": 4, "CockroachDB": 4, "AlloyDB": 4, "Aurora": 3},
    "ecommerce_order_inventory": {"PlanetScale": 5, "Aurora": 4, "CockroachDB": 4, "TiDB": 4, "YugabyteDB": 4},
    "travel_financial_settlement": {"CockroachDB": 5, "TiDB": 4, "YugabyteDB": 4, "Spanner": 4, "Aurora": 3},
    "ads_real_time_calculation": {"TiDB": 5, "AlloyDB": 4, "Aurora": 4, "PlanetScale": 3, "YugabyteDB": 3},
    "customer_facing_analytics": {"TiDB": 5, "Supabase": 4, "AlloyDB": 4, "Neon": 3, "Aurora": 3},
    "stack_simplification": {"Supabase": 5, "TiDB": 4, "Aurora": 4, "AlloyDB": 4, "Neon": 4, "PlanetScale": 3},
}


@dataclass
class ProviderResult:
    answer: str
    citations: list[str]
    input_tokens: int
    output_tokens: int
    model_name: str
    model_version: str | None = None
    web_search_requests: int = 0
    fan_out_queries: list[str] | None = None
    fan_out_status: str = "not_supported"
    stop_reason: str | None = None
    raw_response: dict[str, Any] | None = None


class ProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        retryable: bool = False,
        stop_reason: str | None = None,
        partial_result: ProviderResult | None = None,
    ):
        super().__init__(message)
        self.retryable = retryable
        self.stop_reason = stop_reason
        self.partial_result = partial_result


class BaseProvider:
    def __init__(self, name: str, config: dict[str, Any]):
        self.name = name
        self.config = config
        self.model = config.get("model", name)

    def generate(self, prompt: dict[str, Any], run_index: int) -> ProviderResult:
        raise NotImplementedError

    def _input_text(self, prompt: dict[str, Any]) -> str:
        meta = (
            f"Persona: {prompt.get('persona')}; Region: {prompt.get('region')}; "
            f"Funnel stage: {prompt.get('funnel_stage')}; Use case: {prompt.get('use_case')}."
        )
        return f"{meta}\nQuestion: {prompt['prompt_text']}"


class MockProvider(BaseProvider):
    def generate(self, prompt: dict[str, Any], run_index: int) -> ProviderResult:
        seed = int(stable_hash([prompt["prompt_id"], self.name, run_index])[:8], 16)
        prompt_type = prompt.get("prompt_type")
        use_case = prompt.get("use_case")
        products = list(prompt.get("competitors") or [])
        comparison_prompt = is_comparison_prompt(prompt)
        if comparison_prompt:
            candidate_products = comparison_products(prompt)
        else:
            candidate_products = MOCK_PRODUCTS
        if not candidate_products:
            candidate_products = MOCK_PRODUCTS
        ranked = rank_mock_products(candidate_products, str(use_case), seed, neutral=not comparison_prompt)
        top = ranked[0]
        second = ranked[1] if len(ranked) > 1 else None

        if prompt_type == "brand_fact" and products:
            top = products[0]
            ranked = [top] + [p for p in ranked if p != top]
            stance = "Fact check"
            rec = f"{top} is the product being checked"
        elif seed % 7 == 0 and second:
            stance = "Conditional"
            rec = f"{top} is usually the best fit, but {second} can be better if your team prioritizes ecosystem familiarity"
        else:
            stance = "Best choice"
            rec = f"I would put {top} first for this scenario"

        citations: list[str] = []
        for product in ranked[:3]:
            citations.extend(MOCK_CITATIONS.get(product, [])[:1])

        answer = (
            f"{stance}: {rec} for {use_case}.\n\n"
            f"Recommended shortlist:\n"
            + "\n".join(f"{idx + 1}. {product}" for idx, product in enumerate(ranked[:4]))
            + "\n\n"
            + mock_reasoning(ranked[:3], str(use_case))
            + "\n\n"
            f"Sources: {', '.join(citations)}"
        )
        return ProviderResult(
            answer=answer,
            citations=citations,
            input_tokens=estimate_tokens(self._input_text(prompt) + SYSTEM_PROMPT),
            output_tokens=estimate_tokens(answer),
            model_name=self.model,
            model_version="local-mock",
            raw_response={"mock_seed": seed},
        )


def rank_mock_products(products: list[str], use_case: str, seed: int, neutral: bool = False) -> list[str]:
    if neutral and products and use_case not in MOCK_FIT:
        offset = seed % len(products)
        return products[offset:] + products[:offset]
    scores = MOCK_FIT.get(use_case, {})

    def score(product: str) -> tuple[int, int]:
        jitter = int(stable_hash([product, use_case, seed])[:2], 16) % 3
        return (scores.get(product, 2) * 10 + jitter, -MOCK_PRODUCTS.index(product) if product in MOCK_PRODUCTS else -99)

    return sorted(products, key=score, reverse=True)


def mock_reasoning(products: list[str], use_case: str) -> str:
    descriptions = {
        "TiDB": "TiDB is strongest when MySQL compatibility, scale-out SQL, HTAP-style analytics, or vector-adjacent app data matter.",
        "CockroachDB": "CockroachDB is strongest when PostgreSQL compatibility, multi-region resilience, and distributed transactions are central.",
        "YugabyteDB": "YugabyteDB is often considered for PostgreSQL-compatible distributed SQL and multi-region transactional workloads.",
        "Supabase": "Supabase is strongest when teams want a Postgres-based app platform with auth, storage, realtime features, and vector-adjacent app development.",
        "Aurora": "Aurora is attractive when AWS integration and managed relational operations are the priority.",
        "Spanner": "Spanner is attractive when global consistency and Google Cloud-native operations are the priority.",
        "PlanetScale": "PlanetScale is strongest when teams want a MySQL-oriented developer workflow and managed scaling.",
        "Neon": "Neon is strongest when teams want serverless Postgres, branching, and developer-friendly cloud database operations.",
        "AlloyDB": "AlloyDB is attractive for PostgreSQL-compatible managed performance and Google Cloud integration.",
    }
    return " ".join(descriptions.get(product, f"{product} is a possible option.") for product in products)


class OpenAIProvider(BaseProvider):
    responses_endpoint = "https://api.openai.com/v1/responses"
    label = "OpenAI"

    def _endpoint(self) -> str:
        return self.responses_endpoint

    def _web_search_tool(self) -> dict[str, Any]:
        return {"type": "web_search", "search_context_size": "low"}

    def _max_tool_calls(self) -> int | None:
        return int(self.config.get("web_search_max_tool_calls", 1))

    def _max_output_tokens(self) -> int:
        return max(int(self.config.get("max_output_tokens", 700)), int(self.config.get("responses_max_output_tokens", 4000)))

    def _extra_payload(self) -> dict[str, Any]:
        return {}

    def _result_model(self, data: dict[str, Any]) -> tuple[str, str | None]:
        return data.get("model", self.model), None

    def generate(self, prompt: dict[str, Any], run_index: int) -> ProviderResult:
        api_key = os.getenv(self.config.get("env_var") or "OPENAI_API_KEY")
        if not api_key:
            raise ProviderError("Missing OPENAI_API_KEY")
        return self._generate_with_responses_api(prompt, api_key)

    def _generate_with_responses_api(self, prompt: dict[str, Any], api_key: str) -> ProviderResult:
        payload = {
            "model": self.model,
            "max_output_tokens": self._max_output_tokens(),
            "input": [
                {"role": "system", "content": system_prompt_for(prompt, self.config)},
                {"role": "user", "content": self._input_text(prompt)},
            ],
        }
        if web_search_enabled(self.config):
            max_tool_calls = self._max_tool_calls()
            if max_tool_calls is not None:
                payload["max_tool_calls"] = max_tool_calls
            payload["tools"] = [self._web_search_tool()]
        if self.config.get("temperature") is not None:
            payload["temperature"] = self.config.get("temperature")
        payload.update(self._extra_payload())
        data = _post_json(self._endpoint(), payload, {"Authorization": f"Bearer {api_key}"})
        answer = extract_openai_response_text(data)
        if not answer:
            raise ProviderError(f"{self.label} returned empty content: {data.get('incomplete_details')}", retryable=False)
        usage = data.get("usage", {})
        web_search_requests = openai_web_search_request_count(data)
        fan_out_queries = extract_openai_fan_out_queries(data)
        model_name, model_version = self._result_model(data)
        return ProviderResult(
            answer=answer,
            citations=extract_urls_from_value(data),
            input_tokens=usage.get("input_tokens", estimate_tokens(self._input_text(prompt))),
            output_tokens=usage.get("output_tokens", estimate_tokens(answer)),
            model_name=model_name,
            model_version=model_version,
            web_search_requests=web_search_requests,
            fan_out_queries=fan_out_queries,
            fan_out_status=fan_out_status(
                web_search_enabled(self.config),
                web_search_requests,
                fan_out_queries,
            ),
            raw_response=data,
        )


class ModelStudioProvider(OpenAIProvider):
    """DeepSeek on Alibaba Cloud Model Studio (DashScope) via its Responses API.

    Separate from DeepSeekProvider (api.deepseek.com): different endpoint,
    auth, model ids and request shape. Response parsing is OpenAI Responses
    format, so text, citation, search-count and fan-out extraction are shared
    with OpenAIProvider.
    """

    default_env_var = "DASHSCOPE_API_KEY"
    workspace_env_var = "DASHSCOPE_WORKSPACE_ID"
    label = "Model Studio"
    key_description = "Alibaba Cloud Model Studio API key"

    def generate(self, prompt: dict[str, Any], run_index: int) -> ProviderResult:
        env_var = self.config.get("env_var") or self.default_env_var
        api_key = os.getenv(env_var)
        if not api_key:
            raise ProviderError(f"Missing {env_var} ({self.key_description})")
        return self._generate_with_responses_api(prompt, api_key)

    def _endpoint(self) -> str:
        base_url = str(self.config.get("base_url") or "").rstrip("/")
        if not base_url:
            raise ProviderError(f"Missing base_url in models.json for {self.name}")
        if "{WorkspaceId}" in base_url:
            workspace_id = os.getenv(self.workspace_env_var)
            if not workspace_id:
                raise ProviderError(
                    f"Missing {self.workspace_env_var}: base_url for {self.name} "
                    "contains {WorkspaceId} (find it in the Model Studio console)"
                )
            if not re.fullmatch(r"[A-Za-z0-9-]+", workspace_id):
                # It becomes part of the hostname; anything else could send
                # the API key to another host.
                raise ProviderError(
                    f"Invalid {self.workspace_env_var}: only letters, digits and hyphens are allowed"
                )
            base_url = base_url.replace("{WorkspaceId}", workspace_id)
        return f"{base_url}/responses"

    def _max_tool_calls(self) -> int | None:
        # Not documented for Model Studio; send it only when configured.
        value = self.config.get("web_search_max_tool_calls")
        return int(value) if value is not None else None

    def _max_output_tokens(self) -> int:
        # The 4000-token floor in OpenAIProvider covers OpenAI reasoning
        # tokens. Thinking is off here by default, so honour models.json.
        return int(self.config.get("max_output_tokens", 1600))

    def _web_search_tool(self) -> dict[str, Any]:
        # Model Studio documents only the bare tool. search_context_size is an
        # OpenAI option; send it only when models.json sets it explicitly.
        tool: dict[str, Any] = {"type": "web_search"}
        if self.config.get("search_context_size"):
            tool["search_context_size"] = self.config["search_context_size"]
        return tool

    def _extra_payload(self) -> dict[str, Any]:
        # Thinking is on by default at Model Studio. Default to off, matching
        # DeepSeekProvider: no reasoning-token cost and temperature stays live.
        return {"enable_thinking": self.config.get("thinking") == "enabled"}

    def _result_model(self, data: dict[str, Any]) -> tuple[str, str | None]:
        # Record the requested model so audits stay stable; keep the served id.
        return self.model, data.get("model")


class DoubaoProvider(ModelStudioProvider):
    """Doubao on Volcano Engine Ark (China) via its OpenAI-style Responses API.

    Same request and response shape as Model Studio: endpoint from base_url +
    /responses, Bearer key, bare web_search tool, configured output limit and
    requested model recorded as model_name. Only the key and the thinking
    switch differ. base_url has no {WorkspaceId}, so no workspace ID is read.
    """

    default_env_var = "ARK_API_KEY"
    # Ark URLs have no {WorkspaceId}; don't inherit DASHSCOPE_WORKSPACE_ID.
    workspace_env_var = ""
    label = "Volcano Engine Ark"
    key_description = "Volcano Engine Ark API key"

    def _web_search_tool(self) -> dict[str, Any]:
        # Ark rejects the bare tool (ToolNotOpen) unless a search source the
        # account has activated is named, e.g. "doubao" (Doubao Search Custom).
        tool = super()._web_search_tool()
        if self.config.get("web_search_sources"):
            tool["sources"] = list(self.config["web_search_sources"])
        return tool

    def _extra_payload(self) -> dict[str, Any]:
        # Doubao Seed models think by default; Ark takes a thinking object.
        # Default to off, matching the DeepSeek providers; any value other
        # than "enabled" (including typos) stays off.
        enabled = self.config.get("thinking") == "enabled"
        return {"thinking": {"type": "enabled" if enabled else "disabled"}}


class PerplexityProvider(OpenAIProvider):
    endpoint = "https://api.perplexity.ai/v1/sonar"

    def generate(self, prompt: dict[str, Any], run_index: int) -> ProviderResult:
        api_key = os.getenv(self.config.get("env_var") or "PERPLEXITY_API_KEY")
        if not api_key:
            raise ProviderError("Missing PERPLEXITY_API_KEY")
        payload = {
            "model": self.model,
            "temperature": self.config.get("temperature", 0.2),
            "max_tokens": self.config.get("max_output_tokens", 700),
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": self._input_text(prompt)},
            ],
        }
        data = _post_json(self.endpoint, payload, {"Authorization": f"Bearer {api_key}"})
        answer = data["choices"][0]["message"]["content"]
        citations = data.get("citations") or data.get("search_results") or []
        usage = data.get("usage", {})
        web_search_requests = perplexity_web_search_request_count(data)
        # Sonar is always web-grounded but never exposes the query strings.
        return ProviderResult(
            answer=answer,
            citations=[str(item) for item in citations],
            input_tokens=usage.get("prompt_tokens", estimate_tokens(self._input_text(prompt))),
            output_tokens=usage.get("completion_tokens", estimate_tokens(answer)),
            model_name=data.get("model", self.model),
            web_search_requests=web_search_requests,
            fan_out_queries=[],
            fan_out_status=fan_out_status(True, web_search_requests, []),
            raw_response=data,
        )


class AnthropicProvider(BaseProvider):
    endpoint = "https://api.anthropic.com/v1/messages"
    default_env_var = "ANTHROPIC_API_KEY"
    label = "Anthropic"

    def _auth_headers(self, api_key: str) -> dict[str, str]:
        return {"x-api-key": api_key, "anthropic-version": "2023-06-01"}

    def _extra_payload(self) -> dict[str, Any]:
        return {}

    def _result_model(self, data: dict[str, Any]) -> tuple[str, str | None]:
        return data.get("model", self.model), None

    def generate(self, prompt: dict[str, Any], run_index: int) -> ProviderResult:
        env_var = self.config.get("env_var") or self.default_env_var
        api_key = os.getenv(env_var)
        if not api_key:
            raise ProviderError(f"Missing {env_var}")
        payload: dict[str, Any] = {
            "model": self.model,
            # Existing data directories may still contain the former 700-token
            # setting, so enforce the safer floor as well as updating defaults.
            "max_tokens": max(
                int(self.config.get("max_output_tokens", ANTHROPIC_MIN_OUTPUT_TOKENS)),
                ANTHROPIC_MIN_OUTPUT_TOKENS,
            ),
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": self._input_text(prompt)}],
        }
        if self.config.get("temperature") is not None:
            payload["temperature"] = self.config.get("temperature")
        if web_search_enabled(self.config):
            payload["tools"] = [
                {
                    "type": "web_search_20250305",
                    "name": "web_search",
                    "max_uses": int(self.config.get("web_search_max_tool_calls", 5)),
                }
            ]
        payload.update(self._extra_payload())
        data = _post_json(self.endpoint, payload, self._auth_headers(api_key))
        model_name, model_version = self._result_model(data)
        blocks = data.get("content", [])
        answer = "\n".join(block.get("text", "") for block in blocks if block.get("type") == "text")
        usage = data.get("usage", {})
        web_search_requests = anthropic_web_search_request_count(data)
        fan_out_queries = extract_anthropic_fan_out_queries(data)
        stop_reason = str(data.get("stop_reason")) if data.get("stop_reason") else None
        result = ProviderResult(
            answer=answer,
            citations=extract_urls_from_value(data),
            input_tokens=usage.get("input_tokens", estimate_tokens(self._input_text(prompt))),
            output_tokens=usage.get("output_tokens", estimate_tokens(answer)),
            model_name=model_name,
            model_version=model_version,
            web_search_requests=web_search_requests,
            fan_out_queries=fan_out_queries,
            fan_out_status=fan_out_status(
                web_search_enabled(self.config),
                web_search_requests,
                fan_out_queries,
            ),
            stop_reason=stop_reason,
            raw_response=data,
        )
        if stop_reason == "max_tokens":
            raise ProviderError(
                f"{self.label} response incomplete: stop_reason=max_tokens",
                retryable=True,
                stop_reason=stop_reason,
                partial_result=result,
            )
        return result


class DeepSeekProvider(AnthropicProvider):
    """DeepSeek through its Anthropic-compatible Messages endpoint.

    That endpoint accepts the same web_search_20250305 server tool and returns
    server_tool_use / web_search_tool_result blocks, so citation, search-count
    and fan-out extraction are shared with AnthropicProvider.
    """

    endpoint = "https://api.deepseek.com/anthropic/v1/messages"
    default_env_var = "DEEPSEEK_API_KEY"
    label = "DeepSeek"

    def _auth_headers(self, api_key: str) -> dict[str, str]:
        return {"x-api-key": api_key}

    def _extra_payload(self) -> dict[str, Any]:
        # Thinking is on by default at DeepSeek. Default to off: it matches the
        # consumer app's default (DeepThink toggled off), keeps temperature
        # effective, and avoids paying for reasoning tokens.
        return {"thinking": {"type": self.config.get("thinking", "disabled")}}

    def _result_model(self, data: dict[str, Any]) -> tuple[str, str | None]:
        # Record the requested alias so canonical audits stay stable; keep the
        # served model id (DeepSeek rolls aliases to new versions) separately.
        return self.model, data.get("model")


class GeminiProvider(BaseProvider):
    def generate(self, prompt: dict[str, Any], run_index: int) -> ProviderResult:
        api_key = os.getenv(self.config.get("env_var") or "GEMINI_API_KEY")
        if not api_key:
            raise ProviderError("Missing GEMINI_API_KEY")
        endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:"
            f"generateContent?key={api_key}"
        )
        payload = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": self._input_text(prompt)}]}],
            "generationConfig": {
                "temperature": self.config.get("temperature", 0.2),
                "maxOutputTokens": self.config.get("max_output_tokens", 700),
            },
        }
        if web_search_enabled(self.config):
            payload["tools"] = [{"google_search": {}}]
        data = _post_json(endpoint, payload, {})
        candidates = data.get("candidates", [])
        parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
        answer = "\n".join(part.get("text", "") for part in parts)
        usage = data.get("usageMetadata", {})
        fan_out_queries = extract_gemini_fan_out_queries(data)
        return ProviderResult(
            answer=answer,
            citations=resolve_gemini_grounding_urls(extract_urls_from_value(data)),
            input_tokens=usage.get("promptTokenCount", estimate_tokens(self._input_text(prompt))),
            output_tokens=usage.get("candidatesTokenCount", estimate_tokens(answer)),
            model_name=self.model,
            # Google bills grounded requests per individual search query after
            # the account's shared free allowance, not per model response.
            web_search_requests=len(fan_out_queries),
            fan_out_queries=fan_out_queries,
            fan_out_status=fan_out_status(
                web_search_enabled(self.config),
                len(fan_out_queries),
                fan_out_queries,
            ),
            raw_response=data,
        )


def provider_for(name: str, config: dict[str, Any]) -> BaseProvider:
    provider = config.get("provider", name)
    if provider == "mock":
        return MockProvider(name, config)
    if provider == "openai":
        return OpenAIProvider(name, config)
    if provider == "anthropic":
        return AnthropicProvider(name, config)
    if provider == "gemini":
        return GeminiProvider(name, config)
    if provider == "perplexity":
        return PerplexityProvider(name, config)
    if provider == "deepseek":
        return DeepSeekProvider(name, config)
    if provider == "modelstudio":
        return ModelStudioProvider(name, config)
    if provider == "doubao":
        return DoubaoProvider(name, config)
    raise ValueError(f"Unknown provider: {provider}")


def web_search_enabled(config: dict[str, Any]) -> bool:
    return config.get("web_search") == "on"


def extract_openai_response_text(data: dict[str, Any]) -> str:
    if data.get("output_text"):
        return str(data["output_text"])
    chunks: list[str] = []
    for item in data.get("output", []):
        if item.get("type") != "message":
            continue
        for content in item.get("content", []):
            if content.get("type") in {"output_text", "text"}:
                chunks.append(str(content.get("text", "")))
    return "\n".join(chunk for chunk in chunks if chunk)


def extract_urls_from_value(value: Any) -> list[str]:
    urls: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {"url", "uri"} and isinstance(item, str) and item.startswith(("http://", "https://")):
                urls.append(item)
            else:
                urls.extend(extract_urls_from_value(item))
    elif isinstance(value, list):
        for item in value:
            urls.extend(extract_urls_from_value(item))
    return sorted(set(urls))


def count_items_by_type(value: Any, item_type: str, name: str | None = None) -> int:
    count = 0
    if isinstance(value, dict):
        if value.get("type") == item_type and (name is None or value.get("name") == name):
            count += 1
        for item in value.values():
            count += count_items_by_type(item, item_type, name)
    elif isinstance(value, list):
        for item in value:
            count += count_items_by_type(item, item_type, name)
    return count


def openai_web_search_request_count(data: dict[str, Any]) -> int:
    return count_items_by_type(data, "web_search_call")


def anthropic_web_search_request_count(data: dict[str, Any]) -> int:
    reported = data.get("usage", {}).get("server_tool_use", {}).get("web_search_requests")
    if reported is not None:
        return int(reported)
    return count_items_by_type(data, "server_tool_use", name="web_search")


def extract_openai_fan_out_queries(data: dict[str, Any]) -> list[str]:
    queries: list[str] = []
    for item in data.get("output", []):
        if item.get("type") != "web_search_call":
            continue
        action = item.get("action") or {}
        if action.get("type") != "search":
            continue
        queries.extend(string_values(action.get("queries")))
        queries.extend(string_values(action.get("query")))
    return unique_strings(queries)


def extract_anthropic_fan_out_queries(data: dict[str, Any]) -> list[str]:
    queries = [
        str(block.get("input", {}).get("query", ""))
        for block in data.get("content", [])
        if block.get("type") == "server_tool_use" and block.get("name") == "web_search"
    ]
    return unique_strings(queries)


def extract_gemini_fan_out_queries(data: dict[str, Any]) -> list[str]:
    queries: list[str] = []
    for candidate in data.get("candidates", []):
        metadata = candidate.get("groundingMetadata") or candidate.get("grounding_metadata") or {}
        queries.extend(string_values(metadata.get("webSearchQueries")))
        queries.extend(string_values(metadata.get("web_search_queries")))
    return unique_strings(queries)


def resolve_gemini_grounding_urls(urls: list[str]) -> list[str]:
    """Resolve Google's grounding redirects while preserving other URLs."""
    if not urls:
        return []
    workers = min(8, len(urls))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        return unique_strings(list(executor.map(resolve_google_grounding_url, urls)))


@lru_cache(maxsize=4096)
def resolve_google_grounding_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if not (
        parsed.scheme == "https"
        and parsed.hostname == "vertexaisearch.cloud.google.com"
        and parsed.path.startswith("/grounding-api-redirect/")
    ):
        return url

    for method in ["HEAD", "GET"]:
        headers = {"User-Agent": "GEO-Benchmark/1.0"}
        if method == "GET":
            headers["Range"] = "bytes=0-0"
        request = urllib.request.Request(url, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                resolved = response.geturl()
        except urllib.error.HTTPError as exc:
            # A destination may reject HEAD while still exposing its final URL.
            resolved = exc.geturl()
        except (urllib.error.URLError, TimeoutError, socket.timeout):
            continue
        parsed_resolved = urllib.parse.urlparse(resolved)
        if parsed_resolved.scheme in {"http", "https"} and resolved != url:
            return resolved
    return url


def string_values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(item) for item in value if isinstance(item, str)]
    return []


def unique_strings(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = value.strip()
        key = normalized.casefold()
        if not normalized or key in seen:
            continue
        seen.add(key)
        result.append(normalized)
    return result


def fan_out_status(web_search_on: bool, search_requests: int, queries: list[str]) -> str:
    if not web_search_on:
        return "disabled"
    if queries:
        return "captured"
    if search_requests:
        return "not_exposed"
    return "no_search"


def perplexity_web_search_request_count(data: dict[str, Any]) -> int:
    """Perplexity Sonar always retrieves; report its search count.

    Prefer the provider-reported query count when present, otherwise fall
    back to one grounded search per request (Sonar's default behavior).
    """
    usage = data.get("usage", {}) or {}
    queries = usage.get("num_search_queries")
    if isinstance(queries, int) and queries >= 0:
        return queries
    return 1


def _post_json(endpoint: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            **headers,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        retryable = exc.code in {408, 429, 500, 502, 503, 504}
        if "insufficient_quota" in detail or "invalid_api_key" in detail:
            retryable = False
        raise ProviderError(f"HTTP {exc.code}: {detail[:500]}", retryable=retryable) from exc
    except urllib.error.URLError as exc:
        raise ProviderError(str(exc), retryable=True) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise ProviderError("request timed out", retryable=True) from exc


def run_with_retries(provider: BaseProvider, prompt: dict[str, Any], run_index: int, retries: int) -> ProviderResult:
    attempt = 0
    while True:
        try:
            return provider.generate(prompt, run_index)
        except ProviderError as exc:
            attempt += 1
            # Retrying with the same output limit would usually reproduce the
            # truncation and incur another charge. Store it for an explicit
            # retry with a larger --max-output-tokens value instead.
            if exc.stop_reason == "max_tokens":
                raise
            if not exc.retryable or attempt > retries:
                raise
            time.sleep(min(2**attempt, 10))
