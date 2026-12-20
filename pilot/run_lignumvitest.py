"""Run and verify the live LignumVitest pilot after building the test project."""

import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "pilot/LignumVitest/Pilot.csproj"
MANIFEST = PROJECT.with_name("scenarios.json")
EXAMPLE_TITLE = "Discount applies to an example basket"
EXPECTED = {
    ("A valid discount is reflected", None): ("passed", None, ["passed", "passed", "passed"]),
    ("A stale total fails the assertion", None): ("failed", "assertion", ["passed", "passed", "failed"]),
    ("Unavailable setup blocks checkout", None): ("blocked", "setup", ["failed", "not_run", "not_run"]),
    ("Checkout against an external service", None): ("skipped", None, []),
    ("Checkout with a fixture", None): ("blocked", "fixture", []),
    (EXAMPLE_TITLE, "standard"): ("passed", None, ["passed", "passed", "passed"]),
    (EXAMPLE_TITLE, "stale-expectation"): ("failed", "assertion", ["passed", "passed", "failed"]),
}


def run(*args, **kwargs):
    return subprocess.run(args, cwd=ROOT, text=True, **kwargs)


def cli(*args):
    return run(sys.executable, "-m", "howeva", *args, check=True, capture_output=True).stdout


def verify_run(directory, emojis, attempt):
    directory.mkdir(parents=True)
    events = directory / "events"
    trx = directory / "tests.trx"
    reports = directory / "reports"
    test = run(
        "dotnet", "test", PROJECT, "--no-build", "--no-restore",
        "--filter", "HowevaPilot!=Interruption&HowevaPilot!=HardStop",
        "--results-directory", directory,
        "--logger", "trx;LogFileName=tests.trx",
        "--logger", "console;verbosity=normal",
        env={
            **os.environ,
            "HOWEVA_BDDFY_EVENTS": str(events),
            "LIGNUMVITEST_EMOJIS": emojis,
            "HOWEVA_PILOT_REVERSE_EXAMPLES": "1" if attempt == 2 else "0",
        },
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120,
    )
    console = directory / "console.log"
    console.write_text(test.stdout, encoding="utf-8")
    if test.returncode != 1 or not trx.is_file():
        raise ValueError(f"Expected intentional test failures with TRX results. See {console}")
    console_scenario = "🎬 Scenario:" if emojis == "1" else "Scenario:"
    if console_scenario not in test.stdout or (emojis == "0" and "🎬 Scenario:" in test.stdout):
        raise ValueError(f"Expected LignumVitest console mode {emojis}. See {console}")

    arguments = (
        "import-lignumvitest", events, "--trx", trx, "--manifest", MANIFEST,
        "--run-id", directory.parent.name, "--attempt", str(attempt),
        "--output-dir", reports, "--bddfy-version", "8.0.11", "--environment", "Local",
    )
    print(cli(*arguments), end="")
    paths = sorted(reports.glob("*.json"))
    event_paths = list(events.glob("*.json"))
    if len(paths) != len(EXPECTED) or len(event_paths) != 5:
        raise ValueError(f"Unexpected report or BDDfy event count in {directory}")
    event_rows = [json.loads(path.read_bytes()) for path in event_paths]
    example_rows = sorted(
        (event for event in event_rows if event["parameterized"]),
        key=lambda event: datetime.fromisoformat(event["captured_at"]),
    )
    expected_order = ["standard", "stale-expectation"]
    if attempt == 2:
        expected_order.reverse()
    if [event["case_id"] for event in example_rows] != expected_order:
        raise ValueError(f"Unexpected BDDfy example execution order in {directory}")
    actual = {}
    identities = set()
    for path in paths:
        cli("validate", path)
        record = json.loads(path.read_bytes())
        execution = record["execution"]
        title = record["narrative"]["summary"]
        statuses = [step["status"] for step in execution["steps"]]
        case = record.get("case")
        actual[title, case["case_id"] if case else None] = execution["outcome"], execution["failure_phase"], statuses
        if case and (execution["parameterized"] is not True or case["redacted_inputs"] != {}):
            raise ValueError(f"{path}: expected a case ID with example inputs withheld")
        identities.add(execution["execution_id"])
        if execution["attempt"] != attempt:
            raise ValueError(f"{path}: wrong attempt")
        if statuses and ("specification" not in record or execution["runner"] != "TestStack.BDDfy"):
            raise ValueError(f"{path}: expected BDDfy runner and specification provenance")
        path.with_suffix(".md").write_text(cli("render", path, "--format", "markdown"), encoding="utf-8")
    if actual != EXPECTED:
        raise ValueError(f"Unexpected results in {directory}: {actual}")
    if "saved 0 new records" not in cli(*arguments):
        raise ValueError(f"Importing the same execution again created a new record in {directory}")
    if attempt == 1:
        verify_incomplete_capture(event_rows, arguments)
    return identities


def verify_incomplete_capture(events, import_arguments):
    # Losing the passing example leaves the aggregate xUnit failure intact.
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        for event in events:
            if event.get("case_id") != "standard":
                (directory / f"{event['event_id']}.json").write_text(json.dumps(event), encoding="utf-8")
        arguments = list(import_arguments)
        arguments[1] = directory
        arguments[arguments.index("--output-dir") + 1] = directory / "reports"
        result = run(sys.executable, "-m", "howeva", *arguments, capture_output=True)
        if result.returncode != 1 or "captured case IDs do not match the manifest" not in result.stderr:
            raise ValueError("Expected rejection when a captured example row is missing")


def verify_interrupted_run(directory):
    directory.mkdir(parents=True)
    events = directory / "events"
    trx = directory / "tests.trx"
    reports = directory / "reports"
    marker = directory / "waiting-step.txt"
    test = run(
        "dotnet", "test", PROJECT, "--no-build", "--no-restore",
        "--filter", "HowevaPilot=Interruption",
        "--blame-hang", "--blame-hang-timeout", "5s", "--blame-hang-dump-type", "none",
        "--results-directory", directory, "--logger", "trx;LogFileName=tests.trx",
        "--logger", "console;verbosity=normal",
        env={**os.environ, "HOWEVA_BDDFY_EVENTS": str(events), "HOWEVA_PILOT_WAITING_MARKER": str(marker)},
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=45,
    )
    console = directory / "console.log"
    console.write_text(test.stdout, encoding="utf-8")
    attachments = list(directory.glob("*/Sequence_*.xml"))
    if test.returncode != 1 or not trx.is_file() or len(attachments) != 1 or not marker.is_file():
        raise ValueError(f"Expected VSTest to interrupt the active BDDfy step. See {console}")
    sequence = attachments[0]
    arguments = (
        "import-lignumvitest", events, "--trx", trx, "--sequence", sequence, "--manifest", MANIFEST,
        "--run-id", f"{directory.parent.name}-interrupted", "--output-dir", reports,
        "--bddfy-version", "8.0.11", "--environment", "Local",
    )
    print(cli(*arguments), end="")
    actual = {}
    for path in sorted(reports.glob("*.json")):
        cli("validate", path)
        record = json.loads(path.read_bytes())
        execution = record["execution"]
        title = record["narrative"]["summary"]
        actual[title] = (execution["outcome"], [step["status"] for step in execution["steps"]])
        if execution["outcome"] == "aborted" and execution["finished_at"] is not None:
            raise ValueError(f"{path}: the unfinished checkout has a completion time")
        path.with_suffix(".md").write_text(cli("render", path, "--format", "markdown"), encoding="utf-8")
    if actual != {
        "Checkout completed before interruption": ("passed", ["passed", "passed", "passed"]),
        "Checkout interrupted while waiting": ("aborted", []),
    } or len(list(reports.glob("*.json"))) != 2:
        raise ValueError(f"Unexpected interrupted-run results in {directory}: {actual}")
    if "saved 0 new records" not in cli(*arguments):
        raise ValueError("Re-importing the interrupted run created a new record")
    verify_ambiguous_not_executed(arguments)


def verify_ambiguous_not_executed(import_arguments):
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        arguments = list(import_arguments)
        trx_index = arguments.index("--trx") + 1
        original = ElementTree.parse(arguments[trx_index])
        results = original.find("./{*}Results")
        definitions = original.find("./{*}TestDefinitions")
        sample_result = results.find("./{*}UnitTestResult")
        sample_definition = definitions.find("./{*}UnitTest")
        result = ElementTree.SubElement(results, sample_result.tag, {
            "testId": "waiting-test", "executionId": "waiting-execution", "outcome": "NotExecuted",
        })
        definition = ElementTree.SubElement(definitions, sample_definition.tag, {"id": result.get("testId")})
        ElementTree.SubElement(definition, sample_definition.find("./{*}TestMethod").tag, {
            "adapterTypeName": "executor://xunit/VsTestRunner2/netcoreapp",
            "className": "Howeva.Pilot.InterruptedRunTests", "name": "WaitsForCheckoutService",
        })
        arguments[trx_index] = directory / "tests.trx"
        original.write(arguments[trx_index], encoding="utf-8")
        output_index = arguments.index("--output-dir") + 1
        with_sequence = directory / "with-sequence"
        arguments[output_index] = with_sequence
        cli(*arguments)
        statuses = {json.loads(path.read_bytes())["execution"]["outcome"] for path in with_sequence.glob("*.json")}
        if statuses != {"passed", "aborted"}:
            raise ValueError(f"Expected the sequence to identify the aborted test, found {statuses}")

        sequence_index = arguments.index("--sequence")
        del arguments[sequence_index:sequence_index + 2]
        reports = directory / "reports"
        arguments[arguments.index("--output-dir") + 1] = reports
        cli(*arguments)
        statuses = {json.loads(path.read_bytes())["execution"]["outcome"] for path in reports.glob("*.json")}
        if statuses != {"passed", "unknown"}:
            raise ValueError(f"Expected ambiguous NotExecuted to stay unknown, found {statuses}")


def verify_hard_stop(directory):
    directory.mkdir(parents=True)
    events = directory / "events"
    reports = directory / "reports"
    marker = directory / "active-worker.pid"
    console = directory / "console.log"
    with console.open("w", encoding="utf-8") as log, subprocess.Popen(
        ("dotnet", "test", PROJECT, "--no-build", "--no-restore", "--filter", "HowevaPilot=HardStop",
         "--results-directory", directory, "--logger", "trx;LogFileName=tests.trx"),
        cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        env={**os.environ, "HOWEVA_BDDFY_EVENTS": str(events), "HOWEVA_PILOT_HARD_STOP_MARKER": str(marker)},
    ) as test:
        try:
            deadline = time.monotonic() + 20
            while test.poll() is None and time.monotonic() < deadline:
                if marker.exists():
                    worker = marker.read_text().strip()
                    if worker.isdecimal() and os.getpgid(int(worker)) == test.pid:
                        break
                time.sleep(0.05)
            else:
                raise ValueError(f"The BDDfy test host did not reach its waiting step. See {console}")
        finally:
            if test.poll() is None:
                os.killpg(test.pid, signal.SIGKILL)
        if test.wait(timeout=10) != -signal.SIGKILL or list(directory.rglob("*.trx")):
            raise ValueError(f"Expected an actual hard stop without a TRX file. See {console}")

    arguments = (
        "import-lignumvitest", events, "--hard-stop", "--manifest", MANIFEST,
        "--run-id", f"{directory.parent.name}-hard-stop", "--output-dir", reports,
        "--bddfy-version", "8.0.11", "--environment", "Local",
    )
    print(cli(*arguments), end="")
    starts = {json.loads(path.read_bytes())["case_id"] for path in (events / "starts").glob("*.json")}
    paths = sorted(reports.glob("*.json"))
    actual = {}
    for path in paths:
        cli("validate", path)
        record = json.loads(path.read_bytes())
        execution = record["execution"]
        actual[record["case"]["case_id"]] = execution["outcome"], [step["status"] for step in execution["steps"]]
        if execution["outcome"] == "aborted" and (
            not execution["started_at"] or execution["finished_at"] or not record["narrative"]["steps"]
        ):
            raise ValueError(f"{path}: expected observed start and intended steps without a completion time")
        path.with_suffix(".md").write_text(cli("render", path, "--format", "markdown"), encoding="utf-8")
    if len(paths) != 2 or starts != {"completed", "active"} or actual != {
        "completed": ("passed", ["passed", "passed", "passed"]),
        "active": ("aborted", []),
    }:
        raise ValueError(f"Unexpected hard-stop observations in {directory}: {actual}, starts={starts}")
    if "saved 0 new records" not in cli(*arguments):
        raise ValueError("Re-importing the hard stop created a new record")


def main():
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = ROOT / "artifacts" / "lignumvitest-pilot" / f"{stamp}-{uuid4().hex[:8]}"
    try:
        first = verify_run(output / "emoji-on", "1", 1)
        second = verify_run(output / "emoji-off", "0", 2)
        if first & second:
            raise ValueError("Execution identities overlap across attempts")
        verify_interrupted_run(output / "interrupted")
        verify_hard_stop(output / "hard-stop")
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        print(f"Pilot failed: {error}", file=sys.stderr)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            print(error.stderr, file=sys.stderr)
        return 1
    print(f"Verified eighteen reports across completed, interrupted and hard-stopped runs. Artifacts: {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
