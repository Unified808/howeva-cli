"""Load, create and validate v1 observation records."""

import hashlib
import json
import math
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from jsonschema import Draft202012Validator, FormatChecker

from . import __version__

BASE_KEYWORDS = ("Given", "When", "Then")
SCHEMA = json.loads(Path(__file__).with_name("observation-v1.schema.json").read_text("utf-8"))
FORMATS = FormatChecker()
TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]+)?(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


class RecordError(ValueError):
    """An input could not be interpreted as a Howeva record."""


def parse_timestamp(value):
    return datetime.fromisoformat(value.upper().replace("Z", "+00:00"))


@FORMATS.checks("date-time", raises=ValueError)
def is_timestamp(value):
    if not isinstance(value, str):
        return True
    return TIMESTAMP.fullmatch(value) is not None and parse_timestamp(value).tzinfo is not None


VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FORMATS)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RecordError(f"Duplicate JSON property {key!r}")
        result[key] = value
    return result


def finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise RecordError(f"Non-finite JSON number {value!r}")
    return number


def read_json(stream):
    return json.load(stream, object_pairs_hook=unique_object, parse_float=finite_float, parse_constant=finite_float)


def validate_shape(record):
    errors = []
    for error in VALIDATOR.iter_errors(record):
        segments = [str(part).replace("~", "~0").replace("/", "~1") for part in error.absolute_path]
        location = "/" + "/".join(segments)
        errors.append(f"{location}: {error.message}")
    if errors:
        raise RecordError("\n".join(sorted(errors)))


def clauses(steps, path):
    """Yield each step paired with the Given, When or Then it belongs to."""
    current = None
    for index, step in enumerate(steps):
        keyword = step["keyword"]
        if keyword in BASE_KEYWORDS:
            if current is not None and BASE_KEYWORDS.index(keyword) < BASE_KEYWORDS.index(current):
                raise RecordError(f"{path}/{index}: {keyword} cannot follow {current}")
            current = keyword
        elif current is None:
            raise RecordError(f"{path}/{index}: {keyword} needs a preceding Given, When or Then")
        yield current, step


def completeness(narrative):
    present = {keyword for keyword, _ in clauses(narrative["steps"], "/narrative/steps")}
    if present == set(BASE_KEYWORDS) and narrative["expectation_authority"] != "unknown":
        return "complete"
    return "incomplete"


def snapshot_hash(snapshot):
    encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def validate_record(record):
    validate_shape(record)
    validate_semantics(record)


def validate_semantics(record):
    narrative = record["narrative"]
    if narrative["completeness"] != completeness(narrative):
        raise RecordError("/narrative/completeness: value does not match the steps and expectation authority")

    specification = record.get("specification")
    if specification is not None:
        snapshot = specification["snapshot"]
        if specification["content_hash"] != snapshot_hash(snapshot):
            raise RecordError("/specification/content_hash: value does not match the snapshot")

    execution = record.get("execution")
    if execution is None:
        return
    start, finish = execution["started_at"], execution["finished_at"]
    if start is not None and finish is not None and parse_timestamp(finish) < parse_timestamp(start):
        raise RecordError("/execution/finished_at: precedes started_at")

    seen = set()
    for index, step in enumerate(execution["steps"]):
        step_index = step["step_index"]
        if step_index >= len(narrative["steps"]) or step_index in seen:
            raise RecordError(f"/execution/steps/{index}/step_index: expected a unique narrative step index")
        seen.add(step_index)
        if execution["outcome"] == "passed" and step["status"] in {"failed", "undefined"}:
            raise RecordError(f"/execution/steps/{index}/status: conflicts with a passing execution")


def create_manual_record(draft):
    if not isinstance(draft, dict):
        raise RecordError("Expected a JSON object for the manual report")
    allowed = {"narrative", "application", "evidence", "specification", "case"}
    extra = draft.keys() - allowed
    if extra:
        raise RecordError(f"Unsupported manual report properties: {', '.join(sorted(extra))}")

    narrative = draft.get("narrative")
    if not isinstance(narrative, dict):
        raise RecordError("/narrative: expected an object")
    if "completeness" in narrative:
        raise RecordError("/narrative/completeness: Howeva derives this field when saving a draft")
    record = {
        "schema_version": "1.0",
        "record_id": str(uuid4()),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "producer": {"name": "howeva", "version": __version__, "adapter_version": None},
        "origin": "manual",
        **draft,
        "narrative": {**narrative, "completeness": "incomplete"},
    }
    validate_shape(record)
    record["narrative"]["completeness"] = completeness(record["narrative"])
    validate_semantics(record)
    return record


def write_new_record(path, record):
    """Publish the fully written file atomically and reject existing paths."""
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=".howeva-", delete=False
    ) as staging:
        temporary_path = Path(staging.name)
        try:
            json.dump(record, staging, indent=2, ensure_ascii=True, allow_nan=False)
            staging.write("\n")
            staging.flush()
            os.fsync(staging.fileno())
            staging.close()
            os.link(temporary_path, path)
        finally:
            temporary_path.unlink()
