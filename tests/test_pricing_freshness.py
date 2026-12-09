import json
import unittest
import warnings
from datetime import date
from pathlib import Path

from geo_benchmark.costs import PRICING_MAX_AGE_DAYS, pricing_stale
from geo_benchmark.defaults import DEFAULT_PRICING

ROOT = Path(__file__).resolve().parents[1]
PRICING_FILES = [ROOT / "geo-benchmark/config/pricing.json", ROOT / "geo-benchmark-zh/config/pricing.json"]
SEARCH_ON_MODELS = ["deepseek-v4.1-flash-1017", "doubao-seed-2-1-pro-260915"]


class PricingStaleTest(unittest.TestCase):
    def test_recent_price_is_not_stale(self):
        price = {"checked_on": "2026-12-09"}
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            self.assertFalse(pricing_stale(price, "m", today=date(2026, 12, 20)))

    def test_old_price_is_stale_and_warns(self):
        price = {"checked_on": "2026-12-09", "source": "https://example.test/pricing"}
        today = date.fromordinal(date(2026, 12, 9).toordinal() + PRICING_MAX_AGE_DAYS + 1)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            self.assertTrue(pricing_stale(price, "m", today=today))
        self.assertTrue(any("https://example.test/pricing" in str(w.message) for w in caught))

    def test_price_without_date_is_not_flagged(self):
        self.assertFalse(pricing_stale({"input_per_1m": 1.0}, "m", today=date(2030, 1, 1)))


class SearchOnPricingTest(unittest.TestCase):
    def test_search_on_models_are_priced_and_dated(self):
        for model in SEARCH_ON_MODELS:
            price = DEFAULT_PRICING["models"][model]
            self.assertIsNotNone(price["input_per_1m"], model)
            self.assertIsNotNone(price["output_per_1m"], model)
            date.fromisoformat(price["checked_on"])

    def test_config_files_match_defaults(self):
        for path in PRICING_FILES:
            config = json.loads(path.read_text())
            self.assertEqual(config["pricing_version"], DEFAULT_PRICING["pricing_version"], path)
            for model in SEARCH_ON_MODELS:
                self.assertEqual(config["models"][model], DEFAULT_PRICING["models"][model], f"{path}: {model}")

    def test_usd_rates_follow_native_rates(self):
        # Catches a native price or exchange rate updated without the USD rate.
        for model, price in DEFAULT_PRICING["models"].items():
            if "native_currency" not in price:
                continue
            fx = price["fx_cny_per_usd"]
            for usd_key, native_key in [
                ("input_per_1m", "native_input_per_1m"),
                ("output_per_1m", "native_output_per_1m"),
                ("web_search_fee", "native_web_search_fee"),
            ]:
                self.assertAlmostEqual(price[usd_key], price[native_key] / fx, places=4, msg=f"{model} {usd_key}")


if __name__ == "__main__":
    unittest.main()
