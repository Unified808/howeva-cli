"""Publish an immutable observation to Azure DevOps Services Boards."""

import base64
from html import escape
import json
import os
import re
from urllib.parse import quote, urlencode, urlsplit
from uuid import UUID

from .occurrences import COUNT_PREFIX, count_changes, publication_group, publish_occurrence
from .publication import TrackerClient, publish_once, report_text
from .records import RecordError, validate_record
from .reruns import publish_verification, verification_evidence

TRACKER = "Azure Boards"
VERSION = "7.1"
COMMENTS_VERSION = "7.1-preview.4"
ORGANIZATION = re.compile(r"/[A-Za-z0-9][A-Za-z0-9-]{0,48}/?")
UNSAFE_PROJECT_NAME = re.compile(r"""["'\\\x00-\x1f\x7f]""")


def organization_url(value):
    parts = urlsplit(value)
    cloud = parts.scheme == "https" and parts.hostname == "dev.azure.com" and parts.port in {None, 443}
    loopback = parts.scheme == "http" and parts.hostname == "127.0.0.1"
    if (
        not (cloud or loopback) or not ORGANIZATION.fullmatch(parts.path)
        or parts.username is not None or parts.password is not None or parts.query or parts.fragment
    ):
        raise RecordError("Expected an organization URL such as https://dev.azure.com/YOUR-ORG")
    authority = "dev.azure.com" if cloud else parts.netloc
    return f"{parts.scheme}://{authority}{parts.path.rstrip('/').lower()}"


def authorization():
    token = os.environ.get("HOWEVA_AZURE_DEVOPS_TOKEN", "").strip()
    if token:
        return f"Bearer {token}"
    pat = os.environ.get("HOWEVA_AZURE_DEVOPS_PAT", "").strip()
    if pat:
        return "Basic " + base64.b64encode(f":{pat}".encode()).decode("ascii")
    raise RecordError("Set HOWEVA_AZURE_DEVOPS_TOKEN or HOWEVA_AZURE_DEVOPS_PAT before publishing to Azure Boards")


def work_item_id(result):
    item_id = result.get("id") if isinstance(result, dict) else None
    if type(item_id) is not int or item_id < 1:
        raise RecordError("Azure Boards did not return a valid work item ID")
    return str(item_id)


class BoardsClient(TrackerClient):
    def __init__(self, organization, credentials):
        super().__init__(organization, TRACKER, credentials)

    def resolve_project(self, requested):
        result = self.request("GET", f"/_apis/projects/{quote(requested, safe='')}?api-version={VERSION}")
        try:
            project_id = str(UUID(result["id"]))
            name = result["name"]
        except (TypeError, ValueError, KeyError, AttributeError) as error:
            raise RecordError("Azure DevOps did not return a project ID and name") from error
        if not isinstance(name, str) or not name or UNSAFE_PROJECT_NAME.search(name):
            raise RecordError("Azure DevOps did not return a usable project name")
        return project_id, name

    def find_work_item(self, project_id, project_name, tag):
        result = self.request(
            "POST", f"/{project_id}/_apis/wit/wiql?api-version={VERSION}",
            {"query": f"SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = '{project_name}' "
                      f"AND [System.Tags] CONTAINS '{tag}'"},
        )
        if not isinstance(result, dict) or not isinstance(result.get("workItems"), list):
            raise RecordError("Azure Boards returned an invalid WIQL response")
        matches = set()
        for item in result["workItems"]:
            item_id = work_item_id(item)
            parameters = urlencode({"fields": "System.TeamProject,System.Tags", "api-version": VERSION})
            details = self.request("GET", f"/{project_id}/_apis/wit/workitems/{item_id}?{parameters}")
            fields = details.get("fields") if isinstance(details, dict) else None
            if work_item_id(details) != item_id or not isinstance(fields, dict):
                raise RecordError("Azure Boards returned invalid work item details")
            name = fields.get("System.TeamProject")
            tags = fields.get("System.Tags", "")
            if not isinstance(name, str) or name.casefold() != project_name.casefold() or not isinstance(tags, str):
                raise RecordError("Azure Boards returned a work item without valid project and tag fields")
            if tag.casefold() in {value.strip().casefold() for value in tags.split(";")}:
                matches.add(item_id)
        if len(matches) > 1:
            raise RecordError(f"Multiple Azure Boards work items already have tag {tag} in {project_name}")
        return next(iter(matches), None)

    def create_work_item(self, project_id, item_type, patch):
        kind = quote(item_type, safe="")
        result = self.request(
            "POST", f"/{project_id}/_apis/wit/workitems/${kind}?api-version={VERSION}",
            patch, content_type="application/json-patch+json",
        )
        return work_item_id(result)

    def tag_state(self, project_id, item_id):
        item = self.request(
            "GET", f"/{project_id}/_apis/wit/workitems/{item_id}?fields=System.Tags&api-version={VERSION}",
        )
        if work_item_id(item) != item_id:
            raise RecordError("Azure Boards returned a different work item ID")
        fields = item.get("fields")
        tags = fields.get("System.Tags") if isinstance(fields, dict) else None
        revision = item.get("rev")
        if not isinstance(tags, str) or type(revision) is not int:
            raise RecordError("Azure Boards did not return the work item's tags and revision")
        return [tag.strip() for tag in tags.split(";") if tag.strip()], revision

    def update_count(self, project_id, item_id, group, owner, count):
        current, revision = self.tag_state(project_id, item_id)
        remove, add = count_changes(current, group, owner, count)
        if not (remove or add):
            return False
        tags = [tag for tag in current if tag not in remove] + add
        patch = [
            {"op": "test", "path": "/rev", "value": revision},
            {"op": "replace", "path": "/fields/System.Tags", "value": "; ".join(tags)},
        ]
        result = self.request(
            "PATCH", f"/{project_id}/_apis/wit/workitems/{item_id}?api-version={VERSION}",
            patch, content_type="application/json-patch+json",
        )
        if work_item_id(result) != item_id:
            raise RecordError("Azure Boards returned a different work item ID after the update")
        saved_tags, _ = self.tag_state(project_id, item_id)
        if count_changes(saved_tags, group, owner, count) != ([], []):
            raise RecordError(f"Azure Boards did not confirm occurrence count {count} on work item {item_id}")
        return True

    def check_verification_project(self, project_id, project_name, item_id):
        item = self.request(
            "GET", f"/{project_id}/_apis/wit/workitems/{item_id}?fields=System.TeamProject&api-version={VERSION}",
        )
        fields = item.get("fields") if isinstance(item, dict) else None
        name = fields.get("System.TeamProject") if isinstance(fields, dict) else None
        if work_item_id(item) != item_id or not isinstance(name, str) or name.casefold() != project_name.casefold():
            raise RecordError("The work item no longer belongs to the requested project")

    def find_verification_comment(self, project_id, item_id, marker):
        endpoint = f"/{project_id}/_apis/wit/workItems/{item_id}/comments"
        parameters = {"api-version": COMMENTS_VERSION, "$top": 50}
        seen, matches = set(), set()
        pattern = re.compile(r"(?:^|>)\s*" + re.escape(marker) + r"\s*(?=<|$)")
        while True:
            result = self.request("GET", endpoint + "?" + urlencode(parameters))
            comments = result.get("comments") if isinstance(result, dict) else None
            if not isinstance(comments, list):
                raise RecordError("Azure Boards returned an invalid page of comments")
            for comment in comments:
                text = comment.get("text", "")
                if not comment.get("isDeleted") and isinstance(text, str) and pattern.search(text):
                    matches.add(comment_id(comment, item_id))
            token = result.get("continuationToken")
            if not token:
                if result.get("nextPage"):
                    raise RecordError("Azure Boards omitted the next page token for comments")
                if len(matches) > 1:
                    raise RecordError("Multiple Azure Boards comments already record this Howeva evidence")
                return next(iter(matches), None)
            if not isinstance(token, str) or token in seen:
                raise RecordError("Azure Boards returned an invalid comment continuation")
            seen.add(token)
            parameters["continuationToken"] = token

    def add_verification_comment(self, project_id, project_name, item_id, lines):
        self.check_verification_project(project_id, project_name, item_id)
        endpoint = f"/{project_id}/_apis/wit/workItems/{item_id}/comments"
        result = self.request("POST", f"{endpoint}?format=html&api-version={COMMENTS_VERSION}",
                              {"text": paragraphs(lines)})
        return comment_id(result, item_id)


def comment_id(response, item_id):
    item = response.get("workItemId") if isinstance(response, dict) else None
    value = response.get("commentId", response.get("id")) if isinstance(response, dict) else None
    if str(item) != item_id or type(value) is not int or value < 1:
        raise RecordError("Azure Boards did not return a verification comment ID for this work item")
    return str(value)


def paragraphs(lines):
    return "".join(
        f"<p>{escape(line)}</p>" for text in lines for line in text.splitlines() if line.strip()
    )


def work_item_patch(record, tags):
    summary, lines = report_text(record)
    fields = {"System.Title": summary, "System.Description": paragraphs(lines), "System.Tags": "; ".join(tags)}
    return [{"op": "add", "path": f"/fields/{name}", "value": value} for name, value in fields.items()]


def publish_report(args, record):
    validate_record(record)
    organization = organization_url(args.organization)
    project = args.project.strip()
    item_type = args.work_item_type.strip()
    if not project or project in {".", ".."} or not item_type:
        raise RecordError("Expected an Azure DevOps project name or ID and a work item type")
    report_id = str(UUID(record["record_id"]))
    evidence = verification_evidence(args.verify_against, record) if args.verify_against else None
    group = publication_group(args, record)
    tag = group or "howeva-" + report_id
    if args.dry_run:
        if evidence:
            print(json.dumps({"text": paragraphs(evidence[2])}, ensure_ascii=False, indent=2))
            return
        tags = [tag, COUNT_PREFIX + "1"] if group else [tag]
        patch = work_item_patch(record, tags)
        print(json.dumps(patch, ensure_ascii=False, indent=2))
        return

    client = BoardsClient(organization, authorization())
    project_id, name = client.resolve_project(project)
    if evidence:
        status, item_id, comment = publish_verification(
            args.state, TRACKER, (organization, project_id), record, *evidence,
            find_comment=lambda item, marker: client.find_verification_comment(project_id, item, marker),
            add_comment=lambda item, lines: client.add_verification_comment(project_id, name, item, lines),
        )
        print(f"{status} {item_id} {organization}/{quote(name, safe='')}/_workitems/edit/{item_id} comment={comment}")
        return
    if group:
        status, item_id, count, recurrence = publish_occurrence(
            args.state, TRACKER, (organization, project_id), record, report_id, group,
            find_existing=lambda: client.find_work_item(project_id, name, group),
            create_item=lambda tags: client.create_work_item(project_id, item_type, work_item_patch(record, tags)),
            read_tags=lambda item: client.tag_state(project_id, item)[0],
            update_count=lambda item, tag, owner, count: client.update_count(project_id, item, tag, owner, count),
            find_comment=lambda item, marker: client.find_verification_comment(project_id, item, marker),
            add_comment=lambda item, lines: client.add_verification_comment(project_id, name, item, lines),
        )
        note = f" recurrence={recurrence}" if recurrence else ""
        print(f"{status} {item_id} {organization}/{quote(name, safe='')}/_workitems/edit/{item_id} occurrences={count}{note}")
        return
    patch = work_item_patch(record, [tag])
    status, item_id = publish_once(
        args.state, TRACKER, (organization, project_id), record, report_id,
        lambda: client.find_work_item(project_id, name, tag),
        lambda: client.create_work_item(project_id, item_type, patch),
    )
    print(f"{status} {item_id} {organization}/{quote(name, safe='')}/_workitems/edit/{item_id}")
