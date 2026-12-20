"""HTTP and durable publication state shared by the tracker publishers."""

import json
import os
import re
import sqlite3
from contextlib import closing
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .records import RecordError, snapshot_hash

LEDGER_TABLES = {"Jira": "jira_publication", "Azure Boards": "boards_publication"}
REJECTED_CREATE = {400, 401, 403, 404, 422}
SENSITIVE_TEXT = re.compile(
    r"(?im)-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    r"|\b(?:bearer|basic)[ \t]+[A-Za-z0-9+/_.=~-]+"
    r"""|\b(?:password|passwd|pwd|api[-_ ]?key|(?:access|api|refresh)[-_ ]?token|token|client[-_ ]?secret|sig)["']?[ \t]*[:=][ \t]*(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s&,;]+)"""
    r"|\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b"
)
TRACKER_SECRETS = (
    "HOWEVA_JIRA_API_TOKEN", "HOWEVA_AZURE_DEVOPS_PAT", "HOWEVA_AZURE_DEVOPS_TOKEN",
)


def redact_tracker_text(value, *records):
    literals = {
        item["reference"] for record in records for item in record.get("evidence", ())
        if item["reference"]
    }
    literals.update(secret for name in TRACKER_SECRETS if (secret := os.environ.get(name, "").strip()))
    if literals:
        pattern = "|".join(re.escape(item) for item in sorted(literals, key=len, reverse=True))
        value = re.sub(pattern, "[redacted]", value)
    return SENSITIVE_TEXT.sub("[redacted]", value)


class TrackerHttpError(RecordError):
    def __init__(self, status, tracker, operation):
        self.status = status
        message = f"{tracker} rejected or could not serve {operation} (HTTP {status})"
        if status == 401:
            message += ". Check the tracker credentials before retrying"
        if status == 403:
            message += ". Restore the required project permissions before retrying"
        super().__init__(message)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class TrackerClient:
    def __init__(self, site, tracker, authorization):
        self.site = site
        self.tracker = tracker
        self.headers = {"Authorization": authorization, "Accept": "application/json"}
        self.opener = build_opener(NoRedirect())

    def request(self, method, path, payload=None, *, content_type="application/json"):
        operation = f"{method} {path.partition('?')[0]}"
        headers = dict(self.headers)
        body = None
        if payload is not None:
            headers["Content-Type"] = content_type
            body = json.dumps(payload).encode("utf-8")
        request = Request(self.site + path, data=body, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=20) as response:
                if response.status == 204:
                    return None
                return json.load(response)
        except HTTPError as error:
            raise TrackerHttpError(error.code, self.tracker, operation) from error
        except (HTTPException, OSError, ValueError) as error:
            raise RecordError(f"Could not confirm {self.tracker} response for {operation}") from error


def report_text(record):
    narrative = record["narrative"]
    summary = " ".join(redact_tracker_text(narrative["summary"], record).split())[:255]
    lines = [f"Howeva report {record['record_id']}"]
    if diagnostic := record.get("diagnostic"):
        lines.append(f"Synchronization/tooling issue ({diagnostic['tool']} {diagnostic['check']})")
    if execution := record.get("execution"):
        lines.append(f"Execution: {execution['outcome'].replace('_', ' ')} (attempt {execution['attempt']})")
    lines.extend(redact_tracker_text(f"{step['keyword']} {step['text']}", record) for step in narrative["steps"])
    lines.append("Observation: " + redact_tracker_text(narrative["observation"], record))
    return summary, lines


class PublicationLedger:
    def __init__(self, connection, tracker, destination, report_id, digest):
        self.connection = connection
        self.table = LEDGER_TABLES[tracker]
        self.tracker = tracker
        self.identity = (*destination, report_id)
        self.digest = digest
        connection.execute(f"""
            CREATE TABLE IF NOT EXISTS {self.table} (
                site TEXT NOT NULL, project TEXT NOT NULL, report_id TEXT NOT NULL,
                digest TEXT NOT NULL, issue_key TEXT,
                PRIMARY KEY (site, project, report_id)
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS publication_occurrences (
                tracker TEXT NOT NULL, site TEXT NOT NULL, project TEXT NOT NULL, report_id TEXT NOT NULL,
                group_id TEXT NOT NULL, digest TEXT NOT NULL,
                PRIMARY KEY (tracker, site, project, report_id)
            )
        """)
        connection.commit()

    def check_occurrence_membership(self):
        row = self.connection.execute(
            "SELECT 1 FROM publication_occurrences WHERE tracker = ? AND site = ? AND project = ? AND report_id = ?",
            (self.tracker, *self.identity),
        ).fetchone()
        if row:
            raise RecordError("This report is already assigned to a failure group. Reuse its correlation options.")

    def read(self):
        self.check_occurrence_membership()
        row = self.connection.execute(
            f"SELECT digest, issue_key FROM {self.table} WHERE site = ? AND project = ? AND report_id = ?",
            self.identity,
        ).fetchone()
        if row is not None and row[0] != self.digest:
            raise RecordError(f"This report ID already has a different report in the {self.tracker} publication ledger")
        return row

    def reserve(self):
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.check_occurrence_membership()
            changed = self.connection.execute(
                f"INSERT INTO {self.table} (site, project, report_id, digest) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(site, project, report_id) DO NOTHING",
                (*self.identity, self.digest),
            ).rowcount
        return changed == 1

    def complete(self, key):
        with self.connection:
            self.connection.execute(
                f"UPDATE {self.table} SET issue_key = ? "
                "WHERE site = ? AND project = ? AND report_id = ? AND digest = ? AND issue_key IS NULL",
                (key, *self.identity, self.digest),
            )
            row = self.read()
            if row is None or row[1] != key:
                raise RecordError(f"The {self.tracker} result conflicts with the publication ledger")

    def release_rejected_create(self):
        with self.connection:
            self.connection.execute(
                f"DELETE FROM {self.table} WHERE site = ? AND project = ? AND report_id = ? "
                "AND digest = ? AND issue_key IS NULL",
                (*self.identity, self.digest),
            )


def publish(ledger, find_existing, create_item):
    row = ledger.read()
    if row is not None and row[1] is not None:
        return "Existing", row[1]

    existing = find_existing()
    if existing:
        ledger.reserve()
        ledger.complete(existing)
        return "Existing", existing

    if row is not None or not ledger.reserve():
        row = ledger.read()
        if row is not None and row[1] is not None:
            return "Existing", row[1]
        raise RecordError(f"A {ledger.tracker} create may be in progress or its outcome is unknown. Run again to reconcile.")

    try:
        key = create_item()
    except TrackerHttpError as error:
        if error.status in REJECTED_CREATE:
            ledger.release_rejected_create()
            raise
        raise RecordError(f"{error}. The create outcome is unknown; run again to reconcile.") from error
    except RecordError as error:
        raise RecordError(f"{error}. The create outcome is unknown; run again to reconcile.") from error

    ledger.complete(key)
    return "Created", key


def publish_once(state, tracker, destination, record, report_id, find_existing, create_item):
    state.parent.mkdir(parents=True, exist_ok=True)
    try:
        with closing(sqlite3.connect(state, timeout=20)) as connection:
            ledger = PublicationLedger(connection, tracker, destination, report_id, snapshot_hash(record))
            return publish(ledger, find_existing, create_item)
    except sqlite3.Error as error:
        raise RecordError(f"Could not use the {tracker} publication ledger at {state}: {error}") from error
