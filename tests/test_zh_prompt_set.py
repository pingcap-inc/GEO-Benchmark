import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from geo_benchmark.cli import load_prompts, prepare
from geo_benchmark.io_utils import canonical_data_root, stable_hash

MODULE_PATH = Path(__file__).resolve().parents[1] / "tools" / "build_prompts.py"
SPEC = importlib.util.spec_from_file_location("build_prompts", MODULE_PATH)
build_prompts = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build_prompts)

SHEET = "https://docs.google.com/spreadsheets/d/zh-sheet"


def zh_row(rank, text, branded="Non-branded", cluster="MySQL Scale & Migration"):
    return [str(rank), text, branded, cluster, "Consideration", "Backend / App Engineer", "50"]


class CanonicalRootTest(unittest.TestCase):
    def test_roots(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "geo-benchmark" / "prompts").mkdir(parents=True)
            # Before the zh set exists everything maps to the English root.
            self.assertEqual(canonical_data_root(base / "geo-benchmark-zh-on"), base / "geo-benchmark")
            (base / "geo-benchmark-zh" / "prompts").mkdir(parents=True)
            (base / "geo-benchmark-deepseek").mkdir()  # sibling without prompts is skipped
            cases = {
                "geo-benchmark": "geo-benchmark",
                "geo-benchmark-zh": "geo-benchmark-zh",
                "geo-benchmark-zh-on": "geo-benchmark-zh",
                "geo-benchmark-zh-off": "geo-benchmark-zh",
                "geo-benchmark-websearch-on": "geo-benchmark",
                "geo-benchmark-openai": "geo-benchmark",
                "geo-benchmark-deepseek-smoke": "geo-benchmark",
            }
            for name, expected in cases.items():
                self.assertEqual(canonical_data_root(base / name), base / expected, name)


class BuildZhPromptsTest(unittest.TestCase):
    def test_zh_fields(self):
        prompt = build_prompts.build([zh_row(1, "MySQL 兼容的水平扩展方案有哪些？")], "2026-12", "zh", SHEET)[0]
        self.assertEqual(prompt["prompt_id"], "zh_mysqlscale_001")
        self.assertEqual(prompt["language"], "zh")
        self.assertEqual(prompt["region"], "CN")
        self.assertEqual(prompt["source"]["source_evidence_urls"], [SHEET])
        self.assertEqual(prompt["group"], "discovery")

    def test_english_unchanged(self):
        prompt = build_prompts.build([zh_row(1, "Best database for scale")], "2026-12")[0]
        self.assertEqual(prompt["prompt_id"], "stable_mysqlscale_001")
        self.assertEqual(prompt["region"], "US")
        self.assertNotIn("language", prompt)

    def test_zh_requires_sheet_url(self):
        with self.assertRaises(SystemExit):
            build_prompts.build([zh_row(1, "分布式数据库选型")], "2026-12", "zh")

    def test_chinese_rows_are_not_false_duplicates(self):
        import io
        from contextlib import redirect_stdout

        out = io.StringIO()
        with redirect_stdout(out):
            build_prompts.build(
                [zh_row(1, "分布式数据库选型"), zh_row(2, "HTAP 数据库怎么选"), zh_row(3, "分布式数据库选型")],
                "2026-12", "zh", SHEET,
            )
        self.assertEqual(out.getvalue().count("duplicate wording"), 1)
        self.assertIn("row 3 matches row 1", out.getvalue())

    def test_chinese_comparison_markers(self):
        rows = [
            zh_row(1, "TiDB 和 OceanBase 对比，哪个好？", branded="Branded", cluster="Competitive Comparisons"),
            zh_row(2, "TiDB 还是 CockroachDB？", branded="Branded", cluster="Competitive Comparisons"),
            zh_row(3, "TiDB 支持哪些 MySQL 语法？", branded="Branded", cluster="TiDB Brand & Definitions"),
        ]
        groups = [p["group"] for p in build_prompts.build(rows, "2026-12", "zh", SHEET)]
        self.assertEqual(groups, ["comparison", "comparison", "accuracy"])

    def test_going_global_comparison_markers(self):
        rows = [
            zh_row(1, "TiDB Cloud 和 Aurora MySQL 应该怎么选？", branded="Branded", cluster="Competitive Comparisons"),
            zh_row(2, "TiDB Cloud Lake、ClickHouse 和 Redshift 应该如何筛选？", branded="Branded", cluster="Competitive Comparisons"),
            zh_row(3, "TiDB Cloud Lake、Snowflake 和 Databricks 分别适合什么工作负载？", branded="Branded", cluster="Competitive Comparisons"),
            zh_row(4, "如何对 TiDB Cloud 与已入围的 OLTP 数据库进行测试？", branded="Branded", cluster="Competitive Comparisons"),
            zh_row(5, "迁到 TiDB Cloud 前应该验证哪些 SQL？", branded="Branded", cluster="MySQL Scale & Migration"),
        ]
        groups = [p["group"] for p in build_prompts.build(rows, "2026-12", "zh", SHEET)]
        self.assertEqual(groups, ["comparison"] * 4 + ["accuracy"])


class PromptSetHashTest(unittest.TestCase):
    def test_saved_hashes_match_runtime_hash(self):
        # Reports print the saved hash next to the runtime one; Chinese text
        # must hash the same way in tools/build_prompts.py and io_utils.
        repo = Path(__file__).resolve().parents[1]
        for hash_file in list(repo.glob("geo-benchmark/prompts/*/prompt_set_hash.txt")) + list(
            repo.glob("geo-benchmark-zh/prompts/*/prompt_set_hash.txt")
        ):
            data = json.loads((hash_file.parent / "prompts.json").read_text(encoding="utf-8"))
            prompts = data["prompts"] if isinstance(data, dict) else data
            self.assertEqual(hash_file.read_text().strip(), stable_hash(prompts), hash_file)

    def test_builder_hash_matches_runtime_for_chinese(self):
        sample = [{"prompt_text": "出海做 AI Agent 产品，用什么数据库？"}]
        self.assertEqual(build_prompts.stable_hash(sample), stable_hash(sample))


class PrepareZhSetTest(unittest.TestCase):
    def test_missing_month_is_not_generated(self):
        with tempfile.TemporaryDirectory() as tmp:
            zh = Path(tmp) / "geo-benchmark-zh"
            (zh / "prompts").mkdir(parents=True)
            with self.assertRaisesRegex(SystemExit, "No prompts for 2026-12"):
                prepare(Path(tmp) / "geo-benchmark-zh-on", "2026-12", 120, 0.3, force=False)
            self.assertFalse((zh / "prompts" / "2026-12").exists())

    def test_run_dir_reads_zh_prompts(self):
        with tempfile.TemporaryDirectory() as tmp:
            month_dir = Path(tmp) / "geo-benchmark-zh" / "prompts" / "2026-12"
            month_dir.mkdir(parents=True)
            prompts = build_prompts.build([zh_row(1, "分布式数据库选型")], "2026-12", "zh", SHEET)
            (month_dir / "prompts.json").write_text(json.dumps(prompts, ensure_ascii=False), encoding="utf-8")
            run_dir = Path(tmp) / "geo-benchmark-zh-on"
            prepare(run_dir, "2026-12", 120, 0.3, force=False)  # existing month: no error, no regeneration
            loaded = load_prompts(run_dir, "2026-12")
            self.assertEqual([p["prompt_id"] for p in loaded], ["zh_mysqlscale_001"])
            self.assertEqual(loaded[0]["language"], "zh")


if __name__ == "__main__":
    unittest.main()
