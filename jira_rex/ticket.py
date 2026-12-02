"""A ticket as plain data, for a details view: what the ticket holds, not how a frontend draws it. Also the loading of the
tickets and web previews that a details view shows."""

import concurrent.futures
import time
from dataclasses import dataclass, field
from typing import Any

from . import adf, cache, conf, humanize, jira, reads, ticketfiles, webpreviews


def person_name(value: dict[str, Any] | None) -> str:
    """The display name of a Jira user, status, priority or type record, or its name, or "" when it has neither."""
    return (value or {}).get("displayName") or (value or {}).get("name") or ""


def open_pulls(key: str) -> list["PullRequest"]:
    """The open pull requests of ticket `key`, from Jira's development panel. It is empty without the API token."""
    return [pull for pull in of_issue(reads.load_issue(key)).pulls if pull.status == "OPEN"]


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
    author_id: str = ""  # the account ID, for the avatar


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
    assignee_id: str = ""  # the account IDs of the people, for their avatars
    reporter_id: str = ""
    people: list[dict[str, Any]] = field(default_factory=list)  # Jira's records of the assignee, reporter and comment authors


def pictures_in(blocks: list[adf.Block]) -> list[adf.Block]:
    """The "picture" blocks in `blocks` and in the blocks inside them, in reading order."""
    return [found for block in blocks for found in ([block] if block.kind == "picture" else []) + pictures_in(block.children)]


def link_pictures(blocks: list[adf.Block], attachments: list[dict[str, Any]]) -> None:
    """Sets the "attachment" of each picture in `blocks` to the ID of the image attachment with the same file name. ADF names
    a file by a media ID that no attachment record holds, but the picture's alt text is the file name. Of several files
    with one name, the newest wins."""
    files = {a.get("filename"): a["id"] for a in attachments if a.get("id") and ticketfiles.kind_of(a) == "image"}
    for picture in pictures_in(blocks):
        if picture.attrs["name"] in files:
            picture.attrs["attachment"] = str(files[picture.attrs["name"]])


def picture_files(item: "Ticket") -> list[dict[str, Any]]:
    """The attachment records of the pictures that the description and the comments of `item` show."""
    texts = [item.description, *(comment.body for comment in item.comments)]
    wanted = {picture.attrs.get("attachment") for blocks in texts for picture in pictures_in(blocks)}
    return [a for a in item.attachments if str(a.get("id")) in wanted]


def of_issue(issue: dict[str, Any]) -> Ticket:
    """The ticket for an issue from reads.load_issue (the REST or the `acli jira workitem view` form)."""
    f = issue.get("fields") or {}
    parent = f.get("parent") or {}
    subtasks = []
    for task in f.get("subtasks") or []:
        tf = task.get("fields") or {}
        category = ((tf.get("status") or {}).get("statusCategory") or {}).get("key", "new")
        subtasks.append(Subtask(task.get("key", ""), tf.get("summary", ""), tf.get("status"), category))
    links = [IssueLink(row["verb"], row["key"], row["summary"], row["status"]) for row in reads.link_rows(f.get("issuelinks") or [])]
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
        Comment(
            person_name(c.get("author")),
            (c.get("created") or "")[:10],
            adf.parse(c.get("body")),
            (c.get("author") or {}).get("accountId", ""),
        )
        for c in comment.get("comments") or []
    ]
    named = [f.get("assignee"), f.get("reporter"), *[c.get("author") for c in comment.get("comments") or []]]
    people = list({p["accountId"]: p for p in named if p and p.get("accountId")}.values())
    attachments = list(f.get("attachment") or [])
    description = adf.parse(f.get("description"))
    for blocks in [description, *(c.body for c in comments)]:
        link_pictures(blocks, attachments)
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
        description=description,
        subtasks=subtasks,
        links=links,
        web_links=[(web["title"], web["url"]) for web in issue.get("remotelinks") or []],
        pulls=pulls,
        branches=branches,
        attachments=attachments,
        comments=comments,
        comment_total=comment.get("total", len(comments)),
        assignee_id=(f.get("assignee") or {}).get("accountId", ""),
        reporter_id=(f.get("reporter") or {}).get("accountId", ""),
        people=people,
    )


PRELOAD_MOST = 12  # the most tickets that one ticket makes the popup load ahead
PRELOAD_FRESH = 300  # seconds: a saved ticket this young is not loaded ahead again


class Tickets:
    """The tickets of one details popup. A ticket shows at once from the cache when it was opened before, and loads in
    the background once per popup to bring it up to date. Results arrive in `arrived`, which `apply` takes in the main
    loop, so the popup never waits for Jira."""

    def __init__(self, email: str) -> None:
        self.email = email
        self.issues = {}  # key: issue
        self.fetched = {}  # key: when the issue on show was fetched
        self.errors = {}  # key: why the last load failed
        self.loading = set()
        self.loaded = set()  # loaded during this popup, so not loaded again
        self.arrived = {}
        self.links_loading = set()  # tickets whose web links are still loading; the ticket itself shows before they arrive
        self.links_arrived = {}  # key: its web links, or None when they could not load
        self.previews = {}  # url: the data of its web preview (see load_preview); the saved copy shows until the load ends
        self.previews_loaded = set()  # loaded during this popup, so not loaded again
        self.preview_errors = {}
        self.preview_loading = set()
        self.previews_arrived = {}
        self.preloads = set()  # tickets that this popup loaded ahead, or looked at, so it does not do it again

    def open_preview(self, url: str) -> None:
        """Shows the saved web preview of `url` at once, and loads it in the background, once per popup."""
        if url not in self.previews:
            saved = cache.read_preview(url)
            if saved:
                self.previews[url] = saved
        if url in self.previews_loaded or url in self.preview_loading or url in self.preview_errors:
            return
        self.preview_loading.add(url)

        def work() -> None:
            try:
                preview = webpreviews.load_preview(self.email or jira.my_email(), url)
                cache.write_preview(url, preview)
                self.previews_arrived[url] = ("ok", preview)
            except Exception as e:
                self.previews_arrived[url] = ("err", str(e))

        conf.background(work)

    def open(self, key: str) -> None:
        """Shows `key` from the cache if it is there, and loads it in the background unless this popup did already."""
        if key not in self.issues:
            saved = cache.read_ticket(key)
            if saved:
                self.issues[key], self.fetched[key] = saved
        if key not in self.loading and key not in self.loaded:
            self.loading.add(key)
            self.links_loading.add(key)
            self.errors.pop(key, None)

            saved_id = str((self.issues.get(key) or {}).get("id") or "")

            def work() -> None:
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    remote = pool.submit(reads.fetch_remote_links, self.email or jira.my_email(), key)  # needs only the key
                    try:
                        issue = reads.load_issue(key, self.email, saved_id)
                    except Exception as e:
                        self.arrived[key] = ("err", str(e))
                        self.links_arrived[key] = None
                        return
                    cache.write_ticket(key, issue)  # here, not in apply: a popup closed before the load ends still caches it
                    self.arrived[key] = ("ok", issue)
                    try:
                        links = remote.result()
                    except Exception:  # no API token, or Jira refused: the ticket stays as it is
                        self.links_arrived[key] = None
                        return
                cache.write_ticket(key, {**issue, "remotelinks": links})
                self.links_arrived[key] = links

            conf.background(work)

    def preload(self, keys: list[str]) -> None:
        """Loads the tickets of `keys`, the ones the ticket on show links to, into the cache in the background, so that opening
        one shows its saved copy at once. Skips what this popup has loaded, is loading or looked at, and what the cache saved
        in the last PRELOAD_FRESH seconds, and loads at most PRELOAD_MOST of them, a few at a time. A load that fails is
        dropped: opening that ticket later loads it as usual, and shows the error then."""
        wanted = [k for k in dict.fromkeys(keys) if k not in self.preloads and k not in self.loading and k not in self.loaded]
        self.preloads.update(wanted)
        saved = {k: cache.read_ticket(k) for k in wanted[:PRELOAD_MOST]}
        todo = [k for k, copy in saved.items() if not copy or time.time() - copy[1] >= PRELOAD_FRESH]
        if not todo:
            return

        def load(key: str) -> None:
            try:
                copy = saved[key]
                cache.write_ticket(key, reads.load_issue(key, self.email, str((copy[0] if copy else {}).get("id") or "")))
            except Exception:  # noqa: S110
                pass

        conf.background(lambda: conf.side_by_side(load, todo))

    def reload(self, key: str) -> None:
        """Loads `key` again, for example after a subtask was added to it."""
        self.loaded.discard(key)
        self.open(key)

    def apply(self) -> list[str]:
        """Takes the loads that finished. Returns the ticket keys that failed."""
        for url in list(self.previews_arrived):
            kind, value = self.previews_arrived.pop(url)
            self.preview_loading.discard(url)
            if kind == "ok":
                self.previews[url] = value
                self.previews_loaded.add(url)
            elif url in self.previews:  # the saved copy stays on show
                self.previews_loaded.add(url)
            else:
                self.preview_errors[url] = value
        failed = []
        for key in list(self.arrived):
            kind, value = self.arrived.pop(key)
            self.loading.discard(key)
            self.loaded.add(key)
            if kind == "ok":
                saved_links = (self.issues.get(key) or {}).get("remotelinks")  # kept until the new ones arrive
                self.issues[key] = value if saved_links is None else {**value, "remotelinks": saved_links}
                self.fetched[key] = time.time()
            else:
                self.errors[key] = value
                failed.append(key)
        for key in list(self.links_arrived):
            links = self.links_arrived.pop(key)
            self.links_loading.discard(key)
            if links is not None and key in self.issues:
                self.issues[key] = {**self.issues[key], "remotelinks": links}
        return failed

    def problem(self, key: str) -> str:
        """Why the refresh of `key` failed, or "". Only for a ticket that shows from its saved copy."""
        return f"refresh failed: {self.errors[key]}" if key in self.errors and key in self.issues else ""

    def refreshing(self, key: str) -> str:
        """How old the saved copy of `key` on show is, while it refreshes, or ""."""
        if key in self.errors or not (key in self.loading and key in self.issues):
            return ""
        return f"saved {humanize.age(time.time() - self.fetched[key])} ago · refreshing…"
