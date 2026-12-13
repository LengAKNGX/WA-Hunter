import contextlib
import json
import sqlite3
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from server import app


class SearchTelemetryTests(unittest.TestCase):
    def setUp(self):
        self.original_db_path, self.original_db = app.DB_PATH, app.db
        self.uri = f"file:search_telemetry_{id(self)}?mode=memory&cache=shared"
        self.keeper = sqlite3.connect(self.uri, uri=True)

        def memory_db():
            connection = sqlite3.connect(self.uri, uri=True)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            return connection

        app.DB_PATH = Path("memory.db")
        app.db = memory_db
        app.init_db()
        with app.db() as connection:
            cursor = connection.execute(
                "INSERT INTO users(username,password_hash,created_at) VALUES(?,?,?)",
                (f"user_{id(self)}", "unused", int(time.time())),
            )
            self.user_id = cursor.lastrowid

    def tearDown(self):
        app.DB_PATH, app.db = self.original_db_path, self.original_db
        self.keeper.close()

    def create_hunt(self, iterations=8):
        now = int(time.time())
        with app.db() as connection:
            cursor = connection.execute(
                """INSERT INTO hunts(user_id,title,solution_code,brute_code,iterations,seed,
                   min_n,max_n,min_value,max_value,min_t,max_t,case_format,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (self.user_id, "telemetry", "int main(){}", "int main(){}", iterations, 17,
                 1, 4, -5, 5, 2, 3, "multi_array", now, now),
            )
            return cursor.lastrowid

    def run_hunt_with_fake_execution(self, hunt_id, outputs):
        with patch.object(
            app.tempfile, "TemporaryDirectory", return_value=contextlib.nullcontext("test-job-dir")
        ), patch.object(Path, "write_text", return_value=0), \
                patch.object(app, "compile_pair"), \
                patch.object(app, "run_pair", side_effect=outputs):
            app.process_hunt(hunt_id)

    @staticmethod
    def pair(solution_output="same", oracle_output="same"):
        return (
            {"status": "ok", "output": solution_output, "elapsed_ms": 1},
            {"status": "ok", "output": oracle_output, "elapsed_ms": 1},
        )

    def read_hunt(self, hunt_id):
        with app.db() as connection:
            return connection.execute("SELECT * FROM hunts WHERE id=?", (hunt_id,)).fetchone()

    def test_not_found_persists_actual_search_coverage(self):
        hunt_id = self.create_hunt(iterations=8)
        self.run_hunt_with_fake_execution(hunt_id, [self.pair()] * 8)
        row = self.read_hunt(hunt_id)

        self.assertEqual(row["status"], "not_found")
        stats = json.loads(row["search_stats"])
        self.assertEqual(stats["cases"], 8)
        self.assertGreaterEqual(stats["groups"], 16)
        self.assertEqual(sum(stats["strategy_counts"].values()), 8)
        self.assertGreaterEqual(stats["elapsed_ms"], 0)
        self.assertIn("8 轮测试中未发现差异", row["detail"])
        self.assertIn("实际测试", app.report_for(row))
        self.assertIn(f"{stats['groups']} 组", app.report_for(row))

    def test_stats_migration_adds_nullable_column_to_existing_hunts(self):
        migration_uri = f"file:migration_{id(self)}?mode=memory&cache=shared"
        keeper = sqlite3.connect(migration_uri, uri=True)
        original_db = app.db

        def migration_db():
            connection = sqlite3.connect(migration_uri, uri=True)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            return connection

        try:
            keeper.execute("""CREATE TABLE hunts(
                id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                detail TEXT NOT NULL DEFAULT '',
                updated_at INTEGER NOT NULL
            )""")
            keeper.commit()
            app.db = migration_db
            app.init_db()
            with migration_db() as connection:
                columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(hunts)")
                }
            self.assertIn("search_stats", columns)
        finally:
            app.db = original_db
            keeper.close()

    def test_found_persists_coverage_and_minimized_batch_in_report(self):
        hunt_id = self.create_hunt(iterations=1)
        self.run_hunt_with_fake_execution(hunt_id, lambda *_args: self.pair("2", "1"))
        row = self.read_hunt(hunt_id)

        self.assertEqual(row["status"], "found")
        stats = json.loads(row["search_stats"])
        self.assertEqual(stats["cases"], 1)
        self.assertGreaterEqual(stats["groups"], 2)
        self.assertIn("实际测试", app.report_for(row))
        self.assertTrue(row["counterexample"].startswith("2\n"))


if __name__ == "__main__":
    unittest.main()
