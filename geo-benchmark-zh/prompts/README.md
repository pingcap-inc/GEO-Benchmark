# Chinese prompt set

Monthly Chinese prompts live here as `<month>/prompts.json`, separate from the
English set in `geo-benchmark/prompts/`. Because this folder exists,
`geo-benchmark-zh` is its own prompt root, and run folders named
`geo-benchmark-zh-*` (for example `geo-benchmark-zh-on`) read their prompts
from here. English runs are unaffected.

Build a month from the Chinese sheet (same columns as the English sheet):

    cd tools
    python3 build_prompts.py --language zh --tsv rows_zh.tsv --month 2026-12 \
        --sheet-url <zh sheet URL> --out-dir ../geo-benchmark-zh/prompts/2026-12
