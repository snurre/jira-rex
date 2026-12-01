"""A ticket as plain data, for a details view: what the ticket holds, not how a frontend draws it."""

from dataclasses import dataclass, field
from typing import Any

from . import adf


def person_name(value: dict[str, Any] | None) -> str:
    """The display name of a Jira user, status, priority or type record, or its name, or "" when it has neither."""
    return (value or {}).get("displayName") or (value or {}).get("name") or ""


@dataclass
class Subtask:
    key: str
    summary: str
    status: dict[str, Any] | None  # Jira's status record, with its category
    category: str  # the status category: "new", "indeterminate" or "done"


@dataclass
class IssueLink:
    verb: str  # such as "blocks" or "is blocked by"
    key: str
    summary: str
    status: dict[str, Any] | None


@dataclass
class PullRequest:
    id: str
    url: str
    name: str
    status: str  # "OPEN", "MERGED", "DECLINED" and so on, in capitals
    repository: str


@dataclass
class Branch:
    name: str
    url: str
    repository: str


@dataclass
class Comment:
    author: str
    created: str  # a date, as 2026-03-04
    body: list[adf.Block]


@dataclass
class Ticket:
    key: str
    type: str
    status: dict[str, Any] | None
    priority: str
    flagged: bool
    summary: str
    assignee: str  # "" when nobody holds it
    reporter: str
    labels: list[str]
    parent: dict[str, str] | None  # {"key", "summary"}
    created: str
    updated: str
    description: list[adf.Block]
    subtasks: list[Subtask] = field(default_factory=list)
    links: list[IssueLink] = field(default_factory=list)
    web_links: list[tuple[str, str]] = field(default_factory=list)  # (title, address)
    pulls: list[PullRequest] = field(default_factory=list)
    branches: list[Branch] = field(default_factory=list)
    attachments: list[dict[str, Any]] = field(default_factory=list)  # Jira's attachment records
    comments: list[Comment] = field(default_factory=list)
    comment_total: int = 0  # all the comments the ticket has, of which `comments` holds the newest


def of_issue(issue: dict[str, Any]) -> Ticket:
    """The ticket for an issue from reads.load_issue (the REST or the `acli jira workitem view` form)."""
    f = issue.get("fields") or {}
    parent = f.get("parent") or {}
    subtasks = []
    for task in f.get("subtasks") or []:
        tf = task.get("fields") or {}
        category = ((tf.get("status") or {}).get("statusCategory") or {}).get("key", "new")
        subtasks.append(Subtask(task.get("key", ""), tf.get("summary", ""), tf.get("status"), category))
    links = []
    for link in f.get("issuelinks") or []:
        outward = "outwardIssue" in link
        other = link.get("outwardIssue" if outward else "inwardIssue") or {}
        of = other.get("fields") or {}
        verb = (link.get("type") or {}).get("outward" if outward else "inward", "relates to")
        links.append(IssueLink(verb, other.get("key", ""), of.get("summary", ""), of.get("status")))
    development = issue.get("development") or {}
    pulls = [
        PullRequest(
            pr.get("id", "PR"), pr.get("url", ""), pr.get("name", ""), (pr.get("status") or "").upper(), pr.get("repositoryName", "")
        )
        for pr in development.get("pulls") or []
    ]
    branches = [
        Branch(b.get("name", ""), b.get("url", ""), (b.get("repository") or {}).get("name", "")) for b in development.get("branches") or []
    ]
    comment = f.get("comment") or {}
    comments = [
        Comment(person_name(c.get("author")), (c.get("created") or "")[:10], adf.parse(c.get("body")))
        for c in comment.get("comments") or []
    ]
    return Ticket(
        key=issue.get("key", ""),
        type=person_name(f.get("issuetype")),
        status=f.get("status"),
        priority=person_name(f.get("priority")),
        flagged=bool(issue.get("flagged")),
        summary=f.get("summary") or "",
        assignee=person_name(f.get("assignee")) if f.get("assignee") else "",
        reporter=person_name(f.get("reporter")) if f.get("reporter") else "",
        labels=list(f.get("labels") or []),
        parent={"key": parent.get("key", ""), "summary": (parent.get("fields") or {}).get("summary", "")} if parent else None,
        created=(f.get("created") or "")[:10],
        updated=(f.get("updated") or "")[:10],
        description=adf.parse(f.get("description")),
        subtasks=subtasks,
        links=links,
        web_links=[(web["title"], web["url"]) for web in issue.get("remotelinks") or []],
        pulls=pulls,
        branches=branches,
        attachments=list(f.get("attachment") or []),
        comments=comments,
        comment_total=comment.get("total", len(comments)),
    )
