#!/usr/bin/env bash
set -euo pipefail

DATA_DIR="${DATA_DIR:-geo-benchmark}"
MONTH="${MONTH:-}"
PROVIDERS="${PROVIDERS:-mock}"
RUNS="${RUNS:-1}"
PROMPTS="${PROMPTS:-120}"
UPDATE_RATIO="${UPDATE_RATIO:-0.3}"
ASSUMED_OUTPUT_TOKENS="${ASSUMED_OUTPUT_TOKENS:-}"
WEB_SEARCH="${WEB_SEARCH:-off}"
FACT_JUDGE="${FACT_JUDGE:-off}"
FACT_JUDGE_PROVIDER="${FACT_JUDGE_PROVIDER:-openai}"
FACT_JUDGE_MODEL="${FACT_JUDGE_MODEL:-gpt-5.4-mini}"
FACT_JUDGE_RETRIES="${FACT_JUDGE_RETRIES:-1}"
PROMPT_RESEARCH="${PROMPT_RESEARCH:-off}"

if [[ -z "$MONTH" ]]; then
  echo "Set MONTH=YYYY-MM before running this workflow." >&2
  exit 2
fi

run_args=(
  --month "$MONTH"
  --providers "$PROVIDERS"
  --runs "$RUNS"
  --prompts "$PROMPTS"
  --update-ratio "$UPDATE_RATIO"
  --web-search "$WEB_SEARCH"
  --fact-judge "$FACT_JUDGE"
  --fact-judge-provider "$FACT_JUDGE_PROVIDER"
  --fact-judge-model "$FACT_JUDGE_MODEL"
  --fact-judge-retries "$FACT_JUDGE_RETRIES"
)

if [[ -n "$ASSUMED_OUTPUT_TOKENS" ]]; then
  run_args+=(--assumed-output-tokens "$ASSUMED_OUTPUT_TOKENS")
fi

if [[ "${FORCE:-0}" == "1" ]]; then
  run_args+=(--force)
fi

if [[ "${YES:-0}" == "1" ]]; then
  run_args+=(--yes)
fi

if [[ "${NO_FALLBACK:-0}" == "1" ]]; then
  run_args+=(--no-fallback)
fi

if [[ -n "${ONLY_PROMPT_TYPE:-}" ]]; then
  run_args+=(--only-prompt-type "$ONLY_PROMPT_TYPE")
fi

if [[ -n "${ONLY_PROMPT_IDS:-}" ]]; then
  run_args+=(--only-prompt-ids "$ONLY_PROMPT_IDS")
fi

echo "Preparing prompt set and configuration..."
./geo-bench --data-dir "$DATA_DIR" prepare \
  --month "$MONTH" \
  --prompts "$PROMPTS" \
  --update-ratio "$UPDATE_RATIO"

echo "Validating prompt set..."
./geo-bench --data-dir "$DATA_DIR" validate-prompts --month "$MONTH"

if [[ "$FACT_JUDGE" != "off" ]]; then
  echo "Preparing monthly fact coverage..."
  ./geo-bench --data-dir "$DATA_DIR" prepare-fact-coverage --month "$MONTH"
  echo "Validating monthly fact coverage..."
  ./geo-bench --data-dir "$DATA_DIR" validate-fact-coverage --month "$MONTH"
fi

echo "Running benchmark..."
./geo-bench --data-dir "$DATA_DIR" run "${run_args[@]}"

if [[ "$PROMPT_RESEARCH" == "on" ]]; then
  echo "Generating monthly prompt research candidates..."
  research_args=(
    --month "$MONTH"
    --max-candidates "${PROMPT_RESEARCH_MAX_CANDIDATES:-20}"
    --country "${PROMPT_RESEARCH_COUNTRY:-US}"
    --location-code "${PROMPT_RESEARCH_LOCATION_CODE:-2840}"
    --language-code "${PROMPT_RESEARCH_LANGUAGE_CODE:-en}"
  )
  if [[ "${PROMPT_RESEARCH_REFRESH:-0}" == "1" ]]; then
    research_args+=(--refresh)
  fi
  if [[ -n "${PROMPT_RESEARCH_INTERNAL_SIGNALS:-}" ]]; then
    research_args+=(--internal-signals "$PROMPT_RESEARCH_INTERNAL_SIGNALS")
  fi
  ./geo-bench --data-dir "$DATA_DIR" research-prompts "${research_args[@]}"
fi

echo "Running local checks..."
PYTHONPYCACHEPREFIX="${PYTHONPYCACHEPREFIX:-/private/tmp/geo-benchmark-pycache}" python3 -m py_compile geo_benchmark/*.py
python3 -m unittest discover -s tests

echo "Workflow complete."
