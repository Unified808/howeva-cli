"""Correlate and count distinct failure observations."""

import hashlib
import re
import sqlite3
from contextlib import closing
from uuid import uuid4

from .lifecycle import prepare_lifecycle, recurrence_evidence, reserve_recurrence
from .publication import PublicationLedger, publish, redact_tracker_text
from .records import RecordError, snapshot_hash

GROUP_PREFIX = "howeva-failure-"
LEDGER_PREFIX = "howeva-ledger-"
COUNT_PREFIX = "howeva-occurrences-"
COUNT_TAG = re.compile(r"howeva-occurrences-([1-9][0-9]*)")
AUTOMATIC_PREFIX = "howeva-auto-v1-"
FAILED_OUTCOMES = {"failed", "blocked"}
ASSERTION_FIELDS = ("actual", "error_code", "exception_type", "expected", "operator")


def group_tag(failure_key, record):
    if failure_key is None:
        return None
    key = failure_key.strip()
    if not key or len(key) > 256:
        raise RecordError("A failure key must contain 1 to 256 characters")
    if "execution" in record and record["execution"]["outcome"] not in FAILED_OUTCOMES:
        raise RecordError("An execution must be failed or blocked to count as a failure occurrence")
    return GROUP_PREFIX + hashlib.sha256(key.encode()).hexdigest()


def automatic_group_tag(record):
    execution = record.get("execution")
    specification = record.get("specification")
    case = record.get("case")
    if execution is None or execution["outcome"] not in FAILED_OUTCOMES or specification is None:
        raise RecordError("Automatic correlation needs a failed or blocked execution with a linked specification")
    if execution["parameterized"] is None and case is None:
        raise RecordError("Automatic correlation needs known parameterization or a case ID")
    phase = execution["failure_phase"]
    narrative = record["narrative"]
    failures = []
    for result in sorted(execution["steps"], key=lambda step: step["step_index"]):
        if result["status"] not in {"failed", "undefined"}:
            continue
        index = result["step_index"]
        step = narrative["steps"][index]
        context = result.get("assertion_context", {})
        failures.append({
            "position": index,
            "keyword": step["keyword"],
            "step": " ".join(step["text"].split()),
            "status": result["status"],
            "source_status": result.get("source_status"),
            "assertion": {key: context[key] for key in ASSERTION_FIELDS if key in context},
        })
    if phase in {None, "unknown"} or not failures:
        raise RecordError("Automatic correlation needs a known failure phase and at least one recorded failing step")
    fingerprint = {
        "source": [specification[field] for field in ("source_system", "project", "scenario_id")],
        "case": case["case_id"] if case else None,
        "environment": " ".join((record["application"]["environment"] or "").split()) or None,
        "runner": execution["runner"],
        "outcome": execution["outcome"],
        "phase": phase,
        "source_status": execution.get("source_status"),
        "failures": failures,
        "observation": " ".join(narrative["observation"].split()),
    }
    return AUTOMATIC_PREFIX + snapshot_hash(fingerprint).removeprefix("sha256:")


def publication_group(args, record):
    if args.auto_correlate:
        return automatic_group_tag(record)
    return group_tag(args.failure_key, record)


def count_changes(current, group, owner, count):
    if group not in current or owner not in current:
        raise RecordError("The tracker item belongs to a different occurrence ledger or its markers have changed")
    previous = {tag for tag in current if COUNT_TAG.fullmatch(tag)}
    if count < max((int(tag.removeprefix(COUNT_PREFIX)) for tag in previous), default=0):
        raise RecordError("The tracker occurrence count is ahead of this ledger. Restore the shared ledger.")
    desired = COUNT_PREFIX + str(count)
    return sorted(previous - {desired}), [] if desired in previous else [desired]


def register(connection, ledger, scope, report_id, digest, group, record):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS publication_failure_groups (
            tracker TEXT NOT NULL, site TEXT NOT NULL, project TEXT NOT NULL,
            group_id TEXT NOT NULL, owner TEXT NOT NULL,
            PRIMARY KEY (tracker, site, project, group_id)
        )
    """)
    connection.execute("""
        CREATE INDEX IF NOT EXISTS publication_occurrences_group
        ON publication_occurrences (tracker, site, project, group_id)
    """)
    prepare_lifecycle(connection)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        direct = connection.execute(
            f"SELECT 1 FROM {ledger.table} WHERE site = ? AND project = ? AND report_id = ?",
            (*scope[1:], report_id),
        ).fetchone()
        if direct:
            raise RecordError("This report already has a standalone publication")
        previous = connection.execute(
            "SELECT group_id, digest FROM publication_occurrences "
            "WHERE tracker = ? AND site = ? AND project = ? AND report_id = ?",
            (*scope, report_id),
        ).fetchone()
        if previous and previous != (group, digest):
            raise RecordError("This report ID already belongs to a different failure group or report")
        connection.execute(
            "INSERT INTO publication_failure_groups VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(tracker, site, project, group_id) DO NOTHING",
            (*scope, group, LEDGER_PREFIX + uuid4().hex),
        )
        owner, = connection.execute(
            "SELECT owner FROM publication_failure_groups "
            "WHERE tracker = ? AND site = ? AND project = ? AND group_id = ?",
            (*scope, group),
        ).fetchone()
        if previous is None:
            connection.execute(
                "INSERT INTO publication_occurrences (tracker, site, project, report_id, group_id, digest) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (*scope, report_id, group, digest),
            )
            reserve_recurrence(connection, (*scope, group), record, report_id)
    return owner


def publish_occurrence(state, tracker, destination, record, report_id, group, *,
                       find_existing, create_item, read_tags, update_count, find_comment, add_comment):
    state.parent.mkdir(parents=True, exist_ok=True)
    scope = (tracker, *destination)
    try:
        with closing(sqlite3.connect(state, timeout=60)) as connection:
            ledger = PublicationLedger(connection, tracker, destination, group, group)
            digest = snapshot_hash(record)
            owner = register(connection, ledger, scope, report_id, digest, group, record)

            def find_owned_item():
                item = find_existing()
                if item:
                    current = read_tags(item)
                    if group not in current or owner not in current:
                        raise RecordError("Restore the shared occurrence ledger before updating this tracker item")
                return item

            status, item = publish(
                ledger, find_owned_item,
                lambda: create_item([group, owner, COUNT_PREFIX + "1"]),
            )

            # Serialize the absolute count updates across processes using this ledger.
            # If an update response is lost, the registered report survives for the next retry.
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                count, = connection.execute(
                    "SELECT count(*) FROM publication_occurrences "
                    "WHERE tracker = ? AND site = ? AND project = ? AND group_id = ?",
                    (*scope, group),
                ).fetchone()
                changed = update_count(item, group, owner, count)
            recurrence = recurrence_evidence(connection, (*scope, group), report_id)
            comment = None
            if recurrence is not None:
                pass_id, observed_at, verification_comment = recurrence
                marker = f"Howeva recurrence {report_id}"
                lines = [
                    marker,
                    f"The failure recurred after passing rerun {pass_id} (verification comment {verification_comment}).",
                    f"Failure reported at: {observed_at}",
                    redact_tracker_text(f"Run: {record['execution']['run_id']} (attempt {record['execution']['attempt']})", record),
                    redact_tracker_text(f"Application build: {record['application']['build'] or 'unknown'}", record),
                    redact_tracker_text(f"Observation: {record['narrative']['observation']}", record),
                ]
                recurrence_ledger = PublicationLedger(
                    connection, tracker, destination, f"recurrence:{item}:{report_id}", digest,
                )
                _, comment = publish(
                    recurrence_ledger,
                    lambda: find_comment(item, marker),
                    lambda: add_comment(item, lines),
                )
    except sqlite3.Error as error:
        raise RecordError(f"Could not use the {tracker} occurrence ledger at {state}: {error}") from error
    return ("Updated" if status == "Existing" and changed else status), item, count, comment
