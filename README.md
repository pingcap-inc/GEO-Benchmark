# GEO Benchmark Suite

A repeatable benchmark for measuring how AI answer engines mention, cite, and recommend database products in realistic buying scenarios.

## Metrics

### Scoring cohort and saved-answer rescore

The default cohort scores TiDB and every product recognized by
`geo_benchmark/scoring.py` (36 targets total), including managed SQL,
distributed SQL, vector/search, analytics, and PostgreSQL/MySQL. This is a
fixed measurement cohort, not a claim that every product competes directly
with TiDB for every prompt. Compare products within relevant prompt groups;
mention, citation, and recommendation rates have different meanings. The
cohort includes all products recognized by the current parser, including
incumbents. Newly named products need aliases and URL markers as well as a
target entry. `targets.json` in each canonical data directory and
`DEFAULT_TARGETS` have the same list.

To rescore saved ChatGPT, Claude, and Gemini answers without collecting new
model answers or invoking a paid fact judge, restore each provider's
`runs/<month>/raw_answers.jsonl` and run from the repository root:

```bash
python scripts/rescore-saved-answers.py --month 2026-09
```

The script checks for successful raw answers from all three providers before
writing any reports. It then creates one uploadable ZIP at
`reports/2026-09/geo-benchmark-reports-2026-09.zip`, with an index, manifest,
full provider reports, competitor breakdowns, and saved raw answers. Use
repeatable `--data-dir DIR` arguments when runs are
stored elsewhere. Existing `scored_answers.jsonl` and CSV files do not contain
the full answer text and cannot reconstruct scores for new targets. The
historical six-target reports committed to this repository are therefore
unchanged until their raw answers are restored. The `score` command also
rescores a single run directory offline, with `--web-search on` where needed.

To package already generated ChatGPT, Claude, and Gemini reports without
rescoring:

```bash
python scripts/package-reports.py --month 2026-09
```

The packager requires reports for all three providers with the same target
set, so it cannot silently bundle mismatched competitor cohorts. Use
`--allow-partial` only when you intentionally want an incomplete archive.

### Human review reports

Every run, rescore, retry, and report refresh produces `answer-review.html` and
`answer-review.md` in `<data-dir>/reports/<month>/`. Open the HTML file in a browser
for full answers, citation links, captured search queries, per-target scores,
and saved fact-judge explanations. Failed answers and missing evidence are labeled.
Fact references reflect the configuration when the report is generated, not a
historical snapshot. Saved judge explanations may already be truncated.

To regenerate these files from existing results without API calls:

```bash
./geo-bench --data-dir geo-benchmark-live-canary-search report --month 2026-09
open geo-benchmark-live-canary-search/reports/2026-09/answer-review.html
```

### Cited-domain reports

Every report refresh also produces `cited-domains.html`,
`cited-domain-summary.csv`, and `cited-domain-details.csv`. The offline HTML
report ranks domains by unique prompts and can be filtered by brand class,
prompt group and type, provider, panel, source type, recommended product, and
whether TiDB appeared. Recommendation labels describe products recommended in
answers that cite the domain; they do not claim that the citation caused the
recommendation.

The HTML escapes model content and works offline; source links open only when clicked.

### Monthly prompt research

After a completed benchmark run, the optional prompt research workflow combines
aggregated internal questions, Semrush and DataForSEO external signals, and
captured model fan-out queries. Themes must appear in at least two of the three
signal groups. The command writes up to 20 review candidates and never edits the
approved prompt set.

```bash
MONTH=2026-09 PROVIDERS=openai,anthropic,gemini,perplexity WEB_SEARCH=on \
PROMPT_RESEARCH=on ./scripts/run-benchmark-workflow.sh
```

External responses are cached to avoid repeat charges. See
[`docs/monthly-prompt-research.md`](docs/monthly-prompt-research.md) for seed
governance, internal-input format, API configuration, scoring, and outputs.

### Metric definitions

Reports describe only saved scored answers, which can be a subset of the monthly
prompt list. Coverage tables show the number of eligible answer rows. A metric
with no eligible observations is `N/A` (JSON `null`, CSV empty); a measured zero
remains `0`. Branded prompts are excluded from visibility metrics. The Coverage
section and `cluster-coverage.csv` warn when a target/cluster has fewer than the
configured `minimum_non_branded_prompts_per_cluster` (default 3).

Planned costs honor `--only-prompt-ids` and `--only-prompt-type` on both `run`
and `estimate-cost`. They estimate fresh collection for that selection, excluding
judge calls, retries, and fallback. Output-token and search-count assumptions
default to observed per-answer averages from the previous saved
`cost_summary.json` for that provider, then fall back to `models.json`. Search
fees and token costs are reported separately. These estimates are not spending
limits. Saved-answer costs cover successful stored answers; judge costs cover
the latest scoring invocation. Neither is a lifetime billing ledger.
Unknown model pricing produces an unknown total rather than a zero-dollar cost. Prices with a `checked_on` date older than 45 days are flagged `pricing_stale` and warn with the source to re-check; update the price and `checked_on` together.

- Mention Rate: how often a product appears in eligible non-branded answers.
- Prominence Score: how early a product appears, weighted by position and prompt intent.
- Citation Authority: whether product claims are backed by credible, fresh, accurate sources.
- Recommendation Rate: whether a product is actually recommended, not just listed.
- Recommended Products: every clearly recommended product in an answer, ordered by explicit preference; neutral lists and tied "it depends" answers remain empty.
- Comparison Win Rate: how often a product is the explicit winner in valid comparison answers; conditional and no-clear-winner answers are reported separately and excluded from its denominator.

## Quick Start

```bash
cp .env.example .env.local
./geo-bench check-env --providers openai,anthropic

MONTH=2026-08 PROVIDERS=openai,anthropic RUNS=1 ./scripts/run-benchmark-workflow.sh
```

Any run that uses a paid provider prints the planned-cost estimate and asks for
confirmation before making a single API call. Set `YES=1` (or pass `--yes` to
`geo-bench run`) to skip the prompt in non-interactive shells; a paid run started
without a TTY and without `--yes` aborts before spending. Mock-only runs never prompt.

Run with provider web search:

```bash
MONTH=2026-08 PROVIDERS=openai,anthropic WEB_SEARCH=on RUNS=1 ./scripts/run-benchmark-workflow.sh
```

Run a no-cost local smoke test:

```bash
DATA_DIR=geo-benchmark-dry-run MONTH=2026-09 PROVIDERS=mock RUNS=1 FACT_JUDGE=mock ./scripts/run-benchmark-workflow.sh
```

`FACT_JUDGE=mock` exercises v2 fact selection, review gates, qualifier scope,
structured verdicts, caching, scoring, and reporting without an API key. It
writes semantic accuracy beside the legacy substring score rather than replacing it.

### First paid live test (small set)

Before the full run, validate the live chain (provider auth, real API call,
citation extraction, scoring, reporting) on a few prompts for a few cents. Use an
isolated data dir and a prompt filter; do not use the canonical script, which has
no prompt selection and audits the full month.

```bash
./geo-bench check-env --providers openai
DATA_DIR=geo-benchmark-livetest MONTH=2026-09 PROVIDERS=openai WEB_SEARCH=on RUNS=1 \
  ONLY_PROMPT_IDS=stable_agentinfra_001,stable_agentinfra_002,stable_agentinfra_004 \
  ./scripts/run-benchmark-workflow.sh
```

Leave `YES` unset the first time so the confirmation gate prints the estimate and
prompts before spending. The `geo-benchmark-` prefix keeps this dir reading the
committed prompts and fact base while keeping test answers out of the canonical
dirs. To also exercise the semantic judge, add `FACT_JUDGE=live
FACT_JUDGE_PROVIDER=openai` (requires approved fact coverage). Scale up by adding
providers and dropping `ONLY_PROMPT_IDS` for the full set; the current month has
219 prompts, so a full four-provider search-on run is materially more than the
120-prompt months. Confirm the estimate, then pass `YES=1` for the full run.

When the semantic judge is enabled, the workflow creates that month's fact
coverage CSV from the canonical prompt list. It reuses an approved mapping only
when both the prompt ID and exact prompt text are unchanged. New or edited
branded prompts are marked `needs_review`, and the run stops before any provider
calls until a reviewer assigns a disposition and sets `mapping_status=approved`.

## Key Files

- Prompts: `geo-benchmark/prompts/2026-08/prompts.json`
- Anthropic report: `geo-benchmark/reports/2026-08/llm-report.md`
- OpenAI report: `geo-benchmark-openai/reports/2026-08/llm-report.md`
- Web search on report: `geo-benchmark-websearch-on/reports/2026-08/llm-report.md`
- Filterable source report: `<data-dir>/reports/<month>/cited-domains.html`
- Canonical KPI report: `docs/geo-benchmark-2026-08-canonical-kpi.md`

Raw answer files are intentionally not published. Reports and scored outputs are included for review and comparison.

## Canonical Report Regeneration

Run a canonical raw-to-score benchmark for exactly one provider/mode view:

```bash
VIEW=openai-on MONTH=2026-08 FORCE=1 ./scripts/run-canonical-provider-benchmark.sh
VIEW=openai-off MONTH=2026-08 FORCE=1 ./scripts/run-canonical-provider-benchmark.sh
VIEW=anthropic-on MONTH=2026-08 FORCE=1 ./scripts/run-canonical-provider-benchmark.sh
VIEW=anthropic-off MONTH=2026-08 FORCE=1 ./scripts/run-canonical-provider-benchmark.sh
VIEW=gemini-on MONTH=2026-08 FORCE=1 ./scripts/run-canonical-provider-benchmark.sh
VIEW=gemini-off MONTH=2026-08 FORCE=1 ./scripts/run-canonical-provider-benchmark.sh
VIEW=perplexity-on MONTH=2026-08 FORCE=1 ./scripts/run-canonical-provider-benchmark.sh
VIEW=deepseek-on MONTH=2026-08 FORCE=1 ./scripts/run-canonical-provider-benchmark.sh
VIEW=deepseek-off MONTH=2026-08 FORCE=1 ./scripts/run-canonical-provider-benchmark.sh
```

This command collects raw answers, scores them, writes reports, and audits that the run has one successful answer per prompt in that month's prompt set (six scored target rows each), the expected provider/mode, and the expected model. The expected answer count is derived from the month's `prompts.json`; override it with `--expected-answers` on `audit-canonical-provider-run.py` if needed. Fallback is disabled for canonical runs.
For OpenAI, canonical on/off runs both use the Responses API; the only intended difference is whether the web search tool is enabled.
Gemini grounds through the `google_search` tool, so it has both `gemini-on` and `gemini-off` views; Perplexity Sonar is always web-grounded, so its only canonical view is `perplexity-on`.
DeepSeek runs through DeepSeek's Anthropic-compatible endpoint (`DEEPSEEK_API_KEY`), with thinking mode off by default (`"thinking": "enabled"` in `models.json` turns it on). `deepseek-on` writes to `geo-benchmark-websearch-on` and `deepseek-off` to `geo-benchmark-deepseek`. Pricing also covers `deepseek-v4-pro`, so changing the model in `models.json` keeps cost estimates working.

DeepSeek is also available through Alibaba Cloud Model Studio (Beijing) as `deepseek-zh-on` (`deepseek-v4.1-flash-1017`, the only model documented with the `web_search` tool) and `deepseek-zh-off` (`deepseek-v4.1-flash`). These use `DASHSCOPE_API_KEY` and `DASHSCOPE_WORKSPACE_ID` (the workspace ID fills `{WorkspaceId}` in `base_url`). Search is fixed per entry in `models.json`, and `--web-search` defaults to that mode for these entries (and for Doubao below), so `deepseek-zh-on` searches and its answers are labelled `on` without the flag. A contradicting flag stops the run; other providers still default to `off`. Thinking is off by default (`"thinking": "enabled"` sends `enable_thinking: true`). Prompts or model entries with `"language": "zh"` get the Chinese system prompt, and scoring recognises Chinese recommendation, negative and conditional wording. These entries have no canonical view yet. `deepseek-v4.1-flash-1017` is priced at the Singapore (International) peak rate; `deepseek-v4.1-flash` (search off) is still `null`, so its estimates report as unknown.

The Chinese models run on a separate Chinese prompt set in `geo-benchmark-zh/prompts/<month>/prompts.json`, built from its own sheet with `tools/build_prompts.py --language zh` (see `geo-benchmark-zh/prompts/README.md`). Run folders named `geo-benchmark-zh-*` read that set; every other `geo-benchmark-*` folder still reads the English set, so English runs and KPIs are unchanged. A missing Chinese month stops the run rather than being generated from English seeds. For example:

```bash
./geo-bench --data-dir geo-benchmark-zh-on run --month 2026-12 --providers deepseek-zh-on
./geo-bench --data-dir geo-benchmark-zh-off run --month 2026-12 --providers deepseek-zh-off
```

Doubao runs through Volcano Engine Ark (China, `https://ark.cn-beijing.volces.com/api/v3`) as `doubao-zh-on` and `doubao-zh-off`, using `ARK_API_KEY`. It uses Ark's Responses API with the `web_search` tool and `"sources": ["doubao"]` (from `web_search_sources` in `models.json`; Ark returns `ToolNotOpen` without an activated source), and thinking is off by default (`"thinking": {"type": "disabled"}`; `"thinking": "enabled"` in `models.json` turns it on). Set `model` to the model or endpoint ID (`ep-...`) activated in the Ark console; the default `doubao-seed-2-1-pro-260915` is confirmed working on our account. Pricing is Ark's published RMB rate converted to USD (`fx_cny_per_usd` in `pricing.json`); the search fee is the public-web rate, since the Doubao Search Custom rate is not published. Run it on the Chinese prompt set the same way:

```bash
./geo-bench --data-dir geo-benchmark-zh-doubao-on run --month 2026-12 --providers doubao-zh-on
./geo-bench --data-dir geo-benchmark-zh-doubao-off run --month 2026-12 --providers doubao-zh-off
```

The audit step runs after local collection because raw answer files are not committed to this repository.

Regenerate the canonical KPI report from committed scored outputs:

```bash
python3 scripts/generate-canonical-kpi-report.py --month 2026-08
```

The default report includes four provider/mode KPI views plus Anthropic on/off and OpenAI on/off comparisons.

Generate one provider/mode view:

```bash
python3 scripts/generate-canonical-kpi-report.py --month 2026-08 --view anthropic-on --comparison none
```

Valid views: `anthropic-on`, `openai-on`, `anthropic-off`, `openai-off`.
Valid comparisons: `anthropic`, `openai`, `all`, `none`.
Do not manually blend providers for executive readouts.
