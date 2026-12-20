"""Render validated records without inferring missing results."""

import re

from .records import BASE_KEYWORDS, clauses


def label(value):
    return "Unknown" if value is None else value.replace("_", " ").capitalize()


def block(prefix, text):
    lines = text.splitlines()
    return prefix + lines[0] + "".join("\n    " + line for line in lines[1:])


def render_text(record, heading="Issue"):
    narrative = record["narrative"]
    lines = [block(f"{heading}: ", narrative["summary"])]
    diagnostic = record.get("diagnostic")
    if diagnostic:
        lines.extend([
            "Classification: Synchronization/tooling issue",
            f"Check: {diagnostic['tool']} {diagnostic['check']} (exit {diagnostic['exit_code']})",
            block("Finding: ", narrative["observation"]),
        ])
        for source in diagnostic["inputs"]:
            revision = source["revision"] or "Unavailable"
            lines.append(block(f"  {source['role']}: ", f"{source['path']} ({revision})"))
        return "\n".join(lines + evidence_lines(record)) + "\n"
    specification = record.get("specification")
    if specification:
        lines.append(block("Scenario: ", specification["snapshot"]["title"]))

    grouped = {keyword: [] for keyword in BASE_KEYWORDS}
    for keyword, step in clauses(narrative["steps"], "/narrative/steps"):
        grouped[keyword].append(block(f"  {step['keyword']} ", step["text"]))
    for keyword, steps in grouped.items():
        lines.extend(steps or [f"  {keyword} (unknown)"])

    execution = record.get("execution")
    observation_label = "Observed" if execution and execution["outcome"] == "passed" else "However"
    lines.append(block(f"  {observation_label} ", narrative["observation"]))
    lines.extend([
        "",
        f"Completeness: {label(narrative['completeness'])}",
        f"Expectation: {label(narrative['expectation_authority'])}",
        "Classification: Untriaged",
    ])

    if execution:
        lines.append(f"Execution: {label(execution['outcome'])}, attempt {execution['attempt']}")
        if execution["failure_phase"] is not None:
            lines.append(f"Failure phase: {label(execution['failure_phase'])}")
        statuses = {step["step_index"]: step["status"] for step in execution["steps"]}
        for index, step in enumerate(narrative["steps"]):
            status = label(statuses[index]) if index in statuses else "Unreported"
            lines.append(block(f"  {index + 1}. {status} — {step['keyword']} ", step["text"]))

    if specification:
        lines.append(block("Specification revision: ", specification["revision"]))
    if "case" in record:
        lines.append(block("Case: ", record["case"]["case_id"]))
    lines += [
        block("Application build: ", record["application"]["build"] or "Unknown"),
        block("Environment: ", record["application"]["environment"] or "Unknown"),
    ]
    if "hypothesis" in narrative:
        lines.append(block("Hypothesis: ", narrative["hypothesis"]))
    return "\n".join(lines + evidence_lines(record)) + "\n"


def evidence_lines(record):
    if not record["evidence"]:
        return []
    return ["Evidence:"] + [
        block(f"  - [{label(item['redaction_status'])}] ", item["reference"])
        for item in record["evidence"]
    ]


def render_markdown(record, heading="Issue"):
    text = render_text(record, heading)
    fence_length = max((len(match.group()) for match in re.finditer(r"`+", text)), default=0) + 1
    fence = "`" * max(3, fence_length)
    return f"{fence}text\n{text}{fence}\n"
