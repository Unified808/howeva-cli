"""Reporting foundation regressions covered with the shipped examples."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

from howeva.records import SCHEMA, RecordError, validate_record

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


class ReportingTests(unittest.TestCase):
    def run_cli(self, *args, input=None):
        return subprocess.run(
            [sys.executable, "-m", "howeva", *map(os.fspath, args)],
            cwd=ROOT,
            input=input,
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_success(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)

    def load_blocked(self):
        return json.loads((EXAMPLES / "blocked-observation.json").read_text())

    def test_schema_and_blocked_fixture(self):
        Draft202012Validator.check_schema(SCHEMA)
        validate_record(self.load_blocked())
        result = self.run_cli("render", EXAMPLES / "blocked-observation.json")
        self.assert_success(result)
        self.assertLess(result.stdout.index("Then an order confirmation"), result.stdout.index("However"))
        self.assertIn("Execution: Blocked, attempt 1", result.stdout)
        self.assertIn("Failed — Given", result.stdout)
        self.assertIn("Not run — When", result.stdout)
        self.assertIn("Not run — Then", result.stdout)

    def test_partial_draft_round_trip_protects_existing_artifact(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "observation.json"
            args = ("create", EXAMPLES / "partial-draft.json", "--output", path)
            self.assert_success(self.run_cli(*args))
            original = path.read_bytes()
            result = self.run_cli(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(path.read_bytes(), original)
            self.assert_success(self.run_cli("validate", path))

            result = self.run_cli("render", path, "--format", "markdown", "--heading", "Problem")
            self.assert_success(result)
            self.assertTrue(result.stdout.startswith("```text\nProblem: "))
            self.assertIn("Given (unknown)", result.stdout)
            self.assertIn("When (unknown)", result.stdout)
            self.assertIn("Completeness: Incomplete", result.stdout)
            self.assertNotIn("Execution:", result.stdout)

    def test_concurrent_writers_leave_one_complete_record(self):
        draft = EXAMPLES / "partial-draft.json"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "observation.json"
            command = [sys.executable, "-m", "howeva", "create", draft, "-o", path]
            writers = [
                subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                for _ in range(2)
            ]
            for writer in writers:
                writer.communicate(timeout=10)
            self.assertCountEqual([writer.returncode for writer in writers], [0, 1])
            self.assertEqual(list(Path(directory).iterdir()), [path])
            self.assert_success(self.run_cli("validate", path))

    def test_unknown_step_outcome_is_not_reported_as_not_run(self):
        record = self.load_blocked()
        record["execution"]["steps"].pop()
        result = self.run_cli("render", "-", input=json.dumps(record))
        self.assert_success(result)
        self.assertIn("Unreported — Then", result.stdout)

    def test_rejects_tampered_specification_and_duplicate_execution_step(self):
        record = self.load_blocked()
        record["specification"]["snapshot"]["title"] = "A changed title"
        with self.assertRaisesRegex(RecordError, "/specification/content_hash"):
            validate_record(record)

        record = self.load_blocked()
        record["execution"]["steps"][2]["step_index"] = 1
        with self.assertRaisesRegex(RecordError, "/execution/steps/2/step_index"):
            validate_record(record)

    def test_rejects_parameterized_execution_without_case_and_invalid_timestamp(self):
        record = self.load_blocked()
        record["execution"]["parameterized"] = True
        with self.assertRaisesRegex(RecordError, "'case' is a required property"):
            validate_record(record)

        record = self.load_blocked()
        record["created_at"] = "2026-11-31T09:59:30Z"
        with self.assertRaisesRegex(RecordError, "/created_at"):
            validate_record(record)

    def test_rejects_duplicate_input_fields(self):
        result = self.run_cli("validate", "-", input='{"record_id":"first","record_id":"second"}')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Duplicate JSON property", result.stderr)


if __name__ == "__main__":
    unittest.main()
