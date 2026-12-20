"""Exercise Boards publishing through the CLI and a loopback Azure DevOps API."""

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from test_reruns import passing_rerun, recurring_failure

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "examples/blocked-observation.json"
PROJECT = "Howeva Boards Sandbox"
PROJECT_ID = "055abc37-8239-41a9-99cf-c52deac98663"
WORK_ITEMS = f"/pilot/{PROJECT_ID}/_apis/wit/workitems"
AUTH = "Basic " + base64.b64encode(b":pilot-pat").decode("ascii")


class BoardsTestHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def reply(self, status, result):
        body = json.dumps(result).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        request = urlsplit(self.path)
        path = unquote(request.path)
        if self.headers.get("Authorization") not in {AUTH, "Bearer pilot-entra"} or "api-version=7.1" not in request.query:
            self.reply(401, {})
        elif path in {f"/pilot/_apis/projects/{PROJECT}", f"/pilot/_apis/projects/{PROJECT_ID}"}:
            self.reply(200, {"id": PROJECT_ID, "name": PROJECT})
        elif path.lower().startswith(WORK_ITEMS) and path.endswith("/comments"):
            item_id = int(path.split("/")[-2])
            self.reply(200, {"comments": self.server.comments.get(item_id, [])})
        elif path.startswith(WORK_ITEMS + "/"):
            row = self.server.items.get(int(path.rsplit("/", 1)[-1]))
            self.reply(200, row) if row is not None else self.reply(404, {})
        else:
            self.reply(404, {})

    def do_POST(self):
        request = urlsplit(self.path)
        if self.headers.get("Authorization") not in {AUTH, "Bearer pilot-entra"} or "api-version=7.1" not in request.query:
            self.reply(401, {})
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        path = unquote(request.path)
        if path.lower().startswith(WORK_ITEMS) and path.endswith("/comments"):
            item_id = int(path.split("/")[-2])
            if item_id not in self.server.items or "format=html" not in request.query:
                self.reply(400, {})
                return
            comments = self.server.comments.setdefault(item_id, [])
            comment = {"workItemId": item_id, "commentId": len(comments) + 1, "text": body["text"]}
            comments.append(comment)
            self.reply(200, comment)
        elif path == f"/pilot/{PROJECT_ID}/_apis/wit/wiql":
            match = re.fullmatch(
                r"SELECT \[System.Id\] FROM WorkItems WHERE \[System.TeamProject\] = 'Howeva Boards Sandbox'"
                r" AND \[System.Tags\] CONTAINS '(howeva-(?:failure-|auto-v1-)?[a-f0-9-]+)'", body.get("query", ""),
            )
            if not match:
                self.reply(400, {})
                return
            self.server.queries += 1
            indexed = [
                {"id": item_id} for item_id, item in self.server.items.items()
                if match[1] in item["fields"]["System.Tags"]
            ] if self.server.index_visible else []
            self.reply(200, {"workItems": indexed})
        elif path == f"{WORK_ITEMS}/$Task":
            if self.headers.get("Content-Type") != "application/json-patch+json":
                self.reply(415, {})
                return
            if not isinstance(body, list) or any(operation["op"] != "add" for operation in body):
                self.reply(400, {})
                return
            fields = {operation["path"].removeprefix("/fields/"): operation["value"] for operation in body}
            if set(fields) != {"System.Title", "System.Tags", "System.Description"}:
                self.reply(400, {})
                return
            self.server.posts += 1
            self.server.creating.set()
            if not self.server.allow_create.wait(8):
                self.reply(503, {})
                return
            if self.server.create_error:
                self.reply(self.server.create_error, {"message": "private-server-evidence"})
                return
            item_id = max(self.server.items, default=40) + 1
            item = {"id": item_id, "rev": 1, "fields": {**fields, "System.TeamProject": PROJECT,
                                                        "System.State": "New"}}
            self.server.items[item_id] = item
            if not self.server.lose_response:
                self.reply(200, item)
        else:
            self.reply(404, {})

    def do_PATCH(self):
        request = urlsplit(self.path)
        if (self.headers.get("Authorization") != AUTH
                or self.headers.get("Content-Type") != "application/json-patch+json"
                or not request.path.startswith(WORK_ITEMS + "/")):
            self.reply(400, {})
            return
        item = self.server.items[int(request.path.rsplit("/", 1)[-1])]
        revision, tags = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if revision != {"op": "test", "path": "/rev", "value": item["rev"]}:
            self.reply(409, {})
            return
        if tags["path"] != "/fields/System.Tags" or tags["op"] not in {"add", "replace"}:
            self.reply(400, {})
            return
        item["rev"] += 1
        previous = item["fields"]["System.Tags"].split("; ") if tags["op"] == "add" else []
        item["fields"]["System.Tags"] = "; ".join(dict.fromkeys(previous + tags["value"].split("; ")))
        self.server.updates += 1
        self.reply(200, item)


class BoardsPublicationTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.ledger = Path(workspace.name) / "boards.sqlite3"
        server = ThreadingHTTPServer(("127.0.0.1", 0), BoardsTestHandler)
        server.items = {}
        server.comments = {}
        server.queries = server.posts = server.updates = 0
        server.index_visible = server.lose_response = False
        server.create_error = None
        server.creating = threading.Event()
        server.allow_create = threading.Event()
        server.allow_create.set()
        self.server = server
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join, 5)
        self.addCleanup(server.shutdown)
        self.organization = f"http://127.0.0.1:{server.server_port}/pilot"
        self.env = {**os.environ, "HOWEVA_AZURE_DEVOPS_TOKEN": "", "HOWEVA_AZURE_DEVOPS_PAT": "pilot-pat"}

    def publish(self, project=PROJECT, state=None, *, record=str(REPORT), options=(), input=None):
        return subprocess.run(
            [sys.executable, "-m", "howeva", "publish-boards", record,
             "--organization", self.organization, "--project", project,
             "--state", str(state or self.ledger), *options],
            cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=12, input=input,
        )

    def test_two_publications_create_one_item_even_with_an_unindexed_tag(self):
        first, second = self.publish(), self.publish(PROJECT_ID)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertTrue(first.stdout.startswith("Created 41 "))
        self.assertTrue(second.stdout.startswith("Existing 41 "))
        self.assertEqual(self.server.posts, 1)
        self.assertEqual(self.server.queries, 1)
        self.assertEqual(list(self.server.items), [41])

    def test_permission_rejection_allows_retry_without_exposing_response(self):
        self.server.create_error = 403
        denied = self.publish()
        self.assertEqual(denied.returncode, 1)
        self.assertIn("HTTP 403", denied.stderr)
        self.assertNotIn("private-server-evidence", denied.stderr)
        self.assertFalse(self.server.items)
        self.server.create_error = None
        self.assertEqual(self.publish().returncode, 0)
        self.assertEqual(list(self.server.items), [41])

    def test_ambiguous_service_outage_keeps_the_create_reserved(self):
        self.server.create_error = 503
        failed = self.publish()
        self.assertEqual(failed.returncode, 1)
        self.assertIn("HTTP 503", failed.stderr)
        self.assertIn("create outcome is unknown", failed.stderr)
        self.assertNotIn("private-server-evidence", failed.stderr)
        self.server.create_error = None
        self.assertEqual(self.publish().returncode, 1)
        self.assertEqual(self.server.posts, 1)
        self.assertFalse(self.server.items)

    def test_concurrent_publishers_share_one_create_reservation(self):
        with ThreadPoolExecutor(max_workers=1) as pool:
            self.server.allow_create.clear()
            first = pool.submit(self.publish)
            try:
                self.assertTrue(self.server.creating.wait(5))
                second = self.publish()
                self.assertEqual(second.returncode, 1, second.stderr)
                self.assertIn("in progress", second.stderr)
            finally:
                self.server.allow_create.set()
            created = first.result(timeout=12)
            self.assertEqual(created.returncode, 0, created.stderr)
        self.assertEqual(self.publish().returncode, 0)
        self.assertEqual(self.server.posts, 1)
        self.assertEqual(list(self.server.items), [41])

    def test_lost_response_reconciles_only_exact_tag_matches(self):
        self.server.lose_response = True
        self.env["HOWEVA_AZURE_DEVOPS_TOKEN"] = "pilot-entra"
        first = self.publish()
        self.assertEqual(first.returncode, 1)
        self.assertIn("create outcome is unknown", first.stderr)
        second = self.publish()
        self.assertEqual(second.returncode, 1)
        self.server.index_visible = True
        tag = self.server.items[41]["fields"]["System.Tags"]
        self.server.items[40] = {"id": 40, "fields": {
            "System.TeamProject": PROJECT, "System.Tags": tag + "-other",
        }}
        recovered = self.publish()
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        self.assertTrue(recovered.stdout.startswith("Existing 41 "))
        indexed = self.publish(state=self.ledger.with_name("fresh.sqlite3"))
        self.assertEqual(indexed.returncode, 0, indexed.stderr)
        self.assertTrue(indexed.stdout.startswith("Existing 41 "))
        self.assertEqual(self.server.posts, 1)

    def test_dry_run_escapes_report_html_and_excludes_raw_evidence(self):
        report = json.loads(REPORT.read_bytes())
        report["narrative"]["observation"] = "<img src=x> & custom text"
        report["evidence"] = [{
            "reference": "/private/example.log", "media_type": "text/plain", "captured_at": None,
            "access": None, "retention": None, "redaction_status": "raw",
        }]
        result = self.publish(record="-", options=("--dry-run",), input=json.dumps(report))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("&lt;img src=x&gt; &amp; custom text", result.stdout)
        self.assertNotIn("/private/example.log", result.stdout)
        self.assertFalse(self.ledger.exists())
        self.assertEqual(self.server.posts + self.server.queries, 0)

    def test_published_fields_scrub_secrets_and_copied_evidence_references(self):
        report = json.loads(REPORT.read_bytes())
        report["narrative"]["summary"] = "Failed with api_key=private-key-value"
        report["narrative"]["observation"] = "Bearer private-token-value in /private/evidence.log"
        report["evidence"] = [{
            "reference": "/private/evidence.log", "media_type": "text/plain", "captured_at": None,
            "access": None, "retention": None, "redaction_status": "raw",
        }]
        result = self.publish(record="-", input=json.dumps(report))
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.dumps(self.server.items[41]["fields"])
        self.assertNotIn("private-", payload)
        self.assertNotIn("/private/", payload)
        self.assertIn("[redacted]", payload)

    def test_two_reports_increment_one_work_item_and_replay_leaves_count_at_two(self):
        options = ("--failure-key", "checkout:sign-in-timeout")
        first = self.publish(options=options)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertTrue(first.stdout.startswith("Created 41 "))
        self.assertIn("occurrences=1", first.stdout)
        self.server.items[41]["fields"]["System.Tags"] += "; manual-triage"
        report = json.loads(REPORT.read_bytes())
        report["record_id"] = str(uuid4())
        second = self.publish(record="-", options=options, input=json.dumps(report))
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertTrue(second.stdout.startswith("Updated 41 "))
        self.assertIn("occurrences=2", second.stdout)
        replay = self.publish(record="-", options=options, input=json.dumps(report))
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertTrue(replay.stdout.startswith("Existing 41 "))
        self.assertIn("occurrences=2", replay.stdout)
        self.assertEqual((self.server.posts, self.server.updates, len(self.server.items)), (1, 1, 1))
        tags = self.server.items[41]["fields"]["System.Tags"].split("; ")
        self.assertIn("manual-triage", tags)
        self.assertIn("howeva-occurrences-2", tags)
        self.assertNotIn("howeva-occurrences-1", tags)

        self.server.items[41]["fields"]["System.Tags"] += "; howeva-occurrences-1"
        repaired = self.publish(record="-", options=options, input=json.dumps(report))
        self.assertEqual(repaired.returncode, 0, repaired.stderr)
        self.assertTrue(repaired.stdout.startswith("Updated 41 "))
        self.assertIn("occurrences=2", repaired.stdout)
        tags = self.server.items[41]["fields"]["System.Tags"].split("; ")
        self.assertIn("manual-triage", tags)
        self.assertIn("howeva-occurrences-2", tags)
        self.assertNotIn("howeva-occurrences-1", tags)
        self.assertEqual((self.server.posts, self.server.updates, len(self.server.items)), (1, 2, 1))

    def test_auto_correlation_preserves_different_failure_signatures(self):
        options = ("--auto-correlate",)
        first = self.publish(options=options)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertTrue(first.stdout.startswith("Created 41 "))
        report = json.loads(REPORT.read_bytes())
        report["record_id"] = str(uuid4())
        report["execution"]["run_id"] = "later-run"
        report["specification"]["revision"] = "later-source-revision"
        second = self.publish(record="-", options=options, input=json.dumps(report))
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertTrue(second.stdout.startswith("Updated 41 "))
        self.assertIn("occurrences=2", second.stdout)
        replay = self.publish(record="-", options=options, input=json.dumps(report))
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertTrue(replay.stdout.startswith("Existing 41 "))
        self.assertIn("occurrences=2", replay.stdout)

        report["record_id"] = str(uuid4())
        report["execution"]["failure_phase"] = "action"
        report["execution"]["steps"][0]["status"] = "passed"
        report["execution"]["steps"][1]["status"] = "failed"
        different = self.publish(record="-", options=options, input=json.dumps(report))
        self.assertEqual(different.returncode, 0, different.stderr)
        self.assertTrue(different.stdout.startswith("Created 42 "))
        self.assertIn("occurrences=1", different.stdout)
        self.assertEqual((self.server.posts, self.server.updates, len(self.server.items)), (2, 1, 2))

    def test_passing_rerun_adds_one_comment_without_editing_the_work_item(self):
        first = self.publish(options=("--auto-correlate",))
        self.assertEqual(first.returncode, 0, first.stderr)
        item = self.server.items[41]
        before = json.dumps(item, sort_keys=True)
        passing = passing_rerun(json.loads(REPORT.read_bytes()))
        passing["narrative"]["observation"] += " Authorization: Bearer secret-verification-value"
        options = ("--verify-against", str(REPORT))
        verification = self.publish(record="-", options=options, input=json.dumps(passing))
        self.assertEqual(verification.returncode, 0, verification.stderr)
        self.assertTrue(verification.stdout.startswith("Verified 41 "))
        retry = self.publish(record="-", options=options, input=json.dumps(passing))
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertTrue(retry.stdout.startswith("Existing 41 "))
        self.assertEqual(len(self.server.comments[41]), 1)
        self.assertIn(passing["record_id"], self.server.comments[41][0]["text"])
        self.assertNotIn("secret-verification-value", self.server.comments[41][0]["text"])
        self.assertEqual(json.dumps(item, sort_keys=True), before)
        self.assertEqual((self.server.posts, self.server.updates), (1, 0))

    def test_matching_failure_after_pass_adds_recurrence_to_the_same_item(self):
        options = ("--auto-correlate",)
        initial = self.publish(options=options)
        self.assertEqual(initial.returncode, 0, initial.stderr)
        original = json.loads(REPORT.read_bytes())
        passing = passing_rerun(original)
        verified = self.publish(record="-", options=("--verify-against", str(REPORT)), input=json.dumps(passing))
        self.assertEqual(verified.returncode, 0, verified.stderr)

        # Reporting an older failure after the pass does not make it a recurrence.
        past = recurring_failure(original)
        past["execution"]["started_at"] = original["execution"]["started_at"]
        past["execution"]["finished_at"] = original["execution"]["finished_at"]
        historical = self.publish(record="-", options=options, input=json.dumps(past))
        self.assertEqual(historical.returncode, 0, historical.stderr)
        self.assertIn("occurrences=2", historical.stdout)
        self.assertNotIn("recurrence=", historical.stdout)

        item = self.server.items[41]
        state = item["fields"]["System.State"]
        record = json.dumps(recurring_failure(original))
        updated = self.publish(record="-", options=options, input=record)
        self.assertEqual(updated.returncode, 0, updated.stderr)
        self.assertTrue(updated.stdout.startswith("Updated 41 "))
        self.assertIn("occurrences=3 recurrence=2", updated.stdout)
        replay = self.publish(record="-", options=options, input=record)
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertTrue(replay.stdout.startswith("Existing 41 "))
        self.assertIn("occurrences=3 recurrence=2", replay.stdout)
        self.assertEqual(item["fields"]["System.State"], state)
        self.assertIn("howeva-occurrences-3", item["fields"]["System.Tags"])
        self.assertEqual((self.server.posts, self.server.updates, len(self.server.comments[41])), (1, 2, 2))
