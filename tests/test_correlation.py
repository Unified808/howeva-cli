"""Check what the automatic failure fingerprint treats as identity."""

import json
import unittest
from pathlib import Path

from howeva.occurrences import automatic_group_tag, group_tag
from howeva.records import RecordError, validate_record

REPORT = Path(__file__).resolve().parents[1] / "examples/blocked-observation.json"


class CorrelationTests(unittest.TestCase):
    def load(self):
        return json.loads(REPORT.read_bytes())

    def tag(self, record):
        validate_record(record)
        return automatic_group_tag(record)

    def test_fingerprint_ignores_run_metadata_and_normalizes_whitespace(self):
        report = self.load()
        fingerprint = self.tag(report)
        report["narrative"]["summary"] = "New report title"
        report["narrative"]["observation"] = "Sign-in  timed out\nbefore payment submission could be attempted."
        report["execution"]["run_id"] = "next"
        report["execution"]["execution_id"] = "next"
        report["execution"]["worker_id"] = "new worker"
        report["execution"]["attempt"] = 3
        report["execution"]["runner_version"] = "2.0"
        report["execution"]["steps"].reverse()
        report["application"]["build"] = "new build"
        report["specification"]["revision"] = "new rev"
        self.assertEqual(self.tag(report), fingerprint)
        self.assertNotEqual(group_tag(fingerprint, report), fingerprint)

    def test_different_case_environment_or_assertion_result_has_a_different_key(self):
        initial = self.load()
        initial["execution"]["parameterized"] = True
        initial["case"] = {"case_id": "primary", "redacted_inputs": {"secret": "[redacted]"}}
        initial["execution"]["steps"][0]["assertion_context"] = {"expected": 200, "actual": 503}
        fingerprint = self.tag(initial)
        initial["case"]["redacted_inputs"] = {}
        initial["execution"]["steps"][0]["assertion_context"]["request_id"] = "request-42"
        self.assertEqual(self.tag(initial), fingerprint)
        for section, field, value in (
            ("case", "case_id", "secondary"), ("application", "environment", "other"),
            ("specification", "scenario_id", "different"),
        ):
            with self.subTest(field=field):
                old = initial[section][field]
                initial[section][field] = value
                self.assertNotEqual(self.tag(initial), fingerprint)
                initial[section][field] = old
        initial["execution"]["steps"][0]["assertion_context"]["actual"] = 401
        self.assertNotEqual(self.tag(initial), fingerprint)

    def test_reports_without_stable_failure_evidence_are_refused(self):
        report = self.load()
        report.pop("specification")
        with self.assertRaisesRegex(RecordError, "linked specification"):
            self.tag(report)
        report = self.load()
        report["execution"]["failure_phase"] = "unknown"
        with self.assertRaisesRegex(RecordError, "known failure phase"):
            self.tag(report)
        report = self.load()
        report["execution"]["parameterized"] = None
        with self.assertRaisesRegex(RecordError, "parameterization"):
            self.tag(report)
