"""Publish one immutable observation to a Jira Cloud project."""

import base64
import json
import os
import re
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from .occurrences import COUNT_PREFIX, count_changes, publication_group, publish_occurrence
from .publication import TrackerClient, publish_once, report_text
from .records import RecordError, validate_record
from .reruns import publish_verification, verification_evidence

PROJECT_KEY = re.compile(r"[A-Z][A-Z0-9_]*")
ISSUE_KEY = re.compile(r"[A-Z][A-Z0-9_]*-[0-9]+")


def base_url(value):
    parts = urlsplit(value)
    if (
        not parts.hostname or parts.username is not None or parts.password is not None
        or parts.path not in {"", "/"} or parts.query or parts.fragment
        or not (parts.scheme == "https" or (parts.scheme == "http" and parts.hostname == "127.0.0.1"))
    ):
        raise RecordError("Use the HTTPS Jira site URL without a path (HTTP is for loopback tests only)")
    port = parts.port
    authority = parts.netloc.lower()
    if parts.scheme == "https" and port == 443:
        authority = authority.removesuffix(":443")
    return f"{parts.scheme}://{authority}"


class JiraClient(TrackerClient):
    def __init__(self, site, email, token):
        credentials = base64.b64encode(f"{email}:{token}".encode()).decode("ascii")
        super().__init__(site, "Jira", "Basic " + credentials)

    def find_issue(self, project, label):
        jql = f'project = "{project}" AND labels = "{label}"'
        parameters = {"jql": jql, "fields": "labels", "maxResults": 2}
        keys = set()
        tokens = set()
        while True:
            result = self.request("GET", "/rest/api/3/search/jql?" + urlencode(parameters))
            if not isinstance(result, dict) or not isinstance(result.get("issues"), list):
                raise RecordError("Jira returned an invalid search response")
            for issue in result["issues"]:
                key = issue_key(issue, project)
                fields = issue.get("fields")
                labels = fields.get("labels") if isinstance(fields, dict) else None
                if not isinstance(labels, list) or label not in labels:
                    raise RecordError("A Jira search result did not contain the expected Howeva label")
                keys.add(key)
            if len(keys) > 1:
                raise RecordError(f"Multiple Jira issues already have label {label} in {project}")
            token = result.get("nextPageToken")
            if not token:
                if result.get("isLast") is False:
                    raise RecordError("Jira returned an incomplete search response")
                return next(iter(keys), None)
            if not isinstance(token, str) or token in tokens:
                raise RecordError("Jira returned an invalid search continuation")
            tokens.add(token)
            parameters["nextPageToken"] = token

    def create_issue(self, project, payload):
        return issue_key(self.request("POST", "/rest/api/3/issue", payload), project)

    def read_labels(self, key, project):
        issue = self.request("GET", f"/rest/api/3/issue/{key}?fields=labels")
        if issue_key(issue, project) != key:
            raise RecordError("Jira returned a different issue key")
        fields = issue.get("fields")
        labels = fields.get("labels") if isinstance(fields, dict) else None
        if not isinstance(labels, list) or any(not isinstance(label, str) for label in labels):
            raise RecordError("Jira did not return the issue's labels")
        return labels

    def update_count(self, key, project, group, owner, count):
        remove, add = count_changes(self.read_labels(key, project), group, owner, count)
        if not (remove or add):
            return False
        changes = [{"remove": label} for label in remove] + [{"add": label} for label in add]
        self.request("PUT", f"/rest/api/3/issue/{key}", {"update": {"labels": changes}})
        return True

    def find_verification_comment(self, key, marker):
        start = 0
        matches = set()
        while True:
            result = self.request("GET", f"/rest/api/3/issue/{key}/comment?startAt={start}&maxResults=50")
            comments = result.get("comments") if isinstance(result, dict) else None
            total = result.get("total") if isinstance(result, dict) else None
            if not isinstance(comments, list) or type(total) is not int or result.get("startAt") != start:
                raise RecordError("Jira returned an invalid page of comments")
            for comment in comments:
                body = comment.get("body", {})
                blocks = body.get("content", []) if isinstance(body, dict) else []
                first = blocks[0] if isinstance(blocks, list) and blocks else None
                if isinstance(first, dict) and first.get("type") == "paragraph":
                    text = first.get("content", [])
                    if isinstance(text, list) and text and all(
                        isinstance(node, dict) and node.get("type") == "text"
                        and isinstance(node.get("text"), str) for node in text
                    ) and "".join(node["text"] for node in text) == marker:
                        matches.add(comment_id(comment))
            start += len(comments)
            if start >= total:
                if len(matches) > 1:
                    raise RecordError("Multiple Jira comments already record this Howeva evidence")
                return next(iter(matches), None)
            if not comments:
                raise RecordError("Jira omitted part of the comment list")

    def add_verification_comment(self, key, lines):
        result = self.request("POST", f"/rest/api/3/issue/{key}/comment", {"body": adf(lines)})
        return comment_id(result)


def comment_id(response):
    value = response.get("id") if isinstance(response, dict) else None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+", value):
        raise RecordError("Jira did not return a verification comment ID")
    return value


def issue_key(response, project):
    key = response.get("key") if isinstance(response, dict) else None
    if not isinstance(key, str) or not ISSUE_KEY.fullmatch(key) or not key.startswith(project + "-"):
        raise RecordError("Jira did not return an issue key for the requested project")
    return key


def adf(lines):
    paragraphs = [
        {"type": "paragraph", "content": [{"type": "text", "text": line}]}
        for text in lines for line in text.splitlines() if line.strip()
    ]
    return {"type": "doc", "version": 1, "content": paragraphs}


def issue_payload(record, project, issue_type, labels):
    summary, lines = report_text(record)
    return {"fields": {
        "project": {"key": project},
        "issuetype": {"id" if re.fullmatch(r"[0-9]+", issue_type) else "name": issue_type},
        "summary": summary,
        "description": adf(lines),
        "labels": labels,
    }}


def publish_report(args, record):
    validate_record(record)
    site = base_url(args.site)
    project = args.project.upper()
    if not PROJECT_KEY.fullmatch(project):
        raise RecordError("Expected a Jira project key")
    issue_type = args.issue_type.strip()
    if not issue_type:
        raise RecordError("Expected a Jira issue type name or ID")
    report_id = str(UUID(record["record_id"]))
    evidence = verification_evidence(args.verify_against, record) if args.verify_against else None
    group = publication_group(args, record)
    label = group or "howeva-" + report_id
    if args.dry_run:
        if evidence:
            print(json.dumps({"body": adf(evidence[2])}, ensure_ascii=False, indent=2))
            return
        labels = [label, COUNT_PREFIX + "1"] if group else [label]
        payload = issue_payload(record, project, issue_type, labels)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    email = os.environ.get("HOWEVA_JIRA_EMAIL")
    token = os.environ.get("HOWEVA_JIRA_API_TOKEN")
    if not email or not token:
        raise RecordError("Set HOWEVA_JIRA_EMAIL and HOWEVA_JIRA_API_TOKEN before publishing to Jira")
    client = JiraClient(site, email, token)
    if evidence:
        status, key, comment = publish_verification(
            args.state, "Jira", (site, project), record, *evidence,
            find_comment=client.find_verification_comment, add_comment=client.add_verification_comment,
        )
        print(f"{status} {key} {site}/browse/{key} comment={comment}")
        return
    if group:
        status, key, count, recurrence = publish_occurrence(
            args.state, "Jira", (site, project), record, report_id, group,
            find_existing=lambda: client.find_issue(project, group),
            create_item=lambda labels: client.create_issue(project, issue_payload(record, project, issue_type, labels)),
            read_tags=lambda key: client.read_labels(key, project),
            update_count=lambda key, tag, owner, count: client.update_count(key, project, tag, owner, count),
            find_comment=client.find_verification_comment, add_comment=client.add_verification_comment,
        )
        note = f" recurrence={recurrence}" if recurrence else ""
        print(f"{status} {key} {site}/browse/{key} occurrences={count}{note}")
        return
    payload = issue_payload(record, project, issue_type, [label])
    status, key = publish_once(
        args.state, "Jira", (site, project), record, report_id,
        lambda: client.find_issue(project, label), lambda: client.create_issue(project, payload),
    )
    print(f"{status} {key} {site}/browse/{key}")
