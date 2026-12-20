"""Exercise the Jira publisher through its CLI and a loopback Jira API."""

import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from test_reruns import passing_rerun, recurring_failure

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "examples/blocked-observation.json"
PROJECT = "HOWTEST"
AUTH = "Basic " + base64.b64encode(b"pilot@example.test:test-token").decode("ascii")


class JiraTestHandler(BaseHTTPRequestHandler):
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
        if self.headers.get("Authorization") == AUTH and request.path.startswith("/rest/api/3/issue/"):
            if request.path.endswith("/comment"):
                key = request.path.split("/")[-2]
                comments = self.server.comments.get(key, [])
                start = int(parse_qs(request.query).get("startAt", ["0"])[0])
                self.reply(200, {"startAt": start, "total": len(comments), "comments": comments[start:start + 1]})
                return
            key = request.path.rsplit("/", 1)[-1]
            with self.server.lock:
                issue = next((item for item in self.server.issues if item["key"] == key), None)
                self.reply(200, issue) if issue is not None else self.reply(404, {})
            return
        if self.headers.get("Authorization") != AUTH or request.path != "/rest/api/3/search/jql":
            self.reply(400, {})
            return
        query = parse_qs(request.query)["jql"][0]
        with self.server.lock:
            self.server.searches += 1
            prefix = f'project = "{PROJECT}" AND labels = "'
            if not query.startswith(prefix):
                self.reply(400, {})
                return
            label = query[len(prefix):-1]
            issues = [
                {"key": issue["key"], "fields": {"labels": issue["fields"]["labels"]}}
                for issue in self.server.issues if label in issue["fields"]["labels"]
            ] if self.server.index_visible else []
        self.reply(200, {"isLast": True, "issues": issues})

    def do_POST(self):
        if self.headers.get("Authorization") == AUTH and self.path.endswith("/comment"):
            key = self.path.split("/")[-2]
            if not any(item["key"] == key for item in self.server.issues):
                self.reply(404, {})
                return
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["body"]
            comments = self.server.comments.setdefault(key, [])
            evidence = {"id": str(len(comments) + 1), "body": body}
            comments.append(evidence)
            if not self.server.lose_comment_response:
                self.reply(201, evidence)
            return
        if self.headers.get("Authorization") != AUTH or self.path != "/rest/api/3/issue":
            self.reply(400, {})
            return
        fields = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["fields"]
        if fields["project"] != {"key": PROJECT} or fields["description"]["type"] != "doc":
            self.reply(400, {})
            return
        self.server.creating.set()
        if not self.server.allow_create.wait(timeout=8):
            self.reply(503, {})
            return
        with self.server.lock:
            self.server.posts += 1
            if self.server.reject_create:
                self.reply(self.server.reject_create, {"message": "private-server-evidence"})
                return
            key = f"{PROJECT}-{len(self.server.issues) + 1}"
            self.server.issues.append({"key": key, "fields": {**fields, "status": {"id": "10", "name": "To Do"}}})
        if not self.server.lose_response:
            self.reply(201, {"key": key})

    def do_PUT(self):
        key = self.path.rsplit("/", 1)[-1]
        if self.headers.get("Authorization") != AUTH or not self.path.startswith("/rest/api/3/issue/"):
            self.reply(400, {})
            return
        changes = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["update"]["labels"]
        with self.server.lock:
            issue = next((item for item in self.server.issues if item["key"] == key), None)
            if issue is None:
                self.reply(404, {})
                return
            self.server.updates += 1
            labels = issue["fields"]["labels"]
            for change in changes:
                if "remove" in change:
                    labels.remove(change["remove"])
                else:
                    labels.append(change["add"])
        if not self.server.lose_update_response:
            self.send_response(204)
            self.end_headers()

class PublicationTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.state = Path(workspace.name) / "jira.sqlite3"
        server = ThreadingHTTPServer(("127.0.0.1", 0), JiraTestHandler)
        server.issues = []
        server.comments = {}
        server.searches = server.posts = server.updates = 0
        server.index_visible = server.lose_response = server.reject_create = server.lose_update_response = False
        server.lose_comment_response = False
        server.lock = threading.Lock()
        server.creating = threading.Event()
        server.allow_create = threading.Event()
        server.allow_create.set()
        self.server = server
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join, 5)
        self.addCleanup(server.shutdown)
        self.command = [
            sys.executable, "-m", "howeva", "publish-jira", str(REPORT),
            "--site", f"http://127.0.0.1:{server.server_port}", "--project", PROJECT, "--state", str(self.state),
        ]
        self.env = {**os.environ, "HOWEVA_JIRA_EMAIL": "pilot@example.test", "HOWEVA_JIRA_API_TOKEN": "test-token"}

    def publish(self, command=None, **kwargs):
        return subprocess.run(command or self.command, cwd=ROOT, env=self.env,
                              capture_output=True, text=True, timeout=12, **kwargs)

    def test_same_report_creates_one_issue_even_before_search_indexes_it(self):
        first, second = self.publish(), self.publish()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertTrue(first.stdout.startswith("Created HOWTEST-1 "))
        self.assertTrue(second.stdout.startswith("Existing HOWTEST-1 "))
        self.assertEqual(self.server.posts, 1)
        self.assertEqual(len(self.server.issues), 1)
        self.assertEqual(self.server.searches, 1)
        self.assertTrue(self.server.issues[0]["fields"]["labels"][0].startswith("howeva-"))

    def test_ambiguous_create_is_reconciled_without_a_second_post(self):
        self.server.lose_response = True
        first = self.publish()
        self.assertEqual(first.returncode, 1)
        self.assertIn("create outcome is unknown", first.stderr)
        second = self.publish()
        self.assertEqual(second.returncode, 1)
        self.assertIn("outcome is unknown", second.stderr)
        self.server.index_visible = True
        recovered = self.publish()
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        self.assertTrue(recovered.stdout.startswith("Existing HOWTEST-1 "))
        self.assertEqual(self.server.posts, 1)
        self.assertEqual(len(self.server.issues), 1)

    def test_indexed_issue_is_reused_with_a_fresh_ledger(self):
        first = self.publish()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.server.index_visible = True
        command = self.command.copy()
        command[-1] = str(self.state.with_name("fresh.sqlite3"))
        recovered = self.publish(command)
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        self.assertTrue(recovered.stdout.startswith("Existing HOWTEST-1 "))
        self.assertEqual(self.server.posts, 1)
        self.assertEqual(len(self.server.issues), 1)

    def test_separate_reports_increment_one_issue_and_replay_recovers_an_uncertain_update(self):
        command = [*self.command, "--failure-key", "checkout:sign-in-timeout"]
        first = self.publish(command)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("occurrences=1", first.stdout)
        self.assertTrue(first.stdout.startswith("Created HOWTEST-1 "))
        fields = self.server.issues[0]["fields"]
        fields["labels"].append("manual-triage")
        report = json.loads(REPORT.read_bytes())
        report["record_id"] = str(uuid4())
        command[4] = "-"
        self.server.lose_update_response = True
        second = self.publish(command, input=json.dumps(report))
        self.assertEqual(second.returncode, 1)
        self.server.lose_update_response = False
        replay = self.publish(command, input=json.dumps(report))
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertTrue(replay.stdout.startswith("Existing HOWTEST-1 "))
        self.assertIn("occurrences=2", replay.stdout)
        self.assertEqual((self.server.posts, self.server.updates, len(self.server.issues)), (1, 1, 1))
        self.assertIn("manual-triage", fields["labels"])
        self.assertIn("howeva-occurrences-2", fields["labels"])
        self.assertNotIn("howeva-occurrences-1", fields["labels"])

    def test_auto_correlation_groups_matching_failures_and_keeps_a_different_one_separate(self):
        command = [*self.command, "--auto-correlate"]
        first = self.publish(command)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertTrue(first.stdout.startswith("Created HOWTEST-1 "))
        report = json.loads(REPORT.read_bytes())
        report["record_id"] = str(uuid4())
        report["execution"]["run_id"] = "another-run"
        report["application"]["build"] = "another-build"
        command[4] = "-"
        same = self.publish(command, input=json.dumps(report))
        self.assertEqual(same.returncode, 0, same.stderr)
        self.assertTrue(same.stdout.startswith("Updated HOWTEST-1 "))
        self.assertIn("occurrences=2", same.stdout)

        report["record_id"] = str(uuid4())
        report["narrative"]["observation"] = "Sign-in was rejected because the test account was disabled."
        other = self.publish(command, input=json.dumps(report))
        self.assertEqual(other.returncode, 0, other.stderr)
        self.assertTrue(other.stdout.startswith("Created HOWTEST-2 "))
        self.assertIn("occurrences=1", other.stdout)
        self.assertEqual((self.server.posts, self.server.updates, len(self.server.issues)), (2, 1, 2))

    def test_passing_rerun_reconciles_a_lost_comment_response_without_changing_the_issue(self):
        first = self.publish([*self.command, "--auto-correlate"])
        self.assertEqual(first.returncode, 0, first.stderr)
        issue = self.server.issues[0]
        before = json.dumps(issue, sort_keys=True)
        self.server.comments["HOWTEST-1"] = [{"id": "1", "body": {"type": "doc", "content": []}}]
        passing = passing_rerun(json.loads(REPORT.read_bytes()))
        passing["narrative"]["observation"] += " Authorization: Bearer secret-verification-value"
        command = [*self.command, "--verify-against", str(REPORT)]
        command[4] = "-"
        self.server.lose_comment_response = True
        unknown = self.publish(command, input=json.dumps(passing))
        self.assertEqual(unknown.returncode, 1)
        self.assertIn("outcome is unknown", unknown.stderr)
        retry = self.publish(command, input=json.dumps(passing))
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertTrue(retry.stdout.startswith("Existing HOWTEST-1 "))
        self.assertIn("comment=2", retry.stdout)
        self.assertEqual(len(self.server.comments["HOWTEST-1"]), 2)
        self.assertIn(passing["record_id"], json.dumps(self.server.comments["HOWTEST-1"][1]))
        self.assertNotIn("secret-verification-value", json.dumps(self.server.comments["HOWTEST-1"][1]))
        self.assertEqual(json.dumps(issue, sort_keys=True), before)
        self.assertEqual((self.server.posts, self.server.updates), (1, 0))

    def test_first_matching_failure_after_a_pass_records_one_recurrence(self):
        command = [*self.command, "--auto-correlate"]
        initial = self.publish(command)
        self.assertEqual(initial.returncode, 0, initial.stderr)
        original = json.loads(REPORT.read_bytes())
        passing = passing_rerun(original)
        verify = [*self.command, "--verify-against", str(REPORT)]
        verify[4] = "-"
        verified = self.publish(verify, input=json.dumps(passing))
        self.assertEqual(verified.returncode, 0, verified.stderr)
        fields = self.server.issues[0]["fields"]
        prior_status = fields["status"].copy()
        failure = recurring_failure(original)
        command[4] = "-"
        self.server.lose_comment_response = True
        lost = self.publish(command, input=json.dumps(failure))
        self.assertEqual(lost.returncode, 1)
        self.assertIn("outcome is unknown", lost.stderr)
        self.server.lose_comment_response = False
        retry = self.publish(command, input=json.dumps(failure))
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertIn("occurrences=2 recurrence=2", retry.stdout)
        self.assertEqual((self.server.posts, self.server.updates, len(self.server.issues)), (1, 1, 1))
        self.assertIn("howeva-occurrences-2", fields["labels"])
        self.assertEqual(fields["status"], prior_status)
        self.assertIn(passing["record_id"], json.dumps(self.server.comments["HOWTEST-1"][1]))

        repeated = self.publish(command, input=json.dumps(recurring_failure(original)))
        self.assertEqual(repeated.returncode, 0, repeated.stderr)
        self.assertIn("occurrences=3", repeated.stdout)
        self.assertNotIn("recurrence=", repeated.stdout)
        self.assertEqual(len(self.server.comments["HOWTEST-1"]), 2)

    def test_concurrent_publishers_share_a_single_create_reservation(self):
        self.server.allow_create.clear()
        with subprocess.Popen(
            self.command, cwd=ROOT, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        ) as first:
            try:
                self.assertTrue(self.server.creating.wait(5))
                second = self.publish()
                self.assertEqual(second.returncode, 1)
                self.assertIn("in progress", second.stderr)
            finally:
                self.server.allow_create.set()
            stdout, stderr = first.communicate(timeout=12)
            self.assertEqual(first.returncode, 0, stderr)
            self.assertTrue(stdout.startswith("Created HOWTEST-1 "))
        self.assertEqual(self.server.posts, 1)
        self.assertEqual(len(self.server.issues), 1)

    def test_definitive_rejection_allows_a_retry(self):
        self.server.reject_create = 403
        rejected = self.publish()
        self.assertEqual(rejected.returncode, 1)
        self.assertIn("HTTP 403", rejected.stderr)
        self.assertNotIn("private-server-evidence", rejected.stderr)
        self.server.reject_create = False
        retried = self.publish()
        self.assertEqual(retried.returncode, 0, retried.stderr)
        self.assertEqual(self.server.posts, 2)
        self.assertEqual(len(self.server.issues), 1)

    def test_ambiguous_service_outage_keeps_the_create_reserved(self):
        self.server.reject_create = 503
        failed = self.publish()
        self.assertEqual(failed.returncode, 1)
        self.assertIn("HTTP 503", failed.stderr)
        self.assertIn("create outcome is unknown", failed.stderr)
        self.assertNotIn("private-server-evidence", failed.stderr)
        self.server.reject_create = False
        self.assertEqual(self.publish().returncode, 1)
        self.assertEqual(self.server.posts, 1)
        self.assertFalse(self.server.issues)

    def test_dry_run_does_not_send_evidence_references_or_write_state(self):
        report = json.loads(REPORT.read_bytes())
        report["evidence"] = [{
            "reference": "/private/capture/example.log", "media_type": "text/plain",
            "captured_at": None, "access": None, "retention": None, "redaction_status": "raw",
        }]
        command = self.command.copy()
        command[4] = "-"
        command.append("--dry-run")
        preview = self.publish(command, input=json.dumps(report))
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertNotIn("/private/capture", preview.stdout)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.server.searches + self.server.posts, 0)
        report["narrative"]["summary"] = "Failure for private@example.com"
        report["narrative"]["observation"] = "password='private password' in /private/capture/example.log"
        command.remove("--dry-run")
        result = self.publish(command, input=json.dumps(report))
        self.assertEqual(result.returncode, 0, result.stderr)
        fields = json.dumps(self.server.issues[0]["fields"])
        for secret in ("private@example.com", "private password", "/private/capture"):
            self.assertNotIn(secret, fields)
        self.assertIn("[redacted]", fields)
