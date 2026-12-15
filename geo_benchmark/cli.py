from __future__ import annotations

from .prompt_metadata import apply_metadata_overrides
from .semantic_coverage import export_fields as semantic_export_fields

import argparse
import datetime as dt
import os
import re
import sys
import uuid
from pathlib import Path
from typing import Any

from .costs import FIXED_WEB_SEARCH_PROVIDERS, estimate_actual_cost, estimate_planned_cost
from .defaults import DEFAULT_FACTS, DEFAULT_MODELS, DEFAULT_PRICING, DEFAULT_SOURCE_AUTHORITY, DEFAULT_TARGETS
from .fact_judge import (
    CoverageValidationError,
    JudgeSettings,
    SemanticFactJudge,
    prepare_fact_coverage,
    validate_fact_coverage,
)
from .io_utils import canonical_data_root, ensure_dir, file_hash, previous_month, read_json, read_jsonl, stable_hash, write_json, write_jsonl
from .providers import ProviderError, provider_for, run_with_retries
from .prompt_research import PromptResearchError, ResearchSettings, run_prompt_research
from .reports import write_reports, fmt_optional, format_cost
from .scoring import aggregate_scores, score_answers
from .seed import generate_seed_prompts


def main(argv: list[str] | None = None) -> int:
    load_env_files([PROJECT_ROOT])
    parser = argparse.ArgumentParser(prog="geo-bench", description="Run a GEO benchmark suite.")
    parser.add_argument("--data-dir", default="geo-benchmark", help="Benchmark data directory.")
    sub = parser.add_subparsers(dest="command", required=True)

    prepare_p = sub.add_parser("prepare", help="Prepare config and prompt set.")
    prepare_p.add_argument("--month", required=True)
    prepare_p.add_argument("--prompts", type=int, default=120)
    prepare_p.add_argument("--update-ratio", type=float, default=0.3)
    prepare_p.add_argument("--force", action="store_true")

    run_p = sub.add_parser("run", help="One-command prepare, collect, score, report.")
    run_p.add_argument("--month", required=True)
    run_p.add_argument("--providers", default="mock")
    run_p.add_argument("--targets", default=None)
    run_p.add_argument("--runs", type=int, default=1)
    run_p.add_argument("--prompts", type=int, default=120)
    run_p.add_argument("--update-ratio", type=float, default=0.3)
    run_p.add_argument("--assumed-output-tokens", type=int, default=None)
    run_p.add_argument("--retries", type=int, default=1)
    run_p.add_argument("--web-search", choices=["off", "on"], default=None, help="Enable provider web search in low mode where supported. " + WEB_SEARCH_DEFAULT_HELP)
    run_p.add_argument("--force", action="store_true", help="Overwrite raw/scored/report outputs for the month.")
    run_p.add_argument("--no-fallback", action="store_true", help="Do not auto-retry failed answers with configured fallback models.")
    run_p.add_argument("--only-prompt-type", default=None, help="Only collect prompts of this prompt_type, preserving other raw answers.")
    run_p.add_argument("--only-prompt-ids", default=None, help="Comma-separated prompt_ids to collect, preserving other raw answers.")
    run_p.add_argument("--yes", "-y", action="store_true", help="Skip the pre-spend confirmation for paid providers (for non-interactive runs).")
    add_fact_judge_args(run_p)

    retry_p = sub.add_parser("retry-errors", help="Retry failed raw answers without rerunning successes.")
    retry_p.add_argument("--month", required=True)
    retry_p.add_argument("--provider", required=True)
    retry_p.add_argument("--model", default=None, help="Optional model override for the retry.")
    retry_p.add_argument("--max-output-tokens", type=int, default=None)
    retry_p.add_argument("--retries", type=int, default=1)
    retry_p.add_argument("--targets", default=None)
    retry_p.add_argument("--web-search", choices=["off", "on"], default=None, help=WEB_SEARCH_DEFAULT_HELP)
    add_fact_judge_args(retry_p)

    estimate_p = sub.add_parser("estimate-cost", help="Estimate planned cost without calling providers.")
    estimate_p.add_argument("--month", required=True)
    estimate_p.add_argument("--providers", default="openai,anthropic,gemini,perplexity")
    estimate_p.add_argument("--runs", type=int, default=3)
    estimate_p.add_argument("--prompts", type=int, default=120)
    estimate_p.add_argument("--assumed-output-tokens", type=int, default=None)
    estimate_p.add_argument("--web-search", choices=["off", "on"], default=None, help=WEB_SEARCH_DEFAULT_HELP)
    estimate_p.add_argument("--only-prompt-type", default=None)
    estimate_p.add_argument("--only-prompt-ids", default=None)

    score_p = sub.add_parser("score", help="Score existing raw answers.")
    score_p.add_argument("--month", required=True)
    score_p.add_argument("--targets", default=None)
    score_p.add_argument("--web-search", choices=["off", "on"], default=None, help=WEB_SEARCH_DEFAULT_HELP)
    add_fact_judge_args(score_p)

    report_p = sub.add_parser("report", help="Generate reports from scored answers.")
    report_p.add_argument("--month", required=True)

    compare_p = sub.add_parser("compare", help="Compare two monthly KPI summaries.")
    compare_p.add_argument("--from", "--from-month", dest="from_month", required=True)
    compare_p.add_argument("--to", "--to-month", dest="to_month", required=True)

    audit_p = sub.add_parser("audit-prompts", help="Audit prompt objectivity and brand mentions.")
    audit_p.add_argument("--month", required=True)

    validate_p = sub.add_parser("validate-prompts", help="Validate prompts and fail on benchmark policy violations.")
    validate_p.add_argument("--month", required=True)

    coverage_p = sub.add_parser("prepare-fact-coverage", help="Reuse approved mappings and flag new branded prompts for review.")
    coverage_p.add_argument("--month", required=True)
    coverage_p.add_argument("--from-month", default=None)

    coverage_validate_p = sub.add_parser("validate-fact-coverage", help="Require approved fact mappings for every branded prompt.")
    coverage_validate_p.add_argument("--month", required=True)

    research_p = sub.add_parser(
        "research-prompts",
        help="Combine internal, external, and model-observed signals into review-only prompt candidates.",
    )
    research_p.add_argument("--month", required=True)
    research_p.add_argument("--max-candidates", type=int, default=20)
    research_p.add_argument("--country", default="US", help="Semrush two-letter country code.")
    research_p.add_argument("--location-code", type=int, default=2840, help="DataForSEO location code (2840 is US).")
    research_p.add_argument("--language-code", default="en")
    research_p.add_argument("--workers", type=int, default=4)
    research_p.add_argument("--max-seeds", type=int, default=None, help="Optional canary limit for approved seed queries.")
    research_p.add_argument("--internal-signals", type=Path, default=None)
    research_p.add_argument("--seed-file", type=Path, default=None)
    research_p.add_argument("--refresh", action="store_true", help="Ignore cached external responses and make fresh paid calls.")
    research_p.add_argument("--offline", action="store_true", help="Use saved external responses only; make no paid calls.")
    research_p.add_argument("--skip-paa", action="store_true")
    research_p.add_argument("--skip-trends", action="store_true")
    research_p.add_argument("--skip-semrush", action="store_true")

    env_p = sub.add_parser("check-env", help="Check configured provider API keys without printing secrets.")
    env_p.add_argument("--providers", default="openai,anthropic,gemini,perplexity,deepseek")

    args = parser.parse_args(argv)
    root = Path(args.data_dir)

    if args.command == "prepare":
        prepare(root, args.month, args.prompts, args.update_ratio, args.force)
        return 0
    if args.command == "run":
        prepare(root, args.month, args.prompts, args.update_ratio, force=False)
        validate_prompts_or_exit(root, args.month)
        if args.fact_judge != "off":
            prepare_and_validate_fact_coverage(root, args.month)
        providers = split_csv(args.providers)
        args.web_search = resolve_web_search_mode(root, providers, args.web_search)
        prompt_ids = selected_prompt_ids(root, args.month, args.only_prompt_type, args.only_prompt_ids)
        planned = planned_cost(root, args.month, providers, args.runs, args.assumed_output_tokens, args.web_search, prompt_ids)
        confirm_live_run(root, providers, planned, args.yes)
        collect(root, args.month, providers, args.runs, args.retries, args.force, prompt_ids, args.web_search)
        if not args.no_fallback:
            for result in retry_configured_errors(root, args.month, providers, args.retries, args.web_search):
                if result["attempted"]:
                    print(
                        f"Auto fallback for {result['provider']} with {result['model']}: "
                        f"{result['succeeded']}/{result['attempted']} recovered, "
                        f"{result['failed']} still failed."
                    )
        scored, summary, cost = score_and_report(
            root,
            args.month,
            split_csv(args.targets) if args.targets else None,
            args.web_search,
            JudgeSettings(args.fact_judge, args.fact_judge_provider, args.fact_judge_model, args.fact_judge_retries),
            planned,
        )
        write_json(month_report_dir(root, args.month) / "planned_cost_summary.json", planned)
        print_run_summary(root, args.month, summary, cost, planned, len(scored))
        return 0
    if args.command == "retry-errors":
        args.web_search = resolve_web_search_mode(root, [args.provider], args.web_search)
        if args.fact_judge != "off":
            prepare_and_validate_fact_coverage(root, args.month)
        result = retry_errors(
            root,
            args.month,
            args.provider,
            args.model,
            args.max_output_tokens,
            args.retries,
            args.web_search,
        )
        scored, summary, cost = score_and_report(
            root,
            args.month,
            split_csv(args.targets) if args.targets else None,
            args.web_search,
            JudgeSettings(args.fact_judge, args.fact_judge_provider, args.fact_judge_model, args.fact_judge_retries),
        )
        print(
            f"Retried {result['attempted']} failed answers for {args.provider}: "
            f"{result['succeeded']} succeeded, {result['failed']} still failed."
        )
        if result["backup_path"]:
            print(f"Backup: {result['backup_path']}")
        print(f"Scored answers: {len(scored)}")
        print(f"Saved-answer cost estimate: {format_cost(cost.get('total_estimated_cost_usd'))}")
        print(f"Report: {month_report_dir(root, args.month) / 'llm-report.md'}")
        return 0
    if args.command == "estimate-cost":
        prepare(root, args.month, args.prompts, 0.3, force=False)
        prompt_ids = selected_prompt_ids(root, args.month, args.only_prompt_type, args.only_prompt_ids)
        args.web_search = resolve_web_search_mode(root, split_csv(args.providers), args.web_search)
        estimate = planned_cost(root, args.month, split_csv(args.providers), args.runs, args.assumed_output_tokens, args.web_search, prompt_ids)
        write_json(month_report_dir(root, args.month) / "planned_cost_summary.json", estimate)
        print_cost_estimate(estimate)
        return 0
    if args.command == "score":
        args.web_search = saved_web_search_mode(root, args.month, args.web_search)
        scored, summary, cost = score_and_report(
            root,
            args.month,
            split_csv(args.targets) if args.targets else None,
            args.web_search,
            JudgeSettings(args.fact_judge, args.fact_judge_provider, args.fact_judge_model, args.fact_judge_retries),
        )
        print(
            f"Scored {len(scored)} answers. Overall Mention Rate: {fmt_optional(summary['overall']['mention_rate'])}; "
            f"Prominence Score: {fmt_optional(summary['overall']['prominence_score'])}"
        )
        print(f"Saved-answer cost estimate: {format_cost(cost.get('total_estimated_cost_usd'))}")
        return 0
    if args.command == "report":
        scored_path = month_run_dir(root, args.month) / "scored_answers.jsonl"
        scored = read_jsonl(scored_path)
        target_config = read_json(root / "config" / "targets.json", default=DEFAULT_TARGETS)
        summary = aggregate_scores(
            scored,
            int(target_config.get("minimum_non_branded_prompts_per_cluster", 3)),
        )
        cost_path = month_report_dir(root, args.month) / "cost_summary.json"
        cost = read_json(cost_path, default={})
        raw = read_jsonl(month_run_dir(root, args.month) / "raw_answers.jsonl")
        if cost.get("web_search_mode"):
            raw = [row for row in raw if raw_web_search_mode(row) == cost["web_search_mode"]]
        write_reports(month_report_dir(root, args.month), args.month, summary, scored, cost,
                      raw, read_json(canonical_data_root(root) / "config" / "tidb_fact_base_v2.json", default={}),
                      prompts=load_prompts(root, args.month))
        print(f"Wrote reports to {month_report_dir(root, args.month)}")
        return 0
    if args.command == "compare":
        compare(root, args.from_month, args.to_month)
        return 0
    if args.command == "audit-prompts":
        audit_prompts(root, args.month)
        return 0
    if args.command == "validate-prompts":
        validate_prompts_or_exit(root, args.month)
        return 0
    if args.command == "prepare-fact-coverage":
        try:
            result = prepare_fact_coverage(root, args.month, args.from_month)
        except CoverageValidationError as exc:
            raise SystemExit(str(exc)) from exc
        print(
            f"Fact coverage prepared for {args.month}: {result['total']} branded prompts, "
            f"{result['reused']} reused, {result['needs_review']} need review. "
            f"File: {result['path']}"
        )
        return 0
    if args.command == "validate-fact-coverage":
        try:
            result = validate_fact_coverage(root, args.month)
        except CoverageValidationError as exc:
            raise SystemExit(str(exc)) from exc
        print(f"Fact coverage validation passed for {args.month}: {result['total']} branded prompts.")
        return 0
    if args.command == "research-prompts":
        try:
            result = run_prompt_research(
                root,
                args.month,
                ResearchSettings(
                    max_candidates=args.max_candidates,
                    country=args.country.upper(),
                    location_code=args.location_code,
                    language_code=args.language_code,
                    refresh=args.refresh,
                    offline=args.offline,
                    include_paa=not args.skip_paa,
                    include_trends=not args.skip_trends,
                    include_semrush=not args.skip_semrush,
                    workers=args.workers,
                    max_seeds=args.max_seeds,
                    internal_signals_path=args.internal_signals,
                    seed_file=args.seed_file,
                ),
            )
        except PromptResearchError as exc:
            raise SystemExit(str(exc)) from exc
        print(
            f"Prompt research produced {result['candidate_count']} review candidates from "
            f"{result['signal_count']} signals. Report: {result['report_dir']}"
        )
        for warning in result["warnings"]:
            print(f"Warning: {warning}")
        return 0
    if args.command == "check-env":
        check_env(root, split_csv(args.providers))
        return 0
    return 1


ENV_LINE_RE = re.compile(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$")
PROJECT_ROOT = Path(__file__).resolve().parent.parent
# Only credentials are read from .env files. Anything else (HTTPS_PROXY,
# SSL_CERT_FILE, PYTHON*, ...) could redirect or intercept provider traffic.
ALLOWED_ENV_FILE_KEYS = frozenset(
    {str(cfg["env_var"]) for cfg in DEFAULT_MODELS.values() if cfg.get("env_var")}
    | {"SEMRUSH_API_KEY", "DATAFORSEO_LOGIN", "DATAFORSEO_PASSWORD"}
    # Part of the Model Studio hostname; ModelStudioProvider rejects anything
    # but letters, digits and hyphens so it cannot redirect requests.
    | {"DASHSCOPE_WORKSPACE_ID"}
)


def add_fact_judge_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--fact-judge",
        choices=["off", "mock", "live"],
        default="off",
        help="Write semantic TiDB fact results beside the legacy score.",
    )
    parser.add_argument("--fact-judge-provider", default="openai")
    parser.add_argument("--fact-judge-model", default="gpt-5-mini")
    parser.add_argument("--fact-judge-retries", type=int, default=1)


def prepare_and_validate_fact_coverage(root: Path, month: str) -> dict[str, Any]:
    """Generate the monthly mapping and stop before provider calls if review is pending."""
    try:
        prepare_fact_coverage(root, month)
        return validate_fact_coverage(root, month)
    except CoverageValidationError as exc:
        raise SystemExit(str(exc)) from exc


def load_env_files(base_dirs: list[Path]) -> None:
    seen: set[Path] = set()
    for base_dir in base_dirs:
        for name in [".env", ".env.local"]:
            path = (base_dir / name).resolve()
            if path in seen:
                continue
            seen.add(path)
            if path.exists():
                load_env_file(path)


def load_env_file(path: Path) -> None:
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = ENV_LINE_RE.match(line)
        if not match:
            continue
        key, raw_value = match.groups()
        if key not in ALLOWED_ENV_FILE_KEYS:
            print(f"Ignoring unsupported key {key} in {path}", file=sys.stderr)
            continue
        if os.getenv(key):
            continue
        os.environ[key] = clean_env_value(raw_value)


def clean_env_value(raw_value: str) -> str:
    value = raw_value.strip()
    if value and value[0] in {"'", '"'}:
        quote = value[0]
        if len(value) >= 2 and value[-1] == quote:
            return value[1:-1]
        return value[1:]
    if " #" in value:
        value = value.split(" #", 1)[0].rstrip()
    return value


def prepare(root: Path, month: str, prompt_count: int, update_ratio: float, force: bool) -> None:
    ensure_dir(root)
    config_dir = root / "config"
    ensure_default(config_dir / "models.json", DEFAULT_MODELS)
    ensure_default(config_dir / "pricing.json", DEFAULT_PRICING)
    ensure_default(config_dir / "source_authority.json", DEFAULT_SOURCE_AUTHORITY)
    ensure_default(config_dir / "facts.json", DEFAULT_FACTS)
    ensure_default(config_dir / "targets.json", DEFAULT_TARGETS)

    prompt_dir = prompt_source_root(root) / "prompts" / month
    prompts_path = prompt_dir / "prompts.json"
    if prompts_path.exists() and not force:
        return
    if prompt_source_root(root).name.startswith("geo-benchmark-"):
        # A separate prompt set (geo-benchmark-zh) is built from its own sheet;
        # never fill it with the generated English seed prompts.
        raise SystemExit(
            f"No prompts for {month} in {prompt_dir}. Build them with "
            "tools/build_prompts.py (see that folder's README); they are not generated."
        )
    prompts = generate_prompts_with_previous_stable(root, month, prompt_count, update_ratio)
    prompt_hash = stable_hash(prompts)
    write_json(prompts_path, prompts)
    (prompt_dir / "prompt_set_hash.txt").write_text(prompt_hash + "\n", encoding="utf-8")


def generate_prompts_with_previous_stable(
    root: Path,
    month: str,
    prompt_count: int,
    update_ratio: float,
) -> list[dict[str, Any]]:
    prompt_root = prompt_source_root(root)
    stable_count = round(prompt_count * (1 - update_ratio))
    generated = generate_seed_prompts(month, total=prompt_count, update_ratio=update_ratio)
    previous_path = prompt_root / "prompts" / previous_month(month) / "prompts.json"
    if not previous_path.exists():
        return generated

    previous = read_json(previous_path)
    if len(previous) != prompt_count:
        return generated
    previous_types = {prompt.get("prompt_type") for prompt in previous}
    generated_types = {prompt.get("prompt_type") for prompt in generated}
    if previous_types != generated_types:
        return generated
    stable = [prompt for prompt in previous if prompt.get("panel") == "stable"][:stable_count]
    if len(stable) < stable_count:
        stable = [prompt for prompt in generated if prompt.get("panel") == "stable"][:stable_count]
    dynamic = [prompt for prompt in generated if prompt.get("panel") == "dynamic"]
    return stable + dynamic[: prompt_count - len(stable)]


def ensure_default(path: Path, data: dict[str, Any]) -> None:
    if not path.exists():
        write_json(path, data)


def collect(
    root: Path,
    month: str,
    provider_names: list[str],
    runs: int,
    retries: int,
    force: bool,
    prompt_ids: set[str] | None = None,
    web_search_mode: str = "off",
) -> None:
    prompts = load_prompts(root, month)
    if prompt_ids is not None:
        prompts = [prompt for prompt in prompts if prompt["prompt_id"] in prompt_ids]
    models = read_json(root / "config" / "models.json")
    run_dir = month_run_dir(root, month)
    raw_path = run_dir / "raw_answers.jsonl"
    if force and raw_path.exists():
        retained = [
            row
            for row in read_jsonl(raw_path)
            if not (
                row.get("model_surface") in provider_names
                and raw_web_search_mode(row) == web_search_mode
                and (prompt_ids is None or row.get("prompt_id") in prompt_ids)
            )
        ]
        write_jsonl(raw_path, retained)
    existing_ids = {row.get("answer_id") for row in read_jsonl(raw_path)}
    rows: list[dict[str, Any]] = []

    for provider_name in provider_names:
        if provider_name not in models:
            raise SystemExit(f"Unknown provider '{provider_name}' in models.json")
        provider_config = with_web_search_mode(models[provider_name], web_search_mode)
        provider = provider_for(provider_name, provider_config)
        for prompt in prompts:
            for run_index in range(1, runs + 1):
                answer_id = stable_hash([month, prompt["prompt_id"], provider_name, run_index, web_search_mode])[:24]
                if answer_id in existing_ids:
                    continue
                run_id = str(uuid.uuid4())
                timestamp = dt.datetime.now(dt.timezone.utc).isoformat()
                try:
                    result = run_with_retries(provider, prompt, run_index, retries)
                    row = {
                        "answer_id": answer_id,
                        "run_id": run_id,
                        "status": "ok",
                        "month": month,
                        "prompt_id": prompt["prompt_id"],
                        "prompt_text": prompt["prompt_text"],
                        "model_surface": provider_name,
                        "model_name": result.model_name,
                        "model_version": result.model_version,
                        "web_search_mode": web_search_mode,
                        "web_search_requests": result.web_search_requests,
                        "fan_out_queries": result.fan_out_queries or [],
                        "fan_out_status": result.fan_out_status,
                        "run_index": run_index,
                        "timestamp": timestamp,
                        "raw_answer": result.answer,
                        "raw_citations": result.citations,
                        "input_tokens": result.input_tokens,
                        "output_tokens": result.output_tokens,
                        "stop_reason": result.stop_reason,
                        "raw_answer_hash": stable_hash(result.answer),
                    }
                except ProviderError as exc:
                    partial = exc.partial_result
                    row = {
                        "answer_id": answer_id,
                        "run_id": run_id,
                        "status": "incomplete" if exc.stop_reason else "error",
                        "month": month,
                        "prompt_id": prompt["prompt_id"],
                        "prompt_text": prompt["prompt_text"],
                        "model_surface": provider_name,
                        "model_name": partial.model_name if partial else provider_config.get("model"),
                        "model_version": partial.model_version if partial else None,
                        "web_search_mode": web_search_mode,
                        "web_search_requests": partial.web_search_requests if partial else 0,
                        "fan_out_queries": (partial.fan_out_queries or []) if partial else [],
                        "fan_out_status": partial.fan_out_status if partial else "request_failed",
                        "run_index": run_index,
                        "timestamp": timestamp,
                        "error": str(exc),
                        "retryable": exc.retryable,
                        "stop_reason": exc.stop_reason,
                    }
                    if partial:
                        row.update(
                            {
                                "raw_answer": partial.answer,
                                "raw_citations": partial.citations,
                                "input_tokens": partial.input_tokens,
                                "output_tokens": partial.output_tokens,
                                "raw_answer_hash": stable_hash(partial.answer),
                            }
                        )
                rows.append(row)
                if len(rows) >= 1:
                    write_jsonl_append(raw_path, rows)
                    rows = []
    if rows:
        write_jsonl_append(raw_path, rows)


def write_jsonl_append(path: Path, rows: list[dict[str, Any]]) -> None:
    from .io_utils import append_jsonl

    append_jsonl(path, rows)


def selected_prompt_ids(
    root: Path,
    month: str,
    prompt_type: str | None,
    prompt_ids_csv: str | None,
) -> set[str] | None:
    if not prompt_type and not prompt_ids_csv:
        return None
    prompts = load_prompts(root, month)
    selected: set[str] = set()
    if prompt_type:
        selected.update(prompt["prompt_id"] for prompt in prompts if prompt.get("prompt_type") == prompt_type)
    if prompt_ids_csv:
        selected.update(split_csv(prompt_ids_csv))
    if not selected:
        raise SystemExit("No prompts matched the requested filter.")
    return selected


def retry_errors(
    root: Path,
    month: str,
    provider_name: str,
    model_override: str | None,
    max_output_tokens: int | None,
    retries: int,
    web_search_mode: str = "off",
    eligible_only: bool = False,
) -> dict[str, Any]:
    prompts = load_prompts(root, month)
    prompt_by_id = {prompt["prompt_id"]: prompt for prompt in prompts}
    models = read_json(root / "config" / "models.json")
    if provider_name not in models:
        raise SystemExit(f"Unknown provider '{provider_name}' in models.json")

    run_dir = month_run_dir(root, month)
    raw_path = run_dir / "raw_answers.jsonl"
    raw = read_jsonl(raw_path)
    error_indices = [
        index
        for index, row in enumerate(raw)
        if row.get("model_surface") == provider_name and row.get("status") != "ok"
        and raw_web_search_mode(row) == web_search_mode
        and (not eligible_only or fallback_error_is_eligible(row))
    ]
    if not error_indices:
        return {"attempted": 0, "succeeded": 0, "failed": 0, "backup_path": None}

    timestamp_slug = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_path = run_dir / f"raw_answers.before-retry-{timestamp_slug}.jsonl"
    ensure_dir(backup_path.parent)
    backup_path.write_bytes(raw_path.read_bytes())

    config = dict(models[provider_name])
    if model_override:
        config["model"] = model_override
    if max_output_tokens is not None:
        config["max_output_tokens"] = max_output_tokens
    config = with_web_search_mode(config, web_search_mode)
    provider = provider_for(provider_name, config)

    succeeded = 0
    failed = 0
    for index in error_indices:
        old = raw[index]
        prompt = prompt_by_id.get(old["prompt_id"])
        if not prompt:
            failed += 1
            continue
        run_index = int(old.get("run_index", 1))
        run_id = str(uuid.uuid4())
        timestamp = dt.datetime.now(dt.timezone.utc).isoformat()
        try:
            result = run_with_retries(provider, prompt, run_index, retries)
            raw[index] = {
                "answer_id": old["answer_id"],
                "run_id": run_id,
                "status": "ok",
                "month": month,
                "prompt_id": prompt["prompt_id"],
                "prompt_text": prompt["prompt_text"],
                "model_surface": provider_name,
                "model_name": result.model_name,
                "model_version": result.model_version,
                "web_search_mode": web_search_mode,
                "web_search_requests": result.web_search_requests,
                "fan_out_queries": result.fan_out_queries or [],
                "fan_out_status": result.fan_out_status,
                "run_index": run_index,
                "timestamp": timestamp,
                "raw_answer": result.answer,
                "raw_citations": result.citations,
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                "stop_reason": result.stop_reason,
                "raw_answer_hash": stable_hash(result.answer),
                "retry_of_run_id": old.get("run_id"),
                "retry_error": old.get("error"),
                "retry_model_override": model_override,
            }
            succeeded += 1
        except ProviderError as exc:
            partial = exc.partial_result
            raw[index] = {
                **old,
                "run_id": run_id,
                "timestamp": timestamp,
                "status": "incomplete" if exc.stop_reason else "error",
                "model_name": partial.model_name if partial else config.get("model"),
                "model_version": partial.model_version if partial else None,
                "web_search_mode": web_search_mode,
                "web_search_requests": partial.web_search_requests if partial else 0,
                "fan_out_queries": (partial.fan_out_queries or []) if partial else [],
                "fan_out_status": partial.fan_out_status if partial else "request_failed",
                "error": str(exc),
                "retryable": exc.retryable,
                "stop_reason": exc.stop_reason,
                "retry_of_run_id": old.get("run_id"),
                "retry_error": old.get("error"),
                "retry_model_override": model_override,
            }
            if partial:
                raw[index].update(
                    {
                        "raw_answer": partial.answer,
                        "raw_citations": partial.citations,
                        "input_tokens": partial.input_tokens,
                        "output_tokens": partial.output_tokens,
                        "raw_answer_hash": stable_hash(partial.answer),
                    }
                )
            failed += 1
        write_jsonl(raw_path, raw)
        print(f"retry-errors progress: {succeeded + failed}/{len(error_indices)}")

    return {
        "attempted": len(error_indices),
        "succeeded": succeeded,
        "failed": failed,
        "backup_path": str(backup_path),
    }


def retry_configured_errors(
    root: Path,
    month: str,
    provider_names: list[str],
    retries: int,
    web_search_mode: str = "off",
) -> list[dict[str, Any]]:
    models = read_json(root / "config" / "models.json")
    results: list[dict[str, Any]] = []
    for provider_name in provider_names:
        config = models.get(provider_name, {})
        fallback_model = config.get("fallback_model")
        if not fallback_model:
            continue
        fallback_max_output_tokens = config.get("fallback_max_output_tokens")
        fallback_retries = int(config.get("fallback_retries", retries))
        result = retry_errors(
            root,
            month,
            provider_name,
            fallback_model,
            fallback_max_output_tokens,
            fallback_retries,
            web_search_mode,
            eligible_only=True,
        )
        result["provider"] = provider_name
        result["model"] = fallback_model
        results.append(result)
    return results


def fallback_error_is_eligible(row: dict[str, Any]) -> bool:
    error = str(row.get("error", "")).lower()
    blocked_terms = [
        "missing ",
        "invalid_api_key",
        "insufficient_quota",
        "unauthorized",
        "forbidden",
        "billing",
    ]
    return not any(term in error for term in blocked_terms)


def score_and_report(
    root: Path,
    month: str,
    targets: list[str] | None = None,
    web_search_mode: str = "off",
    judge_settings: JudgeSettings | None = None,
    planned_estimate: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    prompts = load_prompts(root, month)
    raw = [
        row
        for row in read_jsonl(month_run_dir(root, month) / "raw_answers.jsonl")
        if raw_web_search_mode(row) == web_search_mode
    ]
    source_authority = read_json(root / "config" / "source_authority.json")
    facts = read_json(root / "config" / "facts.json")
    pricing = read_json(root / "config" / "pricing.json")
    target_config = read_json(root / "config" / "targets.json", default=DEFAULT_TARGETS)
    targets = targets or target_config["targets"]
    scored = score_answers(raw, prompts, source_authority, facts, targets)
    judge_settings = judge_settings or JudgeSettings()
    judge = None
    if judge_settings.mode != "off":
        try:
            validate_fact_coverage(root, month)
        except CoverageValidationError as exc:
            raise SystemExit(str(exc)) from exc
        judge = SemanticFactJudge(root, month, judge_settings)
        raw_by_id = {row["answer_id"]: row for row in raw if row.get("status") == "ok"}
        prompt_by_id = {prompt["prompt_id"]: prompt for prompt in prompts}
        for row in scored:
            if row.get("target") != "TiDB":
                continue
            raw_row = raw_by_id[row["answer_id"]]
            semantic = judge.judge_answer(
                prompt_by_id[row["prompt_id"]],
                raw_row.get("raw_answer", ""),
                raw_row.get("raw_answer_hash") or stable_hash(raw_row.get("raw_answer", "")),
            )
            row["semantic_fact_judge"] = semantic
            row["semantic_fact_accuracy"] = semantic["accuracy"]
            row["semantic_checked_facts"] = semantic["checked_facts"]
            row["semantic_correct_facts"] = semantic["correct_facts"]
            row["semantic_incorrect_facts"] = semantic["incorrect_facts"]
            row["semantic_not_enough_information_facts"] = semantic["not_enough_information_facts"]
            row["semantic_unavailable_facts"] = semantic["unavailable_facts"]
            row.update(semantic_export_fields(row))
        judge.flush_cache()
    summary = aggregate_scores(
        scored,
        int(target_config.get("minimum_non_branded_prompts_per_cluster", 3)),
    )
    cost = estimate_actual_cost(raw, pricing)
    if planned_estimate is not None:
        cost["planned"] = planned_estimate
    cost["web_search_mode"] = web_search_mode
    cost["fact_judge"] = fact_judge_cost(judge, pricing, judge_settings)
    cost["combined_total_estimated_cost_usd"] = None if cost["fact_judge"]["estimated_cost_usd"] is None or cost.get("total_estimated_cost_usd") is None else round(
        float(cost.get("total_estimated_cost_usd", 0))
        + float(cost["fact_judge"].get("estimated_cost_usd", 0)),
        6,
    )
    run_metadata = add_run_metadata(root, month, summary, cost, facts, source_authority, judge)
    for row in scored:
        row["run_metadata"] = run_metadata
    run_dir = month_run_dir(root, month)
    write_jsonl(run_dir / "scored_answers.jsonl", scored)
    write_json(month_report_dir(root, month) / "cost_summary.json", cost)
    write_reports(month_report_dir(root, month), month, summary, scored, cost, raw,
                  read_json(canonical_data_root(root) / "config" / "tidb_fact_base_v2.json", default={}),
                  prompts=prompts)
    return scored, summary, cost


def fact_judge_cost(
    judge: SemanticFactJudge | None,
    pricing: dict[str, Any],
    settings: JudgeSettings,
) -> dict[str, Any]:
    if judge is None:
        return {"mode": "off", "calls": 0, "estimated_cost_usd": 0.0}
    model_price = pricing.get("models", {}).get(settings.model, {}) if settings.mode == "live" else {}
    pricing_known = settings.mode != "live" or all(
        isinstance(model_price.get(key), (int, float)) and model_price[key] >= 0
        for key in ("input_per_1m", "output_per_1m")
    )
    usage = judge.usage
    cost = (
        usage.input_tokens * float(model_price.get("input_per_1m", 0)) / 1_000_000
        + usage.output_tokens * float(model_price.get("output_per_1m", 0)) / 1_000_000
        + usage.calls * float(model_price.get("request_fee", 0))
    ) if pricing_known else 0.0
    return {
        "mode": settings.mode,
        "provider": settings.provider if settings.mode == "live" else settings.mode,
        "model": settings.model if settings.mode == "live" else "local-mock-v1",
        "calls": usage.calls,
        "cache_hits": usage.cache_hits,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "unavailable": usage.unavailable,
        "estimated_cost_usd": round(cost, 6) if pricing_known else None,
        "pricing_status": "known" if pricing_known else "unknown",
    }


def add_run_metadata(
    root: Path,
    month: str,
    summary: dict[str, Any],
    cost: dict[str, Any],
    facts: dict[str, Any],
    source_authority: dict[str, Any],
    judge: SemanticFactJudge | None,
) -> dict[str, Any]:
    prompt_dir = prompt_source_root(root) / "prompts" / month
    metadata = {
        "prompt_set_hash": stable_hash(load_prompts(root, month)),
        "source_prompt_set_hash": (prompt_dir / "prompt_set_hash.txt").read_text(encoding="utf-8").strip(),
        "prompt_metadata_overrides_version": read_json(
            prompt_source_root(root) / "config" / "prompt_metadata_overrides.json", default={}
        ).get("version"),
        "legacy_facts_version": facts.get("facts_version"),
        "source_authority_version": source_authority.get("source_authority_version"),
        "models_config_hash": file_hash(root / "config" / "models.json"),
        "fact_base_version": judge.fact_base_version if judge else None,
        "fact_judge_mode": judge.settings.mode if judge else "off",
    }
    summary["run_metadata"] = metadata
    cost["run_metadata"] = metadata
    return metadata


def planned_cost(
    root: Path,
    month: str,
    providers: list[str],
    runs: int,
    assumed_output_tokens: int | None,
    web_search_mode: str = "off",
    prompt_ids: set[str] | None = None,
) -> dict[str, Any]:
    prompts = load_prompts(root, month)
    if prompt_ids is not None:
        prompts = [prompt for prompt in prompts if prompt["prompt_id"] in prompt_ids]
    models = read_json(root / "config" / "models.json")
    pricing = read_json(root / "config" / "pricing.json")
    previous_cost = load_previous_cost_summary(root, month)
    return estimate_planned_cost(
        prompts,
        providers,
        runs,
        models,
        pricing,
        assumed_output_tokens,
        web_search_mode,
        previous_cost,
    )


def load_previous_cost_summary(root: Path, month: str) -> dict[str, Any]:
    """Load provider usage from the newest report at or before the planned month."""
    reports_root = root / "reports"
    candidates = sorted(
        (
            path
            for path in reports_root.glob("*/cost_summary.json")
            if path.parent.name <= month
        ),
        key=lambda path: path.parent.name,
        reverse=True,
    )
    providers: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in candidates:
        summary = read_json(path, default={})
        for row in summary.get("providers", []):
            provider = str(row.get("provider") or "")
            if not provider or provider in seen:
                continue
            providers.append(row)
            seen.add(provider)
    return {"providers": providers}


def confirm_live_run(
    root: Path,
    providers: list[str],
    planned: dict[str, Any],
    assume_yes: bool,
) -> None:
    """Show the planned cost and require confirmation before any paid provider call.

    Free provider sets (mock only) proceed silently so dry runs stay frictionless.
    """
    models = read_json(root / "config" / "models.json", default=DEFAULT_MODELS)
    paid_providers = [name for name in providers if models.get(name, {}).get("env_var")]
    if not paid_providers:
        return

    print("About to start a paid live run for these providers: " + ", ".join(paid_providers))
    print_cost_estimate(planned)
    print(
        "This estimate excludes fact judging, retries, and fallback, and can understate "
        "reasoning/search token usage. Actual billing may be higher."
    )

    if assume_yes:
        print("Proceeding without prompting (--yes).")
        return
    if not sys.stdin.isatty():
        raise SystemExit(
            "Refusing to start a paid live run without confirmation in a non-interactive "
            "shell. Re-run with --yes to proceed."
        )
    reply = input("Proceed with this paid live run? [y/N] ").strip().lower()
    if reply not in {"y", "yes"}:
        raise SystemExit("Aborted before any provider calls.")


def load_prompts(root: Path, month: str) -> list[dict[str, Any]]:
    canonical = prompt_source_root(root)
    prompts = read_json(canonical / "prompts" / month / "prompts.json")
    return apply_metadata_overrides(prompts, canonical / "config" / "prompt_metadata_overrides.json")


def prompt_source_root(root: Path) -> Path:
    """Return the canonical prompt root for a benchmark data directory."""
    return canonical_data_root(root)


def month_run_dir(root: Path, month: str) -> Path:
    return root / "runs" / month


def month_report_dir(root: Path, month: str) -> Path:
    return root / "reports" / month


def split_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


WEB_SEARCH_DEFAULT_HELP = (
    "Default: the mode fixed in models.json for providers that set it "
    "(doubao-zh-on / deepseek-zh-on search, the -off entries do not), otherwise off."
)


def resolve_web_search_mode(root: Path, providers: list[str], requested: str | None) -> str:
    """Pick the run's web search mode, which labels every saved answer.

    Model Studio and Doubao entries fix their mode in models.json; --web-search
    does not change it. So the default follows them, and a flag that
    contradicts them stops the run instead of mislabelling its answers.
    Runs without such providers keep the old default, off.
    """
    models = read_json(root / "config" / "models.json", default=DEFAULT_MODELS)
    fixed = {
        name: str(models[name].get("web_search") or "off")
        for name in providers
        if name in models and models[name].get("provider") in FIXED_WEB_SEARCH_PROVIDERS
    }
    modes = set(fixed.values())
    if len(modes) > 1:
        detail = ", ".join(f"{name} = {mode}" for name, mode in sorted(fixed.items()))
        raise SystemExit(f"These providers have different fixed web search modes ({detail}). Run search-on and search-off entries separately.")
    if requested is None:
        return modes.pop() if modes else "off"
    conflicting = sorted(name for name, mode in fixed.items() if mode != requested)
    if conflicting:
        raise SystemExit(
            f"--web-search {requested} conflicts with {', '.join(conflicting)}, whose search mode is fixed to "
            f"{fixed[conflicting[0]]} in models.json. Drop --web-search, or use the matching -on/-off entry."
        )
    return requested


def saved_web_search_mode(root: Path, month: str, requested: str | None) -> str:
    """Default for rescoring: the mode of the saved answers, if they share one."""
    if requested is not None:
        return requested
    rows = read_jsonl(month_run_dir(root, month) / "raw_answers.jsonl")
    modes = {raw_web_search_mode(row) for row in rows}
    return modes.pop() if len(modes) == 1 else "off"


def with_web_search_mode(config: dict[str, Any], web_search_mode: str) -> dict[str, Any]:
    updated = dict(config)
    if updated.get("provider") in {"openai", "anthropic", "gemini", "deepseek"}:
        updated["web_search"] = web_search_mode
    return updated


def raw_web_search_mode(row: dict[str, Any]) -> str:
    return str(row.get("web_search_mode") or "off")


def print_run_summary(
    root: Path,
    month: str,
    summary: dict[str, Any],
    cost: dict[str, Any],
    planned: dict[str, Any],
    scored_count: int,
) -> None:
    report_dir = month_report_dir(root, month)
    print(f"GEO benchmark complete for {month}")
    print(f"Scored answers: {scored_count}")
    for target in summary.get("target_order", []):
        metrics = summary["targets"][target]
        print(
            f"{target}: Mention Rate {fmt_optional(metrics['overall']['mention_rate'])}, "
            f"Prominence Score {fmt_optional(metrics['overall']['prominence_score'])}, "
            f"Stable Mention Rate {fmt_optional(metrics['unchanged']['mention_rate'])}, "
            f"Stable Prominence Score {fmt_optional(metrics['unchanged']['prominence_score'])}, "
            f"Citation Authority {fmt_optional(metrics['overall']['citation_authority'])}, "
            f"Recommendation Rate {fmt_optional(metrics['overall']['qualified_recommendation_rate'])}"
        )
    judge_cost = cost.get("fact_judge", {})
    if judge_cost.get("mode") != "off":
        tidb_metrics = summary.get("targets", {}).get("TiDB", {}).get("overall", {})
        semantic_accuracy = tidb_metrics.get("semantic_brand_accuracy")
        accuracy_text = "N/A" if semantic_accuracy is None else f"{semantic_accuracy}%"
        print(
            f"Semantic fact judge ({judge_cost.get('mode')}): "
            f"accuracy {accuracy_text}, decision coverage "
            f"{round(float(tidb_metrics.get('semantic_brand_accuracy_coverage', 0)) * 100, 2)}%, "
            f"API calls {judge_cost.get('calls', 0)}, cache hits {judge_cost.get('cache_hits', 0)}, "
            f"unavailable facts {judge_cost.get('unavailable', 0)}"
        )
    print(f"Saved-answer usage estimate: {format_cost(cost.get('total_estimated_cost_usd'))}")
    if judge_cost.get("mode") != "off":
        combined = cost.get("combined_total_estimated_cost_usd")
        print("Saved answers + this scoring invocation's judge cost: " + format_cost(combined))
    print(f"Planned fresh collection ({planned.get('prompt_count')} prompts, excludes judge/retries): {format_cost(planned.get('total_estimated_cost_usd'))}")
    print(f"Report: {report_dir / 'llm-report.md'}")


def print_cost_estimate(estimate: dict[str, Any]) -> None:
    print(f"Total estimated cost: {format_cost(estimate['total_estimated_cost_usd'])}")
    print(estimate.get('scope', ''))
    print(estimate.get('assumptions', ''))
    for row in estimate["providers"]:
        print(
            f"- {row['provider']} / {row['model']}: "
            f"{row['requests']} requests, "
            f"{row['input_tokens']} input tokens, "
            f"{row['output_tokens']} output tokens, "
            + format_cost(row['estimated_cost_usd'])
        )
        print(
            f"  output assumption: {row.get('assumed_output_tokens_per_answer')} per answer "
            f"from {row.get('assumed_output_tokens_source')}; "
            f"search assumption: {row.get('searches_per_answer')} per answer "
            f"from {row.get('searches_per_answer_source')}"
        )
        print(
            f"  planned token cost: {format_cost(row.get('token_cost_usd'))}; "
            f"planned web search cost: {format_cost(row.get('web_search_cost_usd'))}"
        )


def compare(root: Path, from_month: str, to_month: str) -> None:
    from_path = month_report_dir(root, from_month) / "kpi_summary.json"
    to_path = month_report_dir(root, to_month) / "kpi_summary.json"
    if not from_path.exists() or not to_path.exists():
        missing = [str(path) for path in [from_path, to_path] if not path.exists()]
        raise SystemExit("Missing monthly report. Run `geo-bench run` first for: " + ", ".join(missing))
    from_summary = read_json(from_path)
    to_summary = read_json(to_path)
    metrics = [
        ("Mention Rate", "mention_rate"),
        ("Prominence Score", "prominence_score"),
        ("Citation Authority", "citation_authority"),
        ("Recommendation Rate", "qualified_recommendation_rate"),
    ]
    print(f"Compare {from_month} -> {to_month}")
    print("Target | Metric | Overall delta | Unchanged delta")
    print("--- | --- | ---: | ---:")
    targets = sorted(set(from_summary.get("targets", {})) & set(to_summary.get("targets", {})))
    if not targets:
        targets = ["TiDB"]
    for target in targets:
        from_metrics = from_summary.get("targets", {}).get(target, from_summary)
        to_metrics = to_summary.get("targets", {}).get(target, to_summary)
        for label, key in metrics:
            from_overall = comparison_metric_value(from_metrics["overall"], key)
            to_overall = comparison_metric_value(to_metrics["overall"], key)
            from_unchanged = comparison_metric_value(from_metrics["unchanged"], key)
            to_unchanged = comparison_metric_value(to_metrics["unchanged"], key)
            overall_delta = "N/A" if from_overall is None or to_overall is None else f"{to_overall - from_overall:+.2f}"
            unchanged_delta = (
                "N/A"
                if from_unchanged is None or to_unchanged is None
                else f"{to_unchanged - from_unchanged:+.2f}"
            )
            print(f"{target} | {label} | {overall_delta} | {unchanged_delta}")


def comparison_metric_value(metrics: dict[str, Any], key: str) -> float | None:
    if key == "prominence_score":
        value = metrics.get(key, metrics.get("answer_share"))
    else:
        value = metrics.get(key)
    return float(value) if value is not None else None


def audit_prompts(root: Path, month: str) -> None:
    prompts = load_prompts(root, month)
    terms = [
        "tidb",
        "cockroachdb",
        "cockroach",
        "yugabytedb",
        "yugabyte",
        "supabase",
        "planetscale",
        "neon",
        "aurora",
        "spanner",
        "alloydb",
        "mysql",
        "postgres",
    ]
    print(f"Prompt audit for {month}")
    print(f"Total prompts: {len(prompts)}")
    for term in terms:
        count = sum(term in prompt["prompt_text"].lower() for prompt in prompts)
        print(f"- {term}: {count}")
    by_type: dict[str, int] = {}
    by_panel: dict[str, int] = {}
    by_validation_status: dict[str, int] = {}
    for prompt in prompts:
        by_type[prompt["prompt_type"]] = by_type.get(prompt["prompt_type"], 0) + 1
        by_panel[prompt["panel"]] = by_panel.get(prompt["panel"], 0) + 1
        status = prompt.get("source", {}).get("validation_status", "unknown")
        by_validation_status[status] = by_validation_status.get(status, 0) + 1
    print(f"By type: {by_type}")
    print(f"By panel: {by_panel}")
    print(f"By validation status: {by_validation_status}")


MEASURED_PRODUCT_PROMPT_TERMS = [
    "tidb",
    "cockroachdb",
    "cockroach",
    "yugabytedb",
    "yugabyte",
    "supabase",
    "planetscale",
    "neon",
    "aurora",
    "spanner",
    "alloydb",
]

SERVERLESS_AI_BANNED_TERMS = [
    "postgres",
    "postgresql",
    "pgvector",
]


def validate_prompts_or_exit(root: Path, month: str) -> None:
    errors = prompt_validation_errors(load_prompts(root, month))
    if errors:
        print(f"Prompt validation failed for {month}: {len(errors)} issue(s)")
        for error in errors[:50]:
            print(f"- {error}")
        if len(errors) > 50:
            print(f"- ... {len(errors) - 50} more issue(s)")
        raise SystemExit(1)
    print(f"Prompt validation passed for {month}.")


def prompt_validation_errors(prompts: list[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    seen_texts: dict[str, str] = {}
    seen_ids: set[str] = set()
    for index, prompt in enumerate(prompts, start=1):
        prompt_id = str(prompt.get("prompt_id", f"row_{index}"))
        prompt_text = str(prompt.get("prompt_text", ""))
        lower_text = prompt_text.lower()

        if prompt_id in seen_ids:
            errors.append(f"{prompt_id}: duplicate prompt_id")
        seen_ids.add(prompt_id)

        if lower_text in seen_texts:
            errors.append(f"{prompt_id}: duplicate prompt_text also used by {seen_texts[lower_text]}")
        else:
            seen_texts[lower_text] = prompt_id

        brand_class = str(prompt.get("brand_class", "non_branded")).strip().lower()
        if brand_class not in {"branded", "non_branded"}:
            errors.append(f"{prompt_id}: brand_class must be 'branded' or 'non_branded', got '{brand_class}'")

        # Branded prompts name our products on purpose: they measure whether
        # AI assistants describe TiDB accurately, not whether TiDB is
        # discovered. The ban still applies to non-branded prompts, where a
        # leaked product name would inflate the visibility score.
        if brand_class != "branded":
            for term in MEASURED_PRODUCT_PROMPT_TERMS:
                if contains_term(lower_text, term):
                    errors.append(f"{prompt_id}: prompt_text contains measured product term '{term}'")

        if prompt.get("use_case") == "serverless_ai":
            for term in SERVERLESS_AI_BANNED_TERMS:
                if contains_term(lower_text, term):
                    errors.append(f"{prompt_id}: serverless_ai prompt_text contains banned term '{term}'")

        source = prompt.get("source", {})
        if source.get("validation_status") not in {"case_pattern_validated", "observed_query_validated"}:
            errors.append(f"{prompt_id}: missing approved source.validation_status")
        if not source.get("source_evidence_urls"):
            errors.append(f"{prompt_id}: missing source.source_evidence_urls")
    return errors


def contains_term(text: str, term: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", text) is not None


def check_env(root: Path, provider_names: list[str]) -> None:
    models = read_json(root / "config" / "models.json", default=DEFAULT_MODELS)
    for provider_name in provider_names:
        if provider_name not in models:
            print(f"{provider_name}: unknown provider")
            continue
        env_var = models[provider_name].get("env_var")
        if not env_var:
            print(f"{provider_name}: no API key required")
            continue
        print(f"{provider_name}: {env_var}={bool(os.getenv(env_var))}")


if __name__ == "__main__":
    sys.exit(main())
