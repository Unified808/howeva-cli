"""Command-line capture, validation and rendering."""

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .boards import publish_report as publish_boards_report
from .jira import publish_report
from .lignumvitest import import_records
from .records import create_manual_record, read_json, validate_record, write_new_record
from .render import render_markdown, render_text
from .sync_diagnostics import add_arguments as add_sync_arguments, check_sync

MANUAL_TEMPLATE = {
    "narrative": {
        "summary": "",
        "steps": [],
        "observation": "",
        "expectation_authority": "unknown",
    },
    "application": {"build": None, "environment": None},
    "evidence": [],
}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="howeva", description="Capture and render Howeva observations.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("template", help="print a blank manual report draft")

    create = commands.add_parser("create", help="validate a manual draft and save a new record")
    create.add_argument("input", help="draft JSON file, or - for standard input")
    create.add_argument("--output", "-o", type=Path, required=True, help="new observation JSON file")

    validate = commands.add_parser("validate", help="validate an observation record")
    validate.add_argument("input", help="observation JSON file, or - for standard input")

    render = commands.add_parser("render", help="validate and display an observation")
    render.add_argument("input", help="observation JSON file, or - for standard input")
    render.add_argument("--format", choices=("text", "markdown"), default="text")
    render.add_argument("--heading", choices=("Issue", "Bug", "Problem"), default="Issue")
    lignum = commands.add_parser("import-lignumvitest", help="save reports from live BDDfy events")
    lignum.add_argument("events", type=Path, help="directory of captured BDDfy JSON events")
    lignum.add_argument("--output-dir", type=Path, required=True)
    lignum.add_argument("--run-id", required=True)
    lignum.add_argument("--attempt", type=int, default=1)
    lignum.add_argument("--manifest", type=Path, help="scenario and xUnit method mappings")
    lignum.add_argument("--trx", type=Path, help="xUnit TRX results for mapped tests")
    lignum.add_argument("--sequence", type=Path, help="VSTest Blame sequence attachment from the same TRX run")
    lignum.add_argument("--hard-stop", action="store_true", help="recover durable starts after the test host has stopped without TRX")
    lignum.add_argument("--bddfy-version", help="BDDfy package version, if known")
    lignum.add_argument("--build", help="application build, if known")
    lignum.add_argument("--environment", help="test environment, if known")
    add_sync_arguments(commands)
    jira = commands.add_parser("publish-jira", help="publish a validated observation to Jira Cloud")
    jira.add_argument("input", help="observation JSON file, or - for standard input")
    jira.add_argument("--site", required=True, help="Jira Cloud site URL")
    jira.add_argument("--project", required=True, help="Jira project key")
    jira.add_argument("--issue-type", default="Task", help="Jira issue type name or ID")
    jira.add_argument("--state", type=Path, default=Path(".howeva/jira.sqlite3"), help="durable publication ledger")
    jira.add_argument("--dry-run", action="store_true", help="print Jira fields without contacting Jira")
    boards = commands.add_parser("publish-boards", help="publish a validated observation to Azure DevOps Boards")
    boards.add_argument("input", help="observation JSON file, or - for standard input")
    boards.add_argument("--organization", required=True, help="Azure DevOps organization URL")
    boards.add_argument("--project", required=True, help="Azure DevOps project name or ID")
    boards.add_argument("--work-item-type", default="Task", help="Azure Boards work item type")
    boards.add_argument("--state", type=Path, default=Path(".howeva/boards.sqlite3"), help="publication ledger")
    boards.add_argument("--dry-run", action="store_true", help="print the patch without contacting Azure DevOps")
    for tracker in (jira, boards):
        correlation = tracker.add_mutually_exclusive_group()
        correlation.add_argument("--failure-key", help="count this report against an explicitly identified failure")
        correlation.add_argument("--auto-correlate", action="store_true", help="group matching structured failures")
        correlation.add_argument("--verify-against", type=Path, metavar="FAILED_REPORT",
                                 help="attach a matching pass to the previously published failure")
    args = parser.parse_args(argv)

    try:
        if args.command == "template":
            print(json.dumps(MANUAL_TEMPLATE, indent=2))
            return 0
        if args.command == "import-lignumvitest":
            created, total = import_records(args)
            print(f"Validated {total} observations and saved {created} new records to {args.output_dir}")
            return 0
        if args.command == "check-lignumvitest-sync":
            return check_sync(args)
        if args.input == "-":
            data = read_json(sys.stdin)
        else:
            with Path(args.input).open(encoding="utf-8") as stream:
                data = read_json(stream)
        if args.command == "create":
            record = create_manual_record(data)
            write_new_record(args.output, record)
            print(f"Saved {args.output}")
        elif args.command == "validate":
            validate_record(data)
            print(f"Valid observation {data['record_id']}")
        elif args.command == "publish-jira":
            publish_report(args, data)
        elif args.command == "publish-boards":
            publish_boards_report(args, data)
        else:
            validate_record(data)
            renderer = render_markdown if args.format == "markdown" else render_text
            print(renderer(data, args.heading), end="")
    except (OSError, ValueError) as error:
        print(f"howeva: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
