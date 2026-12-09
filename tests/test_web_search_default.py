import tempfile
import unittest
from pathlib import Path

from geo_benchmark.cli import main, prepare, resolve_web_search_mode, saved_web_search_mode
from geo_benchmark.io_utils import read_json, write_jsonl


class WebSearchDefaultTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        prepare(self.root, "2026-12", 5, 0.3, force=False)

    def tearDown(self):
        self.tmp.cleanup()

    def estimate_mode(self, *args):
        main(["--data-dir", str(self.root), "estimate-cost", "--month", "2026-12", "--prompts", "5", *args])
        estimate = read_json(self.root / "reports" / "2026-12" / "planned_cost_summary.json")
        return {row["provider"]: row["web_search_mode"] for row in estimate["providers"]}

    def test_cli_without_flag_follows_fixed_mode(self):
        self.assertEqual(self.estimate_mode("--providers", "doubao-zh-on"), {"doubao-zh-on": "on"})
        self.assertEqual(self.estimate_mode("--providers", "doubao-zh-off"), {"doubao-zh-off": "off"})

    def test_cli_without_flag_keeps_off_for_other_providers(self):
        self.assertEqual(self.estimate_mode("--providers", "openai"), {"openai": "off"})

    def test_cli_conflicting_flag_stops(self):
        with self.assertRaises(SystemExit):
            self.estimate_mode("--providers", "doubao-zh-on", "--web-search", "off")

    def test_fixed_on_providers_default_to_on(self):
        self.assertEqual(resolve_web_search_mode(self.root, ["doubao-zh-on"], None), "on")
        self.assertEqual(resolve_web_search_mode(self.root, ["deepseek-zh-on"], None), "on")

    def test_fixed_off_providers_default_to_off(self):
        self.assertEqual(resolve_web_search_mode(self.root, ["doubao-zh-off"], None), "off")

    def test_other_providers_keep_off_default(self):
        self.assertEqual(resolve_web_search_mode(self.root, ["openai", "anthropic"], None), "off")
        self.assertEqual(resolve_web_search_mode(self.root, ["mock"], None), "off")

    def test_explicit_flag_still_applies_to_optional_providers(self):
        self.assertEqual(resolve_web_search_mode(self.root, ["openai"], "on"), "on")

    def test_matching_flag_is_accepted(self):
        self.assertEqual(resolve_web_search_mode(self.root, ["doubao-zh-on"], "on"), "on")

    def test_conflicting_flag_stops(self):
        with self.assertRaisesRegex(SystemExit, "conflicts with doubao-zh-on"):
            resolve_web_search_mode(self.root, ["doubao-zh-on"], "off")

    def test_mixed_fixed_modes_stop(self):
        with self.assertRaisesRegex(SystemExit, "different fixed web search modes"):
            resolve_web_search_mode(self.root, ["doubao-zh-on", "doubao-zh-off"], None)

    def test_score_default_follows_saved_answers(self):
        run_dir = self.root / "runs" / "2026-12"
        self.assertEqual(saved_web_search_mode(self.root, "2026-12", None), "off")
        write_jsonl(run_dir / "raw_answers.jsonl", [{"web_search_mode": "on"}, {"web_search_mode": "on"}])
        self.assertEqual(saved_web_search_mode(self.root, "2026-12", None), "on")
        self.assertEqual(saved_web_search_mode(self.root, "2026-12", "off"), "off")
        write_jsonl(run_dir / "raw_answers.jsonl", [{"web_search_mode": "on"}, {"web_search_mode": "off"}])
        self.assertEqual(saved_web_search_mode(self.root, "2026-12", None), "off")


if __name__ == "__main__":
    unittest.main()
