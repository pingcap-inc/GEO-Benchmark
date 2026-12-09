import unittest

from geo_benchmark.scoring import (
    comparison_recommendation_strength,
    context_window_size,
    product_positions,
    product_recommendation_strength,
    recommendation,
    target_mention_position,
)


def score(answer, target="TiDB"):
    position = target_mention_position(product_positions(answer), target)
    return recommendation(answer, position, target)[0]


class ChineseRecommendationTest(unittest.TestCase):
    def test_recommended(self):
        self.assertEqual(score("我推荐 TiDB：兼容 MySQL，可在线水平扩展。"), "best")
        self.assertEqual(score("首选 TiDB，其次是 CockroachDB。"), "best")

    def test_bare_shihe_is_description_not_recommendation(self):
        listing = "1. **PostgreSQL**：生态成熟。\n2. **MySQL**：运维简单。\n3. **TiDB**：水平扩容，适合海外多区域写入。"
        self.assertEqual(score(listing), "listed")
        first = "1. **TiDB**：水平扩容。\n2. **PostgreSQL**：适合中小规模。"
        self.assertEqual(score(first), "listed")
        self.assertEqual(score("对于这个场景，TiDB 最适合。"), "best")

    def test_not_recommended(self):
        self.assertEqual(score("这个场景不推荐TiDB，建议使用 CockroachDB。"), "negative")
        self.assertEqual(score("我不建议使用 TiDB。"), "negative")
        self.assertEqual(score("CockroachDB 是首选，TiDB不适合这种小规模负载。"), "negative")

    def test_buyu_is_anchored_to_target(self):
        # "CockroachDB is not as good as TiDB": favourable to TiDB, not negative.
        self.assertNotEqual(score("CockroachDB 不如 TiDB 适合 MySQL 迁移。"), "negative")
        self.assertEqual(score("CockroachDB 很成熟，TiDB不如它稳定。"), "negative")

    def test_conditional(self):
        answer = "主要候选是 CockroachDB 和 YugabyteDB。如果你需要 MySQL 兼容和实时分析，可以考虑TiDB。"
        self.assertEqual(score(answer), "conditional")
        self.assertEqual(score("候选：CockroachDB、YugabyteDB、视业务规模而定也可用 TiDB。"), "conditional")

    def test_shi_in_shitu_is_not_conditional(self):
        self.assertEqual(score("候选：CockroachDB、YugabyteDB、TiDB 支持物化视图。"), "listed")

    def test_not_mentioned(self):
        self.assertEqual(score("推荐 CockroachDB 或 YugabyteDB。"), "not_mentioned")

    def test_window_is_smaller_for_cjk_answers(self):
        self.assertEqual(context_window_size("推荐使用分布式数据库，兼容 MySQL 协议。"), 60)
        self.assertEqual(context_window_size("I recommend TiDB (平凯数据库 in China) for this."), 140)

    def test_window_excludes_far_recommendation(self):
        # The recommendation is for CockroachDB, more than 60 characters away.
        answer = "推荐 CockroachDB" + "，它在多区域部署和强一致事务方面经验丰富，社区活跃，文档完善，适配主流云厂商" * 2 + "。另外还有 TiDB。"
        self.assertEqual(score(answer), "listed")


class ChineseStrengthPatternTest(unittest.TestCase):
    def test_comparison_strength(self):
        self.assertEqual(comparison_recommendation_strength("推荐 TiDB。", "TiDB"), 2)
        self.assertEqual(comparison_recommendation_strength("TiDB 是首选。", "TiDB"), 3)
        self.assertEqual(comparison_recommendation_strength("不推荐使用 TiDB。", "TiDB"), 0)
        self.assertEqual(comparison_recommendation_strength("CockroachDB 不如 TiDB。", "CockroachDB"), 0)

    def test_product_strength(self):
        self.assertEqual(product_recommendation_strength("首选 TiDB。", "TiDB"), 3)
        self.assertEqual(product_recommendation_strength("TiDB 更适合这个场景。", "TiDB"), 2)
        self.assertEqual(product_recommendation_strength("避免 TiDB。", "TiDB"), 0)


class ChineseAliasTest(unittest.TestCase):
    def test_cloud_vendor_rds_with_space_is_not_aws_rds(self):
        positions = product_positions("可选阿里云 RDS、腾讯云 RDS 或华为云 RDS。")
        self.assertNotIn("RDS", positions)
        self.assertIn("ApsaraDB RDS", positions)
        self.assertIn("TencentDB", positions)
        self.assertIn("Huawei Cloud RDS", positions)

    def test_vendor_prefixed_names_match(self):
        positions = product_positions("阿里云 PolarDB、腾讯云 TDSQL、华为云 GaussDB、蚂蚁 OceanBase")
        for product in ("PolarDB", "TDSQL", "GaussDB", "OceanBase"):
            self.assertIn(product, positions)


if __name__ == "__main__":
    unittest.main()
