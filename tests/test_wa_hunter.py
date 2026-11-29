import random
import unittest

from wa_hunter import (
    ArrayGenerator, HuntStats, RunResult, comparison_outcome, confirmed_difference,
    coverage_markdown, differs, encode_case, encode_input, minimize, minimize_batch,
    should_log_iteration,
)


class WaHunterTests(unittest.TestCase):
    def test_encode_case(self):
        self.assertEqual(encode_case([3, 1, 4]), "3\n3 1 4\n")

    def test_encode_multi_array_input(self):
        self.assertEqual(
            encode_input([[3, 1, 4], [9, 2]], "multi_array"),
            "2\n3\n3 1 4\n2\n9 2\n",
        )

    def test_encode_single_array_compatibility(self):
        self.assertEqual(
            encode_input([[3, 1, 4]], "single_array"),
            "3\n3 1 4\n",
        )

    def test_all_strategies_are_covered_first(self):
        cfg = {
            "min_n": 1,
            "max_n": 8,
            "min_value": -10,
            "max_value": 10,
        }
        generator = ArrayGenerator(cfg, random.Random(7))
        observed = [generator.next_case()[0] for _ in generator.STRATEGIES]
        self.assertEqual(observed, generator.STRATEGIES)

    def test_minimize_deletes_and_shrinks(self):
        result, checks = minimize([8, 4, -99, 7], lambda a: any(x < 0 for x in a))
        self.assertEqual(result, [-1])
        self.assertGreater(checks, 0)

    def test_minimize_keeps_int64_precision(self):
        value = -(2**63)
        result, _ = minimize([value], lambda a: a[0] <= -(2**62), value, 2**63 - 1)
        self.assertEqual(result, [-(2**62)])

    def test_minimize_batch_removes_groups_then_shrinks_values(self):
        result, checks = minimize_batch(
            [[8, 4], [7, -99, 3], [5]],
            lambda cases: any(x < 0 for group in cases for x in group),
        )
        self.assertEqual(result, [[-1]])
        self.assertGreater(checks, 0)

    def test_minimize_batch_can_keep_two_groups_for_state_leak(self):
        result, _ = minimize_batch(
            [[9, 8], [7, 6], [5]],
            lambda cases: len(cases) >= 2,
        )
        self.assertEqual(len(result), 2)

    def test_hunt_stats_explain_strategy_coverage(self):
        stats = HuntStats()
        ok = RunResult("ok", "1", "", 0.5)
        timeout = RunResult("timeout", "", "", 10.0)
        stats.record("boundary", [[1, 2, 3]], ok, timeout)
        text = coverage_markdown(stats, 12.5)
        self.assertIn("Executed generated inputs: 1", text)
        self.assertIn("Test groups: 1", text)
        self.assertIn("Generated elements: 3", text)
        self.assertIn("| boundary | 1 |", text)
        self.assertIn("brute 1", text)

    def test_progress_log_keeps_coverage_checkpoints_and_failures(self):
        self.assertTrue(should_log_iteration(1, False, 25))
        self.assertTrue(should_log_iteration(25, False, 25))
        self.assertTrue(should_log_iteration(8, True, 25))
        self.assertFalse(should_log_iteration(8, False, 25))

    def test_oracle_failure_is_not_a_counterexample(self):
        solution = RunResult("ok", "1", "", 1.0)
        oracle = RunResult("timeout", "", "", 1000.0)
        self.assertEqual(comparison_outcome(solution, oracle), "oracle_failure")
        self.assertFalse(differs(solution, oracle))

    def test_candidate_failure_with_healthy_oracle_is_a_counterexample(self):
        solution = RunResult("runtime_error(1)", "", "boom", 1.0)
        oracle = RunResult("ok", "1", "", 1.0)
        self.assertEqual(comparison_outcome(solution, oracle), "candidate_failure")
        self.assertTrue(differs(solution, oracle))

    def test_confirmation_rejects_flaky_difference(self):
        mismatch = (RunResult("ok", "2", "", 1.0), RunResult("ok", "1", "", 1.0))
        same = (RunResult("ok", "1", "", 1.0), RunResult("ok", "1", "", 1.0))
        runs = iter([mismatch, same])
        self.assertFalse(confirmed_difference(lambda: next(runs), 2))

    def test_confirmation_accepts_stable_difference(self):
        mismatch = (RunResult("ok", "2", "", 1.0), RunResult("ok", "1", "", 1.0))
        self.assertTrue(confirmed_difference(lambda: mismatch, 2))


if __name__ == "__main__":
    unittest.main()
