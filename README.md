# Howeva

Howeva captures issue observations using Given–When–Then–However (GWT-H). The local CLI saves manual reports as versioned JSON records and renders them as text or Markdown. It also validates and renders complete records supplied by automated producers.

## Install the CLI

Use Python 3.10 or newer. From a source checkout, install the CLI into a virtual environment.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/howeva --version
```

To install from the [GitHub Release](https://github.com/Unified808/howeva-cli/releases/tag/v0.1.0), download its wheel and pass the filename to `pip install` in your environment. The installed `howeva` command and `python -m howeva` have the same interface.

## Use the GitHub Action

The composite action validates one observation and writes a rendered file. Use it on Linux or macOS after checking out the calling repository and generating or downloading an observation. The `observation` input accepts a workspace-relative or absolute file path. The `format` input defaults to `markdown` and also accepts `text`. An unreadable or invalid observation fails the step. The `report` output contains the absolute filename on success.

Use these steps in a job. Include the upload step when the rendered report is appropriate for the workflow's artifact audience.

```yaml
permissions:
  contents: read

jobs:
  report:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: Unified808/howeva-cli@v0.1.0
        id: howeva
        with:
          observation: reports/observation.json
      - uses: actions/upload-artifact@v4
        with:
          name: howeva-report
          path: ${{ steps.howeva.outputs.report }}
          if-no-files-found: error
```

The report can contain narrative and evidence references from the input. Review those fields before sharing the artifact.

## Run the examples

From the repository root, use Python 3.10 or newer and a filesystem that supports hard links.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Create and inspect a partial manual report. Choose a fresh output path each time you want to save a new observation.

```sh
.venv/bin/python -m howeva create examples/partial-draft.json --output observation.json
.venv/bin/python -m howeva validate observation.json
.venv/bin/python -m howeva render observation.json --format markdown
```

Inspect the example of an automated run blocked during setup.

```sh
.venv/bin/python -m howeva render examples/blocked-observation.json
```

The narrative shows the intended action and assertion. The execution section shows that neither ran. If a producer omits a step's status, the renderer displays **Unreported**. **Not run** requires an explicit status from the producer.

## Capture a report

Generate a draft with `.venv/bin/python -m howeva template > draft.json`. Add a summary, a factual observation and any known intended steps. Select the expectation authority from `approved_specification`, `reporter_expectation`, `disputed` and `unknown`. Use JSON `null` for an unknown application build or environment. Evidence entries are references and carry their own access, retention and redaction metadata. Keep any hypothesis in the optional `narrative.hypothesis` field.

Run `create draft.json --output observation.json` through the CLI to save the record. Howeva assigns the record ID and timestamp and derives completeness from the Given, When and Then clauses and the expectation authority. An observation can be complete as a report even when the associated execution was blocked. The CLI refuses to replace an existing output path. Keep the saved JSON as the original observation.

The `render` command accepts `--format text` or `--format markdown` and `--heading Issue`, `Bug` or `Problem`. Use `-` as the input to read a draft or observation from standard input. The CLI works locally. It records evidence references as supplied and performs no publication or evidence redaction.

## Record contract

[Observation schema v1](howeva/observation-v1.schema.json) uses JSON Schema Draft 2020-12. The CLI also checks narrative order and completeness, snapshot hashes, and execution step references. [JSON Schema Draft 2020-12 specification](https://json-schema.org/draft/2020-12)

- The intended steps use Given, When and Then in order, with And and But continuing the current clause. The observation is a separate field.
- A linked specification includes its source, project, stable scenario ID, immutable revision and captured snapshot. The v1 hash is `sha256:` followed by the lowercase hex digest of the snapshot serialized using Python's `json.dumps` with `sort_keys=True`, `separators=(",", ":")`, `ensure_ascii=True` and `allow_nan=False`. Hash the snapshot alone with no trailing newline. The implementation is `howeva.records.snapshot_hash`.
- Automated records carry run and execution identities plus the attempt number. Per-step results reference the zero-based index into the intended narrative. Use an empty results array if the producer has no step-level data. A known parameterized execution needs a case ID and redacted inputs. Use `null` for unknown start or finish times and unknown parameterization.
- [The blocked run fixture](examples/blocked-observation.json) demonstrates the contract without a test runner.

## Live LignumVitest pilot

The pilot uses .NET 8, LignumVitest.Testing 1.0.12-beta and TestStack.BDDfy 8.0.11. Set up the Python environment above, then build and run from the repository root.

```sh
dotnet build pilot/LignumVitest/Pilot.csproj
.venv/bin/python pilot/run_lignumvitest.py
```

The runner executes tests generated from the checkout specification and a BDDfy example table with emojis enabled and disabled. It expects four intentional xUnit failures and one skip per completed run. It validates seven Howeva records per attempt, checks that reversing the example table preserves the case IDs, and confirms that re-importing creates zero records. A third run uses VSTest's hang timeout to verify the completed and aborted reports. A fourth sends SIGKILL to an isolated test process group on macOS or Linux and verifies recovery without TRX. JSON, Markdown and available runner artifacts are saved under `artifacts/lignumvitest-pilot/`. [Checkout specification](pilot/LignumVitest/specs/Checkout.md) · [Example table](pilot/LignumVitest/DiscountExamplesTests.cs)

To try capture in another project using the same BDDfy version, include [the capture processor](adapters/lignumvitest/HowevaBddfyCapture.cs) in the test project and call `HowevaBddfyCapture.Configure()` alongside `LignumVitestBddfy.Configure()` before any tests run. Set `HOWEVA_BDDFY_EVENTS` to a fresh directory for each run or retry. Keep the test-process exit status and import status separately in CI.

```sh
.venv/bin/python -m howeva import-lignumvitest path/to/events \
  --output-dir path/to/reports --run-id run-42 --attempt 1 --bddfy-version 8.0.11
```

Use `--manifest` to associate BDDfy class and scenario titles with stable specification IDs. Pass `--trx` with the manifest to reconcile mapped methods with xUnit results and capture constructor failures and skips that produce no BDDfy events. The importer checks the SHA-256 of any source file declared in the manifest. [Pilot manifest](pilot/LignumVitest/scenarios.json)

For a native BDDfy example table, bind a `howevaCaseId` column with a stable identifier for each row. Use letters, digits, hyphens, underscores or periods, beginning with a letter or digit. Howeva emits a record per row and leaves example inputs empty. Add `case_ids` to the manifest to verify that every declared row was captured. For a mapped method, the importer checks the aggregate xUnit result against the individual row outcomes.

Reports retain BDDfy step titles and result codes and include the exception type on failure. Timing unavailable from BDDfy stays unknown. The pilot's outer-runner reconciliation covers one xUnit result per mapped method. xUnit theories with separate test results for each data row and tracker publishing remain outside this pilot.

### Import an interrupted run

Keep the BDDfy event directory and TRX together with the VSTest Blame sequence if the runner produced one. For a hang, VSTest can collect the sequence with `--blame-hang --blame-hang-timeout 30s --blame-hang-dump-type none`.

```sh
.venv/bin/python -m howeva import-lignumvitest path/to/events \
  --manifest path/to/scenarios.json --trx path/to/tests.trx \
  --sequence path/to/Sequence_RUN.xml --output-dir path/to/reports --run-id run-43
```

Howeva retains completed BDDfy observations and reports a mapped test as **Aborted** when VSTest supplies an interrupted outcome or the attached sequence identifies the test as unfinished. A bare `NotExecuted` result during an interrupted run stays **Unknown**. Test methods absent from both artifacts have no observed disposition, and an aborted report has no invented step results or completion time.

### Recover after a hard stop without TRX

The BDDfy adapter writes a start record to `starts/` when the first step begins and a completion record with the same ID when the scenario finishes. For an example table, the preceding row's result is recorded before another row begins. Keep the entire event directory and run recovery after the test host has stopped.

```sh
.venv/bin/python -m howeva import-lignumvitest path/to/events --hard-stop \
  --manifest path/to/scenarios.json --output-dir path/to/reports --run-id run-44
```

Completed records take precedence over their matching starts. An unmatched start produces an **Aborted** report with the observed start time and intended steps. Step outcomes and completion time remain unknown. Cases that never reached a BDDfy step have no start record and produce no report. Earlier event directories can still supply their saved completions.

## LignumVitest sync diagnostics

Use `check-lignumvitest-sync` with the LignumVitest CLI 1.0.12-beta executable or DLL. Run it from the source checkout so relative paths resolve the same way they do in LignumVitest.

```sh
.venv/bin/python -m howeva check-lignumvitest-sync \
  --cli /path/to/LignumVitest.Cli.dll --output-dir artifacts/sync \
  validate --from-md Checkout.md --to-cs CheckoutTests.generated.cs --split-steps

.venv/bin/python -m howeva check-lignumvitest-sync \
  --cli /path/to/LignumVitest.Cli.dll --output-dir artifacts/sync \
  steps-audit Checkout.md --steps-file CheckoutTests.steps.cs
```

Validation also accepts `--from-cs` and `--to-md`. Findings include structural drift, missing step implementations and stubs. Each carries the check's exit code, SHA-256 revisions for the Markdown and C# inputs passed to the tool, and links to the captured logs. Howeva reports these as **Synchronization/tooling issues**. The observation schema excludes test execution data from diagnostic records.

The wrapper preserves the LignumVitest exit code for CI. A stub can produce a finding with exit code 0. A malformed invocation saves its logs and produces zero findings. To rerun the live verification, use `.venv/bin/python pilot/run_sync_diagnostics.py --cli /path/to/LignumVitest.Cli.dll`. The pilot uses isolated copies and saves its output under `artifacts/lignumvitest-sync/`.

## Publish to Jira Cloud

`publish-jira` sends the report's summary, narrative and recorded outcome to the chosen Jira project. Evidence references and attachments stay in the local report. Review the payload with `--dry-run`. The project must allow issue creation and search for the publishing account. Choose an issue type that accepts summary, description and labels without additional required fields. The default is `Task`, and `--issue-type` accepts a name or numeric ID. [Jira create issue API](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issues/#api-rest-api-3-issue-post)

Set `HOWEVA_JIRA_EMAIL` and `HOWEVA_JIRA_API_TOKEN` in your local environment or CI secret store. The pilot uses Jira Cloud basic authentication with an API token for the site URL. [Jira Cloud authentication](https://developer.atlassian.com/cloud/jira/platform/basic-auth-for-rest-apis/)

```sh
.venv/bin/python -m howeva publish-jira report.json \
  --site https://YOUR-SITE.atlassian.net --project YOURTEST \
  --issue-type Task --state .howeva/jira.sqlite3
```

Run the command twice with the same report ID, destination and ledger. The first successful publish prints `Created` and the second prints `Existing` with the same issue key. In the test project, search for the label `howeva-<record_id>` to verify the matching issue.

Keep one persistent SQLite ledger for publishers targeting the same Jira site and project. It reserves the report ID before sending the create request and records the Jira key after confirmation. If a response is lost, rerun the command to reconcile by label. Jira search can take time to show new issues, so an unresolved reservation stays pending and suppresses another create. Separate ledgers can find an indexed issue by its label. The shared ledger provides the concurrency guarantee while indexing is pending. [Jira enhanced search](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issue-search/#api-rest-api-3-search-jql-get)

## Publish to Azure DevOps Boards

`publish-boards` accepts an Azure DevOps Services organization URL, a project name or ID, and a work item type. It publishes the report summary, narrative and recorded outcome as an HTML description with a `howeva-<record_id>` tag. Evidence references and attachments stay local. The default work item type is `Task`. Use `--dry-run` to preview the JSON Patch. [Azure Boards work item API](https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/create?view=azure-devops-rest-7.1)

Set `HOWEVA_AZURE_DEVOPS_TOKEN` to a Microsoft Entra access token for Azure DevOps. If your organization uses PATs, set `HOWEVA_AZURE_DEVOPS_PAT` to an organization-scoped token with **Work Items (Read & write)** and **Project and Team (Read)**. The publishing account needs permission to view and create work items and add new tags. [Azure CLI token instructions](https://learn.microsoft.com/en-us/azure/devops/cli/entra-tokens) · [Boards permissions](https://learn.microsoft.com/en-us/azure/devops/organizations/security/set-permissions-access-work-tracking)

```sh
.venv/bin/python -m howeva publish-boards examples/blocked-observation.json \
  --organization https://dev.azure.com/YOUR-ORG --project "Howeva Test" \
  --work-item-type Task --state .howeva/boards.sqlite3
```

For a fresh test, run the same command twice with the same report and ledger. Expect `Created` followed by `Existing` with the same work item ID. In **Boards → Queries**, filter the test project by the report tag and confirm that one work item matches. The tag for the bundled sample is `howeva-355dc86b-6704-47c9-9563-4cb00ab06de4`. [Querying Azure Boards tags](https://learn.microsoft.com/en-us/azure/devops/boards/queries/add-tags-to-work-items?view=azure-devops)

Use one persistent ledger across publishers targeting the same organization and project. Howeva identifies the destination by Azure DevOps project ID. If a create response is lost, rerun the command to reconcile by exact tag. An unresolved attempt stays pending and suppresses another create.

From a fresh checkout, create a Python environment and run the live deduplication check against a sandbox project where you can create work items.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python pilot/verify_boards.py \
  --organization https://dev.azure.com/YOUR-ORG --project "Howeva Test" --prompt-pat
```

The verifier publishes one synthetic report twice, queries Boards for an exact tag match, and saves the proof in `artifacts/boards-verification/verified.json`. Reruns reuse the same report in that output directory. Use a new `--output` directory for a fresh check. Omit `--prompt-pat` if the publisher credentials are already set in your environment.

## Track repeat failures

Pass the same `--failure-key` when distinct Howeva reports belong to one failure. Use a key that describes a specific recurring failure. Howeva does not infer the key from the report title. The first publish creates an item with `howeva-occurrences-1`. Another distinct report updates that item to `howeva-occurrences-2`. A retry of either report leaves the count at two. Failed and blocked test executions can contribute occurrences.

```sh
.venv/bin/python -m howeva publish-jira first.json \
  --site https://YOUR-SITE.atlassian.net --project YOURTEST \
  --failure-key checkout:sign-in-timeout
.venv/bin/python -m howeva publish-jira second.json \
  --site https://YOUR-SITE.atlassian.net --project YOURTEST \
  --failure-key checkout:sign-in-timeout
```

The same option is available on `publish-boards`. Jira exposes the count as a label and Azure Boards exposes it as a tag. Count updates preserve other labels and tags. The existing issue or work item description keeps the original report. Keep the same persistent ledger for each destination, including when retrying an interrupted publish. A report already published individually stays associated with its individual publication.

### Automatic correlation

Use `--auto-correlate` in place of `--failure-key` on either publisher. Howeva matches failed or blocked automated reports by their linked scenario, parameterized case where applicable, environment, runner, failure phase, failing steps, selected assertion details and observation. It normalizes whitespace in failure text. Changes to the build, source revision, timestamps, worker or attempt do not split otherwise matching reports.

Automatic correlation requires a linked specification, known parameterization or a case ID, a known failure phase and at least one recorded failing step. A report with insufficient failure evidence is rejected in this mode. Use an explicit failure key when the runner's observations lack the detail needed to distinguish different causes. Keep the same ledger and correlation option for publish retries.

### Attach a passing rerun

Pass the saved failure report with `--verify-against` when publishing a matching pass. Howeva resolves that failure to its existing item using the same publication ledger. The failure report identifies the item even when the scenario has several distinct failures. The rerun must be later, cover the same linked scenario, case, environment, configuration and intended steps, and explicitly report every intended step as passed.

```sh
.venv/bin/python -m howeva publish-jira passing.json \
  --site https://YOUR-SITE.atlassian.net --project YOURTEST \
  --verify-against failed.json
```

`publish-boards` accepts the same option. Howeva adds one verification comment with the rerun ID, run, build and observed result. A retry reuses that comment. The item's workflow status and failure occurrence count stay unchanged. [Jira comments API](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issue-comments/) · [Azure Boards comments API](https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/comments/add-work-item-comment?view=azure-devops-rest-7.1)

### Record a recurrence

Publish a later matching failure with the same correlation option and ledger. Once a matching pass is recorded, the first newly published failure observed after that pass adds a recurrence comment to the existing item. Howeva increments the failure count and preserves the workflow status. Retrying that failure reuses the recurrence comment and leaves the count unchanged. Further matching failures count as additional occurrences. A new confirmed passing rerun can start another recurrence cycle.

A failure that started before the pass can still count as an occurrence. If its start time is unknown, Howeva compares the finish time or report timestamp. To start tracking recurrence from a verification comment published before this feature was added, rerun the original `--verify-against` command with the same pass and ledger. This records the lifecycle event locally and reuses the tracker comment.

### Publisher permissions, outages, and evidence

Use one durable ledger per tracker across concurrent publishers targeting the same project. A concurrent invocation can report that a create is in progress. Retry the same command with the same ledger. After a permission rejection, restore access and retry. If a create returned a service error or its response was lost, a retry searches for the exact Howeva marker and reuses the item when it is visible. If the outcome remains unknown, the reservation stays in place for operator investigation. Preserve the ledger while investigating.

Tracker payloads exclude evidence attachments and redact literal evidence references copied into narrative text, configured tracker credentials, and common patterns such as labeled secrets, auth tokens, private keys, and email addresses. The same filtering applies to dry runs and verification and recurrence comments. Tracker error response bodies are kept out of CLI diagnostics. Review the narrative and dry run for sensitive values outside those patterns before publishing to a shared project.

## Verify

```sh
.venv/bin/python -m unittest discover -s tests -v
```

The Jira and Azure Boards tests exercise their publishers through HTTP against local API test services with synthetic projects.

## Prepare a release

Set the CLI version in [howeva/__init__.py](howeva/__init__.py) and include the repository license. A pushed tag matching the version, such as `v0.1.0`, triggers the release workflow. It builds the source distribution and wheel, checks both archives, tests the installed CLI, and attaches the distributions to a draft GitHub Release. Review the draft before publishing it. The same tag selects the version of the composite action.

## License

Howeva is licensed under [Apache License 2.0](LICENSE).
