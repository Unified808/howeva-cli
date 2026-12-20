"""Attach an observed passing rerun to its published failure."""

import sqlite3
from contextlib import closing
from uuid import UUID

from .lifecycle import intended_steps, record_verification
from .publication import PublicationLedger, publish, redact_tracker_text
from .records import RecordError, parse_timestamp, read_json, snapshot_hash, validate_record

SPEC_IDENTITY = ("source_system", "project", "scenario_id")


def verification_evidence(path, passing):
    with path.open(encoding="utf-8") as stream:
        failure = read_json(stream)
    validate_record(failure)
    original = failure.get("execution")
    rerun = passing.get("execution")
    if original is None or original["outcome"] not in {"failed", "blocked"}:
        raise RecordError("Verification requires an earlier failed or blocked execution")
    if rerun is None or rerun["outcome"] != "passed":
        raise RecordError("Verification requires a passing automated execution")

    failed_spec, passed_spec = failure.get("specification"), passing.get("specification")
    if not failed_spec or not passed_spec or any(failed_spec[key] != passed_spec[key] for key in SPEC_IDENTITY):
        raise RecordError("The failure and the pass must have the same linked scenario")
    old_case = failure.get("case", {}).get("case_id")
    new_case = passing.get("case", {}).get("case_id")
    if old_case != new_case or (
        old_case is None and (original["parameterized"] is not False or rerun["parameterized"] is not False)
    ) or failure.get("case") != passing.get("case"):
        raise RecordError("The failure and the pass must have the same known case or both be non-parameterized")

    environment = failure["application"]["environment"]
    if environment is None or environment != passing["application"]["environment"]:
        raise RecordError("The pass must have the same known environment as the failure")
    if failure["application"].get("configuration") != passing["application"].get("configuration"):
        raise RecordError("The failure and pass report different application configurations")
    original_time = parse_timestamp(original["finished_at"] or failure["created_at"])
    rerun_time = parse_timestamp(rerun["finished_at"] or passing["created_at"])
    if failure["record_id"] == passing["record_id"] or rerun_time <= original_time or (
        original["run_id"] == rerun["run_id"] and rerun["attempt"] <= original["attempt"]
    ) or (
        rerun["started_at"] is not None and parse_timestamp(rerun["started_at"]) < original_time
    ):
        raise RecordError("The passing rerun must be a distinct, later execution")

    before, after = (intended_steps(record) for record in (failure, passing))
    if not before or before != after:
        raise RecordError("The passing rerun must cover the same intended steps")
    statuses = {step["step_index"]: step["status"] for step in rerun["steps"]}
    if any(statuses.get(index) != "passed" for index in range(len(after))):
        raise RecordError("Verification requires an explicit pass for every intended step")

    marker = "Howeva passing rerun " + str(UUID(passing["record_id"]))
    lines = [
        marker,
        f"Verification evidence for failure report {failure['record_id']}.",
        f"Scenario: {passed_spec['scenario_id']}",
        f"Case: {new_case}" if new_case else "Case: non-parameterized",
        f"Environment: {environment}",
        f"Application build: {passing['application']['build'] or 'unknown'}",
        f"Run: {rerun['run_id']} (attempt {rerun['attempt']})",
        f"Execution: {rerun['execution_id']}",
        f"Completed or reported at: {rerun_time.isoformat()}",
        f"All {len(after)} intended steps reported Passed.",
        f"Observation: {passing['narrative']['observation']}",
    ]
    return failure, marker, [marker, *(redact_tracker_text(line, failure, passing) for line in lines[1:])]


def published_failure(ledger, failure_id, failure):
    connection = ledger.connection
    destination = ledger.identity[:2]
    digest = snapshot_hash(failure)
    member = connection.execute(
        "SELECT group_id, digest FROM publication_occurrences "
        "WHERE tracker = ? AND site = ? AND project = ? AND report_id = ?",
        (ledger.tracker, *destination, failure_id),
    ).fetchone()
    if member and member[1] != digest:
        raise RecordError("The failure report differs from the published occurrence")
    row = connection.execute(
        f"SELECT digest, issue_key FROM {ledger.table} WHERE site = ? AND project = ? AND report_id = ?",
        (*destination, member[0] if member else failure_id),
    ).fetchone()
    if row is None or row[1] is None:
        raise RecordError("The failure has no confirmed item in this publication ledger")
    if not member and row[0] != digest:
        raise RecordError("The failure report differs from the published report")
    return row[1], member[0] if member else None


def publish_verification(state, tracker, destination, record, failure, marker, lines, *,
                         find_comment, add_comment):
    if not state.is_file():
        raise RecordError("Use the publication ledger that contains the original failure")
    failure_id = str(UUID(failure["record_id"]))
    report_id = str(UUID(record["record_id"]))
    try:
        with closing(sqlite3.connect(state, timeout=20)) as connection:
            failure_ledger = PublicationLedger(connection, tracker, destination, failure_id, snapshot_hash(failure))
            item, group = published_failure(failure_ledger, failure_id, failure)
            evidence_id = f"verification:{item}:{report_id}"
            ledger = PublicationLedger(connection, tracker, destination, evidence_id, snapshot_hash(record))
            status, comment = publish(
                ledger,
                lambda: find_comment(item, marker),
                lambda: add_comment(item, lines),
            )
            if group is not None:
                record_verification(connection, (tracker, *destination, group), record, report_id, comment)
    except sqlite3.Error as error:
        raise RecordError(f"Could not use the {tracker} publication ledger at {state}: {error}") from error
    return ("Verified" if status == "Created" else "Existing"), item, comment
