#!/usr/bin/env bash
set -euo pipefail

VIEW="${VIEW:-${1:-}}"
MONTH="${MONTH:-2026-08}"
RUNS="${RUNS:-1}"
PROMPTS="${PROMPTS:-120}"
UPDATE_RATIO="${UPDATE_RATIO:-0.3}"
ASSUMED_OUTPUT_TOKENS="${ASSUMED_OUTPUT_TOKENS:-}"
FORCE="${FORCE:-0}"
# Empty RETRIES uses each provider's configured retries (default 1).
RETRIES="${RETRIES:-}"

if [[ -z "$VIEW" ]]; then
  echo "Usage: VIEW=<anthropic-on|openai-on|anthropic-off|openai-off|gemini-on|gemini-off|perplexity-on|deepseek-on|deepseek-off|chatgpt-consumer-on> MONTH=2026-08 FORCE=1 $0" >&2
  exit 2
fi

case "$VIEW" in
  anthropic-on)
    DATA_DIR="geo-benchmark-websearch-on"
    PROVIDERS="anthropic"
    WEB_SEARCH="on"
    EXPECTED_MODEL="claude-sonnet-5"
    ;;
  openai-on)
    DATA_DIR="geo-benchmark-websearch-on"
    PROVIDERS="openai"
    WEB_SEARCH="on"
    EXPECTED_MODEL="gpt-5.4-mini-2026-03-17"
    ;;
  anthropic-off)
    DATA_DIR="geo-benchmark"
    PROVIDERS="anthropic"
    WEB_SEARCH="off"
    EXPECTED_MODEL="claude-sonnet-5"
    ;;
  openai-off)
    DATA_DIR="geo-benchmark-openai"
    PROVIDERS="openai"
    WEB_SEARCH="off"
    EXPECTED_MODEL="gpt-5.4-mini-2026-03-17"
    ;;
  gemini-on)
    # Gemini grounds through the google_search tool.
    DATA_DIR="geo-benchmark-websearch-on"
    PROVIDERS="gemini"
    WEB_SEARCH="on"
    EXPECTED_MODEL="gemini-3.5-flash-lite"
    ;;
  gemini-off)
    DATA_DIR="geo-benchmark-gemini"
    PROVIDERS="gemini"
    WEB_SEARCH="off"
    EXPECTED_MODEL="gemini-3.5-flash-lite"
    ;;
  perplexity-on)
    # Perplexity Sonar is always web-grounded; on is its only canonical mode.
    DATA_DIR="geo-benchmark-websearch-on"
    PROVIDERS="perplexity"
    WEB_SEARCH="on"
    EXPECTED_MODEL="sonar"
    ;;
  deepseek-on)
    DATA_DIR="geo-benchmark-websearch-on"
    PROVIDERS="deepseek"
    WEB_SEARCH="on"
    EXPECTED_MODEL="deepseek-flash"
    ;;
  deepseek-off)
    DATA_DIR="geo-benchmark-deepseek"
    PROVIDERS="deepseek"
    WEB_SEARCH="off"
    EXPECTED_MODEL="deepseek-flash"
    ;;
  chatgpt-consumer-on)
    DATA_DIR="geo-benchmark-websearch-on"
    PROVIDERS="chatgpt_consumer"
    WEB_SEARCH="on"
    EXPECTED_MODEL="chatgpt-consumer"
    ;;
  *)
    echo "Unknown VIEW: $VIEW" >&2
    echo "Valid views: anthropic-on, openai-on, anthropic-off, openai-off, gemini-on, gemini-off, perplexity-on, deepseek-on, deepseek-off, chatgpt-consumer-on" >&2
    exit 2
    ;;
esac

if [[ "$RUNS" != "1" ]]; then
  echo "Canonical runs require RUNS=1. Got RUNS=$RUNS" >&2
  exit 2
fi

run_args=(
  --data-dir "$DATA_DIR"
  run
  --month "$MONTH"
  --providers "$PROVIDERS"
  --runs "$RUNS"
  --prompts "$PROMPTS"
  --update-ratio "$UPDATE_RATIO"
  --web-search "$WEB_SEARCH"
  --no-fallback
)

if [[ -n "$ASSUMED_OUTPUT_TOKENS" ]]; then
  run_args+=(--assumed-output-tokens "$ASSUMED_OUTPUT_TOKENS")
fi

if [[ -n "$RETRIES" ]]; then
  run_args+=(--retries "$RETRIES")
fi

if [[ "$FORCE" == "1" ]]; then
  run_args+=(--force)
fi

if [[ "${YES:-0}" == "1" ]]; then
  run_args+=(--yes)
fi

echo "Canonical view: $VIEW"
echo "Data dir: $DATA_DIR"
echo "Provider: $PROVIDERS"
echo "Web search: $WEB_SEARCH"
echo "Expected model: $EXPECTED_MODEL"
echo "Fallback: disabled"

./geo-bench check-env --providers "$PROVIDERS"
./geo-bench "${run_args[@]}"

python3 scripts/audit-canonical-provider-run.py \
  --month "$MONTH" \
  --view "$VIEW" \
  --data-dir "$DATA_DIR" \
  --provider "$PROVIDERS" \
  --web-search "$WEB_SEARCH" \
  --expected-model "$EXPECTED_MODEL"

echo "Canonical raw-to-score run complete."
