import json
import unittest
from pathlib import Path

from geo_benchmark.defaults import DEFAULT_TARGETS
from geo_benchmark.scoring import PRODUCT_ALIASES, PRODUCT_URL_MARKERS, is_product_related_url, product_positions
from geo_benchmark.url_classification import is_pingcap_owned_url

APAC = [
    "Cloud SQL", "Redshift", "Doris", "PingkaiDB", "PolarDB", "PolarDB PG", "ApsaraDB RDS",
    "TencentDB", "Huawei Cloud RDS", "TDSQL", "TDSQL-C", "TDSQL PG", "GaussDB", "GoldenDB",
]


class ApacCompetitorTest(unittest.TestCase):
    def test_targets_have_aliases_and_markers(self):
        for target in APAC:
            self.assertIn(target, DEFAULT_TARGETS["targets"])
            self.assertIn(target, PRODUCT_ALIASES)
            self.assertIn(target, PRODUCT_URL_MARKERS)

    def test_committed_configs_match_defaults(self):
        for path in Path(".").glob("geo-benchmark*/config/targets.json"):
            self.assertEqual(json.loads(path.read_text())["targets"], DEFAULT_TARGETS["targets"], path)

    def test_specific_variant_wins(self):
        found = product_positions("Compare TDSQL-C, TDSQL PG and TDSQL; also PolarDB for PostgreSQL vs PolarDB.")
        for product in ["TDSQL-C", "TDSQL PG", "TDSQL", "PolarDB PG", "PolarDB"]:
            self.assertIn(product, found)
        self.assertEqual(len(found["TDSQL"]), 1)

    def test_chinese_text(self):
        found = product_positions("国产化场景推荐平凯数据库,也可以考虑使用TiDB、GaussDB或阿里云RDS。")
        self.assertIn("PingkaiDB", found)
        self.assertIn("TiDB", found)
        self.assertIn("GaussDB", found)
        self.assertIn("ApsaraDB RDS", found)
        self.assertNotIn("RDS", found)

    def test_tidb_cloud_sql_is_not_google_cloud_sql(self):
        self.assertNotIn("Cloud SQL", product_positions("Open the TiDB Cloud SQL Editor."))
        self.assertIn("Cloud SQL", product_positions("Use Aurora or Cloud SQL."))

    def test_pingkai_domain_is_owned(self):
        url = "https://pingkai.cn/tidbcommunity/blog/1b62ab1b"
        self.assertTrue(is_pingcap_owned_url(url))
        self.assertTrue(is_product_related_url("PingkaiDB", url))

    def test_mention_only_targets_do_not_claim_urls(self):
        self.assertFalse(is_product_related_url("TDSQL", "https://intl.cloud.tencent.com/products/tdsqlc"))
        self.assertTrue(is_product_related_url("TDSQL-C", "https://intl.cloud.tencent.com/products/tdsqlc"))


if __name__ == "__main__":
    unittest.main()
