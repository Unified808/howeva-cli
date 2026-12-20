"""Persist passing verification and reserve the next recurrence for a failure group."""

from datetime import timezone

from .records import parse_timestamp, snapshot_hash


def intended_steps(record):
    return [(step["keyword"], " ".join(step["text"].split()), step.get("arguments"))
            for step in record["narrative"]["steps"]]


def observation_time(record, *, start=False):
    execution = record["execution"]
    value = (execution["started_at"] if start else None) or execution["finished_at"] or record["created_at"]
    return parse_timestamp(value).astimezone(timezone.utc).isoformat(timespec="microseconds")


def verification_scope(record):
    specification = record["specification"]
    application = record["application"]
    return snapshot_hash({
        "scenario": [specification[field] for field in ("source_system", "project", "scenario_id")],
        "case": record.get("case"),
        "parameterized": record["execution"]["parameterized"] if "case" not in record else True,
        "environment": application["environment"],
        "configuration": application.get("configuration"),
        "steps": intended_steps(record),
    })


def prepare_lifecycle(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS publication_group_verifications (
            tracker TEXT NOT NULL, site TEXT NOT NULL, project TEXT NOT NULL, group_id TEXT NOT NULL,
            pass_id TEXT NOT NULL, verification_scope TEXT NOT NULL, observed_at TEXT NOT NULL,
            comment_id TEXT NOT NULL,
            PRIMARY KEY (tracker, site, project, group_id, pass_id)
        )
    """)
    connection.execute("""
        CREATE INDEX IF NOT EXISTS publication_group_verifications_scope
        ON publication_group_verifications (tracker, site, project, group_id, verification_scope, observed_at)
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS publication_recurrences (
            tracker TEXT NOT NULL, site TEXT NOT NULL, project TEXT NOT NULL, group_id TEXT NOT NULL,
            failure_id TEXT NOT NULL, pass_id TEXT NOT NULL, observed_at TEXT NOT NULL,
            PRIMARY KEY (tracker, site, project, group_id, failure_id),
            UNIQUE (tracker, site, project, group_id, pass_id)
        )
    """)


def record_verification(connection, group_scope, record, pass_id, comment):
    prepare_lifecycle(connection)
    with connection:
        connection.execute(
            "INSERT INTO publication_group_verifications "
            "(tracker, site, project, group_id, pass_id, verification_scope, observed_at, comment_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(tracker, site, project, group_id, pass_id) DO NOTHING",
            (*group_scope, pass_id, verification_scope(record), observation_time(record), comment),
        )


def reserve_recurrence(connection, group_scope, record, failure_id):
    if "execution" not in record or "specification" not in record:
        return
    # A failure that started before the latest pass is not evidence that the
    # failure recurred after that pass, even if this report arrived later.
    pass_row = connection.execute(
        "SELECT pass_id, observed_at FROM publication_group_verifications "
        "WHERE tracker = ? AND site = ? AND project = ? AND group_id = ? AND verification_scope = ? "
        "ORDER BY observed_at DESC, pass_id DESC LIMIT 1",
        (*group_scope, verification_scope(record)),
    ).fetchone()
    if pass_row is None or observation_time(record, start=True) <= pass_row[1]:
        return
    connection.execute(
        "INSERT INTO publication_recurrences "
        "(tracker, site, project, group_id, failure_id, pass_id, observed_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(tracker, site, project, group_id, pass_id) DO NOTHING",
        (*group_scope, failure_id, pass_row[0], observation_time(record)),
    )


def recurrence_evidence(connection, group_scope, failure_id):
    return connection.execute(
        "SELECT r.pass_id, r.observed_at, v.comment_id FROM publication_recurrences r "
        "JOIN publication_group_verifications v USING (tracker, site, project, group_id, pass_id) "
        "WHERE r.tracker = ? AND r.site = ? AND r.project = ? AND r.group_id = ? AND r.failure_id = ?",
        (*group_scope, failure_id),
    ).fetchone()
