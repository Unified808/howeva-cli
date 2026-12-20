"""Exercise synchronization observations against real LignumVitest CLI checks."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "pilot/LignumVitest"
MODULE = [sys.executable, "-m", "howeva"]


def cli(cwd, *arguments, input=None):
    return subprocess.run(
        [*MODULE, *arguments], cwd=cwd, env={**os.environ, "PYTHONPATH": str(ROOT)},
        input=input, text=True, capture_output=True, timeout=130,
    )


def prepare(directory):
    directory.mkdir(parents=True)
    for path in (FIXTURES / "specs/Checkout.md", *FIXTURES.glob("CheckoutTests*.cs")):
        shutil.copyfile(path, directory / path.name)


def replace(path, original, new):
    content = path.read_text(encoding="utf-8")
    if content.count(original) != 1:
        raise ValueError(f"{path}: expected exactly one matching fixture line")
    path.write_text(content.replace(original, new), encoding="utf-8")


def check(directory, tool, name, command, exit_code, findings):
    output = directory / name
    result = cli(directory, "check-lignumvitest-sync", "--cli", tool, "--output-dir", output, *command)
    if result.returncode != exit_code:
        raise ValueError(f"{name}: expected exit {exit_code}, got {result.returncode}\n{result.stdout}{result.stderr}")
    reports = sorted(output.glob("*/reports/*.json"))
    actual = {}
    for path in reports:
        valid = cli(ROOT, "validate", path)
        if valid.returncode:
            raise ValueError(f"{path}: {valid.stderr}")
        record = json.loads(path.read_bytes())
        diagnostic = record["diagnostic"]
        if "execution" in record or record["narrative"]["steps"] or "case" in record:
            raise ValueError(f"{path}: a sync finding must not contain test execution data")
        sample = json.loads((ROOT / "examples/blocked-observation.json").read_bytes())
        combined = {**record, "execution": sample["execution"]}
        if cli(ROOT, "validate", "-", input=json.dumps(combined)).returncode != 1:
            raise ValueError(f"{path}: the schema accepted a diagnostic with a test outcome")
        if diagnostic["classification"] != "synchronization_tooling_issue" or diagnostic["exit_code"] != exit_code:
            raise ValueError(f"{path}: wrong diagnostic classification or exit code")
        for source in diagnostic["inputs"]:
            revision = "sha256:" + hashlib.sha256((directory / source["path"]).read_bytes()).hexdigest()
            if source["revision"] != revision:
                raise ValueError(f"{path}: source revision mismatch: {source['path']}")
        rendered = cli(ROOT, "render", path, "--format", "markdown")
        if rendered.returncode or "Classification: Synchronization/tooling issue" not in rendered.stdout:
            raise ValueError(f"{path}: wrong report render\n{rendered.stderr}")
        if any(label in rendered.stdout for label in ("Execution:", "Failure phase:", "Given (unknown)")):
            raise ValueError(f"{path}: sync finding rendered as a test")
        path.with_suffix(".md").write_text(rendered.stdout, encoding="utf-8")
        actual[diagnostic["finding"]] = diagnostic.get("method")
    if actual != findings or len(reports) != len(findings):
        raise ValueError(f"{name}: unexpected findings {actual}\n{result.stdout}{result.stderr}")
    print(f"{name}: tool exit {exit_code}, {len(reports)} valid reports")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cli", type=Path, required=True, help="LignumVitest.Cli 1.0.12-beta executable or DLL")
    tool = parser.parse_args().cli.resolve(strict=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    root = ROOT / "artifacts" / "lignumvitest-sync" / f"{stamp}-{uuid4().hex[:8]}"
    clean, drift, stub = (root / variant for variant in ("clean", "drift", "stub"))
    validate_md = ("validate", "--from-md", "Checkout.md", "--to-cs", "CheckoutTests.generated.cs",
                   "--namespace", "Howeva.Pilot", "--split-steps")
    validate_cs = ("validate", "--from-cs", "CheckoutTests.generated.cs", "--to-md", "Checkout.md")
    audit = ("steps-audit", "Checkout.md", "--steps-file", "CheckoutTests.steps.cs")
    try:
        for directory in (clean, drift, stub):
            prepare(directory)
        replace(drift / "Checkout.md", "When the total remains stale", "When the checkout cache expires")
        replace(stub / "CheckoutTests.steps.cs", "_total *= 0.9m;", "throw new NotImplementedException();")

        check(clean, tool, "validate", validate_md, 0, {})
        check(clean, tool, "steps-audit", audit, 0, {})
        check(drift, tool, "validate-from-md", validate_md, 1, {"specification_drift": None})
        check(drift, tool, "validate-from-cs", validate_cs, 1, {"specification_drift": None})
        check(drift, tool, "steps-audit", audit, 1, {"missing_step": "TheCheckoutCacheExpires"})
        check(stub, tool, "steps-audit", audit, 0, {"step_stub": "TheDiscountIsApplied"})
        check(clean, tool, "invalid-invocation", ("steps-audit", "Checkout.md", "--steps-file", "does-not-exist.cs"),
              1, {})
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        print(f"Sync verification failed: {error}\nArtifacts: {root}", file=sys.stderr)
        return 1
    print(f"Verified four synchronization reports and three runs without findings. Artifacts: {root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
