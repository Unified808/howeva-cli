import argparse
import getpass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from uuid import uuid4

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from howeva.boards import BoardsClient, authorization, organization_url
from howeva.records import RecordError, validate_record

def connect(organization, project, prompt):
    env = dict(os.environ)
    if prompt:
        if not sys.stdin.isatty():
            raise ValueError("Run this script in Terminal for the hidden PAT prompt.")
        pat = getpass.getpass("Azure DevOps PAT (hidden): ").strip()
        if not pat:
            raise ValueError("A PAT is required.")
        os.environ.pop("HOWEVA_AZURE_DEVOPS_TOKEN", None)
        os.environ["HOWEVA_AZURE_DEVOPS_PAT"] = pat
        env.pop("HOWEVA_AZURE_DEVOPS_TOKEN", None)
        env["HOWEVA_AZURE_DEVOPS_PAT"] = pat

    if os.environ.get("HOWEVA_AZURE_DEVOPS_TOKEN") or os.environ.get("HOWEVA_AZURE_DEVOPS_PAT"):
        client = BoardsClient(organization, authorization())
        return client, client.resolve_project(project), env

    raise ValueError("Set HOWEVA_AZURE_DEVOPS_TOKEN or HOWEVA_AZURE_DEVOPS_PAT, or use --prompt-pat.")


def run(args):
    organization = organization_url(args.organization)
    project = args.project
    folder = args.output.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    report = folder / "report.json"
    if not report.exists():
        record = json.loads((root / "examples/blocked-observation.json").read_text())
        record["record_id"] = str(uuid4())
        record["created_at"] = datetime.now(timezone.utc).isoformat()
        record["narrative"]["summary"] = "Howeva Azure Boards deduplication check (synthetic)"
        validate_record(record)
        with report.open("x", encoding="utf-8") as file:
            json.dump(record, file, indent=2)
    client, (project_id, canonical_name), env = connect(organization, project, args.prompt_pat)
    label = "howeva-" + json.loads(report.read_text())["record_id"]
    command = [
        sys.executable, "-m", "howeva", "publish-boards", str(report),
        "--organization", organization, "--project", project, "--state", str(args.state.resolve()),
    ]
    results = []
    for _ in range(2):
        result = subprocess.run(command, cwd=root, env=env, text=True, capture_output=True, timeout=90)
        if result.returncode:
            raise ValueError(result.stderr.strip() or f"Publisher exited {result.returncode}")
        status, item, url = result.stdout.strip().split()
        print(result.stdout, end="", flush=True)
        results.append({"status": status, "work_item_id": item, "url": url})
        (folder / "attempts.json").write_text(json.dumps(results, indent=2) + "\n")
    item = results[0]["work_item_id"]
    if not re.fullmatch(r"[1-9][0-9]*", item) or results[1]["work_item_id"] != item or results[1]["status"] != "Existing":
        raise ValueError("The publications did not resolve to a single work item ID.")

    for wait in (0, 2, 4, 8, 12):
        if wait:
            time.sleep(wait)
        found = client.find_work_item(project_id, canonical_name, label)
        if found == item:
            break
        if found is not None:
            raise ValueError(f"The tag lookup returned a different work item ({found}).")
    else:
        raise ValueError("Boards search has not confirmed the work item yet. Rerun with the same report and ledger.")
    proof = {
        "organization": organization, "project": canonical_name, "project_id": project_id,
        "tag": label, "attempts": results, "boards_matches": [found],
    }
    (folder / "verified.json").write_text(json.dumps(proof, indent=2) + "\n")
    print(f"Verified: exactly one work item matches the report tag ({item}).", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--organization", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--state", type=Path, default=Path(".howeva/boards.sqlite3"))
    parser.add_argument("--output", type=Path, default=Path("artifacts/boards-verification"))
    parser.add_argument("--prompt-pat", action="store_true")
    try:
        run(parser.parse_args())
    except (RecordError, ValueError, OSError, EOFError, subprocess.SubprocessError) as error:
        print(f"Verification stopped: {error}", file=sys.stderr)
        sys.exit(1)
