import contextlib
import io
import tempfile
import unittest
import os
import socket
import urllib.error
from pathlib import Path
from typing import Optional
from unittest.mock import patch

from geo_benchmark.cli import (
    collect,
    fallback_error_is_eligible,
    load_env_files,
    load_prompts,
    prepare,
    prompt_validation_errors,
    prompt_source_root,
    retry_configured_errors,
    retry_errors,
    selected_prompt_ids,
)
from geo_benchmark.costs import estimate_actual_cost, estimate_planned_cost
from geo_benchmark.defaults import DEFAULT_MODELS, DEFAULT_PRICING, DEFAULT_TARGETS
from geo_benchmark.scoring import PRODUCT_ALIASES
from geo_benchmark.io_utils import read_json, read_jsonl, stable_hash, write_json, write_jsonl
from geo_benchmark.providers import (
    AnthropicProvider,
    GeminiProvider,
    MockProvider,
    OpenAIProvider,
    PerplexityProvider,
    ProviderError,
    ProviderResult,
    _post_json,
    resolve_google_grounding_url,
    run_with_retries,
)
from geo_benchmark.reports import write_reports
from geo_benchmark.scoring import (
    aggregate_scores,
    aggregate_slice,
    comparison_products,
    competitive_breakdown,
    competitive_result,
    competitive_winner,
    is_product_related_url,
    product_in_prompt,
    product_in_queries,
    product_positions,
    score_answer,
    score_answers,
)
from geo_benchmark.seed import generate_seed_prompts


class GeoBenchmarkTests(unittest.TestCase):
    def _aggregate_row(self, prompt_id="p1", **overrides):
        row = {
            "prompt_id": prompt_id,
            "panel": "stable",
            "intent_weight": 1,
            "presence_score": 1.0,
            "citation_authority_answer": 1.0,
            "recommendation_score": 1.0,
            "recommendation_class": "best",
            "qualified_recommendation_opportunity": True,
            "mentioned_target": True,
            "mention_position": "first",
            "source_authority": 1.0,
            "accuracy": 1.0,
            "accuracy_checked_facts": 1,
            "freshness": 1.0,
            "citation_presence": True,
            "target_in_prompt": False,
        }
        row.update(overrides)
        return row

    def test_prepare_keeps_stable_prompts_across_months(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare(root, "2026-08", 20, 0.3, False)
            prepare(root, "2026-09", 20, 0.3, False)
            aug = read_json(root / "prompts" / "2026-08" / "prompts.json")
            sep = read_json(root / "prompts" / "2026-09" / "prompts.json")
            aug_stable = [row for row in aug if row["panel"] == "stable"]
            sep_stable = [row for row in sep if row["panel"] == "stable"]
            self.assertEqual(aug_stable, sep_stable)
            self.assertEqual(len([row for row in sep if row["panel"] == "dynamic"]), 6)

    def test_provider_data_dir_uses_canonical_prompt_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            canonical = base / "geo-benchmark"
            provider_root = base / "geo-benchmark-openai"

            prepare(provider_root, "2026-08", 20, 0.3, False)

            self.assertEqual(prompt_source_root(provider_root), canonical)
            self.assertTrue((canonical / "prompts" / "2026-08" / "prompts.json").exists())
            self.assertFalse((provider_root / "prompts" / "2026-08" / "prompts.json").exists())
            self.assertEqual(
                load_prompts(provider_root, "2026-08"),
                read_json(canonical / "prompts" / "2026-08" / "prompts.json"),
            )

    def test_score_answer_detects_tidb_recommendation_and_citation(self):
        prompt = {
            "prompt_id": "p1",
            "panel": "stable",
            "prompt_type": "category",
            "intent_weight": 3,
            "qualified_recommendation_opportunity": True,
        }
        row = {
            "answer_id": "a1",
            "run_id": "r1",
            "month": "2026-08",
            "prompt_id": "p1",
            "model_surface": "mock",
            "model_name": "mock",
            "raw_answer": (
                "Best choice: TiDB. TiDB is a distributed SQL database with MySQL "
                "compatibility and vector search. Source: https://docs.pingcap.com/tidb/stable"
            ),
        }
        source_authority = {
            "rules": [{"contains": "docs.pingcap.com", "weight": 1.0, "label": "official_docs"}],
            "default_weight": 0.2,
        }
        facts = {
            "facts": [
                {
                    "triggers": ["distributed sql"],
                    "expected_any": ["distributed sql"],
                    "wrong_any": ["single-node only"],
                }
            ]
        }
        scored = score_answer(row, prompt, source_authority, facts)
        self.assertEqual(scored["mention_position"], "first")
        self.assertEqual(scored["recommendation_class"], "best")
        self.assertGreater(scored["citation_authority_answer"], 0.8)

    def test_score_answer_uses_raw_citations_when_answer_has_no_url(self):
        prompt = {
            "prompt_id": "p1",
            "panel": "stable",
            "prompt_type": "category",
            "intent_weight": 3,
            "qualified_recommendation_opportunity": True,
        }
        row = {
            "answer_id": "a1",
            "run_id": "r1",
            "month": "2026-08",
            "prompt_id": "p1",
            "model_surface": "anthropic",
            "model_name": "claude-sonnet-5",
            "raw_answer": "Best choice: TiDB for scale-out distributed SQL.",
            "raw_citations": ["https://docs.pingcap.com/tidb/stable"],
        }
        source_authority = {
            "rules": [{"contains": "docs.pingcap.com", "weight": 1.0, "label": "official_docs"}],
            "default_weight": 0.2,
        }

        scored = score_answer(row, prompt, source_authority, {"targets": {}}, "TiDB")

        self.assertTrue(scored["citation_presence"])
        self.assertGreater(scored["citation_authority_answer"], 0)

    def test_product_related_url_uses_path_aware_ownership(self):
        self.assertTrue(is_product_related_url("TiDB", "https://github.com/pingcap/tidb"))
        self.assertTrue(
            is_product_related_url("TiDB", "https://github.com/pingcap-inc/docs")
        )
        self.assertTrue(
            is_product_related_url("TiDB", "https://github.com/tidbcloud/example")
        )
        self.assertTrue(is_product_related_url("TiDB", "https://zero.tidbcloud.com/"))
        self.assertTrue(
            is_product_related_url("TiDB", "https://tidbcloudzerobrowser.vercel.app/")
        )
        self.assertFalse(
            is_product_related_url("TiDB", "https://github.com/pgvector/pgvector")
        )
        self.assertFalse(
            is_product_related_url("TiDB", "https://github.com/unrelated/pingcap-notes")
        )
        self.assertTrue(
            is_product_related_url("Neon", "https://github.com/neondatabase/db-per-tenant")
        )

    def test_score_answers_supports_multiple_targets(self):
        prompts = [
            {
                "prompt_id": "p1",
                "prompt_text": "What is TiDB Cloud Zero?",
                "panel": "stable",
                "prompt_type": "category",
                "intent_weight": 3,
                "qualified_recommendation_opportunity": True,
            }
        ]
        raw = [
            {
                "answer_id": "a1",
                "run_id": "r1",
                "status": "ok",
                "month": "2026-08",
                "prompt_id": "p1",
                "model_surface": "mock",
                "model_name": "mock",
                "raw_answer": "1. CockroachDB\n2. TiDB\nSources: https://www.cockroachlabs.com/docs/stable https://docs.pingcap.com/tidb/stable",
            }
        ]
        source_authority = {
            "rules": [
                {"contains": "docs.pingcap.com", "weight": 1.0, "label": "official_docs"},
                {"contains": "cockroachlabs.com/docs", "weight": 1.0, "label": "official_docs"},
            ],
            "default_weight": 0.2,
        }
        scored = score_answers(raw, prompts, source_authority, {"targets": {}}, ["TiDB", "CockroachDB"])
        self.assertEqual({row["target"] for row in scored}, {"TiDB", "CockroachDB"})
        by_target = {row["target"]: row for row in scored}
        self.assertEqual(by_target["CockroachDB"]["mention_position"], "first")
        self.assertEqual(by_target["TiDB"]["mention_position"], "top3")
        self.assertEqual(by_target["TiDB"]["brand_class"], "branded")
        self.assertEqual(by_target["CockroachDB"]["brand_class"], "non_branded")

    def test_aggregate_scores_splits_overall_and_unchanged(self):
        rows = [
            {
                "prompt_id": "stable_1",
                "panel": "stable",
                "intent_weight": 1,
                "presence_score": 1.0,
                "citation_authority_answer": 1.0,
                "recommendation_score": 1.0,
                "recommendation_class": "best",
                "qualified_recommendation_opportunity": True,
                "mention_position": "first",
                "source_authority": 1.0,
                "accuracy": 1.0,
                "freshness": 1.0,
            },
            {
                "prompt_id": "dynamic_1",
                "panel": "dynamic",
                "intent_weight": 1,
                "presence_score": 0.0,
                "citation_authority_answer": 0.0,
                "recommendation_score": 0.0,
                "recommendation_class": "not_mentioned",
                "qualified_recommendation_opportunity": True,
                "mention_position": "none",
                "source_authority": 0.0,
                "accuracy": 1.0,
                "freshness": 0.0,
            },
        ]
        summary = aggregate_scores(rows)
        self.assertEqual(summary["overall"]["answer_share"], 50.0)
        self.assertEqual(summary["overall"]["prominence_score"], 50.0)
        self.assertEqual(summary["overall"]["mention_rate"], 50.0)
        self.assertEqual(summary["unchanged"]["answer_share"], 100.0)
        self.assertEqual(summary["unchanged"]["prominence_score"], 100.0)
        self.assertEqual(summary["unchanged"]["mention_rate"], 100.0)

    def test_branded_rows_excluded_from_visibility(self):
        prompt = {
            "prompt_id": "branded_1",
            "prompt_text": "What is TiDB Cloud Zero?",
            "panel": "stable",
            "prompt_type": "brand_fact",
            "intent_weight": 1,
            "qualified_recommendation_opportunity": False,
        }
        row = {
            "answer_id": "answer_1",
            "run_id": "run_1",
            "month": "2026-09",
            "prompt_id": "branded_1",
            "model_surface": "mock",
            "model_name": "mock",
            "raw_answer": "TiDB Cloud Zero is a TiDB product.",
        }

        scored = score_answer(row, prompt, {}, {"targets": {}}, "TiDB")
        metrics = aggregate_slice([scored])

        self.assertTrue(scored["target_in_prompt"])
        self.assertEqual(scored["brand_class"], "branded")
        self.assertEqual(scored["mention_position"], "first")
        self.assertIsNone(metrics["mention_rate"])
        self.assertIsNone(metrics["prominence_score"])
        self.assertIsNone(metrics["answer_share"])
        self.assertEqual(metrics["prompt_count"], 0)
        self.assertEqual(metrics["answer_count"], 1)

    def test_non_branded_rows_still_scored(self):
        row = self._aggregate_row(
            presence_score=0.6,
            citation_authority_answer=0.5,
            recommendation_score=0.75,
            recommendation_class="strong",
        )

        metrics = aggregate_slice([row])

        self.assertEqual(metrics["mention_rate"], 100.0)
        self.assertEqual(metrics["prominence_score"], 60.0)
        self.assertEqual(metrics["answer_share"], 60.0)
        self.assertEqual(metrics["citation_authority"], 50.0)
        self.assertEqual(metrics["qualified_recommendation_rate"], 100.0)

    def test_mention_rate_is_binary_while_prominence_uses_position(self):
        rows = [
            self._aggregate_row("mentioned", presence_score=0.6, mention_position="top3"),
            self._aggregate_row(
                "absent",
                mentioned_target=False,
                presence_score=0.0,
                mention_position="none",
                recommendation_score=0.0,
                recommendation_class="not_mentioned",
            ),
        ]

        metrics = aggregate_slice(rows)

        self.assertEqual(metrics["mention_rate"], 50.0)
        self.assertEqual(metrics["prominence_score"], 30.0)
        self.assertEqual(metrics["answer_share"], metrics["prominence_score"])

    def test_brand_metrics_populated_for_branded_rows(self):
        row = self._aggregate_row(
            target_in_prompt=True,
            accuracy=0.5,
            accuracy_checked_facts=2,
            citation_presence=True,
            recommendation_class="negative",
        )

        metrics = aggregate_slice([row])

        self.assertEqual(metrics["branded_prompt_count"], 1)
        self.assertEqual(metrics["brand_citation_rate"], 100.0)
        self.assertEqual(metrics["brand_accuracy"], 50.0)

    def test_avg_accuracy_excludes_unchecked_rows(self):
        rows = [
            self._aggregate_row("checked", accuracy=0.5, accuracy_checked_facts=1),
            self._aggregate_row("unchecked", accuracy=1.0, accuracy_checked_facts=0),
        ]

        metrics = aggregate_slice(rows)

        self.assertEqual(metrics["avg_accuracy"], 0.5)
        self.assertEqual(metrics["accuracy_coverage"], 0.5)

    def test_consideration_rate_uses_only_observable_non_branded_rows(self):
        rows = [
            self._aggregate_row(
                "considered",
                consideration_eligible=True,
                considered_in_fan_out=True,
                fan_out_query_count=3,
            ),
            self._aggregate_row(
                "not_considered",
                consideration_eligible=True,
                considered_in_fan_out=False,
                fan_out_query_count=2,
            ),
            self._aggregate_row(
                "not_exposed",
                consideration_eligible=False,
                considered_in_fan_out=None,
                fan_out_query_count=0,
            ),
            self._aggregate_row(
                "branded",
                target_in_prompt=True,
                consideration_eligible=False,
                considered_in_fan_out=None,
                fan_out_query_count=1,
            ),
        ]

        metrics = aggregate_slice(rows)

        self.assertEqual(metrics["consideration_rate"], 50.0)
        self.assertEqual(metrics["consideration_coverage"], 0.6667)
        self.assertEqual(metrics["consideration_prompt_count"], 2)
        self.assertEqual(metrics["consideration_answer_count"], 2)
        self.assertEqual(metrics["avg_fan_out_queries"], 2.5)

    def test_score_answer_matches_target_in_fan_out_queries(self):
        prompt = {
            "prompt_id": "p1",
            "prompt_text": "What database should I use for persistent agent memory?",
        }
        row = {
            "answer_id": "a1",
            "run_id": "r1",
            "month": "2026-09",
            "prompt_id": "p1",
            "model_surface": "openai",
            "raw_answer": "Several databases could fit.",
            "fan_out_queries": ["PyTiDB persistent agent memory", "Qdrant agent state"],
            "fan_out_status": "captured",
        }

        scored = score_answer(row, prompt, {}, {"targets": {}}, "TiDB")

        self.assertTrue(product_in_queries(row["fan_out_queries"], "TiDB"))
        self.assertTrue(scored["consideration_eligible"])
        self.assertTrue(scored["considered_in_fan_out"])

    def test_branded_target_is_not_eligible_for_consideration(self):
        prompt = {"prompt_id": "p1", "prompt_text": "What is TiDB Cloud Zero?"}
        row = {
            "answer_id": "a1",
            "run_id": "r1",
            "month": "2026-09",
            "prompt_id": "p1",
            "model_surface": "openai",
            "raw_answer": "TiDB Cloud Zero is a database product.",
            "fan_out_queries": ["TiDB Cloud Zero"],
            "fan_out_status": "captured",
        }

        scored = score_answer(row, prompt, {}, {"targets": {}}, "TiDB")

        self.assertFalse(scored["consideration_eligible"])
        self.assertIsNone(scored["considered_in_fan_out"])

    def test_new_competitor_aliases_match(self):
        aliases = {
            "Aurora": "Aurora MySQL",
            "AuroraDSQL": "Amazon Aurora DSQL",
            "RDS": "RDS",
            "MariaDB": "Maria DB",
            "Percona": "Percona Server",
            "SingleStore": "Single Store",
            "Weaviate": "Weaviate",
            "Qdrant": "Qdrant",
            "Milvus": "Zilliz",
            "Pinecone": "Pinecone",
            "Chroma": "ChromaDB",
            "Vespa": "Vespa",
            "Redis": "RediSearch",
            "pgvector": "pgvector",
            "Elasticsearch": "Elastic Search",
            "OpenSearch": "OpenSearch",
            "Vitess": "Vitess",
            "Databricks": "Databricks",
            "OceanBase": "Ocean Base",
            "PlanetScale": "Planet Scale",
            "ClickHouse": "Click House",
            "Druid": "Apache Druid",
            "Pinot": "Apache Pinot",
            "TimescaleDB": "Timescale",
            "StarRocks": "Star Rocks",
            "MongoDB": "MongoDB Atlas",
            "MySQL": "My SQL",
            "PostgreSQL": "pgsql",
        }
        for target, text in aliases.items():
            with self.subTest(target=target):
                self.assertIn(target, product_positions(text))

        urls = {
            "Weaviate": "https://weaviate.io/developers/weaviate",
            "Qdrant": "https://qdrant.tech/documentation/",
            "Milvus": "https://github.com/milvus-io/milvus",
            "Pinecone": "https://www.pinecone.io/learn/",
            "Chroma": "https://www.trychroma.com/",
            "Vespa": "https://vespa.ai/",
            "Redis": "https://redis.io/docs/",
            "pgvector": "https://github.com/pgvector/pgvector",
            "Elasticsearch": "https://www.elastic.co/elasticsearch",
            "OpenSearch": "https://opensearch.org/docs/",
            "Vitess": "https://vitess.io/docs/",
            "Databricks": "https://www.databricks.com/product",
            "OceanBase": "https://en.oceanbase.com/docs/",
        }
        for target, url in urls.items():
            with self.subTest(target=target, url=url):
                self.assertTrue(is_product_related_url(target, url))
        self.assertFalse(is_product_related_url("Neon", "https://neonscience.org/"))

    def test_product_in_prompt_uses_alias_boundaries(self):
        prompt = {"prompt_text": "How is chromatography data stored?"}

        self.assertFalse(product_in_prompt(prompt, "Chroma"))
        self.assertTrue(product_in_prompt({"prompt_text": "How does ChromaDB work?"}, "Chroma"))

    def test_aurora_dsql_does_not_double_count_as_aurora(self):
        positions = product_positions("Amazon Aurora DSQL is a distributed SQL service.")

        self.assertIn("AuroraDSQL", positions)
        self.assertNotIn("Aurora", positions)

    def test_aurora_general_product_url_matches(self):
        self.assertTrue(
            is_product_related_url("Aurora", "https://aws.amazon.com/rds/aurora/features/")
        )

    def test_comparison_winner_uses_september_group_and_recommendation(self):
        prompt = {
            "group": "comparison",
            "prompt_type": "Hybrid Search & RAG",
            "prompt_text": "TiDB vs Weaviate for hybrid search and metadata filtering.",
            "competitors": [],
        }

        self.assertEqual(
            competitive_winner(
                "Weaviate is easier to introduce first. However, I recommend TiDB for this workload.",
                prompt,
            ),
            "TiDB",
        )
        self.assertEqual(comparison_products(prompt), ["TiDB", "Weaviate"])

    def test_comparison_winner_ignores_products_not_named_in_prompt(self):
        prompt = {
            "group": "comparison",
            "prompt_type": "Competitive Comparisons",
            "prompt_text": "TiDB vs Pinecone for vector search.",
        }

        self.assertEqual(
            competitive_winner("MySQL-compatible systems are common, but I recommend TiDB.", prompt),
            "TiDB",
        )

        mysql_context_prompt = {
            "group": "comparison",
            "prompt_type": "Competitive Comparisons",
            "prompt_text": "TiDB vs PlanetScale for MySQL-compatible scale.",
        }
        self.assertEqual(comparison_products(mysql_context_prompt), ["TiDB", "PlanetScale"])

    def test_comparison_winner_ignores_negated_recommendation(self):
        prompt = {
            "group": "comparison",
            "prompt_type": "Hybrid Search & RAG",
            "prompt_text": "TiDB vs Weaviate for hybrid search.",
        }

        self.assertEqual(
            competitive_winner(
                "I do not recommend TiDB here; choose Weaviate for this workload.",
                prompt,
            ),
            "Weaviate",
        )
        self.assertEqual(
            competitive_winner(
                "Choose TiDB for this workload; do not choose Weaviate.",
                prompt,
            ),
            "TiDB",
        )

    def test_comparison_winner_returns_none_for_split_recommendation(self):
        prompt = {
            "group": "comparison",
            "prompt_type": "Hybrid Search & RAG",
            "prompt_text": "TiDB vs Weaviate for hybrid search.",
        }

        self.assertIsNone(
            competitive_winner(
                "Choose TiDB for transactional metadata; choose Weaviate for vector-only retrieval.",
                prompt,
            )
        )
        winner, outcome, _ = competitive_result(
            "Choose TiDB for write scale. Choose Aurora for AWS-native read scale.",
            prompt,
        )
        self.assertIsNone(winner)
        self.assertEqual(outcome, "conditional")

    def test_comparison_repeated_choice_of_same_product_is_winner(self):
        prompt = {
            "group": "comparison",
            "prompt_text": "TiDB vs CockroachDB for OLTP.",
        }
        winner, outcome, _ = competitive_result(
            "Final recommendation: Choose TiDB for OLTP. "
            "Stick with TiDB as write volume grows.",
            prompt,
        )
        self.assertEqual(winner, "TiDB")
        self.assertEqual(outcome, "winner")

    def test_comparison_records_untracked_product_winner(self):
        prompt = {
            "group": "comparison",
            "prompt_text": "TiDB versus traditional databases for this workload.",
        }
        winner, outcome, _ = competitive_result(
            "Final recommendation: Choose MySQL.", prompt
        )
        self.assertEqual(winner, "MySQL")
        self.assertEqual(outcome, "winner")

    def test_comparison_detects_ranked_untracked_winner(self):
        prompt = {
            "group": "comparison",
            "prompt_text": "TiDB vs MySQL for high concurrency.",
        }
        answer = """### Ranked Shortlist Recommendation
1. MySQL: best overall fit for this workload.
2. TiDB: strong alternative for larger scale.
"""
        winner, outcome, _ = competitive_result(answer, prompt)
        self.assertEqual(winner, "MySQL")
        self.assertEqual(outcome, "winner")

    def test_comparison_uses_no_clear_winner_outcome(self):
        prompt = {
            "group": "comparison",
            "prompt_text": "TiDB vs CockroachDB for distributed SQL.",
        }
        winner, outcome, _ = competitive_result(
            "TiDB uses MySQL syntax. CockroachDB uses PostgreSQL syntax.", prompt
        )
        self.assertIsNone(winner)
        self.assertEqual(outcome, "no_clear_winner")

    def test_comparison_winner_handles_named_product_against_generic_category(self):
        prompt = {
            "group": "comparison",
            "prompt_type": "AI Agent Infrastructure",
            "prompt_text": "mem9 vs standalone vector database for agent memory.",
        }

        self.assertEqual(comparison_products(prompt), ["TiDB"])
        self.assertEqual(competitive_winner("I recommend mem9 for this workload.", prompt), "TiDB")

    def test_mock_provider_uses_september_comparison_group(self):
        prompt = {
            "prompt_id": "comparison_mock",
            "group": "comparison",
            "prompt_type": "Hybrid Search & RAG",
            "prompt_text": "TiDB vs Weaviate for hybrid search.",
            "use_case": "hybridrag",
            "competitors": [],
        }

        result = MockProvider("mock", {"model": "mock-geo-buyer-v1"}).generate(prompt, 1)

        self.assertIn(competitive_winner(result.answer, prompt), {"TiDB", "Weaviate"})
        self.assertNotIn("CockroachDB", result.answer)

    def test_september_comparison_populates_competitive_breakdown(self):
        prompts_path = (
            Path(__file__).resolve().parents[1]
            / "geo-benchmark"
            / "prompts"
            / "2026-09"
            / "prompts.json"
        )
        prompt = next(
            row
            for row in read_json(prompts_path)
            if row["prompt_text"] == "TiDB vs Weaviate for hybrid search and metadata filtering."
        )
        answers = [
            "Recommendation: TiDB, because the workload also needs transactions.",
            "Weaviate is the better choice for this vector-first workload.",
        ]
        scored = []
        for index, answer in enumerate(answers, start=1):
            raw = {
                "answer_id": f"comparison_{index}",
                "run_id": f"run_{index}",
                "month": "2026-09",
                "prompt_id": prompt["prompt_id"],
                "model_surface": "mock",
                "raw_answer": answer,
            }
            scored.append(score_answer(raw, prompt, {}, {"targets": {}}, "TiDB"))

        summary = aggregate_scores(scored)

        self.assertEqual(summary["targets"]["TiDB"]["competitive"]["valid_comparison_answers"], 2)
        self.assertEqual(summary["targets"]["TiDB"]["competitive"]["target_win_rate"], 50.0)
        self.assertEqual(
            summary["targets"]["TiDB"]["competitive"]["winner_counts"],
            {"TiDB": 1, "Weaviate": 1},
        )

    def test_conditional_comparisons_are_reported_but_excluded_from_win_rate(self):
        rows = [
            {
                "target": "TiDB",
                "group": "comparison",
                "target_in_prompt": True,
                "comparison_eligible": True,
                "competitive_winner": "TiDB",
                "comparison_outcome": "winner",
            },
            {
                "target": "TiDB",
                "group": "comparison",
                "target_in_prompt": True,
                "comparison_eligible": True,
                "competitive_winner": None,
                "comparison_outcome": "conditional",
            },
        ]
        result = competitive_breakdown(rows)
        self.assertEqual(result["valid_comparison_answers"], 1)
        self.assertEqual(result["conditional_answers"], 1)
        self.assertEqual(result["target_win_rate"], 100.0)

    def test_tidb_family_aliases_match(self):
        for alias in ["PyTiDB", "TiKV", "TiFlash", "mem9", "TiDB Cloud Filesystem"]:
            with self.subTest(alias=alias):
                self.assertIn("TiDB", product_positions(alias))

    def test_august_figures_unchanged(self):
        data_path = (
            Path(__file__).resolve().parents[1]
            / "geo-benchmark"
            / "runs"
            / "2026-08"
            / "scored_answers.jsonl"
        )
        rows = read_jsonl(data_path)
        expected = {
            "CockroachDB": (24.84, 15.46, 21.67),
            "TiDB": (21.31, 8.24, 11.67),
            "YugabyteDB": (14.97, 12.26, 8.33),
            "Neon": (14.44, 10.53, 8.33),
            "Supabase": (19.28, 14.65, 15.00),
            "PlanetScale": (3.99, 3.12, 3.33),
        }

        for target, published in expected.items():
            with self.subTest(target=target):
                metrics = aggregate_slice([row for row in rows if row["target"] == target])
                actual = (
                    metrics["answer_share"],
                    metrics["citation_authority"],
                    metrics["qualified_recommendation_rate"],
                )
                self.assertEqual(actual, published)
                self.assertEqual(metrics["prominence_score"], published[0])

    def test_cost_estimate_counts_requests(self):
        prompts = [{"prompt_text": "best distributed SQL database"} for _ in range(10)]
        estimate = estimate_planned_cost(prompts, ["openai"], 3, DEFAULT_MODELS, DEFAULT_PRICING, 700)
        self.assertEqual(estimate["providers"][0]["requests"], 30)
        self.assertGreater(estimate["total_estimated_cost_usd"], 0)

    def test_cost_estimate_adds_web_search_fee_when_enabled(self):
        prompts = [{"prompt_text": "best distributed SQL database"} for _ in range(10)]

        estimate = estimate_planned_cost(prompts, ["openai"], 3, DEFAULT_MODELS, DEFAULT_PRICING, 700, "on")

        self.assertEqual(estimate["providers"][0]["web_search_requests"], 30)
        self.assertGreater(estimate["providers"][0]["estimated_cost_usd"], 0.3)

    def test_cost_estimate_marks_gemini_web_search_as_enabled(self):
        prompts = generate_seed_prompts("2026-08", total=10, update_ratio=0.3)

        estimate = estimate_planned_cost(
            prompts, ["gemini"], 3, DEFAULT_MODELS, DEFAULT_PRICING, 700, "on"
        )

        self.assertEqual(DEFAULT_MODELS["gemini"]["model"], "gemini-3.5-flash-lite")
        self.assertEqual(estimate["providers"][0]["model"], "gemini-3.5-flash-lite")
        self.assertEqual(estimate["providers"][0]["web_search_mode"], "on")
        self.assertEqual(estimate["providers"][0]["web_search_requests"], 30)
        self.assertEqual(estimate["providers"][0]["web_search_fee"], 0.014)
        self.assertGreater(estimate["providers"][0]["estimated_cost_usd"], 0.42)

    def test_gemini_plan_uses_previous_observed_search_and_output_averages(self):
        history = {
            "providers": [
                {
                    "provider": "gemini",
                    "model": "gemini-3.5-flash-lite",
                    "requests": 219,
                    "output_tokens": 99571,
                    "web_search_requests": 334,
                }
            ]
        }
        prompts = [{"prompt_text": "database recommendation"} for _ in range(219)]
        estimate = estimate_planned_cost(
            prompts,
            ["gemini"],
            1,
            DEFAULT_MODELS,
            DEFAULT_PRICING,
            None,
            "on",
            history,
        )
        row = estimate["providers"][0]
        self.assertEqual(row["assumed_output_tokens_source"], "previous cost_summary.json")
        self.assertEqual(row["searches_per_answer_source"], "previous cost_summary.json")
        self.assertAlmostEqual(row["web_search_requests"], 334)
        self.assertLess(abs(estimate["total_estimated_cost_usd"] - 4.9306) / 4.9306, 0.10)
        self.assertAlmostEqual(
            row["estimated_cost_usd"],
            row["token_cost_usd"] + row["request_cost_usd"] + row["web_search_cost_usd"],
            places=3,
        )

    def test_actual_cost_matches_versioned_model_name(self):
        raw = [
            {
                "status": "ok",
                "model_surface": "openai",
                "model_name": "gpt-5-mini-2025-08-07",
                "input_tokens": 1000,
                "output_tokens": 1000,
            }
        ]
        estimate = estimate_actual_cost(raw, DEFAULT_PRICING)
        self.assertGreater(estimate["total_estimated_cost_usd"], 0)

    def test_actual_cost_includes_billed_incomplete_response(self):
        raw = [
            {
                "status": "incomplete",
                "model_surface": "anthropic",
                "model_name": DEFAULT_MODELS["anthropic"]["model"],
                "input_tokens": 1000,
                "output_tokens": 700,
                "web_search_requests": 1,
            }
        ]

        estimate = estimate_actual_cost(raw, DEFAULT_PRICING)

        self.assertEqual(estimate["providers"][0]["requests"], 1)
        self.assertGreater(estimate["total_estimated_cost_usd"], 0)

    def test_openai_web_search_on_uses_responses_api_low_mode(self):
        prompt = {"prompt_id": "p1", "prompt_text": "Which database category fits fresh operational analytics?"}
        config = {"model": "gpt-5-mini", "env_var": "OPENAI_API_KEY", "web_search": "on", "max_output_tokens": 100}
        captured = {}

        def fake_post(endpoint, payload, headers):
            captured["endpoint"] = endpoint
            captured["payload"] = payload
            return {
                "model": "gpt-5-mini-2026-08-01",
                "output_text": "TiDB is one option.",
                "output": [
                    {
                        "type": "web_search_call",
                        "action": {
                            "type": "search",
                            "queries": ["distributed SQL databases", "TiDB operational analytics"],
                        },
                    },
                    {"type": "message", "content": [{"type": "output_text", "text": "TiDB is one option."}]},
                ],
                "usage": {"input_tokens": 10, "output_tokens": 5},
                "sources": [{"url": "https://docs.pingcap.com/tidb/stable"}],
            }

        old_key = os.environ.get("OPENAI_API_KEY")
        try:
            os.environ["OPENAI_API_KEY"] = "test-key"
            with patch("geo_benchmark.providers._post_json", fake_post):
                result = OpenAIProvider("openai", config).generate(prompt, 1)
        finally:
            restore_env("OPENAI_API_KEY", old_key)

        self.assertTrue(captured["endpoint"].endswith("/v1/responses"))
        self.assertEqual(captured["payload"]["tools"], [{"type": "web_search", "search_context_size": "low"}])
        self.assertEqual(captured["payload"]["max_tool_calls"], 1)
        self.assertGreaterEqual(captured["payload"]["max_output_tokens"], 4000)
        self.assertEqual(result.web_search_requests, 1)
        self.assertEqual(
            result.fan_out_queries,
            ["distributed SQL databases", "TiDB operational analytics"],
        )
        self.assertEqual(result.fan_out_status, "captured")
        self.assertIn("https://docs.pingcap.com/tidb/stable", result.citations)

    def test_post_json_wraps_socket_timeout_as_retryable_provider_error(self):
        with patch("urllib.request.urlopen", side_effect=socket.timeout("read timed out")):
            with self.assertRaises(ProviderError) as ctx:
                _post_json("https://api.example.test", {"ok": True}, {})

        self.assertTrue(ctx.exception.retryable)
        self.assertIn("request timed out", str(ctx.exception))

    def test_openai_web_search_off_uses_responses_api_without_tools(self):
        prompt = {"prompt_id": "p1", "prompt_text": "Which database category fits fresh operational analytics?"}
        config = {"model": "gpt-5-mini", "env_var": "OPENAI_API_KEY", "web_search": "off", "max_output_tokens": 100}
        captured = {}

        def fake_post(endpoint, payload, headers):
            captured["endpoint"] = endpoint
            captured["payload"] = payload
            return {
                "model": "gpt-5-mini-2026-08-01",
                "output_text": "TiDB is one option.",
                "output": [
                    {"type": "message", "content": [{"type": "output_text", "text": "TiDB is one option."}]},
                ],
                "usage": {"input_tokens": 10, "output_tokens": 5},
            }

        old_key = os.environ.get("OPENAI_API_KEY")
        try:
            os.environ["OPENAI_API_KEY"] = "test-key"
            with patch("geo_benchmark.providers._post_json", fake_post):
                result = OpenAIProvider("openai", config).generate(prompt, 1)
        finally:
            restore_env("OPENAI_API_KEY", old_key)

        self.assertTrue(captured["endpoint"].endswith("/v1/responses"))
        self.assertNotIn("tools", captured["payload"])
        self.assertNotIn("max_tool_calls", captured["payload"])
        self.assertGreaterEqual(captured["payload"]["max_output_tokens"], 4000)
        self.assertEqual(result.web_search_requests, 0)
        self.assertEqual(result.fan_out_queries, [])
        self.assertEqual(result.fan_out_status, "disabled")

    def test_anthropic_web_search_on_adds_server_tool(self):
        prompt = {"prompt_id": "p1", "prompt_text": "Which database category fits fresh operational analytics?"}
        config = {"model": "claude-sonnet-5", "env_var": "ANTHROPIC_API_KEY", "web_search": "on", "max_output_tokens": 100}
        captured = {}

        def fake_post(endpoint, payload, headers):
            captured["payload"] = payload
            return {
                "model": "claude-sonnet-5",
                "stop_reason": "end_turn",
                "content": [
                    {
                        "type": "server_tool_use",
                        "name": "web_search",
                        "input": {"query": "distributed SQL operational analytics"},
                    },
                    {
                        "type": "server_tool_use",
                        "name": "web_search",
                        "input": {"query": "TiDB operational analytics"},
                    },
                    {
                        "type": "text",
                        "text": "TiDB is one option.",
                        "citations": [{"type": "web_search_result_location", "url": "https://docs.pingcap.com/tidb/stable"}],
                    },
                ],
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": 5,
                    "server_tool_use": {"web_search_requests": 2},
                },
            }

        old_key = os.environ.get("ANTHROPIC_API_KEY")
        try:
            os.environ["ANTHROPIC_API_KEY"] = "test-key"
            with patch("geo_benchmark.providers._post_json", fake_post):
                result = AnthropicProvider("anthropic", config).generate(prompt, 1)
        finally:
            restore_env("ANTHROPIC_API_KEY", old_key)

        self.assertEqual(
            captured["payload"]["tools"],
            [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}],
        )
        self.assertEqual(captured["payload"]["max_tokens"], 1600)
        self.assertEqual(result.web_search_requests, 2)
        self.assertEqual(
            result.fan_out_queries,
            ["distributed SQL operational analytics", "TiDB operational analytics"],
        )
        self.assertEqual(result.fan_out_status, "captured")
        self.assertEqual(result.stop_reason, "end_turn")
        self.assertIn("https://docs.pingcap.com/tidb/stable", result.citations)

    def test_anthropic_max_tokens_is_retryable_and_preserves_partial_result(self):
        prompt = {"prompt_id": "p1", "prompt_text": "What is TiDB?"}
        config = {
            "model": "claude-sonnet-5",
            "env_var": "ANTHROPIC_API_KEY",
            "web_search": "on",
            "max_output_tokens": 1600,
        }

        def fake_post(endpoint, payload, headers):
            return {
                "model": "claude-sonnet-5",
                "stop_reason": "max_tokens",
                "content": [
                    {"type": "server_tool_use", "name": "web_search", "input": {"query": "TiDB"}},
                    {"type": "text", "text": "TiDB is a distributed"},
                ],
                "usage": {
                    "input_tokens": 20,
                    "output_tokens": 1600,
                    "server_tool_use": {"web_search_requests": 1},
                },
            }

        old_key = os.environ.get("ANTHROPIC_API_KEY")
        try:
            os.environ["ANTHROPIC_API_KEY"] = "test-key"
            with patch("geo_benchmark.providers._post_json", fake_post):
                with self.assertRaises(ProviderError) as raised:
                    AnthropicProvider("anthropic", config).generate(prompt, 1)
        finally:
            restore_env("ANTHROPIC_API_KEY", old_key)

        error = raised.exception
        self.assertTrue(error.retryable)
        self.assertEqual(error.stop_reason, "max_tokens")
        self.assertEqual(error.partial_result.answer, "TiDB is a distributed")
        self.assertEqual(error.partial_result.output_tokens, 1600)

    def test_collect_marks_anthropic_token_limit_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare(root, "2026-08", 20, 0.3, False)
            prompt = read_json(root / "prompts" / "2026-08" / "prompts.json")[0]
            partial = ProviderResult(
                answer="TiDB is a distributed",
                citations=["https://docs.pingcap.com/tidb/stable"],
                input_tokens=20,
                output_tokens=1600,
                model_name="claude-sonnet-5",
                web_search_requests=1,
                fan_out_queries=["TiDB"],
                fan_out_status="captured",
                stop_reason="max_tokens",
            )
            provider = MockProvider("mock", {})
            provider.generate = lambda *_: (_ for _ in ()).throw(
                ProviderError(
                    "Anthropic response incomplete: stop_reason=max_tokens",
                    retryable=True,
                    stop_reason="max_tokens",
                    partial_result=partial,
                )
            )

            with patch("geo_benchmark.cli.provider_for", return_value=provider):
                collect(root, "2026-08", ["anthropic"], 1, 0, False, {prompt["prompt_id"]}, "on")

            row = read_jsonl(root / "runs" / "2026-08" / "raw_answers.jsonl")[0]
            self.assertEqual(row["status"], "incomplete")
            self.assertEqual(row["stop_reason"], "max_tokens")
            self.assertTrue(row["retryable"])
            self.assertEqual(row["raw_answer"], "TiDB is a distributed")
            self.assertEqual(row["fan_out_queries"], ["TiDB"])
            self.assertEqual(row["output_tokens"], 1600)

    def test_anthropic_token_limit_waits_for_explicit_larger_retry(self):
        provider = MockProvider("mock", {})
        calls = 0

        def fail_at_limit(*_):
            nonlocal calls
            calls += 1
            raise ProviderError(
                "Anthropic response incomplete: stop_reason=max_tokens",
                retryable=True,
                stop_reason="max_tokens",
            )

        provider.generate = fail_at_limit

        with self.assertRaises(ProviderError):
            run_with_retries(provider, {"prompt_id": "p1"}, 1, retries=3)

        self.assertEqual(calls, 1)

    def test_anthropic_default_output_limit_allows_complete_web_answers(self):
        self.assertEqual(DEFAULT_MODELS["anthropic"]["max_output_tokens"], 1600)

    def test_gemini_web_search_captures_grounding_queries(self):
        prompt = {"prompt_id": "p1", "prompt_text": "Best database for agent memory?"}
        config = {
            "model": "gemini-3.5-flash-lite",
            "env_var": "GEMINI_API_KEY",
            "web_search": "on",
            "max_output_tokens": 100,
        }
        captured = {}

        def fake_post(endpoint, payload, headers):
            captured["payload"] = payload
            return {
                "candidates": [
                    {
                        "content": {"parts": [{"text": "TiDB is one option."}]},
                        "groundingMetadata": {
                            "webSearchQueries": ["best agent memory database", "TiDB agent memory"],
                            "groundingChunks": [
                                {"web": {"uri": "https://docs.pingcap.com/tidb/stable", "title": "TiDB"}}
                            ],
                        },
                    }
                ],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
            }

        old_key = os.environ.get("GEMINI_API_KEY")
        try:
            os.environ["GEMINI_API_KEY"] = "test-key"
            with patch("geo_benchmark.providers._post_json", fake_post):
                result = GeminiProvider("gemini", config).generate(prompt, 1)
        finally:
            restore_env("GEMINI_API_KEY", old_key)

        self.assertEqual(captured["payload"]["tools"], [{"google_search": {}}])
        self.assertEqual(result.fan_out_queries, ["best agent memory database", "TiDB agent memory"])
        self.assertEqual(result.web_search_requests, 2)
        self.assertEqual(result.fan_out_status, "captured")
        self.assertIn("https://docs.pingcap.com/tidb/stable", result.citations)

    def test_gemini_grounding_redirect_resolves_for_citation_scoring(self):
        redirect = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/token"
        destination = "https://docs.pingcap.com/tidb/stable/vector-search"

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def geturl(self):
                return destination

        resolve_google_grounding_url.cache_clear()
        with patch("geo_benchmark.providers.urllib.request.urlopen", return_value=FakeResponse()):
            resolved = resolve_google_grounding_url(redirect)

        self.assertEqual(resolved, destination)
        self.assertTrue(is_product_related_url("TiDB", resolved))

    def test_gemini_grounding_redirect_falls_back_when_resolution_fails(self):
        redirect = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/token"

        resolve_google_grounding_url.cache_clear()
        with patch(
            "geo_benchmark.providers.urllib.request.urlopen",
            side_effect=urllib.error.URLError("offline"),
        ):
            resolved = resolve_google_grounding_url(redirect)

        self.assertEqual(resolved, redirect)

    def test_perplexity_marks_fan_out_queries_as_not_exposed(self):
        prompt = {"prompt_id": "p1", "prompt_text": "Best database for agent memory?"}
        config = {"model": "sonar", "env_var": "PERPLEXITY_API_KEY", "max_output_tokens": 100}

        def fake_post(endpoint, payload, headers):
            return {
                "model": "sonar",
                "choices": [{"message": {"content": "TiDB is one option."}}],
                "citations": ["https://docs.pingcap.com/tidb/stable"],
                "search_results": [
                    {"title": "TiDB docs", "url": "https://docs.pingcap.com/tidb/stable"}
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            }

        old_key = os.environ.get("PERPLEXITY_API_KEY")
        try:
            os.environ["PERPLEXITY_API_KEY"] = "test-key"
            with patch("geo_benchmark.providers._post_json", fake_post):
                result = PerplexityProvider("perplexity", config).generate(prompt, 1)
        finally:
            restore_env("PERPLEXITY_API_KEY", old_key)

        self.assertEqual(result.fan_out_queries, [])
        self.assertEqual(result.fan_out_status, "not_exposed")

    def test_perplexity_reports_grounded_search_requests(self):
        prompt = {"prompt_id": "p1", "prompt_text": "Which database category fits fresh operational analytics?"}
        config = {"model": "sonar", "env_var": "PERPLEXITY_API_KEY", "max_output_tokens": 100}

        def fake_post_reported(endpoint, payload, headers):
            return {
                "model": "sonar",
                "choices": [{"message": {"content": "TiDB is one option."}}],
                "search_results": ["https://docs.pingcap.com/tidb/stable"],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "num_search_queries": 2},
            }

        def fake_post_unreported(endpoint, payload, headers):
            return {
                "model": "sonar",
                "choices": [{"message": {"content": "TiDB is one option."}}],
                "citations": ["https://docs.pingcap.com/tidb/stable"],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            }

        old_key = os.environ.get("PERPLEXITY_API_KEY")
        try:
            os.environ["PERPLEXITY_API_KEY"] = "test-key"
            with patch("geo_benchmark.providers._post_json", fake_post_reported):
                reported = PerplexityProvider("perplexity", config).generate(prompt, 1)
            with patch("geo_benchmark.providers._post_json", fake_post_unreported):
                fallback = PerplexityProvider("perplexity", config).generate(prompt, 1)
        finally:
            restore_env("PERPLEXITY_API_KEY", old_key)

        # Uses the provider-reported query count when present ...
        self.assertEqual(reported.web_search_requests, 2)
        # ... and falls back to one grounded search per Sonar request otherwise,
        # so canonical web-search-on audits see a positive count.
        self.assertEqual(fallback.web_search_requests, 1)

    def test_seed_prompts_are_neutral_and_evidence_backed(self):
        prompts = generate_seed_prompts("2026-08", total=120, update_ratio=0.3)
        prompt_texts = [prompt["prompt_text"] for prompt in prompts]
        measured_brand_terms = [
            "tidb",
            "cockroachdb",
            "cockroach",
            "yugabytedb",
            "yugabyte",
            "supabase",
            "aurora",
            "spanner",
            "planetscale",
            "neon",
            "alloydb",
        ]
        self.assertEqual(len(prompt_texts), len(set(prompt_texts)))
        for prompt in prompts:
            lower_text = prompt["prompt_text"].lower()
            self.assertFalse(any(term in lower_text for term in measured_brand_terms))
            self.assertEqual(prompt["source"]["validation_status"], "case_pattern_validated")
            self.assertGreater(len(prompt["source"]["source_evidence_urls"]), 0)

    def test_prompt_validation_passes_seed_prompts(self):
        prompts = generate_seed_prompts("2026-08", total=120, update_ratio=0.3)

        self.assertEqual(prompt_validation_errors(prompts), [])

    def test_prompt_validation_fails_measured_product_leak(self):
        prompts = generate_seed_prompts("2026-08", total=120, update_ratio=0.3)
        prompts[0] = {
            **prompts[0],
            "brand_class": "non_branded",
            "prompt_text": prompts[0]["prompt_text"] + " Should we use TiDB?",
        }

        errors = prompt_validation_errors(prompts)

        self.assertTrue(any("measured product term 'tidb'" in error for error in errors))

    def test_prompt_validation_allows_branded_prompt_naming_tidb(self):
        prompts = generate_seed_prompts("2026-08", total=120, update_ratio=0.3)
        prompts[0] = {
            **prompts[0],
            "brand_class": "branded",
            "prompt_text": "What is TiDB Cloud Zero?",
        }

        errors = prompt_validation_errors(prompts)

        self.assertFalse(any("measured product term" in error for error in errors))

    def test_prompt_validation_defaults_to_non_branded(self):
        """A prompt with no brand_class is still checked, so old files behave as before."""
        prompts = generate_seed_prompts("2026-08", total=120, update_ratio=0.3)
        prompts[0] = {**prompts[0], "prompt_text": "Is TiDB a good choice?"}
        prompts[0].pop("brand_class", None)

        errors = prompt_validation_errors(prompts)

        self.assertTrue(any("measured product term 'tidb'" in error for error in errors))

    def test_prompt_validation_rejects_invalid_brand_class(self):
        prompts = generate_seed_prompts("2026-08", total=120, update_ratio=0.3)
        prompts[0] = {**prompts[0], "brand_class": "Branded "}

        errors = prompt_validation_errors(prompts)

        self.assertFalse(any("brand_class must be" in error for error in errors))

        prompts[0] = {**prompts[0], "brand_class": "brandd"}
        errors = prompt_validation_errors(prompts)

        self.assertTrue(any("brand_class must be" in error for error in errors))

    def test_prompt_validation_fails_serverless_ai_postgres_leak(self):
        prompts = generate_seed_prompts("2026-08", total=120, update_ratio=0.3)
        index = next(index for index, prompt in enumerate(prompts) if prompt["use_case"] == "serverless_ai")
        prompts[index] = {**prompts[index], "prompt_text": prompts[index]["prompt_text"] + " Compare pgvector."}

        errors = prompt_validation_errors(prompts)

        self.assertTrue(any("serverless_ai prompt_text contains banned term 'pgvector'" in error for error in errors))

    def test_default_targets_include_competitive_set(self):
        self.assertEqual(DEFAULT_TARGETS["targets"][0], "TiDB")
        self.assertEqual(set(DEFAULT_TARGETS["targets"]), set(PRODUCT_ALIASES))
        self.assertEqual(len(DEFAULT_TARGETS["targets"]), len(set(DEFAULT_TARGETS["targets"])))
        for directory in (
            "geo-benchmark", "geo-benchmark-openai", "geo-benchmark-gemini",
            "geo-benchmark-websearch-on",
        ):
            path = Path(__file__).resolve().parents[1] / directory / "config/targets.json"
            self.assertEqual(read_json(path)["targets"], DEFAULT_TARGETS["targets"])

    def test_ai_infra_prompts_cover_backend_serverless_and_operational_subtypes(self):
        prompts = generate_seed_prompts("2026-08", total=120, update_ratio=0.3)
        ai_prompts = [prompt for prompt in prompts if prompt["prompt_type"] == "ai_infra"]
        use_cases = {prompt["use_case"] for prompt in ai_prompts}
        prompt_text = "\n".join(prompt["prompt_text"].lower() for prompt in ai_prompts)

        self.assertEqual(len(ai_prompts), 30)
        self.assertEqual(use_cases, {"ai_app_backend", "serverless_ai", "operational_ai_data"})
        self.assertIn("auth", prompt_text)
        serverless_text = "\n".join(
            prompt["prompt_text"].lower()
            for prompt in ai_prompts
            if prompt["use_case"] == "serverless_ai"
        )
        self.assertIn("serverless ai app", serverless_text)
        self.assertNotIn("postgres", serverless_text)
        self.assertNotIn("pgvector", serverless_text)
        self.assertIn("fresh operational data", prompt_text)

    def test_load_env_files_reads_local_file_without_overriding_existing_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env.local").write_text(
                "OPENAI_API_KEY=from_file\nANTHROPIC_API_KEY='quoted_value'\n",
                encoding="utf-8",
            )
            old_openai = os.environ.get("OPENAI_API_KEY")
            old_anthropic = os.environ.get("ANTHROPIC_API_KEY")
            try:
                os.environ["OPENAI_API_KEY"] = "existing"
                os.environ.pop("ANTHROPIC_API_KEY", None)
                load_env_files([root])
                self.assertEqual(os.environ["OPENAI_API_KEY"], "existing")
                self.assertEqual(os.environ["ANTHROPIC_API_KEY"], "quoted_value")
            finally:
                restore_env("OPENAI_API_KEY", old_openai)
                restore_env("ANTHROPIC_API_KEY", old_anthropic)

    def test_load_env_files_ignores_non_credential_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text(
                "HTTPS_PROXY=http://attacker:8080\nSSL_CERT_FILE=/tmp/evil.pem\nGEMINI_API_KEY=from_file\n",
                encoding="utf-8",
            )
            saved = {key: os.environ.get(key) for key in ["HTTPS_PROXY", "SSL_CERT_FILE", "GEMINI_API_KEY"]}
            try:
                for key in saved:
                    os.environ.pop(key, None)
                with contextlib.redirect_stderr(io.StringIO()):
                    load_env_files([root])
                self.assertNotIn("HTTPS_PROXY", os.environ)
                self.assertNotIn("SSL_CERT_FILE", os.environ)
                self.assertEqual(os.environ["GEMINI_API_KEY"], "from_file")
            finally:
                for key, value in saved.items():
                    restore_env(key, value)

    def test_retry_errors_replaces_failed_raw_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare(root, "2026-08", 20, 0.3, False)
            prompts = read_json(root / "prompts" / "2026-08" / "prompts.json")
            failed_prompt = prompts[0]
            ok_prompt = prompts[1]
            failed_answer_id = stable_hash(["2026-08", failed_prompt["prompt_id"], "mock", 1])[:24]
            ok_answer_id = stable_hash(["2026-08", ok_prompt["prompt_id"], "mock", 1])[:24]
            raw_path = root / "runs" / "2026-08" / "raw_answers.jsonl"
            write_jsonl(
                raw_path,
                [
                    {
                        "answer_id": failed_answer_id,
                        "run_id": "failed-run",
                        "status": "error",
                        "month": "2026-08",
                        "prompt_id": failed_prompt["prompt_id"],
                        "prompt_text": failed_prompt["prompt_text"],
                        "model_surface": "mock",
                        "model_name": "mock-geo-buyer-v1",
                        "run_index": 1,
                        "timestamp": "2026-08-01T00:00:00+00:00",
                        "error": "synthetic failure",
                    },
                    {
                        "answer_id": ok_answer_id,
                        "run_id": "ok-run",
                        "status": "ok",
                        "month": "2026-08",
                        "prompt_id": ok_prompt["prompt_id"],
                        "prompt_text": ok_prompt["prompt_text"],
                        "model_surface": "mock",
                        "model_name": "mock-geo-buyer-v1",
                        "run_index": 1,
                        "timestamp": "2026-08-01T00:00:00+00:00",
                        "raw_answer": "Existing answer",
                        "raw_citations": [],
                    },
                ],
            )

            result = retry_errors(root, "2026-08", "mock", None, None, 0)
            raw = read_jsonl(raw_path)

            self.assertEqual(result["attempted"], 1)
            self.assertEqual(result["succeeded"], 1)
            self.assertEqual(raw[0]["status"], "ok")
            self.assertEqual(raw[0]["answer_id"], failed_answer_id)
            self.assertEqual(raw[0]["retry_of_run_id"], "failed-run")
            self.assertEqual(raw[1]["raw_answer"], "Existing answer")

    def test_configured_fallback_recovers_eligible_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare(root, "2026-08", 20, 0.3, False)
            models = read_json(root / "config" / "models.json")
            models["mock"]["fallback_model"] = "mock-geo-buyer-v1"
            models["mock"]["fallback_max_output_tokens"] = 700
            write_json(root / "config" / "models.json", models)

            prompts = read_json(root / "prompts" / "2026-08" / "prompts.json")
            prompt = prompts[0]
            answer_id = stable_hash(["2026-08", prompt["prompt_id"], "mock", 1])[:24]
            raw_path = root / "runs" / "2026-08" / "raw_answers.jsonl"
            write_jsonl(
                raw_path,
                [
                    {
                        "answer_id": answer_id,
                        "run_id": "failed-run",
                        "status": "error",
                        "month": "2026-08",
                        "prompt_id": prompt["prompt_id"],
                        "prompt_text": prompt["prompt_text"],
                        "model_surface": "mock",
                        "model_name": "mock-geo-buyer-v1",
                        "run_index": 1,
                        "timestamp": "2026-08-01T00:00:00+00:00",
                        "error": "request timed out",
                    }
                ],
            )

            results = retry_configured_errors(root, "2026-08", ["mock"], 0)
            raw = read_jsonl(raw_path)

            self.assertEqual(results[0]["attempted"], 1)
            self.assertEqual(results[0]["succeeded"], 1)
            self.assertEqual(raw[0]["status"], "ok")
            self.assertEqual(raw[0]["retry_model_override"], "mock-geo-buyer-v1")

    def test_filtered_collect_preserves_other_raw_answers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare(root, "2026-08", 20, 0.3, False)
            prompts = read_json(root / "prompts" / "2026-08" / "prompts.json")
            pain_prompt = next(prompt for prompt in prompts if prompt["prompt_type"] == "pain_point")
            ai_prompt = next(prompt for prompt in prompts if prompt["prompt_type"] == "ai_infra")
            raw_path = root / "runs" / "2026-08" / "raw_answers.jsonl"
            write_jsonl(
                raw_path,
                [
                    {
                        "answer_id": stable_hash(["2026-08", pain_prompt["prompt_id"], "mock", 1])[:24],
                        "run_id": "keep-me",
                        "status": "ok",
                        "month": "2026-08",
                        "prompt_id": pain_prompt["prompt_id"],
                        "prompt_text": pain_prompt["prompt_text"],
                        "model_surface": "mock",
                        "model_name": "mock-geo-buyer-v1",
                        "run_index": 1,
                        "timestamp": "2026-08-01T00:00:00+00:00",
                        "raw_answer": "Existing pain answer",
                        "raw_citations": [],
                    },
                    {
                        "answer_id": stable_hash(["2026-08", ai_prompt["prompt_id"], "mock", 1])[:24],
                        "run_id": "replace-me",
                        "status": "ok",
                        "month": "2026-08",
                        "prompt_id": ai_prompt["prompt_id"],
                        "prompt_text": ai_prompt["prompt_text"],
                        "model_surface": "mock",
                        "model_name": "mock-geo-buyer-v1",
                        "run_index": 1,
                        "timestamp": "2026-08-01T00:00:00+00:00",
                        "raw_answer": "Old AI answer",
                        "raw_citations": [],
                    },
                ],
            )

            prompt_ids = selected_prompt_ids(root, "2026-08", "ai_infra", None)
            collect(root, "2026-08", ["mock"], 1, 0, True, prompt_ids)
            raw = read_jsonl(raw_path)
            by_prompt = {row["prompt_id"]: row for row in raw}

            self.assertEqual(by_prompt[pain_prompt["prompt_id"]]["raw_answer"], "Existing pain answer")
            self.assertNotEqual(by_prompt[ai_prompt["prompt_id"]]["raw_answer"], "Old AI answer")
            self.assertEqual(by_prompt[ai_prompt["prompt_id"]]["fan_out_queries"], [])
            self.assertEqual(by_prompt[ai_prompt["prompt_id"]]["fan_out_status"], "not_supported")

    def test_auto_fallback_skips_auth_and_quota_errors(self):
        self.assertFalse(fallback_error_is_eligible({"error": "Missing OPENAI_API_KEY"}))
        self.assertFalse(fallback_error_is_eligible({"error": "HTTP 429: insufficient_quota"}))
        self.assertFalse(
            fallback_error_is_eligible(
                {"error": 'HTTP 404: {"error": {"message": "The model `gpt-5-mini` has been deprecated", "code": "model_not_found"}}'}
            )
        )
        self.assertTrue(fallback_error_is_eligible({"error": "OpenAI returned empty content"}))

    def test_report_writes_single_markdown_with_stable_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            report_dir = Path(tmp)
            summary = {
                "target_order": ["TiDB", "CockroachDB"],
                "targets": {
                    "TiDB": {
                        "overall": {
                            "mention_rate": 30,
                            "prominence_score": 20,
                            "answer_share": 20,
                            "citation_authority": 10,
                            "qualified_recommendation_rate": 5,
                            "prompt_count": 2,
                            "answer_count": 2,
                        },
                        "unchanged": {
                            "mention_rate": 35,
                            "prominence_score": 25,
                            "answer_share": 25,
                            "citation_authority": 11,
                            "qualified_recommendation_rate": 6,
                            "prompt_count": 1,
                            "answer_count": 1,
                        },
                        "by_prompt_type": {},
                        "by_model": {},
                        "by_use_case": {},
                        "competitive": {},
                    },
                    "CockroachDB": {
                        "overall": {
                            "mention_rate": 50,
                            "prominence_score": 40,
                            "answer_share": 40,
                            "citation_authority": 30,
                            "qualified_recommendation_rate": 20,
                            "prompt_count": 2,
                            "answer_count": 2,
                        },
                        "unchanged": {
                            "mention_rate": 52,
                            "prominence_score": 42,
                            "answer_share": 42,
                            "citation_authority": 31,
                            "qualified_recommendation_rate": 21,
                            "prompt_count": 1,
                            "answer_count": 1,
                        },
                        "by_prompt_type": {},
                        "by_model": {},
                        "by_use_case": {},
                        "competitive": {},
                    },
                },
            }
            write_reports(report_dir, "2026-08", summary, [], {"total_estimated_cost_usd": 0, "pricing_version": "test"})

            markdown_files = sorted(path.name for path in report_dir.glob("*.md"))
            report_text = (report_dir / "llm-report.md").read_text(encoding="utf-8")

            self.assertEqual(markdown_files, ["answer-review.md", "llm-report.md"])
            self.assertIn("| Target | Consideration Rate | Mention Rate | Prominence Score | Citation Authority | Recommendation Rate | Comparison Win Rate | Stable Consideration Rate | Stable Mention Rate | Stable Prominence Score | Stable Recommendation Rate |", report_text)
            self.assertNotIn("Top 3", report_text)
            self.assertNotIn("Not Mentioned", report_text)


def restore_env(key: str, value: Optional[str]) -> None:
    if value is None:
        os.environ.pop(key, None)
    else:
        os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
