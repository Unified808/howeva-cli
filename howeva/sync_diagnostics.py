"""Capture structural findings from the LignumVitest CLI pilot."""

import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from . import __version__
from .records import RecordError, validate_record, write_new_record

TOOL_VERSION = "1.0.12-beta"
VALIDATION_MESSAGES = {
    "Generated C# differs from committed file.": "specification_drift",
    "Generated Markdown differs from committed file (strict mode).": "specification_drift",
    "Generated scenario structure differs from committed spec.": "specification_drift",
    "Steps file is missing for split-steps validation.": "missing_steps_file",
}
AUDIT_ROW = re.compile(
    r"  (?P<step>.+?) {2,}(?P<method>\S+) {2,}(?P<status>implemented|stub|missing)"
    r" {2,}(?P<files>.+?) {2,}(?P<specs>.+)"
)
AUDIT_SUMMARY = re.compile(r"Summary: (\d+) unique step\(s\) — (\d+) implemented, (\d+) stub, (\d+) missing")


def add_arguments(commands):
    sync = commands.add_parser("check-lignumvitest-sync", help="capture findings from a LignumVitest sync check")
    sync.add_argument("--cli", type=Path, required=True, help=f"LignumVitest {TOOL_VERSION} executable or DLL")
    sync.add_argument("--output-dir", type=Path, required=True)
    checks = sync.add_subparsers(dest="check", required=True)
    validate = checks.add_parser("validate")
    validate.add_argument("--from-md", type=Path)
    validate.add_argument("--to-cs", type=Path)
    validate.add_argument("--from-cs", type=Path)
    validate.add_argument("--to-md", type=Path)
    for flag in ("namespace", "class-access", "env-prefix"):
        validate.add_argument("--" + flag)
    for flag in ("split-steps", "strict", "with-skippable"):
        validate.add_argument("--" + flag, action="store_true")
    audit = checks.add_parser("steps-audit")
    audit.add_argument("specs", nargs="+", type=Path)
    for check in (validate, audit):
        check.add_argument("--steps-file", type=Path, required=check is audit)
        check.add_argument("--steps-base-class")
        check.add_argument("--steps-file-glob")


def invocation(args):
    command = [args.check]
    if args.check == "validate":
        if args.from_md and args.to_cs and not (args.from_cs or args.to_md):
            markdown, csharp = args.from_md, args.to_cs
            command += ["--from-md", str(markdown), "--to-cs", str(csharp)]
        elif args.from_cs and args.to_md and not (args.from_md or args.to_cs):
            markdown, csharp = args.to_md, args.from_cs
            command += ["--from-cs", str(csharp), "--to-md", str(markdown)]
        else:
            raise RecordError("Use either --from-md with --to-cs or --from-cs with --to-md")
        if args.from_md and args.split_steps and not csharp.stem.lower().endswith(".generated"):
            csharp = csharp.with_name(csharp.stem + ".generated.cs")
        inputs = {"markdown": [markdown], "csharp": [csharp]}
        if args.from_md and args.split_steps and not args.steps_file:
            steps = csharp.with_name(csharp.stem[:-len(".generated")] + ".steps.cs")
            inputs["csharp"].append(steps)
        for flag in ("namespace", "class_access", "env_prefix", "split_steps", "strict", "with_skippable"):
            value = getattr(args, flag)
            if value:
                command.append("--" + flag.replace("_", "-"))
                if value is not True:
                    command.append(value)
    else:
        command += [str(path) for path in args.specs]
        inputs = {"markdown": args.specs, "csharp": []}

    for flag in ("steps_file", "steps_base_class", "steps_file_glob"):
        value = getattr(args, flag)
        if value:
            command.extend(["--" + flag.replace("_", "-"), str(value)])
    if args.steps_file:
        inputs["csharp"].append(args.steps_file)
    return command, inputs


def source_revisions(inputs):
    sources = []
    for role, paths in inputs.items():
        for path in dict.fromkeys(paths):
            try:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except FileNotFoundError:
                revision = None
            else:
                revision = "sha256:" + digest
            sources.append({"role": role, "path": str(path), "revision": revision})
    return sources


def parse_validate(stdout, exit_code):
    prefix = "[LignumVitest] "
    for line in stdout.splitlines():
        if not line.startswith(prefix):
            continue
        message = line.removeprefix(prefix)
        finding = VALIDATION_MESSAGES.get(message)
        if message.startswith("Missing step implementation: "):
            finding = "missing_step"
        if finding and exit_code == 1:
            return [(finding, message, None)]
    if exit_code == 0 and not stdout.strip():
        return []
    raise RecordError("LignumVitest validate did not produce a recognized sync result")


def parse_audit(stdout, exit_code):
    if "[LignumVitest] Steps audit (read-only)" not in stdout.splitlines():
        raise RecordError("LignumVitest steps-audit did not produce a recognized audit")
    rows = []
    summary = None
    for line in stdout.splitlines():
        row = AUDIT_ROW.fullmatch(line)
        if row:
            rows.append(row.groupdict())
        if match := AUDIT_SUMMARY.fullmatch(line):
            summary = tuple(map(int, match.groups()))
    counts = Counter(row["status"] for row in rows)
    if summary != (len(rows), counts["implemented"], counts["stub"], counts["missing"]):
        raise RecordError("LignumVitest steps-audit rows and summary disagree")
    if exit_code != int(counts["missing"] > 0):
        raise RecordError("LignumVitest steps-audit exit status and findings disagree")
    return [
        (
            "missing_step" if row["status"] == "missing" else "step_stub",
            f"{row['method']} is {row['status']} for {row['step'].strip()} ({row['specs']}).",
            row["method"],
        )
        for row in rows if row["status"] != "implemented"
    ]


def make_report(check, exit_code, sources, evidence, captured_at, finding):
    kind, message, method = finding
    diagnostic = {
        "classification": "synchronization_tooling_issue",
        "tool": "LignumVitest",
        "tool_version": TOOL_VERSION,
        "check": check,
        "finding": kind,
        "exit_code": exit_code,
        "inputs": sources,
    }
    if method is not None:
        diagnostic["method"] = method
    record = {
        "schema_version": "1.0",
        "record_id": str(uuid4()),
        "created_at": captured_at,
        "producer": {"name": "Howeva/LignumVitest sync", "version": __version__, "adapter_version": "0.1.0"},
        "origin": "automated",
        "narrative": {
            "summary": f"LignumVitest {check}: {kind.replace('_', ' ')}",
            "observation": message,
            "steps": [],
            "completeness": "incomplete",
            "expectation_authority": "unknown",
        },
        "diagnostic": diagnostic,
        "application": {"build": None, "environment": None},
        "evidence": evidence,
    }
    validate_record(record)
    return record


def check_sync(args):
    command, inputs = invocation(args)
    sources = source_revisions(inputs)
    cli = args.cli.resolve(strict=True)
    executable = ["dotnet", str(cli)] if cli.suffix.lower() == ".dll" else [str(cli)]
    try:
        result = subprocess.run([*executable, *command], stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    except subprocess.TimeoutExpired as error:
        raise RecordError("LignumVitest did not finish within 120 seconds") from error
    captured_at = datetime.now(timezone.utc).isoformat()
    capture = args.output_dir / str(uuid4())
    capture.mkdir(parents=True)
    evidence = []
    for name, data in (("stdout.log", result.stdout), ("stderr.log", result.stderr)):
        (capture / name).write_bytes(data)
        if data:
            evidence.append({
                "reference": (capture / name).resolve().as_uri(),
                "media_type": "text/plain",
                "captured_at": captured_at,
                "access": "Local capture",
                "retention": None,
                "redaction_status": "raw",
            })
    stdout = result.stdout.decode("utf-8", errors="replace")
    stderr = result.stderr.decode("utf-8", errors="replace")
    print(stdout, end="")
    print(stderr, end="", file=sys.stderr)
    (capture / "check.json").write_text(json.dumps({
        "check": args.check, "exit_code": result.returncode, "tool_version": TOOL_VERSION,
        "captured_at": captured_at,
    }, indent=2) + "\n", encoding="utf-8")
    if source_revisions(inputs) != sources:
        raise RecordError(f"LignumVitest inputs changed during capture. Logs: {capture}")
    try:
        parser = parse_validate if args.check == "validate" else parse_audit
        findings = parser(stdout, result.returncode)
    except RecordError as error:
        raise RecordError(f"{error}. Logs: {capture}") from error
    reports = capture / "reports"
    reports.mkdir()
    for finding in findings:
        record = make_report(args.check, result.returncode, sources, evidence, captured_at, finding)
        write_new_record(reports / f"{record['record_id']}.json", record)
    print(f"Saved {len(findings)} synchronization findings to {capture}")
    return result.returncode
