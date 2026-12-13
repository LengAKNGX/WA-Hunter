import contextlib
import hashlib
import io
import json
import sqlite3
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from server import app


class WebWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.original_db_path, self.original_db = app.DB_PATH, app.db
        self.uri = f"file:web_workflow_{id(self)}?mode=memory&cache=shared"
        self.keeper = sqlite3.connect(self.uri, uri=True)

        def memory_db():
            connection = sqlite3.connect(self.uri, uri=True)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            return connection

        app.DB_PATH = Path("memory.db")
        app.db = memory_db
        app.init_db()
        now = int(time.time())
        self.users = {}
        with app.db() as connection:
            for name, is_admin in (("owner", 0), ("outsider", 0), ("admin", 1)):
                cursor = connection.execute(
                    "INSERT INTO users(username,password_hash,is_admin,created_at) VALUES(?,?,?,?)",
                    (f"{name}_{id(self)}", "unused", is_admin, now),
                )
                token = f"session-{name}"
                csrf = f"csrf-{name}"
                connection.execute(
                    "INSERT INTO sessions VALUES(?,?,?,?)",
                    (hashlib.sha256(token.encode()).hexdigest(), cursor.lastrowid,
                     csrf, now + 600),
                )
                self.users[name] = {"token": token, "csrf": csrf, "id": cursor.lastrowid}

    def tearDown(self):
        app.DB_PATH, app.db = self.original_db_path, self.original_db
        self.keeper.close()

    def request(self, method, path, actor=None, form=None):
        body = urlencode(form or {}).encode()
        captured = {}

        def start(status, headers):
            captured["status"] = status
            captured["headers"] = dict(headers)

        environment = {
            "PATH_INFO": path,
            "REQUEST_METHOD": method,
            "CONTENT_LENGTH": str(len(body)),
            "CONTENT_TYPE": "application/x-www-form-urlencoded",
            "wsgi.input": io.BytesIO(body),
        }
        if actor:
            environment["HTTP_COOKIE"] = f"wah_session={self.users[actor]['token']}"
        captured["body"] = b"".join(app.app(environment, start)).decode("utf-8")
        return captured

    def submit_manual_hunt(self):
        owner = self.users["owner"]
        response = self.request("POST", "/hunt/new", "owner", {
            "csrf": owner["csrf"],
            "title": "two-group manual hunt",
            "solution_code": "candidate cpp",
            "brute_code": "oracle cpp",
            "iterations": "1",
            "seed": "7",
            "case_format": "multi_array",
            "t_range": "2,2",
            "n_range": "1,2",
            "min_value": "0",
            "max_value": "5",
            "consent": "yes",
        })
        self.assertEqual(response["status"], "303 See Other")
        return int(response["headers"]["Location"].rsplit("/", 1)[1])

    def run_worker(self, run_pair):
        job_directory = contextlib.nullcontext("test-job-dir")
        with patch.object(app.tempfile, "TemporaryDirectory", return_value=job_directory), \
                patch.object(Path, "write_text", return_value=0), \
                patch.object(app, "compile_pair"), \
                patch.object(app, "run_pair", side_effect=run_pair):
            self.assertTrue(app.process_next_job())

    def row(self, hunt_id):
        with app.db() as connection:
            return connection.execute("SELECT * FROM hunts WHERE id=?", (hunt_id,)).fetchone()

    def test_manual_multigroup_submission_through_admin_unlock_and_private_download(self):
        hunt_id = self.submit_manual_hunt()
        self.assertEqual(self.row(hunt_id)["status"], "queued")
        pair = (
            {"status": "ok", "output": "2", "stderr": "", "elapsed_ms": 1},
            {"status": "ok", "output": "1", "stderr": "", "elapsed_ms": 1},
        )
        with patch.object(app, "request_oracle") as request_oracle:
            self.run_worker(lambda *_args: pair)
            request_oracle.assert_not_called()
        found = self.row(hunt_id)
        self.assertEqual(found["status"], "found")
        self.assertTrue(found["counterexample"].startswith("2\n"))
        stats = json.loads(found["search_stats"])
        self.assertEqual(stats["cases"], 1)
        self.assertEqual(stats["groups"], 2)

        outsider_page = self.request("GET", f"/hunt/{hunt_id}", "outsider")
        outsider_download = self.request("GET", f"/hunt/{hunt_id}/counterexample.txt", "outsider")
        self.assertEqual(outsider_page["status"], "404 Not Found")
        self.assertEqual(outsider_download["status"], "404 Not Found")
        owner_page = self.request("GET", f"/hunt/{hunt_id}", "owner")
        self.assertIn("计划测试", owner_page["body"])
        self.assertIn("实际测试", owner_page["body"])

        payment_request = self.request(
            "POST", f"/admin/hunt/{hunt_id}/request-payment", "admin",
            {"csrf": self.users["admin"]["csrf"]},
        )
        self.assertEqual(payment_request["status"], "303 See Other")
        locked = self.request("GET", f"/hunt/{hunt_id}/counterexample.txt", "owner")
        self.assertEqual(locked["status"], "402 Payment Required")

        claim = self.request("POST", f"/hunt/{hunt_id}/payment/claim", "owner", {
            "csrf": self.users["owner"]["csrf"],
            "payment_claim": "A1B2",
        })
        self.assertEqual(claim["status"], "303 See Other")
        unlock = self.request("POST", f"/admin/hunt/{hunt_id}/paid", "admin", {
            "csrf": self.users["admin"]["csrf"],
        })
        self.assertEqual(unlock["status"], "303 See Other")

        delivered_case = self.request("GET", f"/hunt/{hunt_id}/counterexample.txt", "owner")
        delivered_report = self.request("GET", f"/hunt/{hunt_id}/report.md", "owner")
        self.assertEqual(delivered_case["status"], "200 OK")
        self.assertEqual(delivered_report["status"], "200 OK")
        self.assertTrue(delivered_case["body"].startswith("2\n"))
        self.assertIn("实际测试", delivered_report["body"])

    def test_oracle_timeout_fails_job_without_creating_deliverable(self):
        hunt_id = self.submit_manual_hunt()
        pair = (
            {"status": "ok", "output": "2", "stderr": "", "elapsed_ms": 1},
            {"status": "timeout", "output": "", "stderr": "", "elapsed_ms": 1200},
        )
        self.run_worker(lambda *_args: pair)
        failed = self.row(hunt_id)
        self.assertEqual(failed["status"], "failed")
        self.assertIn("Oracle", failed["detail"])
        self.assertIsNotNone(failed["search_stats"])
        self.assertEqual(
            self.request("GET", f"/hunt/{hunt_id}/counterexample.txt", "owner")["status"],
            "402 Payment Required",
        )


if __name__ == "__main__":
    unittest.main()
