import hashlib
import io
import sqlite3
import time
import unittest
from pathlib import Path

from server import app
from server.core import (
    ArrayGenerator, comparison_outcome, confirmed_difference, differs, minimize, minimize_batch,
)


class OracleValidationTests(unittest.TestCase):
    def test_server_uses_shared_generator(self):
        self.assertIs(app.Generator, ArrayGenerator)

    def test_accepts_bounded_cpp_oracle(self):
        result = app.validate_oracle({
            "supported": True,
            "reason": "simple reference",
            "brute_cpp": "#include <iostream>\nint main(){int n;std::cin>>n;std::cout<<n;}",
            "min_n": 1,
            "max_n": 10,
            "min_value": -5,
            "max_value": 5,
            "assumptions": ["single case"],
            "review_notes": "check output semantics",
        })
        self.assertEqual(result["max_n"], 10)
        self.assertIn("single case", result["notes"])

    def test_rejects_unsupported_problem(self):
        with self.assertRaisesRegex(RuntimeError, "暂不支持"):
            app.validate_oracle({"supported": False, "reason": "graph input"})

    def test_rejects_system_calls(self):
        with self.assertRaisesRegex(RuntimeError, "禁止"):
            app.validate_oracle({
                "supported": True,
                "brute_cpp": "int main(){system(\"id\");}",
                "min_n": 1, "max_n": 2, "min_value": 0, "max_value": 1,
            })

    def test_accepts_signed_int64_limits(self):
        result = app.validate_oracle({
            "supported": True,
            "brute_cpp": "#include <iostream>\nint main(){long long x;std::cin>>x;}",
            "min_n": 1,
            "max_n": app.MAX_TEST_N,
            "min_value": app.INT64_MIN,
            "max_value": app.INT64_MAX,
        })
        self.assertEqual(result["min_value"], -(2**63))
        self.assertEqual(result["max_value"], 2**63 - 1)

    def test_server_minimize_keeps_int64_precision(self):
        value = app.INT64_MIN
        result, _ = minimize([value], lambda a: a[0] <= -(2**62), value, app.INT64_MAX)
        self.assertEqual(result, [-(2**62)])

    def test_server_minimizer_respects_check_budget(self):
        values = list(range(30))
        _, checks = minimize(values, lambda _: False, -100, 100, max_checks=app.MAX_MINIMIZE_CHECKS)
        self.assertLessEqual(checks, app.MAX_MINIMIZE_CHECKS)

    def test_large_n_reduces_iteration_budget(self):
        self.assertEqual(app.MAX_TEST_N, 100000)
        self.assertEqual(app.bounded_iterations(100, 100000), 10)
        self.assertEqual(app.bounded_iterations(100, 10000), 100)
        self.assertEqual(app.bounded_iterations(100, 10000, 10), 10)

    def test_batch_text_encodes_t_and_each_array(self):
        self.assertEqual(
            app.batch_text([[1, 2], [3]], "multi_array"),
            "2\n2\n1 2\n1\n3\n",
        )

    def test_server_batch_minimize_removes_irrelevant_groups(self):
        result, checks = minimize_batch(
            [[8], [7, -99], [6]],
            lambda cases: any(x < 0 for group in cases for x in group),
            -100, 100,
        )
        self.assertEqual(result, [[-1]])
        self.assertGreater(checks, 0)

    def test_oracle_timeout_is_inconclusive_not_difference(self):
        solution = {"status": "ok", "output": "1"}
        oracle = {"status": "timeout", "output": ""}
        self.assertEqual(comparison_outcome(solution, oracle), "oracle_failure")
        self.assertFalse(differs(solution, oracle))

    def test_confirmation_requires_repeatable_output(self):
        first = ({"status": "ok", "output": "2"}, {"status": "ok", "output": "1"})
        second = ({"status": "ok", "output": "3"}, {"status": "ok", "output": "1"})
        runs = iter([first, second])
        self.assertFalse(confirmed_difference(lambda: next(runs), attempts=2))

    def test_budget_recommendation_reduces_large_jobs(self):
        iterations, text = app.budget_recommendation(10, 10000, 100)
        self.assertEqual(iterations, 10)
        self.assertIn("自动采用 10 轮", text)

    def test_visual_format_selector_contains_both_examples(self):
        html = app.format_choice_fields()
        self.assertIn('value="multi_array"', html)
        self.assertIn('value="single_array"', html)
        self.assertIn("n1", html)

    def test_rejects_ai_range_expansion(self):
        data = {
            "supported": True,
            "brute_cpp": "#include <iostream>\nint main(){return 0;}",
            "min_t": 1, "max_t": 2, "min_n": 1, "max_n": 12,
            "min_value": 1, "max_value": 2000000,
        }
        allowed = {"min_t": 1, "max_t": 10, "min_n": 1, "max_n": 10000, "min_value": 1, "max_value": 20000}
        with self.assertRaisesRegex(RuntimeError, "擅自扩大"):
            app.validate_oracle(data, allowed)

    def test_accepts_ai_range_subset(self):
        data = {
            "supported": True,
            "brute_cpp": "#include <iostream>\nint main(){return 0;}",
            "min_t": 1, "max_t": 2, "min_n": 1, "max_n": 12,
            "min_value": 1, "max_value": 20000,
        }
        allowed = {"min_t": 1, "max_t": 10, "min_n": 1, "max_n": 10000, "min_value": 1, "max_value": 20000}
        self.assertEqual(app.validate_oracle(data, allowed)["max_value"], 20000)


class PaymentAccessTests(unittest.TestCase):
    def test_delivery_is_locked_until_paid(self):
        row = {"paid_at": None}
        self.assertFalse(app.can_view_delivery(row, {"is_admin": 0}))
        self.assertTrue(app.can_view_delivery(row, {"is_admin": 1}))
        row["paid_at"] = 123
        self.assertTrue(app.can_view_delivery(row, {"is_admin": 0}))

    def test_payment_state_tracks_claim(self):
        row = {
            "paid_at": None,
            "payment_claim": "1234",
            "payment_requested_at": 100,
            "status": "found",
        }
        self.assertIn("等待管理员核对", app.payment_state(row))


class DatabaseIntegrationTests(unittest.TestCase):
    def test_fresh_database_contains_multigroup_migration_columns(self):
        original_path, original_db = app.DB_PATH, app.db
        uri = "file:wah_hunter_test?mode=memory&cache=shared"
        keeper = sqlite3.connect(uri, uri=True)

        def memory_db():
            connection = sqlite3.connect(uri, uri=True)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            return connection

        try:
            app.DB_PATH = Path("memory.db")
            app.db = memory_db
            app.init_db()
            with app.db() as connection:
                columns = {row[1] for row in connection.execute("PRAGMA table_info(hunts)")}
            self.assertTrue({"case_format", "min_t", "max_t", "constraint_min_t", "constraint_max_t"} <= columns)
        finally:
            app.DB_PATH, app.db = original_path, original_db
            keeper.close()

    def test_new_hunt_page_uses_visual_choices_and_advanced_settings(self):
        original_path, original_db = app.DB_PATH, app.db
        uri = "file:wah_hunter_web_test?mode=memory&cache=shared"
        keeper = sqlite3.connect(uri, uri=True)

        def memory_db():
            connection = sqlite3.connect(uri, uri=True)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            return connection

        try:
            app.DB_PATH, app.db = Path("memory.db"), memory_db
            app.init_db()
            token = "test-session"
            with app.db() as connection:
                cursor = connection.execute(
                    "INSERT INTO users(username,password_hash,created_at) VALUES(?,?,?)",
                    ("tester", "unused", int(time.time())),
                )
                connection.execute(
                    "INSERT INTO sessions VALUES(?,?,?,?)",
                    (hashlib.sha256(token.encode()).hexdigest(), cursor.lastrowid,
                     "csrf-token", int(time.time()) + 60),
                )
            captured = {}

            def start(status, headers):
                captured["status"], captured["headers"] = status, headers

            body = b"".join(app.app({
                "PATH_INFO": "/hunt/new", "REQUEST_METHOD": "GET",
                "HTTP_COOKIE": f"wah_session={token}", "wsgi.input": io.BytesIO(),
            }, start)).decode("utf-8")
            self.assertEqual(captured["status"], "200 OK")
            self.assertIn("format-card", body)
            self.assertIn("多测试组（推荐）", body)
            self.assertIn("高级设置：轮数与随机种子", body)
            self.assertIn("自动推荐实际测试轮数", body)
        finally:
            app.DB_PATH, app.db = original_path, original_db
            keeper.close()


if __name__ == "__main__":
    unittest.main()
