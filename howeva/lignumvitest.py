"""Import local events from the LignumVitest BDDfy processor and xUnit's TRX logger."""

import hashlib
import json
import re
from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid5
from xml.etree import ElementTree

from . import __version__
from .records import RecordError, completeness, read_json, snapshot_hash, validate_record, write_new_record

ADAPTER_VERSION = "0.1.0"
KEYWORDS = {
    "SetupState": "Given",
    "Transition": "When",
    "Assertion": "Then",
    "ConsecutiveSetupState": "And",
    "ConsecutiveTransition": "And",
    "ConsecutiveAssertion": "And",
    "ConsecutiveStep": "And",
}
FAILURE_PHASES = {
    "Initialize": "setup",
    "SetupState": "setup",
    "ConsecutiveSetupState": "setup",
    "Transition": "action",
    "ConsecutiveTransition": "action",
    "Assertion": "assertion",
    "ConsecutiveAssertion": "assertion",
    "TearDown": "teardown",
}
STEP_STATUSES = {
    "Passed": "passed",
    "Failed": "failed",
    "NotExecuted": "not_run",
    "NotImplemented": "undefined",
}
CASE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
INTERRUPTED = {"Aborted", "Canceled", "Cancelled", "Timeout"}


@dataclass
class TrxRun:
    results: dict
    interrupted: bool
    unfinished: set
    run_id: str | None
    recorded_at: str | None


def load(path):
    with path.open(encoding="utf-8") as stream:
        return read_json(stream)


def load_manifest(path):
    if path is None:
        return {}
    manifest = load(path)
    entries = {}
    test_methods = set()
    scenario_ids = set()
    for item in manifest["scenarios"]:
        key = item["test_class"], item["title"]
        method = item["test_class"], item["test_method"]
        scenario_id = item["scenario_id"]
        if key in entries or method in test_methods or scenario_id in scenario_ids:
            raise RecordError(f"{path}: ambiguous or duplicate scenario mapping for {key!r}")
        if "case_ids" in item:
            case_ids = item["case_ids"]
            if (not isinstance(case_ids, list) or not case_ids
                    or any(not isinstance(case_id, str) or not CASE_ID.fullmatch(case_id) for case_id in case_ids)
                    or len(set(case_ids)) != len(case_ids)):
                raise RecordError(f"{path}: expected distinct case IDs for {key!r}")
        if "source_path" in item:
            source = path.parent / item["source_path"]
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            if item["revision"] != f"sha256:{digest}":
                raise RecordError(f"{source}: does not match the manifest revision")
        entries[key] = item
        test_methods.add(method)
        scenario_ids.add(scenario_id)
    return entries


def event_narrative(event, unfinished=False):
    steps, results = [], []
    first_failure = None
    for raw in event["steps"]:
        result = STEP_STATUSES.get(raw["status"], "unknown")
        if first_failure is None and result in {"failed", "undefined"}:
            first_failure = raw
        keyword = KEYWORDS.get(raw["order"])
        if not raw["reported"] or keyword is None:
            continue
        text = raw["title"].strip()
        explicit = re.match(r"^(Given|When|Then|And|But)\s+(.+)", text, flags=re.DOTALL)
        if explicit and (explicit[1] == keyword or (keyword == "And" and explicit[1] == "But")):
            keyword, text = explicit.groups()
        if not text:
            continue
        if not unfinished:
            results.append({"step_index": len(steps), "status": result, "source_status": raw["status"]})
        steps.append({"keyword": keyword, "text": text})

    if unfinished:
        observation = "BDDfy started this scenario before the test host stopped. No completion was captured."
        return steps, results, "aborted", None, observation

    phase = None
    status = event["status"]
    if status in {"Failed", "NotImplemented"}:
        phase = "unknown"
        if first_failure is not None:
            phase = FAILURE_PHASES.get(first_failure["order"], "unknown")
        if status == "NotImplemented" or (first_failure and first_failure["status"] == "NotImplemented"):
            phase = "undefined_step"
        outcome = "blocked" if phase in {"setup", "undefined_step"} else "failed"
    else:
        outcome = "passed" if status == "Passed" else "unknown"

    observation = f"BDDfy reported {status}."
    if first_failure and first_failure.get("exception_type"):
        observation += f" The step raised {first_failure['exception_type']}."
    return steps, results, outcome, phase, observation


def read_xml(path):
    try:
        return ElementTree.parse(path).getroot()
    except ElementTree.ParseError as error:
        raise RecordError(f"{path}: {error}") from error


def read_trx(path, sequence_path):
    root = read_xml(path)
    summary = root.find("./{*}ResultSummary")
    if summary is None or not summary.get("outcome"):
        raise RecordError(f"{path}: no run outcome to reconcile")
    interrupted = summary.get("outcome") in INTERRUPTED | {"Error"}
    # VSTest 17.11 can use Failed for an aborted run and put the abort in RunInfo.
    for message in summary.findall("./{*}RunInfos/{*}RunInfo/{*}Text"):
        if re.search(r"\btest run was (?:aborted|cancell?ed)\b", message.text or "", re.IGNORECASE):
            interrupted = True

    unfinished = set()
    if sequence_path is not None:
        attachments = summary.findall("./{*}CollectorDataEntries/{*}Collector")
        names = {
            attachment.get("href", "").replace("\\", "/").rsplit("/", 1)[-1]
            for collector in attachments
            if collector.get("uri", "").lower() == "datacollector://microsoft/testplatform/extensions/blame/v1"
            for attachment in collector.findall("./{*}UriAttachments/{*}UriAttachment/{*}A")
        }
        if sequence_path.name not in names:
            raise RecordError(f"{sequence_path}: sequence is not a Blame attachment of {path}")
        sequence = read_xml(sequence_path)
        if sequence.tag != "TestSequence":
            raise RecordError(f"{sequence_path}: expected a VSTest TestSequence")
        for test in sequence.findall("Test"):
            name, completed = test.get("Name"), test.get("Completed", "").lower()
            if not name or completed not in {"true", "false"}:
                raise RecordError(f"{sequence_path}: test sequence entry is incomplete")
            if completed == "false":
                unfinished.add(name)
        interrupted = interrupted or bool(unfinished)

    tests = {}
    for test in root.findall("./{*}TestDefinitions/{*}UnitTest"):
        method = test.find("{*}TestMethod")
        if method is not None and method.get("adapterTypeName", "").startswith("executor://xunit/"):
            tests[test.get("id")] = method.get("className"), method.get("name")

    results = {}
    for result in root.findall("./{*}Results/{*}UnitTestResult"):
        method = tests.get(result.get("testId"))
        if method is not None:
            results.setdefault(method, []).append(result)
    times = root.find("./{*}Times")
    recorded_at = (times.get("finish") or times.get("creation")) if times is not None else None
    return TrxRun(results, interrupted, unfinished, root.get("id"), recorded_at)


def make_record(args, source_id, recorded_at, title, steps, results, outcome, phase, observation,
                source_status, runner, runner_version=None, mapping=None, story=None, timing=(None, None),
                case_id=None):
    identity = json.dumps([args.run_id, args.attempt, runner, source_id], separators=(",", ":"))
    record_id = str(uuid5(NAMESPACE_URL, "howeva:lignumvitest:" + identity))
    linked = mapping is not None and "source_path" in mapping and bool(steps)
    narrative = {
        "summary": title,
        "steps": steps,
        "observation": observation,
        "expectation_authority": "approved_specification" if linked else "unknown",
    }
    narrative["completeness"] = completeness(narrative)
    record = {
        "schema_version": "1.0",
        "record_id": record_id,
        "created_at": recorded_at,
        "producer": {"name": "Howeva/LignumVitest", "version": __version__, "adapter_version": ADAPTER_VERSION},
        "origin": "automated",
        "narrative": narrative,
        "execution": {
            "run_id": args.run_id,
            "execution_id": record_id,
            "attempt": args.attempt,
            "worker_id": None,
            "runner": runner,
            "runner_version": runner_version,
            "started_at": timing[0],
            "finished_at": timing[1],
            "parameterized": case_id is not None if runner == "TestStack.BDDfy" else None,
            "outcome": outcome,
            "failure_phase": phase,
            "source_status": source_status,
            "steps": results,
        },
        "application": {"build": args.build, "environment": args.environment},
        "evidence": [],
    }
    if case_id is not None:
        record["case"] = {"case_id": case_id, "redacted_inputs": {}}
    if linked:
        snapshot = {"title": title, "steps": steps, "source_path": mapping["source_path"]}
        if "source_line" in mapping:
            snapshot["source_line"] = mapping["source_line"]
        if story:
            snapshot["source_details"] = {"story": story}
        record["specification"] = {
            "source_system": "LignumVitest",
            "project": mapping["project"],
            "scenario_id": mapping["scenario_id"],
            "revision": mapping["revision"],
            "snapshot": snapshot,
            "content_hash": snapshot_hash(snapshot),
        }
    validate_record(record)
    return record


def outer_record(args, trx, mapping, method, result, captured):
    name = ".".join(method)
    status = result.get("outcome") if result is not None else None
    timing = (result.get("startTime"), result.get("endTime")) if result is not None else (None, None)
    recorded_at = timing[1] or trx.recorded_at
    is_unfinished = name in trx.unfinished and status not in {"Passed", "Failed", "Skipped"}
    if is_unfinished or status in INTERRUPTED:
        outcome, phase = "aborted", None
        observation = "VSTest reported that this test was unfinished when the run was interrupted."
        started_at = timing[0] if status in INTERRUPTED else None
        status = status if status in INTERRUPTED else "VSTest sequence: Completed=False"
        timing = started_at, None
    elif captured or result is None:
        return None
    else:
        observation = f"xUnit reported {status}; no BDDfy step results were captured."
        if status == "Failed":
            stack = result.findtext("./{*}Output/{*}ErrorInfo/{*}StackTrace", "")
            constructor = f"at {mapping['test_class']}..ctor("
            if not trx.interrupted and "TestStack.BDDfy.Engine.Run(" in stack:
                raise RecordError(f"{method}: xUnit reported a BDDfy failure without a matching capture")
            outcome, phase = ("blocked", "fixture") if constructor in stack else ("failed", "unknown")
            if phase == "fixture":
                observation = "The test class constructor failed before BDDfy reported any steps."
        elif status == "NotExecuted" and trx.interrupted:
            outcome, phase = "unknown", None
            observation = "VSTest reported NotExecuted during an interrupted run; the test's disposition is unknown."
            timing = (None, None)
        elif status in {"NotExecuted", "Skipped"}:
            outcome, phase = "skipped", None
        elif status == "Passed" and trx.interrupted:
            outcome, phase = "passed", None
        else:
            raise RecordError(f"{method}: xUnit reported {status} without a matching BDDfy event")

    source_id = result.get("executionId") if result is not None else None
    if source_id is None and trx.run_id and is_unfinished:
        source_id = f"sequence:{trx.run_id}:{name}"
    if not source_id or not recorded_at:
        raise RecordError(f"{method}: VSTest has no execution identity or report timestamp")
    return make_record(
        args, source_id, recorded_at, mapping["title"], [], [], outcome, phase, observation,
        status, "xUnit (VSTest TRX)", timing=timing,
    )


def read_events(directory, hard_stop):
    completed = {}
    for path in sorted(directory.glob("*.json")):
        event = load(path)
        event_id = event["event_id"]
        if event_id in completed:
            raise RecordError(f"{path}: duplicate BDDfy event ID")
        if event["status"] == "Started":
            raise RecordError(f"{path}: expected a BDDfy completion event")
        completed[event_id] = event
        yield path, event, False

    if not hard_stop:
        return
    for path in sorted((directory / "starts").glob("*.json")):
        event = load(path)
        if event["status"] != "Started":
            raise RecordError(f"{path}: expected a BDDfy start event")
        completion = completed.get(event["event_id"])
        if completion is None:
            yield path, event, True
        elif any(event.get(key) != completion.get(key)
                 for key in ("capture_version", "test_class", "title", "parameterized", "case_id")):
            raise RecordError(f"{path}: start and completion identify different BDDfy scenarios")


def collect_records(args):
    mappings = load_manifest(args.manifest)
    trx = read_trx(args.trx, args.sequence) if args.trx else None
    records = {}
    observed_methods = {}
    seen_cases = set()
    mapped_classes = {test_class for test_class, _ in mappings}
    for path, event, unfinished in read_events(args.events, args.hard_stop):
        if event["capture_version"] != 1 or type(event["parameterized"]) is not bool:
            raise RecordError(f"{path}: expected a v1 BDDfy event with known parameterization")
        title = event["title"]
        scenario = event["test_class"], title
        mapping = mappings.get(scenario)
        if mapping is None and event["test_class"] in mapped_classes:
            raise RecordError(f"{path}: review the manifest mapping for scenario {title!r}")
        case_id = event.get("case_id")
        if event["parameterized"]:
            if not isinstance(case_id, str) or not CASE_ID.fullmatch(case_id):
                raise RecordError(f"{path}: a parameterized event needs a stable howevaCaseId")
            case_key = scenario, case_id
            if case_key in seen_cases:
                raise RecordError(f"{path}: repeated case {case_id!r} for {title!r} in the same attempt")
            seen_cases.add(case_key)
        elif case_id is not None:
            raise RecordError(f"{path}: a non-parameterized event cannot have a case ID")
        steps, results, outcome, phase, observation = event_narrative(event, unfinished)
        if mapping:
            method = mapping["test_class"], mapping["test_method"]
            outcomes = observed_methods.setdefault(method, {})
            if case_id in outcomes or (outcomes and (None in outcomes or case_id is None)):
                raise RecordError(f"{path}: repeated or mixed scenario capture for {title!r}")
            outcomes[case_id] = outcome
        record = make_record(
            args, event["event_id"], event["captured_at"], title, steps, results, outcome, phase,
            observation, event["status"], "TestStack.BDDfy", args.bddfy_version, mapping, event.get("story"),
            timing=(event["captured_at"], None) if unfinished else (None, None),
            case_id=case_id,
        )
        record_id = record["record_id"]
        if record_id in records:
            raise RecordError(f"{path}: duplicate BDDfy event ID")
        records[record_id] = record

    for mapping in mappings.values():
        method = mapping["test_class"], mapping["test_method"]
        results = trx.results.get(method, []) if trx else []
        if len(results) > 1:
            raise RecordError(f"{method}: multiple xUnit results in the same attempt")
        if method in observed_methods:
            outcomes = observed_methods[method]
            outer_status = results[0].get("outcome") if results else None
            method_interrupted = args.hard_stop or (
                trx and trx.interrupted and outer_status not in {"Passed", "Failed"}
            )
            expected_cases = mapping.get("case_ids")
            if expected_cases is not None:
                cases = set(expected_cases)
                missing_cases = cases.difference(outcomes)
                if outcomes.keys() - cases or (missing_cases and not method_interrupted):
                    raise RecordError(f"{method}: captured case IDs do not match the manifest")
            if trx and not method_interrupted:
                if not results:
                    raise RecordError(f"{method}: expected one matching xUnit result")
                statuses = set(outcomes.values())
                expected = None
                if statuses & {"failed", "blocked"}:
                    expected = "Failed"
                elif statuses == {"passed"}:
                    expected = "Passed"
                if expected is not None and outer_status != expected:
                    raise RecordError(f"{method}: BDDfy and xUnit outcomes disagree")
        if trx is None:
            continue
        record = outer_record(args, trx, mapping, method, results[0] if results else None,
                              method in observed_methods)
        if record is None:
            continue
        if record["record_id"] in records:
            raise RecordError(f"{method}: duplicate TRX execution ID")
        records[record["record_id"]] = record

    if not records:
        raise RecordError("No BDDfy events or mapped xUnit results were found")
    return records


def import_records(args):
    if args.hard_stop and (args.trx or args.sequence):
        raise RecordError("Hard-stop recovery uses BDDfy event files without TRX or a Blame sequence")
    if args.sequence and not args.trx:
        raise RecordError("The TRX run is required to verify the Blame sequence attachment")
    if args.trx and not args.manifest:
        raise RecordError("A scenario manifest is required to reconcile TRX")
    try:
        records = collect_records(args)
    except (KeyError, TypeError, AttributeError) as error:
        raise RecordError(f"Malformed BDDfy event, manifest or TRX data: {error}") from error
    args.output_dir.mkdir(parents=True, exist_ok=True)
    created = 0
    for record_id, record in records.items():
        path = args.output_dir / f"{record_id}.json"
        try:
            write_new_record(path, record)
        except FileExistsError:
            if load(path) != record:
                raise RecordError(f"{path}: existing record differs from the imported observation")
        else:
            created += 1
    return created, len(records)
