"""eval_metrics 离线单测：含 URL 末尾斜杠/大小写归一与边界。"""

from __future__ import annotations

import os
import sys
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from eval_metrics import dcg_at_k, mrr, ndcg_at_k, recall_at_k  # noqa: E402


class NormalizedGradesTests(unittest.TestCase):
    def setUp(self):
        self.grades = {"HTTPS://Example.COM/a/": 3, "https://example.com/b": 2, "https://example.com/c": 0}

    def test_trailing_slash_and_case_match(self):
        ranked = ["https://example.com/a/", "http://other.test/x", "https://example.com/b/"]
        self.assertGreater(dcg_at_k(ranked, self.grades, 10), 0)
        self.assertAlmostEqual(mrr(ranked, self.grades), 1.0)
        self.assertAlmostEqual(recall_at_k(ranked, self.grades, 20), 1.0)
        self.assertGreater(ndcg_at_k(ranked, self.grades, 10), 0.0)

    def test_k_cutoff_applies_to_recall_and_dcg(self):
        ranked = ["https://example.com/z"] * 11 + ["https://example.com/a/"]
        self.assertEqual(recall_at_k(ranked, self.grades, 10), 0.0)
        self.assertEqual(dcg_at_k(ranked, self.grades, 10), 0.0)

    def test_empty_or_zero_grades_do_not_divide_by_zero(self):
        self.assertEqual(ndcg_at_k(["https://example.com/a"], {}, 10), 0.0)
        self.assertEqual(ndcg_at_k(["https://example.com/a"], {"https://example.com/a": 0}, 10), 0.0)
        self.assertEqual(recall_at_k([], self.grades, 20) >= 0.0, True)


if __name__ == "__main__":
    unittest.main()
