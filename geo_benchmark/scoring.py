from __future__ import annotations

import re
from collections import Counter, defaultdict
from statistics import mean
from typing import Any
from urllib.parse import urlparse

from .url_classification import code_host_org, code_host_product, is_pingcap_owned_url

from .io_utils import estimate_tokens


PRODUCT_ALIASES = {
    # --- PingCAP -------------------------------------------------------
    "TiDB": [
        "tidb", "tidb cloud", "tidb serverless", "pingcap tidb", "pingcap",
        "tidb cloud zero", "tidb cloud starter", "tidb cloud essential",
        "tidb cloud premium", "tidb cloud dedicated", "tidb cloud filesystem",
        "tidb x", "pytidb", "tikv", "tiflash", "ticdc", "tidb operator",
        "tidb lightning", "chat2query", "mem9", "drive9",
        # Longer span than Google's "cloud sql", so "TiDB Cloud SQL Editor"
        # is not counted as a Cloud SQL mention.
        "tidb cloud sql",
    ],
    # PingCAP's China enterprise edition (TiDB 企业版). Own brand, scored on
    # its own so domestic China visibility is reported separately from TiDB.
    "PingkaiDB": ["pingkaidb", "pingkai db", "pingkai database", "平凯数据库", "平凯星辰"],

    # --- Distributed SQL -----------------------------------------------
    "CockroachDB": ["cockroachdb", "cockroach"],
    "YugabyteDB": ["yugabytedb", "yugabyte"],
    "Spanner": ["spanner", "cloud spanner", "google spanner"],
    "AlloyDB": ["alloydb"],
    "OceanBase": ["oceanbase", "ocean base"],
    "SingleStore": ["singlestore", "single store"],
    "AuroraDSQL": ["aurora dsql", "amazon aurora dsql"],

    # --- MySQL ecosystem -----------------------------------------------
    "Aurora": ["aurora", "amazon aurora", "aws aurora", "aurora mysql"],
    "RDS": ["rds", "amazon rds", "aws rds"],
    "MariaDB": ["mariadb", "maria db"],
    "Percona": ["percona", "percona server"],
    "Vitess": ["vitess"],
    "PlanetScale": ["planetscale", "planet scale"],

    # --- Serverless / app backend --------------------------------------
    "Supabase": ["supabase"],
    "Neon": ["neon", "neon.tech"],

    # --- Agent storage and sandboxes -------------------------------------
    # Match full product names: bare "prisma", "vercel" and "turso" also
    # match the Prisma ORM, Vercel hosting and the Turso database.
    "Prisma Postgres": ["prisma postgres"],
    "Vercel Drives": ["vercel drives", "vercel drive"],
    "Turso AgentFS": ["agentfs", "turso agentfs"],
    "E2B": ["e2b"],
    "Daytona": ["daytona"],

    # --- Vector and retrieval ------------------------------------------
    "Pinecone": ["pinecone"],
    "Weaviate": ["weaviate"],
    "Qdrant": ["qdrant"],
    "Milvus": ["milvus", "zilliz"],
    "Chroma": ["chroma", "chromadb", "chroma db"],
    "Vespa": ["vespa"],
    "pgvector": ["pgvector"],
    "Redis": ["redis", "redisearch"],

    # --- Search ---------------------------------------------------------
    "Elasticsearch": ["elasticsearch", "elastic search"],
    "OpenSearch": ["opensearch"],

    # --- Real-time analytics / OLAP -------------------------------------
    "ClickHouse": ["clickhouse", "click house"],
    "Druid": ["apache druid", "druid"],
    "Pinot": ["apache pinot", "pinot"],
    "TimescaleDB": ["timescaledb", "timescale"],
    "StarRocks": ["starrocks", "star rocks"],

    # --- Data platform ---------------------------------------------------
    "MongoDB": ["mongodb", "mongo db", "mongodb atlas"],
    "Snowflake": ["snowflake"],
    "Databricks": ["databricks"],

    # --- APAC: China-based customers going global ------------------------
    # Aurora, OceanBase, ClickHouse, Snowflake, Databricks and Milvus/Zilliz
    # were already tracked above.
    "Cloud SQL": ["cloud sql", "google cloud sql", "gcp cloud sql"],
    "Redshift": ["redshift", "amazon redshift", "aws redshift"],
    "Doris": ["apache doris", "doris", "selectdb", "velodb"],

    # --- APAC: China domestic (compared against PingkaiDB) ---------------
    # Bare "polardb" (and PolarDB-X) count as PolarDB; PG editions are split
    # out because MySQL-family and PG-family serverless are separate tracks.
    "PolarDB": ["polardb", "alibaba polardb", "polardb mysql", "polardb for mysql", "polardb-x"],
    "PolarDB PG": ["polardb pg", "polardb-pg", "polardb for postgresql", "polardb postgresql", "polardb for pg"],
    "ApsaraDB RDS": ["apsaradb rds", "apsaradb for rds", "alibaba cloud rds", "aliyun rds", "阿里云rds", "阿里云 rds"],
    "TencentDB": ["tencentdb", "tencentdb for mysql", "tencent cloud rds", "腾讯云rds", "腾讯云 rds"],
    "Huawei Cloud RDS": ["huawei cloud rds", "huaweicloud rds", "华为云rds", "华为云 rds"],
    # TDSQL is Tencent's distributed database; TDSQL-C is the cloud-native
    # MySQL service (formerly CynosDB); the longer alias wins on overlap.
    "TDSQL": ["tdsql", "tencent tdsql", "tdsql mysql", "tdsql for mysql"],
    "TDSQL-C": ["tdsql-c", "tdsql c", "cynosdb"],
    "TDSQL PG": ["tdsql pg", "tdsql-pg", "tdsql for postgresql", "tdsql postgresql", "tbase"],
    "GaussDB": ["gaussdb", "huawei gaussdb", "opengauss"],
    "GoldenDB": ["goldendb", "golden db"],

    # --- Incumbents -----------------------------------------------------
    "MySQL": ["mysql", "my sql"],
    "PostgreSQL": ["postgresql", "postgres", "pgsql"],
}

PRODUCT_URL_MARKERS = {
    # --- PingCAP -------------------------------------------------------
    "TiDB": [
        "pingcap.com", "pingcap.co.jp", "github.com/pingcap", "mem9.ai", "drive9.ai",
        "tidb.io", "tidbcloud.com", "tidbcloudzerobrowser.vercel.app", "docs.pingcap.com",
    ],
    "PingkaiDB": ["pingkai.cn"],

    # --- Distributed SQL -----------------------------------------------
    "CockroachDB": ["cockroachlabs.com", "github.com/cockroachdb"],
    "YugabyteDB": ["docs.yugabyte.com", "yugabyte.com", "github.com/yugabyte"],
    "Spanner": ["cloud.google.com/spanner"],
    "AlloyDB": ["cloud.google.com/alloydb"],
    "OceanBase": ["oceanbase.com", "en.oceanbase.com"],
    "SingleStore": ["singlestore.com"],
    "AuroraDSQL": [
        "docs.aws.amazon.com/aurora-dsql/",
        "aws.amazon.com/rds/aurora/dsql/",
    ],

    # --- MySQL ecosystem -----------------------------------------------
    "Aurora": [
        "docs.aws.amazon.com/amazonrds/latest/aurorauserguide/",
        "aws.amazon.com/rds/aurora/",
    ],
    "RDS": ["docs.aws.amazon.com/amazonrds/latest/userguide/"],
    "MariaDB": ["mariadb.org", "mariadb.com"],
    "Percona": ["percona.com"],
    "Vitess": ["vitess.io", "github.com/vitessio"],
    "PlanetScale": ["planetscale.com"],

    # --- Serverless / app backend --------------------------------------
    "Supabase": ["supabase.com", "github.com/supabase"],
    "Neon": ["neon.tech", "neon.com"],

    # --- Agent storage and sandboxes -------------------------------------
    "Prisma Postgres": ["prisma.io/postgres", "prisma.io/docs/postgres"],
    "Vercel Drives": ["vercel.com/docs/sandbox/concepts/drives", "vercel-drives"],
    "Turso AgentFS": ["agentfs.ai", "docs.turso.tech/agentfs"],
    "E2B": ["e2b.dev"],
    "Daytona": ["daytona.io"],

    # --- Vector and retrieval ------------------------------------------
    "Pinecone": ["pinecone.io"],
    "Weaviate": ["weaviate.io", "github.com/weaviate"],
    "Qdrant": ["qdrant.tech", "github.com/qdrant"],
    "Milvus": ["milvus.io", "zilliz.com", "github.com/milvus-io"],
    "Chroma": ["trychroma.com", "github.com/chroma-core"],
    "Vespa": ["vespa.ai", "github.com/vespa-engine"],
    "pgvector": ["github.com/pgvector"],
    "Redis": ["redis.io", "github.com/redis"],

    # --- Search ---------------------------------------------------------
    "Elasticsearch": ["elastic.co", "github.com/elastic"],
    "OpenSearch": ["opensearch.org"],

    # --- Real-time analytics / OLAP -------------------------------------
    "ClickHouse": ["clickhouse.com", "github.com/clickhouse"],
    "Druid": ["druid.apache.org"],
    "Pinot": ["pinot.apache.org", "startree.ai"],
    "TimescaleDB": ["docs.tigerdata.com", "timescale.com", "github.com/timescale"],
    "StarRocks": ["starrocks.io", "github.com/starrocks"],

    # --- Data platform ---------------------------------------------------
    "MongoDB": ["mongodb.com", "github.com/mongodb"],
    "Snowflake": ["docs.snowflake.com", "snowflake.com"],
    "Databricks": ["docs.databricks.com", "databricks.com"],

    # --- APAC: China-based customers going global ------------------------
    "Cloud SQL": ["cloud.google.com/sql"],
    "Redshift": ["aws.amazon.com/redshift", "docs.aws.amazon.com/redshift"],
    "Doris": ["doris.apache.org", "velodb.io", "selectdb.com"],

    # --- APAC: China domestic --------------------------------------------
    # Empty lists are mention-only until the official domains are confirmed;
    # without an entry the scorer would fall back to a name substring match.
    "PolarDB": [
        "alibabacloud.com/product/polardb", "alibabacloud.com/help/en/polardb",
        "aliyun.com/product/polardb", "help.aliyun.com/zh/polardb",
    ],
    "PolarDB PG": ["polardb-for-postgresql"],
    "ApsaraDB RDS": [],
    "TencentDB": [],
    "Huawei Cloud RDS": [],
    "TDSQL": [],
    "TDSQL-C": [
        "cloud.tencent.com/product/cynosdb", "intl.cloud.tencent.com/products/tdsqlc",
        "tencentcloud.com/products/tdsqlc", "tencentcloud.com/document/product/1098",
    ],
    "TDSQL PG": [],
    "GaussDB": ["huaweicloud.com/product/gaussdb", "opengauss.org"],
    "GoldenDB": [],

    # --- Incumbents -----------------------------------------------------
    "MySQL": ["dev.mysql.com", "mysql.com"],
    "PostgreSQL": ["postgresql.org"],
}

RECOMMEND_WORDS = [
    "recommend",
    "recommended",
    "best",
    "choose",
    "shortlist",
    "top option",
    "strong option",
    "first",
    "\u9996\u9009",
    "\u63a8\u8350",
    "建议",
    "最佳选择",
    "最适合",
    # Not bare 适合 ("suited to"): it describes most listed options
    # ("TiDB：适合多区域写入") and appears in nearly every Chinese answer,
    # which made the first-listed product "best" by default.
    "优先考虑",
]

# Negated forms that contain a RECOMMEND_WORDS entry ("不推荐" contains "推荐").
# They are removed before looking for recommendation words.
NEGATED_RECOMMEND_WORDS = ["不推荐", "不建议", "不适合", "不是首选", "不是最佳选择"]

CONDITIONAL_WORDS = ["if you", "good if", "when you", "depending", "conditional"]
# 视…而定 / 视情况 rather than a bare 视, which also appears in 视图 (view) and
# 视频; 若 excludes 若干 ("several").
CONDITIONAL_ZH_RE = re.compile(r"如果|取决于|情况下|视情况|视.{0,12}而定|若(?!干)")

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")

# Chinese recommendation phrasing for the regex-based strength scorers. An
# optional verb (使用 "use", 采用 "adopt") often sits between the verb and name.
ZH_VERB = r"\s*(?:使用|采用|选用|选择)?\s*"
ZH_NEGATIVE = r"(?:不推荐|不建议|避免|不会选择?|不选)"
ZH_NEGATIVE_AFTER = r"\s*并?(?:不适合|不如|不是首选|不是最佳选择)"
ZH_TOP_AFTER = r"\s*(?:是|为|会是)?\s*(?:首选|最佳选择)"
ZH_RECOMMEND = r"(?:推荐|建议|首选|优先考虑|选择|选用)"
ZH_RECOMMEND_AFTER = r"\s*(?:是|为|会是)?\s*(?:最适合|更适合|更好的选择|推荐方案)"

URL_RE = re.compile(r"https?://[^\s)\]>,]+", re.IGNORECASE)


def score_answers(
    raw_answers: list[dict[str, Any]],
    prompts: list[dict[str, Any]],
    source_authority: dict[str, Any],
    facts: dict[str, Any],
    targets: list[str] | None = None,
) -> list[dict[str, Any]]:
    prompt_by_id = {prompt["prompt_id"]: prompt for prompt in prompts}
    targets = targets or ["TiDB", "CockroachDB"]
    rows: list[dict[str, Any]] = []
    for row in raw_answers:
        if row.get("status") != "ok":
            continue
        prompt = prompt_by_id[row["prompt_id"]]
        for target in targets:
            rows.append(score_answer(row, prompt, source_authority, facts, target))
    return rows


def score_answer(
    row: dict[str, Any],
    prompt: dict[str, Any],
    source_authority: dict[str, Any],
    facts: dict[str, Any],
    target: str = "TiDB",
) -> dict[str, Any]:
    answer = row.get("raw_answer", "")
    positions = product_positions(answer)
    target_positions = positions.get(target, [])
    mentioned_target = bool(target_positions)
    mention_position = target_mention_position(positions, target)
    presence_score = {"first": 1.0, "top3": 0.6, "other": 0.2, "none": 0.0}[mention_position]

    urls = sorted(set(extract_urls(answer) + extract_raw_citation_urls(row.get("raw_citations", []))))
    citation_rows = classify_citations(urls, source_authority)
    target_citations = [item for item in citation_rows if is_product_related_url(target, item["url"])]
    citation_presence = bool(target_citations)
    source_score = mean([item["weight"] for item in target_citations]) if target_citations else 0.0
    grounding_score = grounding(answer, citation_presence)
    target_in_prompt = product_in_prompt(prompt, target)
    if mentioned_target or target_in_prompt:
        accuracy_score, checked_facts, correct_facts = accuracy(answer, facts, target)
    else:
        # Generic trigger words such as "distributed", "vector", or "Postgres"
        # must not activate facts for a product the answer never discusses.
        accuracy_score, checked_facts, correct_facts = 1.0, 0, 0
    freshness_score = freshness(target_citations)
    citation_authority_answer = (
        (1.0 if citation_presence else 0.0)
        * source_score
        * grounding_score
        * accuracy_score
        * freshness_score
    )

    rec_class, rec_score, rec_reasons = recommendation(answer, mention_position, target)
    all_recommended_products = extract_recommended_products(answer)
    comparison_candidates = comparison_products(prompt)
    winner, comparison_outcome, comparison_outcome_reason = competitive_result(answer, prompt)
    fan_out_queries = [str(query) for query in row.get("fan_out_queries", [])]
    fan_out_status = str(row.get("fan_out_status") or "unavailable")
    consideration_eligible = not target_in_prompt and fan_out_status in {"captured", "no_search"}
    considered_in_fan_out = (
        product_in_queries(fan_out_queries, target) if consideration_eligible else None
    )

    return {
        "answer_id": row["answer_id"],
        "target_answer_id": f"{row['answer_id']}::{target}",
        "target": target,
        "run_id": row["run_id"],
        "month": row["month"],
        "prompt_id": row["prompt_id"],
        "model_surface": row["model_surface"],
        "model_name": row.get("model_name"),
        "web_search_mode": row.get("web_search_mode", "off"),
        "web_search_requests": row.get("web_search_requests", 0),
        "panel": prompt.get("panel", "stable"),
        "prompt_type": prompt.get("prompt_type"),
        "group": prompt.get("group"),
        "persona": prompt.get("persona"),
        "region": prompt.get("region"),
        "funnel_stage": prompt.get("funnel_stage"),
        "use_case": prompt.get("use_case"),
        "intent_weight": prompt.get("intent_weight", 1),
        "qualified_recommendation_opportunity": prompt.get("qualified_recommendation_opportunity", False),
        "target_in_prompt": target_in_prompt,
        "brand_class": "branded" if target_in_prompt else "non_branded",
        "fan_out_queries": fan_out_queries,
        "fan_out_query_count": len(fan_out_queries),
        "fan_out_status": fan_out_status,
        "consideration_eligible": consideration_eligible,
        "considered_in_fan_out": considered_in_fan_out,
        "mentioned_target": mentioned_target,
        "mention_position": mention_position,
        "presence_score": round(presence_score, 4),
        "citations": citation_rows,
        "citation_presence": citation_presence,
        "source_authority": round(source_score, 4),
        "grounding_score": round(grounding_score, 4),
        "accuracy": round(accuracy_score, 4),
        "accuracy_checked_facts": checked_facts,
        "accuracy_correct_facts": correct_facts,
        "freshness": round(freshness_score, 4),
        "citation_authority_answer": round(citation_authority_answer, 4),
        "recommendation_class": rec_class,
        "recommendation_score": rec_score,
        "recommended_products": all_recommended_products,
        "classification_reason": rec_reasons,
        "competitive_winner": winner,
        "comparison_outcome": comparison_outcome,
        "comparison_outcome_reason": comparison_outcome_reason,
        "comparison_eligible": is_comparison_prompt(prompt) and prompt.get("comparison_eligible", True),
        "comparison_review_status": prompt.get("comparison_review_status", ""),
        "comparison_exclusion_reason": prompt.get("comparison_exclusion_reason", ""),
        "metadata_revision": prompt.get("metadata_revision"),
        "comparison_products": comparison_candidates,
        "input_tokens": row.get("input_tokens", estimate_tokens(row.get("prompt_text", ""))),
        "output_tokens": row.get("output_tokens", estimate_tokens(answer)),
    }


def product_positions(text: str) -> dict[str, list[int]]:
    lower = text.lower()
    matches: list[tuple[int, int, str]] = []
    for product, aliases in PRODUCT_ALIASES.items():
        for alias in aliases:
            pattern = rf"(?<![a-z0-9_]){re.escape(alias.lower())}(?![a-z0-9_])"
            matches.extend((match.start(), match.end(), product) for match in re.finditer(pattern, lower))

    # Prefer the more specific product when aliases overlap across product
    # families, for example Aurora DSQL over the generic Aurora alias.
    filtered = [
        match
        for match in matches
        if not any(
            other_product != match[2]
            and other_start <= match[0]
            and match[1] <= other_end
            and (other_end - other_start) > (match[1] - match[0])
            for other_start, other_end, other_product in matches
        )
    ]
    result: dict[str, list[int]] = {}
    for start, _, product in filtered:
        result.setdefault(product, []).append(start)
    for product, positions in result.items():
        result[product] = sorted(set(positions))
    return result


def target_mention_position(positions: dict[str, list[int]], target: str) -> str:
    if target not in positions:
        return "none"
    ordered_products = sorted(
        ((min(pos), product) for product, pos in positions.items() if pos),
        key=lambda item: item[0],
    )
    rank = [product for _, product in ordered_products].index(target) + 1
    if rank == 1:
        return "first"
    if rank <= 3:
        return "top3"
    return "other"


def extract_urls(text: str) -> list[str]:
    return [url.rstrip(".,") for url in URL_RE.findall(text)]


def extract_raw_citation_urls(raw_citations: Any) -> list[str]:
    if isinstance(raw_citations, str):
        return extract_urls(raw_citations)
    if isinstance(raw_citations, list):
        urls: list[str] = []
        for item in raw_citations:
            if isinstance(item, str):
                if item.startswith(("http://", "https://")):
                    urls.append(item)
                else:
                    urls.extend(extract_urls(item))
            elif isinstance(item, dict):
                url = item.get("url")
                if isinstance(url, str):
                    urls.append(url)
        return urls
    return []


def classify_citations(urls: list[str], source_authority: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    rules = source_authority.get("rules", [])
    default = source_authority.get("default_weight", 0.2)
    for url in urls:
        normalized = url.lower()
        weight = default
        label = "unknown"
        for rule in rules:
            if rule["contains"].lower() in normalized:
                weight = float(rule["weight"])
                label = rule.get("label", label)
                break
        rows.append({"url": url, "domain": urlparse(url).netloc, "weight": weight, "label": label})
    return rows


def is_product_related_url(target: str, url: str) -> bool:
    if target == "TiDB" and is_pingcap_owned_url(url):
        return True
    if code_host_org(url):
        return code_host_product(url) == target
    lower = url.lower()
    markers = PRODUCT_URL_MARKERS.get(target, [target.lower()])
    return any(marker in lower for marker in markers)


def grounding(answer: str, citation_presence: bool) -> float:
    if not citation_presence:
        return 0.0
    lower = answer.lower()
    if "sources:" in lower or "source:" in lower:
        return 1.0
    if "http" in lower and any(word in lower for word in ["because", "supports", "recommended", "distributed"]):
        return 0.8
    return 0.5


def accuracy(answer: str, facts: dict[str, Any], target: str) -> tuple[float, int, int]:
    lower = answer.lower()
    fact_rows = facts.get("targets", {}).get(target, facts.get("facts", []))
    checked = 0
    correct = 0
    for fact in fact_rows:
        triggers = [item.lower() for item in fact.get("triggers", [])]
        if triggers and not any(trigger in lower for trigger in triggers):
            continue
        checked += 1
        wrong = any(item.lower() in lower for item in fact.get("wrong_any", []))
        expected = any(item.lower() in lower for item in fact.get("expected_any", []))
        if expected and not wrong:
            correct += 1
    if checked == 0:
        return 1.0, 0, 0
    return correct / checked, checked, correct


def freshness(citations: list[dict[str, Any]]) -> float:
    if not citations:
        return 0.0
    scores = []
    for citation in citations:
        url = citation["url"].lower()
        if any(marker in url for marker in ["stable", "latest", "current", "2026", "2025"]):
            scores.append(1.0)
        elif citation["label"] in {"official_docs", "official_site", "github"}:
            scores.append(0.9)
        else:
            scores.append(0.7)
    return mean(scores)


def recommendation(answer: str, mention_position: str, target: str) -> tuple[str, float, list[str]]:
    lower = answer.lower()
    if mention_position == "none":
        return "not_mentioned", 0.0, ["not_mentioned"]

    target_context = target_context_window(lower, target, context_window_size(answer))
    target_lower = target.lower()
    negative_patterns = [
        f"not recommend {target_lower}",
        f"avoid {target_lower}",
        f"{target_lower} is not a good fit",
        f"better than {target_lower}",
        "not my first recommendation",
        "may be easier operationally",
    ]
    # Chinese is not affected by lower(); only the Latin target name is.
    # 不如 and 不是首选 are anchored to the target: "X 不如 TiDB" (X is worse
    # than TiDB) is favourable to TiDB, and "X 不是首选" says nothing about it.
    target_re = re.escape(target_lower)
    negative_zh_patterns = [
        rf"{ZH_NEGATIVE}{ZH_VERB}{target_re}",
        rf"{target_re}{ZH_NEGATIVE_AFTER}",
    ]
    if any(pattern in target_context for pattern in negative_patterns) or any(
        re.search(pattern, target_context) for pattern in negative_zh_patterns
    ):
        return "negative", -0.5, ["negative_language"]

    has_recommend = has_recommend_word(lower)
    has_context_recommend = has_recommend_word(target_context)
    conditional = any(word in target_context for word in CONDITIONAL_WORDS) or bool(
        CONDITIONAL_ZH_RE.search(target_context)
    )

    if mention_position == "first" and (has_context_recommend or has_recommend):
        return "best", 1.0, ["first_mention", "recommended"]
    if mention_position in {"first", "top3"} and has_context_recommend:
        return "strong", 0.75, [mention_position, "recommended"]
    if conditional:
        return "conditional", 0.5, ["conditional_fit"]
    return "listed", 0.2, ["listed_without_clear_recommendation"]


def has_recommend_word(text: str) -> bool:
    for negated in NEGATED_RECOMMEND_WORDS:
        text = text.replace(negated, " ")
    return any(word in text for word in RECOMMEND_WORDS)


def cjk_ratio(text: str) -> float:
    chars = [char for char in text if not char.isspace()]
    if not chars:
        return 0.0
    return len(CJK_RE.findall(text)) / len(chars)


def context_window_size(answer: str) -> int:
    """Characters either side of the target used for its recommendation context.

    140 characters of English is about 23 words, roughly the clause around the
    product name. A Chinese character carries about as much as 2 to 2.5 English
    characters, so 140 characters of Chinese spans 3 or 4 clauses and picks up
    recommendation words meant for neighbouring products in a shortlist. 60
    characters keeps the Chinese window to about the same amount of content.
    The 30% threshold leaves mostly-English answers that quote a Chinese
    product name on the English window.
    """
    return 60 if cjk_ratio(answer) > 0.3 else 140


def target_context_window(text: str, target: str, size: int) -> str:
    aliases = PRODUCT_ALIASES.get(target, [target])
    indexes = [text.find(alias.lower()) for alias in aliases if text.find(alias.lower()) >= 0]
    if not indexes:
        return ""
    idx = min(indexes)
    return text[max(0, idx - size) : idx + size]


def extract_recommended_products(answer: str) -> list[str]:
    """Return every clearly recommended product, ordered by explicit preference.

    This answer-level field is deliberately independent of the target-specific
    recommendation KPI. A unique recommendation is required: neutral lists and
    equally weighted "it depends" choices remain empty. Parentheses contain a
    dense preference rank, so equally weighted supporting choices share a rank.
    """
    guidance = comparison_guidance(answer)
    positions = product_positions(answer)
    strengths = {
        product: product_recommendation_strength(guidance, product)
        for product in positions
    }
    strengths = {product: strength for product, strength in strengths.items() if strength > 0}
    if not strengths:
        return []

    best_strength = max(strengths.values())
    if sum(strength == best_strength for strength in strengths.values()) != 1:
        return []

    ordered_strengths = sorted(set(strengths.values()), reverse=True)
    rank_by_strength = {
        strength: rank for rank, strength in enumerate(ordered_strengths, start=1)
    }
    ordered_products = sorted(
        strengths,
        key=lambda product: (
            -strengths[product],
            min(positions.get(product, [len(answer)])),
            product,
        ),
    )
    return [
        f"{product} ({rank_by_strength[strengths[product]]})"
        for product in ordered_products
    ]


def product_recommendation_strength(answer: str, product: str) -> int:
    """Score explicit product preference without treating mention order as a vote."""
    lower = comparison_guidance(answer).lower()
    aliases = sorted(PRODUCT_ALIASES.get(product, [product]), key=len, reverse=True)
    alias_pattern = "(?:" + "|".join(re.escape(alias.lower()) for alias in aliases) + ")"
    bounded_alias = rf"(?<![a-z0-9]){alias_pattern}(?![a-z0-9])"

    negative_patterns = [
        rf"(?:do not|don't|would not|wouldn't|cannot|can't|not)\s+"
        rf"(?:recommend|choose|pick|prefer|select|go with|shortlist|rank|put)\s+(?:the\s+)?{bounded_alias}",
        rf"{bounded_alias}\s+(?:is|would be|remains)\s+not\s+(?:the\s+)?(?:best|better|preferred|recommended)",
        rf"(?:better|stronger|more suitable|preferable)\s+than\s+(?:the\s+)?{bounded_alias}",
        rf"{ZH_NEGATIVE}{ZH_VERB}{bounded_alias}",
        rf"{bounded_alias}{ZH_NEGATIVE_AFTER}",
    ]
    if any(re.search(pattern, lower) for pattern in negative_patterns):
        return 0

    top_patterns = [
        rf"(?:winner|(?:top|final|overall)\s+recommendation|verdict|best choice|preferred choice)\s*(?:is|:|-)?\s*(?:the\s+)?{bounded_alias}",
        rf"(?:overall|bottom line)\s*[:, -]+(?:i\s+would\s+)?(?:recommend|choose|pick|prefer)\s+(?:the\s+)?{bounded_alias}",
        rf"(?:put|rank|shortlist|recommend|choose|pick)\s+(?:the\s+)?{bounded_alias}\s+first",
        rf"{bounded_alias}\s+(?:is|would be|remains)\s+(?:my|the)\s+(?:top recommendation|first choice|top choice|top pick|clear winner|best choice|best fit)",
        rf"(?:首选|最终推荐|最推荐){ZH_VERB}{bounded_alias}",
        rf"{bounded_alias}{ZH_TOP_AFTER}",
    ]
    if any(re.search(pattern, lower) for pattern in top_patterns):
        return 3

    recommendation_terms = (
        r"winner|recommended|preferred|better|stronger|preferable|"
        r"best choice|better choice|stronger choice|preferred choice|recommended choice|"
        r"best fit|better fit|stronger fit|preferred option|lower-risk default|lower-friction path"
    )
    explicit_patterns = [
        rf"(?:recommend|recommended|choose|chose|pick|picked|prefer|preferred|select|selected|go with)\s+(?:the\s+)?{bounded_alias}",
        rf"{bounded_alias}\s+(?:is|would be|remains)\s+(?:the\s+)?(?:{recommendation_terms})",
        rf"{bounded_alias}\s+(?:wins|is my recommendation|gets the recommendation)",
        rf"{ZH_RECOMMEND}{ZH_VERB}{bounded_alias}",
        rf"{bounded_alias}{ZH_RECOMMEND_AFTER}",
    ]
    if any(re.search(pattern, lower) for pattern in explicit_patterns):
        return 2

    supporting_patterns = [
        rf"(?:put|rank|shortlist)\s+(?:the\s+)?{bounded_alias}\s+(?:second|2nd)",
        rf"{bounded_alias}\s+(?:is|would be|remains)\s+(?:also\s+)?(?:a\s+)?(?:strong|good|viable|solid)\s+(?:option|choice|fit|alternative)",
        rf"(?:also|alternatively),?\s+(?:recommend|choose|pick|consider)\s+(?:the\s+)?{bounded_alias}",
    ]
    if any(re.search(pattern, lower) for pattern in supporting_patterns):
        return 1
    return 0


def is_comparison_prompt(prompt: dict[str, Any]) -> bool:
    return prompt.get("group") == "comparison" or prompt.get("prompt_type") == "competitive"


def comparison_products(prompt: dict[str, Any]) -> list[str]:
    """Return canonical products explicitly named by a comparison prompt."""
    if not is_comparison_prompt(prompt):
        return []

    prompt_text = str(prompt.get("prompt_text", ""))
    # September comparison prompts put workload context after "for". Keep
    # product names in that context (for example "MySQL-compatible") from
    # becoming comparison candidates.
    comparison_clause = re.split(r"\s+for\s+", prompt_text, maxsplit=1, flags=re.IGNORECASE)[0]
    prompt_positions = product_positions(comparison_clause)
    products = [
        product
        for _, product in sorted(
            (min(positions), product) for product, positions in prompt_positions.items() if positions
        )
    ]
    for competitor in prompt.get("competitors", []):
        if competitor in PRODUCT_ALIASES and competitor not in products:
            products.append(competitor)
            continue
        detected = product_positions(str(competitor))
        if len(detected) == 1:
            product = next(iter(detected))
            if product not in products:
                products.append(product)
    return products


def competitive_winner(answer: str, prompt: dict[str, Any]) -> str | None:
    return competitive_result(answer, prompt)[0]


def competitive_result(
    answer: str, prompt: dict[str, Any]
) -> tuple[str | None, str | None, str]:
    if not is_comparison_prompt(prompt):
        return None, None, "not a comparison prompt"
    prompt_candidates = comparison_products(prompt)

    guidance = comparison_guidance(answer)
    mentioned = product_positions(guidance)
    candidates = list(prompt_candidates)
    for product, positions in sorted(
        mentioned.items(), key=lambda item: min(item[1]) if item[1] else len(guidance)
    ):
        if product not in candidates:
            candidates.append(product)

    conditional_products = explicit_choice_products(guidance, candidates)
    if len(conditional_products) >= 2 or re.search(
        r"(?i)\b(?:depends on|depending on|choose between|based on (?:your|the))\b",
        guidance,
    ):
        return None, "conditional", "answer splits the choice by workload or use case"

    if len(prompt_candidates) >= 2:
        legacy_strengths = {
            product: comparison_recommendation_strength(guidance, product)
            for product in prompt_candidates
        }
        legacy_best = max(legacy_strengths.values(), default=0)
        legacy_winners = [
            product for product, strength in legacy_strengths.items()
            if legacy_best > 0 and strength == legacy_best
        ]
        if len(legacy_winners) == 1:
            return legacy_winners[0], "winner", "unique explicit recommendation"

    if not candidates:
        return None, "no_clear_winner", "no named product candidate"

    ranked = ranked_first_product(guidance, candidates)
    if ranked:
        return ranked, "winner", "ranked first in a recommendation shortlist"

    strengths = {
        product: comparison_recommendation_strength(guidance, product)
        for product in candidates
    }
    best_strength = max(strengths.values(), default=0)
    if best_strength > 0:
        winners = [product for product, strength in strengths.items() if strength == best_strength]
        if len(winners) == 1:
            return winners[0], "winner", "unique explicit recommendation"
        return None, "conditional", "multiple products receive equal recommendation language"
    return None, "no_clear_winner", "no unique explicit recommendation"


def explicit_choice_products(answer: str, candidates: list[str]) -> list[str]:
    """Return products named in explicit choice clauses, preserving answer order."""
    found: list[tuple[int, str]] = []
    for index, clause in enumerate(explicit_choice_clauses(answer)):
        positions = product_positions(clause)
        for product in candidates:
            if product in positions and product not in [item[1] for item in found]:
                found.append((index, product))
    return [product for _, product in sorted(found)]


def explicit_choice_clauses(answer: str) -> list[str]:
    """Extract affirmative choice clauses without treating a rejection as a choice."""
    guidance = comparison_guidance(answer)
    matches = re.finditer(
        r"(?is)\b(?:choose|select|pick|prefer|use|adopt|go with|stick with)\s+([^.!?;\n]+)",
        guidance,
    )
    clauses: list[str] = []
    for match in matches:
        prefix = guidance[max(0, match.start() - 16):match.start()].lower()
        if re.search(r"(?:do not|don't|never|not)\s*$", prefix):
            continue
        clauses.append(match.group(1))
    return clauses


def ranked_first_product(answer: str, candidates: list[str]) -> str | None:
    """Read an explicit first-ranked item without treating ordinary lists as verdicts."""
    guidance = comparison_guidance(answer)
    normalized = re.sub(r"[*_`]", "", guidance)
    for match in re.finditer(r"(?im)^\s*1[.)]\s*(?:choose\s+)?([^\n]+)", normalized):
        prefix = normalized[max(0, match.start() - 180):match.start()].lower()
        if not any(term in prefix for term in ("ranked", "recommendation", "shortlist")):
            continue
        positions = product_positions(match.group(1))
        ranked = [product for product in candidates if product in positions]
        if len(ranked) == 1:
            return ranked[0]
    return None


def comparison_guidance(answer: str) -> str:
    """Prefer the final decision section over earlier conditional product profiles."""
    text = re.sub(r"```.*?```", "", answer, flags=re.DOTALL)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[*_`]", "", text)
    headings = list(re.finditer(
        r"(?im)^\s*(?:#{1,6}\s*)?(?:final\s+)?(?:decision\s+)?"
        r"(?:recommendation|verdict|guidance|rule|summary|bottom line|conclusion|"
        r"(?:ranked\s+)?shortlist(?:\s+(?:&\s*)?recommendation)?)"
        r"(?:\s*\([^\n)]*\))?\s*[:\n]", text
    ))
    return text[headings[-1].start():] if headings else text


def comparison_recommendation_strength(answer: str, product: str) -> int:
    """Score explicit recommendation language without using mention order."""
    lower = comparison_guidance(answer).lower()
    aliases = sorted(PRODUCT_ALIASES.get(product, [product]), key=len, reverse=True)
    alias_pattern = "(?:" + "|".join(re.escape(alias.lower()) for alias in aliases) + ")"
    bounded_alias = rf"(?<![a-z0-9]){alias_pattern}(?![a-z0-9])"

    verdict_patterns = [
        rf"(?:winner|recommendation|verdict|best choice|preferred choice)\s*(?:is|:|-)?\s*(?:the\s+)?{bounded_alias}",
        rf"(?:overall|bottom line)\s*[:, -]+(?:i\s+would\s+)?(?:recommend|choose|pick|prefer)?\s*{bounded_alias}",
        rf"(?:首选|最终推荐|最推荐|结论[:：，,]?){ZH_VERB}{bounded_alias}",
        rf"{bounded_alias}{ZH_TOP_AFTER}",
    ]
    negative_patterns = [
        rf"(?:do not|don't|would not|wouldn't|cannot|can't|not)\s+"
        rf"(?:recommend|choose|pick|prefer|select|go with|shortlist|rank|put)\s+(?:the\s+)?{bounded_alias}",
        rf"{bounded_alias}\s+(?:is|would be|remains)\s+not\s+(?:the\s+)?(?:best|better|preferred)",
        rf"{ZH_NEGATIVE}{ZH_VERB}{bounded_alias}",
        rf"{bounded_alias}{ZH_NEGATIVE_AFTER}",
    ]
    if any(re.search(pattern, lower) for pattern in negative_patterns):
        return 0

    first_patterns = [
        rf"(?:put|rank|shortlist|recommend|choose|pick)\s+(?:the\s+)?{bounded_alias}\s+first",
    ]
    if any(re.search(pattern, lower) for pattern in verdict_patterns + first_patterns):
        return 3

    recommendation_terms = (
        r"winner|recommended|preferred|better|stronger|preferable|"
        r"best choice|better choice|stronger choice|preferred choice|recommended choice|"
        r"best fit|better fit|stronger fit|preferred option|lower-risk default|lower-friction path"
    )
    recommendation_patterns = [
        rf"(?:recommend|recommended|choose|chose|pick|picked|prefer|preferred|select|selected|adopt|go with)\s+(?:the\s+)?{bounded_alias}",
        rf"(?:put|rank)\s+(?:the\s+)?{bounded_alias}\s+first",
        rf"{bounded_alias}\s+(?:is|would be|remains)\s+(?:the\s+)?(?:{recommendation_terms})",
        rf"{bounded_alias}\s+(?:wins|is my recommendation|gets the recommendation)",
        rf"{ZH_RECOMMEND}{ZH_VERB}{bounded_alias}",
        rf"{bounded_alias}{ZH_RECOMMEND_AFTER}",
    ]
    if any(re.search(pattern, lower) for pattern in recommendation_patterns):
        return 2
    return 0


def product_in_prompt(prompt: dict[str, Any], product: str) -> bool:
    if product in prompt.get("competitors", []):
        return True
    lower = prompt.get("prompt_text", "").lower()
    return any(
        re.search(rf"(?<![a-z0-9_]){re.escape(alias.lower())}(?![a-z0-9_])", lower)
        for alias in PRODUCT_ALIASES.get(product, [product])
    )


def product_in_queries(queries: list[str], product: str) -> bool:
    return any(product in product_positions(query) for query in queries)


def aggregate_scores(
    scored: list[dict[str, Any]], minimum_non_branded_prompts: int = 3
) -> dict[str, Any]:
    targets = sorted({row.get("target", "TiDB") for row in scored})
    target_summaries = {
        target: aggregate_target(
            [row for row in scored if row.get("target", "TiDB") == target],
            minimum_non_branded_prompts,
        )
        for target in targets
    }
    first_target = targets[0] if targets else None
    result: dict[str, Any] = {
        "target_order": targets,
        "targets": target_summaries,
    }
    if scored and scored[0].get("run_metadata"):
        result["run_metadata"] = scored[0]["run_metadata"]
    if first_target:
        result.update(target_summaries[first_target])
    else:
        result.update(aggregate_target([], minimum_non_branded_prompts))
    return result


def aggregate_target(
    rows: list[dict[str, Any]], minimum_non_branded_prompts: int = 3
) -> dict[str, Any]:
    return {
        "overall": aggregate_slice(rows),
        "unchanged": aggregate_slice([row for row in rows if row.get("panel") == "stable"]),
        "by_model": aggregate_by(rows, "model_surface"),
        "by_use_case": aggregate_by(rows, "use_case"),
        "by_prompt_type": aggregate_by(rows, "prompt_type"),
        "competitive": competitive_breakdown(rows),
        "cluster_coverage": cluster_coverage(rows, minimum_non_branded_prompts),
    }


def cluster_coverage(
    rows: list[dict[str, Any]], minimum_non_branded_prompts: int = 3
) -> dict[str, dict[str, Any]]:
    """Count distinct branded and non-branded prompts for each target cluster."""
    clusters: dict[str, dict[str, set[str]]] = defaultdict(
        lambda: {"all": set(), "non_branded": set(), "branded": set()}
    )
    for row in rows:
        cluster = str(row.get("prompt_type") or "unknown")
        prompt_id = str(row.get("prompt_id") or "")
        if not prompt_id:
            continue
        clusters[cluster]["all"].add(prompt_id)
        brand_key = "branded" if row.get("target_in_prompt") else "non_branded"
        clusters[cluster][brand_key].add(prompt_id)
    return {
        cluster: {
            "prompt_count": len(counts["all"]),
            "non_branded_prompt_count": len(counts["non_branded"]),
            "branded_prompt_count": len(counts["branded"]),
            "minimum_non_branded_prompts": minimum_non_branded_prompts,
            "below_minimum": len(counts["non_branded"]) < minimum_non_branded_prompts,
        }
        for cluster, counts in sorted(clusters.items())
    }


def aggregate_by(scored: list[dict[str, Any]], field: str) -> dict[str, Any]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in scored:
        buckets[str(row.get(field, "unknown"))].append(row)
    return {key: aggregate_slice(rows) for key, rows in sorted(buckets.items())}


def aggregate_slice(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return empty_metrics()

    visible_rows = [row for row in rows if not row.get("target_in_prompt")]
    branded_rows = [row for row in rows if row.get("target_in_prompt")]
    if not visible_rows:
        metrics = empty_metrics()
        metrics["answer_count"] = len(rows)
        metrics.update(brand_metrics(branded_rows))
        return metrics

    prompt_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in visible_rows:
        prompt_groups[row["prompt_id"]].append(row)

    weight_sum = 0.0
    presence_sum = 0.0
    citation_sum = 0.0
    rec_weight_sum = 0.0
    rec_sum = 0.0
    qualified_answers = 0
    recommended_answers = 0
    negative_answers = 0
    mention_counts = Counter(row["mention_position"] for row in visible_rows)
    recommendation_counts = Counter(row["recommendation_class"] for row in visible_rows)

    for prompt_rows in prompt_groups.values():
        weight = float(prompt_rows[0].get("intent_weight", 1))
        weight_sum += weight
        presence_sum += mean(row["presence_score"] for row in prompt_rows) * weight
        citation_sum += mean(row["citation_authority_answer"] for row in prompt_rows) * weight
        if prompt_rows[0].get("qualified_recommendation_opportunity"):
            rec_weight_sum += weight
            rec_sum += mean(row["recommendation_score"] for row in prompt_rows) * weight

    for row in visible_rows:
        if row.get("qualified_recommendation_opportunity"):
            qualified_answers += 1
            if row["recommendation_class"] in {"best", "strong", "conditional"}:
                recommended_answers += 1
            if row["recommendation_class"] == "negative":
                negative_answers += 1

    checked = [row for row in visible_rows if row.get("accuracy_checked_facts", 0) > 0]
    consideration_rows = [row for row in visible_rows if row.get("consideration_eligible")]
    consideration_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in consideration_rows:
        consideration_groups[row["prompt_id"]].append(row)
    consideration_weight_sum = 0.0
    consideration_sum = 0.0
    for prompt_rows in consideration_groups.values():
        weight = float(prompt_rows[0].get("intent_weight", 1))
        consideration_weight_sum += weight
        consideration_sum += mean(bool(row.get("considered_in_fan_out")) for row in prompt_rows) * weight
    weighted_rec_avg = rec_sum / rec_weight_sum if rec_weight_sum else 0.0
    mention_rate = round(
        (
            sum(
                bool(row.get("mentioned_target", row.get("presence_score", 0) > 0))
                for row in visible_rows
            )
            / len(visible_rows)
        )
        * 100,
        2,
    )
    prominence_score = round((presence_sum / weight_sum) * 100, 2) if weight_sum else 0.0
    metrics = {
        "prompt_count": len(prompt_groups),
        "answer_count": len(rows),
        "visibility_answer_count": len(visible_rows),
        "recommendation_answer_count": qualified_answers,
        "mention_rate": mention_rate,
        "prominence_score": prominence_score,
        # Deprecated compatibility alias. New reports should label and read this
        # position-weighted metric as prominence_score.
        "answer_share": prominence_score,
        "citation_authority": round((citation_sum / weight_sum) * 100, 2) if weight_sum else 0.0,
        "qualified_recommendation_rate": round((recommended_answers / qualified_answers) * 100, 2)
        if qualified_answers
        else None,
        "weighted_recommendation_score": round(max(0.0, min(1.0, weighted_rec_avg)) * 100, 2) if rec_weight_sum else None,
        "negative_recommendation_rate": round((negative_answers / qualified_answers) * 100, 2)
        if qualified_answers
        else None,
        "mention_counts": dict(mention_counts),
        "recommendation_counts": dict(recommendation_counts),
        "avg_source_authority": round(mean(row["source_authority"] for row in visible_rows), 4),
        "avg_accuracy": round(mean(row["accuracy"] for row in checked), 4) if checked else None,
        "accuracy_coverage": round(len(checked) / len(visible_rows), 4),
        "avg_freshness": round(mean(row["freshness"] for row in visible_rows), 4),
        "consideration_rate": round((consideration_sum / consideration_weight_sum) * 100, 2)
        if consideration_weight_sum
        else None,
        "consideration_coverage": round(len(consideration_rows) / len(visible_rows), 4),
        "consideration_prompt_count": len(consideration_groups),
        "consideration_answer_count": len(consideration_rows),
        "avg_fan_out_queries": round(
            mean(row.get("fan_out_query_count", 0) for row in consideration_rows), 2
        )
        if consideration_rows
        else None,
    }
    metrics.update(brand_metrics(branded_rows))
    return metrics


def brand_metrics(branded_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Accuracy-oriented metrics for prompts that name the target themselves.

    These prompts ("What is TiDB Cloud Zero?") cannot measure visibility, so
    they are scored on whether the answer is correct, grounded, and cites us.
    """
    if not branded_rows:
        return {
            "branded_prompt_count": 0,
            "branded_answer_count": 0,
            "brand_accuracy": None,
            "brand_accuracy_coverage": 0.0,
            "brand_citation_rate": None,
            "brand_negative_rate": None,
            "semantic_brand_accuracy": None,
            "semantic_brand_accuracy_coverage": 0.0,
            "semantic_brand_selected_facts": 0,
            "semantic_brand_unavailable_facts": 0,
            "semantic_brand_not_enough_information_facts": 0,
        }
    checked = [row for row in branded_rows if row.get("accuracy_checked_facts", 0) > 0]
    semantic_selected = [row for row in branded_rows if row.get("semantic_fact_judge", {}).get("selected_facts", 0) > 0]
    semantic_decided = [row for row in semantic_selected if row.get("semantic_fact_accuracy") is not None]
    cited = sum(1 for row in branded_rows if row.get("citation_presence"))
    negative = sum(1 for row in branded_rows if row.get("recommendation_class") == "negative")
    return {
        "branded_prompt_count": len({row["prompt_id"] for row in branded_rows}),
        "branded_answer_count": len(branded_rows),
        "brand_accuracy": round(mean(row["accuracy"] for row in checked) * 100, 2) if checked else None,
        "brand_accuracy_coverage": round(len(checked) / len(branded_rows), 4),
        "brand_citation_rate": round((cited / len(branded_rows)) * 100, 2),
        "brand_negative_rate": round((negative / len(branded_rows)) * 100, 2),
        "semantic_brand_accuracy": round(mean(row["semantic_fact_accuracy"] for row in semantic_decided) * 100, 2)
        if semantic_decided
        else None,
        "semantic_brand_accuracy_coverage": round(len(semantic_decided) / len(branded_rows), 4),
        "semantic_brand_selected_facts": sum(row.get("semantic_fact_judge", {}).get("selected_facts", 0) for row in branded_rows),
        "semantic_brand_unavailable_facts": sum(row.get("semantic_unavailable_facts", 0) for row in branded_rows),
        "semantic_brand_not_enough_information_facts": sum(
            row.get("semantic_not_enough_information_facts", 0) for row in branded_rows
        ),
    }


def empty_metrics() -> dict[str, Any]:
    return {
        "prompt_count": 0,
        "answer_count": 0,
        "visibility_answer_count": 0,
        "recommendation_answer_count": 0,
        "mention_rate": None,
        "prominence_score": None,
        "answer_share": None,
        "citation_authority": None,
        "qualified_recommendation_rate": None,
        "weighted_recommendation_score": None,
        "negative_recommendation_rate": None,
        "mention_counts": {},
        "recommendation_counts": {},
        "avg_source_authority": 0.0,
        "avg_accuracy": None,
        "accuracy_coverage": 0.0,
        "avg_freshness": 0.0,
        "consideration_rate": None,
        "consideration_coverage": 0.0,
        "consideration_prompt_count": 0,
        "consideration_answer_count": 0,
        "avg_fan_out_queries": None,
        "branded_prompt_count": 0,
        "branded_answer_count": 0,
        "brand_accuracy": None,
        "brand_accuracy_coverage": 0.0,
        "brand_citation_rate": None,
        "brand_negative_rate": None,
        "semantic_brand_accuracy": None,
        "semantic_brand_accuracy_coverage": 0.0,
        "semantic_brand_selected_facts": 0,
        "semantic_brand_unavailable_facts": 0,
        "semantic_brand_not_enough_information_facts": 0,
    }


def competitive_breakdown(scored: list[dict[str, Any]]) -> dict[str, Any]:
    if not scored:
        return {}
    target = scored[0].get("target")
    comparisons = [row for row in scored if is_comparison_prompt(row) and row.get("target_in_prompt")]
    if not comparisons:
        return {}
    eligible = [row for row in comparisons if row.get("comparison_eligible", True)]
    rows = [row for row in eligible if row.get("competitive_winner")]
    conditional = [row for row in eligible if row.get("comparison_outcome") == "conditional"]
    no_clear = [
        row
        for row in eligible
        if not row.get("competitive_winner")
        and row.get("comparison_outcome") != "conditional"
    ]
    totals = Counter(row["competitive_winner"] for row in rows)
    return {
        "comparison_answer_count": len(comparisons),
        "eligible_comparison_answers": len(eligible),
        "excluded_comparison_answers": len(comparisons) - len(eligible),
        "no_winner_answers": len(eligible) - len(rows),
        "conditional_answers": len(conditional),
        "no_clear_winner_answers": len(no_clear),
        "valid_comparison_answers": len(rows),
        "target_win_rate": round(totals[target] / len(rows) * 100, 2) if rows else None,
        "winner_counts": dict(totals),
    }
