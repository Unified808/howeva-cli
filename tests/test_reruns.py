"""Validate the evidence required to attach a passing rerun."""

import copy
import json
import unittest
from pathlib import Path
from uuid import uuid4

from howeva.records import RecordError, validate_record
from howeva.reruns import verification_evidence

FAILURE = Path(__file__).resolve().parents[1] / "examples/blocked-observation.json"


def passing_rerun(failure):
    passing = copy.deepcopy(failure)
    passing.update(record_id="9733d6d5-409e-4d9a-bdd9-f3a21afd81ea", created_at="2026-11-21T09:01:00Z")
    passing["application"]["build"] = "checkout-build-18"
    passing["narrative"]["observation"] = "Payment completed and the order confirmation appeared."
    execution = passing["execution"]
    execution.update(outcome="passed", failure_phase=None, run_id="rerun-43", execution_id="rerun-43-execution",
                     started_at="2026-11-21T09:00:00Z", finished_at="2026-11-21T09:01:00Z")
    execution["steps"] = [
        {"step_index": index, "status": "passed"}
        for index, _ in enumerate(passing["narrative"]["steps"])
    ]
    return passing


def recurring_failure(failure):
    recurrence = copy.deepcopy(failure)
    recurrence.update(record_id=str(uuid4()), created_at="2026-11-22T09:01:00Z")
    recurrence["execution"].update(
        run_id="recurrence-44", execution_id=str(uuid4()),
        started_at="2026-11-22T09:00:00Z", finished_at="2026-11-22T09:01:00Z",
    )
    return recurrence


class VerificationMatchTests(unittest.TestCase):
    def test_reports_the_passing_run_and_build_without_raw_evidence(self):
        passing = passing_rerun(json.loads(FAILURE.read_bytes()))
        passing["evidence"] = [{
            "reference": "/private/evidence.log", "media_type": "text/plain",
            "captured_at": None, "access": None, "retention": None, "redaction_status": "raw",
        }]
        validate_record(passing)
        _, marker, lines = verification_evidence(FAILURE, passing)
        self.assertIn(passing["record_id"], marker)
        self.assertIn("Application build: checkout-build-18", lines)
        self.assertIn("All 3 intended steps reported Passed.", lines)
        self.assertNotIn("evidence.log", "\n".join(lines))

    def test_rejects_missing_step_result_and_an_unrelated_environment(self):
        passing = passing_rerun(json.loads(FAILURE.read_bytes()))
        passing["execution"]["steps"].pop()
        validate_record(passing)
        with self.assertRaisesRegex(RecordError, "explicit pass for every intended step"):
            verification_evidence(FAILURE, passing)
        passing = passing_rerun(json.loads(FAILURE.read_bytes()))
        passing["application"]["environment"] = "other"
        with self.assertRaisesRegex(RecordError, "same known environment"):
            verification_evidence(FAILURE, passing)

    def test_rejects_skips_and_an_unrelated_scenario(self):
        passing = passing_rerun(json.loads(FAILURE.read_bytes()))
        passing["execution"]["outcome"] = "skipped"
        with self.assertRaisesRegex(RecordError, "passing automated execution"):
            verification_evidence(FAILURE, passing)
        passing = passing_rerun(json.loads(FAILURE.read_bytes()))
        passing["specification"]["scenario_id"] = "other.scenario"
        with self.assertRaisesRegex(RecordError, "same linked scenario"):
            verification_evidence(FAILURE, passing)
