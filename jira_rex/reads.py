"""Loads from Jira: the cards of a board, the backlog, a ticket, the boards and filters, and what the pickers list."""

import concurrent.futures
import contextlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, TypeVar

from . import conf, jira

T = TypeVar("T")


def fetch(query: str) -> list[conf.Card]:
    raw = json.loads(
        jira.acli(
            "jira",
            "workitem",
            "search",
            "--jql",
            query,
            "--fields",
            ACLI_FIELDS,
            "--paginate",
            "--json",
        )
    )
    return [to_card(i) for i in raw]


CARD_FIELDS = "status,assignee,summary,issuetype,priority,labels,parent"


ACLI_FIELDS = "key,status,assignee,summary,issuetype,priority,labels"  # `acli … search` does not allow `parent`


def fetch_parents(email: str, query: str) -> dict[str, dict[str, str]]:
    """The parent (epic) of every issue of `query` that has one, as {key: {key, summary}}. Needs the API token, because
    `acli` cannot return the parent."""
    parents, token = {}, ""
    while True:
        page = f"&nextPageToken={urllib.parse.quote(token)}" if token else ""
        data = json.loads(
            jira.rest(email, "GET", f"/rest/api/3/search/jql?jql={urllib.parse.quote(query)}&fields=parent&maxResults=500{page}")
        )
        for issue in data.get("issues") or []:
            parent = (issue.get("fields") or {}).get("parent")
            if parent:
                parents[issue["key"]] = {"key": parent["key"], "summary": (parent.get("fields") or {}).get("summary", "")}
        token = data.get("nextPageToken") or ""
        if data.get("isLast", True) or not token:
            return parents


FLAG_BATCH = 200  # keys per search in fetch_flagged


FLAG_VALUE = "Impediment"  # the one option of the "Flagged" field


def fetch_flagged(email: str, keys: list[str]) -> set[str]:
    """The keys among `keys` that carry Jira's flag. Needs the API token, because `acli` cannot read custom fields."""
    flagged: set[str] = set()
    for start in range(0, len(keys), FLAG_BATCH):
        query = f"key in ({','.join(keys[start : start + FLAG_BATCH])}) AND Flagged is not EMPTY"
        data = json.loads(
            jira.rest(email, "GET", f"/rest/api/3/search/jql?jql={urllib.parse.quote(query)}&fields=key&maxResults={FLAG_BATCH}")
        )
        flagged |= {issue["key"] for issue in data.get("issues") or []}
    return flagged


def mark_flagged(email: str, cards: list[conf.Card]) -> None:
    """Sets `flagged` on each card. Without the API token, no card shows as flagged."""
    with contextlib.suppress(RuntimeError, ValueError, KeyError):
        flagged = fetch_flagged(email, [card["key"] for card in cards])
        for card in cards:
            card["flagged"] = card["key"] in flagged


def flag_field(email: str) -> str:
    """The id of the "Flagged" field, which differs between sites. Found once per run. Needs the API token."""
    if not jira.FLAG_FIELD_ID:
        for field in json.loads(jira.rest(email, "GET", "/rest/api/3/field")):
            if field.get("name") == "Flagged" and str(field.get("id", "")).startswith("customfield_"):
                jira.FLAG_FIELD_ID.append(field["id"])
                break
        else:
            raise RuntimeError("this site has no Flagged field")
    return jira.FLAG_FIELD_ID[0]


def rest_card_fields(email: str) -> str:
    """The fields of a REST card search: CARD_FIELDS and the "Flagged" field, so the flags come with the cards and need
    no search of their own. Without the "Flagged" field, CARD_FIELDS alone. Needs the API token."""
    try:
        return f"{CARD_FIELDS},{flag_field(email)}"
    except (RuntimeError, ValueError, KeyError, TypeError, AttributeError):  # cards without flags, rather than no cards
        return CARD_FIELDS


def to_card(issue: dict[str, Any], group: str = "") -> conf.Card:
    fields = issue["fields"]
    parent = fields.get("parent")
    card: conf.Card = {
        "key": issue["key"],
        "summary": fields["summary"],
        "status": fields["status"]["name"],
        "category": fields["status"].get("statusCategory", {}).get("key", ""),
        "assignee": fields.get("assignee"),
        "type": fields["issuetype"]["name"],
        "subtask": bool(fields["issuetype"].get("subtask")),
        "priority": (fields.get("priority") or {}).get("name"),
        "labels": fields.get("labels") or [],
        "flagged": bool(issue.get("flagged") or (jira.FLAG_FIELD_ID and fields.get(jira.FLAG_FIELD_ID[0]))),
        "parent": {"key": parent["key"], "summary": (parent.get("fields") or {}).get("summary", "")} if parent else None,
    }
    if group:
        card["group"] = group
    return card


def agile_issues(email: str, path: str, group: str) -> list[conf.Card]:
    """The open issues of an agile REST list (`/board/N/backlog`, `/sprint/N/issue`), in rank order, as cards of `group`."""
    query = urllib.parse.quote("statusCategory != Done")
    fields = rest_card_fields(email)

    def page(start: int) -> dict[str, Any]:
        return json.loads(jira.rest(email, "GET", f"{path}?startAt={start}&maxResults=100&fields={fields}&jql={query}"))

    first = page(0)
    issues, size = first["issues"], len(first["issues"])
    if size:  # the first page gives the total, so the other pages load side by side
        issues += [issue for more in conf.side_by_side(page, range(size, first["total"], size)) for issue in more["issues"]]
    return [to_card(issue, group) for issue in issues]


def fetch_backlog(email: str, board: str) -> list[conf.Card]:
    """What Jira's backlog page of `board` shows: the open and future sprints with their issues (scrum boards), then the
    backlog. The backlog loads while the sprints do. Needs the API token."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        backlog = pool.submit(agile_issues, email, f"/rest/agile/1.0/board/{board}/backlog", "Backlog")
        try:
            sprints = json.loads(jira.rest(email, "GET", f"/rest/agile/1.0/board/{board}/sprint?state=active,future&maxResults=50"))[
                "values"
            ]
        except RuntimeError:  # a kanban board has no sprints
            sprints = []

        def sprint_issues(sprint: dict[str, Any]) -> list[conf.Card]:
            return agile_issues(email, f"/rest/agile/1.0/sprint/{sprint['id']}/issue", f"{sprint['name']} ({sprint['state']})")

        return [card for cards in conf.side_by_side(sprint_issues, sprints) for card in cards] + backlog.result()


def fetch_rest(email: str, query: str) -> list[conf.Card]:
    """The cards of `query`, with their epics and flags, through the REST API. About five times faster than `acli`. Needs
    the API token."""
    cards, token, fields = [], "", rest_card_fields(email)
    while True:
        page = f"&nextPageToken={urllib.parse.quote(token)}" if token else ""
        data = json.loads(
            jira.rest(email, "GET", f"/rest/api/3/search/jql?jql={urllib.parse.quote(query)}&fields={fields}&maxResults=100{page}")
        )
        cards += [to_card(issue) for issue in data.get("issues") or []]
        token = data.get("nextPageToken") or ""
        if data.get("isLast", True) or not token:
            return cards


def load_cards(email: str, query: str) -> list[conf.Card]:
    """The cards of `query` with their epics and flags: through the REST API, or through `acli` when that fails, for
    example without the API token."""
    try:
        cards = fetch_rest(email, query)
    except (RuntimeError, ValueError, KeyError):
        cards = fetch(query)
        try:
            parents = fetch_parents(email, query)
            for card in cards:
                card["parent"] = parents.get(card["key"])
        except (RuntimeError, ValueError, KeyError):
            pass  # without the API token, cards have no epic: epic filters and lanes then put every card under "no epic"
        mark_flagged(email, cards)
    return cards


def board_extras(email: str, board: str, own_columns: bool) -> dict[str, Any]:
    """What a refresh reads from the Jira board `board`: its columns (unless `own_columns`) or a note why they are
    unavailable, its WIP limits, its active sprints and its kind, as the keys of fetch_all's result. The columns and the sprints load
    side by side."""
    extras: dict[str, Any] = {"limits": {}}
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        sprints = pool.submit(active_sprints, email, board)
        kind = pool.submit(recent_board_kind, email, board)
        try:
            layout, extras["limits"] = recent_board_columns(email, board)
            if not own_columns:
                extras["layout"] = layout
        except (RuntimeError, ValueError, KeyError) as e:
            if not own_columns:
                extras["note"] = f"Board columns unavailable ({e}); showing the statuses found"
        extras["sprints"] = sprints.result()
        extras["kind"] = kind.result()
    return extras


def fetch_all(me: str, query: str, own_columns: bool, board: str, backlog: str = "") -> dict[str, Any]:
    """Everything a refresh brings in: the cards of `query`, the columns of the Jira board when `board` is set and the
    columns are not (`own_columns`), the board's WIP limits and active sprints, and the user's email. With a `backlog` board
    id, the cards are what Jira's backlog page of that board shows. The independent calls run side by side. Takes its
    settings as arguments because it runs in a thread while the board on show may change."""
    result = {"me": me or jira.my_email(), "cards": [], "layout": None, "note": "", "limits": {}, "sprints": [], "kind": ""}
    with concurrent.futures.ThreadPoolExecutor() as pool:
        account = pool.submit(jira.my_account, result["me"])
        extras = pool.submit(board_extras, result["me"], board, own_columns) if board else None
        loaded = False
        if backlog:
            try:
                result["cards"] = fetch_backlog(result["me"], backlog)
                loaded = True
            except (RuntimeError, ValueError, KeyError) as e:
                result["note"] = f"Jira's backlog is unavailable ({e}); showing the issues the board leaves out"
        if not loaded:
            result["cards"] = load_cards(result["me"], query)
        result["account"] = account.result()
        if extras:
            result.update(extras.result())
    return result


def load_assignable(email: str, project: str) -> list[dict[str, Any]]:
    """People the tickets of `project` can be assigned to. Needs the API token."""
    if not project:
        return []
    users = json.loads(jira.rest(email, "GET", f"/rest/api/3/user/assignable/search?project={project}&maxResults=200"))
    return [u for u in users if u.get("accountType") == "atlassian" and u.get("active", True)]


def board_sprints(email: str, board: str) -> list[dict[str, Any]]:
    """The active and future sprints of a board, active first, as {id, name, state}. Needs the API token."""
    values = json.loads(jira.rest(email, "GET", f"/rest/agile/1.0/board/{board}/sprint?state=active,future&maxResults=50"))["values"]
    return [{"id": v["id"], "name": v["name"], "state": v["state"]} for v in values]


def ticket_types(project: dict[str, Any], default: str, subtasks: bool = False) -> list[str]:
    """The issue types a ticket can be created as, `default` first. Only subtask types with `subtasks`, else none of them.
    `project` is `acli jira project view --json`."""
    names = [t["name"] for t in project.get("issueTypes", []) if bool(t.get("subtask")) == subtasks]
    return sorted(names, key=lambda name: name != default) or ([] if subtasks else [default])


def fetch_development(email: str, issue_id: str) -> dict[str, list[Any]]:
    """The pull requests and branches linked to an issue, from Jira's development panel, as {"pulls": [...], "branches":
    [...]}. Needs the API token. The panel's API (dev-status) is not public, so the board treats a failure as no data."""
    summary = json.loads(jira.rest(email, "GET", f"/rest/dev-status/latest/issue/summary?issueId={issue_id}")).get("summary") or {}
    kinds = {kind for part in ("pullrequest", "branch") for kind in ((summary.get(part) or {}).get("byInstanceType") or {})}

    def details(kind: str) -> list[dict[str, Any]]:
        query = f"issueId={issue_id}&applicationType={urllib.parse.quote(kind)}&dataType=pullrequest"
        return json.loads(jira.rest(email, "GET", f"/rest/dev-status/latest/issue/detail?{query}")).get("detail") or []

    found = [detail for each in conf.side_by_side(details, sorted(kinds)) for detail in each]
    return {
        "pulls": [pull for detail in found for pull in detail.get("pullRequests") or []],
        "branches": [branch for detail in found for branch in detail.get("branches") or []],
    }


def fetch_remote_links(email: str, key: str) -> list[dict[str, str]]:
    """The web links of a ticket, from the Links panel of its Jira page (a Confluence page, a pull request or any
    address), as [{"title", "url"}] in Jira's order. Needs the API token."""
    links = json.loads(jira.rest(email, "GET", f"/rest/api/3/issue/{key}/remotelink"))
    found = [link.get("object") or {} for link in links]
    return [{"title": obj.get("title") or obj["url"], "url": obj["url"]} for obj in found if obj.get("url")]


DETAIL_FIELDS = (
    "summary,status,issuetype,priority,assignee,reporter,labels,parent,subtasks,issuelinks,description,comment,created,updated,attachment"
)


def load_issue(key: str, email: str = "", issue_id: str = "") -> dict[str, Any]:
    """A ticket for the details view with DETAIL_FIELDS: through the REST API (0.3 to 0.7 s, where `acli … view` takes 1
    to 30 s), or through `acli` when that fails, for example without the API token. It adds the ticket's flag, which is
    read while the ticket loads, and its development panel when the API token allows. The panel needs the ticket's
    numeric id: with `issue_id` (from a copy in the cache) it loads while the ticket does, else after it."""
    email = email or jira.my_email()
    with concurrent.futures.ThreadPoolExecutor() as pool:
        flagged = pool.submit(fetch_flagged, email, [key])
        development = pool.submit(fetch_development, email, issue_id) if issue_id else None
        try:
            issue = json.loads(jira.rest(email, "GET", f"/rest/api/3/issue/{key}?fields={DETAIL_FIELDS}"))
        except (RuntimeError, ValueError):
            issue = json.loads(jira.acli("jira", "workitem", "view", key, "--fields", DETAIL_FIELDS, "--json"))
        with contextlib.suppress(RuntimeError, ValueError, KeyError):
            same = development is not None and str(issue["id"]) == issue_id  # a key can move to another ticket
            issue["development"] = development.result() if same and development else fetch_development(email, issue["id"])
        with contextlib.suppress(RuntimeError, ValueError, KeyError):
            issue["flagged"] = key in flagged.result()
    return issue


def allowed_statuses(email: str, key: str) -> set[str]:
    """The statuses that the ticket `key` can move to now, from the transitions its workflow allows. Needs the API token."""
    answer = json.loads(jira.rest(email, "GET", f"/rest/api/3/issue/{urllib.parse.quote(key)}/transitions"))
    return {t["to"]["name"] for t in answer.get("transitions", [])}


def load_priorities(email: str) -> list[str]:
    """The priority names of the site, highest first. Needs the API token."""
    return [p["name"] for p in json.loads(jira.rest(email, "GET", "/rest/api/3/priority"))]


def load_link_types() -> list[dict[str, str]]:
    """The site's link types as {"name", "inward", "outward"}: "Blocks", "is blocked by", "blocks". With the API token, the
    REST API gives the two phrases that Jira shows. `acli` gives only the names, so then the phrases are empty."""
    email = jira.my_email()
    try:
        if jira.has_token(email):
            answer = jira.rest(email, "GET", "/rest/api/3/issueLinkType")
        else:
            answer = jira.either(
                lambda: jira.acli("jira", "workitem", "link", "type", "--json"),
                lambda: jira.rest(email, "GET", "/rest/api/3/issueLinkType"),
            )
        return [
            {"name": t["name"], "inward": t.get("inward") or "", "outward": t.get("outward") or ""}
            for t in json.loads(answer)["issueLinkTypes"]
        ]
    except (ValueError, KeyError, TypeError) as e:
        raise RuntimeError(f"could not read the link types: {e}") from e


def link_rows(links: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The links of a ticket, from the `issuelinks` of an issue, as {id, verb, key, summary, status} of the ticket at the other
    end. The verb says how this ticket stands to it, as Jira does: "blocks" or "is blocked by"."""
    rows = []
    for link in links or []:
        outward = "outwardIssue" in link
        other = link.get("outwardIssue" if outward else "inwardIssue") or {}
        fields = other.get("fields") or {}
        verb = (link.get("type") or {}).get("outward" if outward else "inward", "relates to")
        rows.append(
            {
                "id": str(link.get("id", "")),
                "verb": verb,
                "key": other.get("key", ""),
                "summary": fields.get("summary", ""),
                "status": fields.get("status"),
            }
        )
    return rows


def load_issue_links(key: str) -> list[dict[str, Any]]:
    """The links of the ticket `key` as `link_rows` gives them. With the API token, through the REST API, which has the phrase
    and the summary of each link. Without it, through `acli`, which gives the type name and the other key only."""
    email = jira.my_email()
    try:
        if jira.has_token(email):
            fields = json.loads(jira.rest(email, "GET", f"/rest/api/3/issue/{urllib.parse.quote(key)}?fields=issuelinks"))["fields"]
            return link_rows(fields.get("issuelinks") or [])
        answer = json.loads(jira.acli("jira", "workitem", "link", "list", "--key", key, "--json"))
        return [
            {
                "id": str(link["id"]),
                "verb": link.get("typeName", "links"),
                "key": link.get("outwardIssueKey") or link.get("inwardIssueKey") or "",
                "summary": "",
                "status": None,
            }
            for link in answer.get("issueLinks") or []
        ]
    except (ValueError, KeyError, TypeError) as e:
        raise RuntimeError(f"could not read the links: {e}") from e


def load_description(key: str) -> dict[str, Any] | None:
    """A ticket's description as ADF, or None when it has none."""
    out = jira.either(
        lambda: jira.acli("jira", "workitem", "view", key, "--fields", "description", "--json"),
        lambda: jira.rest(jira.my_email(), "GET", f"/rest/api/3/issue/{urllib.parse.quote(key)}?fields=description"),
    )
    try:
        return (json.loads(out).get("fields") or {}).get("description")
    except ValueError as e:
        raise RuntimeError(str(e)) from e


def load_project(project: str) -> dict[str, Any]:
    """The project as `acli jira project view` or the REST API describes it, with its ticket types (`issueTypes`). Empty
    when the answer is not JSON."""
    out = jira.either(
        lambda: jira.acli("jira", "project", "view", "--key", project, "--json"),
        lambda: jira.rest(jira.my_email(), "GET", f"/rest/api/3/project/{urllib.parse.quote(project)}"),
    )
    try:
        return json.loads(out)
    except ValueError:
        return {}


def load_projects() -> list[dict[str, Any]]:
    """Every project the user can see, as dicts with a `key`, from `acli jira project list` or the REST API."""

    def with_acli() -> list[dict[str, Any]]:
        data = json.loads(jira.acli("jira", "project", "list", "--paginate", "--json"))
        return data if isinstance(data, list) else []

    return jira.either(with_acli, lambda: jira.get_pages(jira.my_email(), "/rest/api/3/project/search"))


def load_boards() -> list[dict[str, Any]]:
    """Every board the user can see, as {id, name, type, location}, from `acli jira board search` or, with the API
    token, the agile REST API."""

    def with_rest() -> list[dict[str, Any]]:
        found = jira.get_pages(jira.my_email(), "/rest/agile/1.0/board")
        return [{**b, "location": (b.get("location") or {}).get("displayName", "")} for b in found]  # acli's location is the text

    def with_acli() -> list[dict[str, Any]]:
        data = json.loads(jira.acli("jira", "board", "search", "--paginate", "--json"))
        return data.get("values", []) if isinstance(data, dict) else data

    return jira.either(with_acli, with_rest)


def board_jql(kind: str, filter_id: str | int, sub_query: str = "", done_days: str = "") -> str:
    """What a board shows: its filter and the board's extra query (`sub_query`, which a Kanban board can have), limited to
    the open sprint on a scrum board, and what finished recently."""
    current = "sprint in openSprints()" if kind == "scrum" else "statusCategory != Done"
    scope = f"filter = {filter_id}" + (f" AND ({sub_query})" if sub_query else "")
    return f"{scope} AND ({current} OR (statusCategory = Done AND resolved >= -{done_days or 7}d))"


def board_settings(email: str, board_id: str, done_days: str = "") -> conf.Settings:
    """Settings for a project that shows one Jira board: its name, columns, query and project key. The query also loads what
    finished in the last `done_days` days (7 by default). Needs the API token."""
    info, config = jira.get_all(email, [f"/rest/agile/1.0/board/{board_id}", f"/rest/agile/1.0/board/{board_id}/configuration"])
    sub_query = (config.get("subQuery") or {}).get("query") or ""
    settings = {"NAME": info["name"], "BOARD": str(board_id), "JQL": board_jql(info["type"], config["filter"]["id"], sub_query, done_days)}
    key = (info.get("location") or {}).get("projectKey")
    return {**settings, "PROJECT": key} if key else settings


def load_filters() -> list[dict[str, str]]:
    """Your own and your favourite saved Jira filters, as {id, name, jql}, from `acli jira filter list` or, with the API
    token, the REST API, both lists side by side."""

    def with_acli() -> list[list[dict[str, Any]]]:
        answers = conf.side_by_side(lambda flag: json.loads(jira.acli("jira", "filter", "list", flag, "--json")), ["--my", "--favourite"])
        return [found.get("values") or [] for found in answers]

    def with_rest() -> list[list[dict[str, Any]]]:
        return jira.get_all(jira.my_email(), ["/rest/api/3/filter/my", "/rest/api/3/filter/favourite"])

    filters = {}
    for found in jira.either(with_acli, with_rest):
        for f in found:
            if f.get("jql"):
                filters[str(f["id"])] = {"id": str(f["id"]), "name": f.get("name") or f"Filter {f['id']}", "jql": f["jql"]}
    return list(filters.values())


def my_tickets() -> list[dict[str, str]]:
    """The user's open tickets in every project, newest change first, as [{key, summary, status}], for the plugin's
    "Jira: My Tickets" action."""
    query = "assignee = currentUser() AND statusCategory != Done ORDER BY updated DESC"

    def with_acli() -> list[dict[str, Any]]:
        return json.loads(
            jira.acli("jira", "workitem", "search", "--jql", query, "--fields", "key,summary,status", "--limit", "100", "--json")
        )

    def with_rest() -> list[dict[str, Any]]:
        path = f"/rest/api/3/search/jql?jql={urllib.parse.quote(query)}&fields=summary,status&maxResults=100"
        return json.loads(jira.rest(jira.my_email(), "GET", path)).get("issues") or []

    issues = jira.either(with_acli, with_rest)
    return [{"key": i["key"], "summary": i["fields"]["summary"], "status": i["fields"]["status"]["name"]} for i in issues]


def board_columns(email: str, board: str) -> tuple[list[tuple[str, list[str]]], dict[str, Any]]:
    """The columns of a Jira board as [(title, [status names])], and its WIP limits. Needs the API token.

    The limits are {"columns": {title: [min, max]}, "subtasks": whether subtasks count}. They are empty when a classic board
    does not enforce them (constraint type "none"), even when columns have numbers set. A team-managed board (type "simple")
    has no constraint type and always says "none", so its numbers count: someone set them.
    """
    config, statuses = jira.get_all(email, [f"/rest/agile/1.0/board/{board}/configuration", "/rest/api/3/status"])
    names = {s["id"]: s["name"] for s in statuses}
    columns = config["columnConfig"]["columns"]
    layout = [(c["name"], [names[s["id"]] for s in c["statuses"] if s["id"] in names]) for c in columns]
    constraint = config["columnConfig"].get("constraintType") or "none"
    limits = {c["name"]: [c.get("min"), c.get("max")] for c in columns if c.get("min") is not None or c.get("max") is not None}
    enforced = constraint != "none" or config.get("type") == "simple"
    return layout, {"columns": limits, "subtasks": constraint == "issueCount"} if enforced and limits else {}


COLUMNS_TTL = 600  # seconds a board's columns and limits are used again before a refresh loads them anew
_columns: dict[tuple[str, str], tuple[float, tuple[list[tuple[str, list[str]]], dict[str, Any]]]] = {}


def recent_board_columns(email: str, board: str, now: float | None = None) -> tuple[list[tuple[str, list[str]]], dict[str, Any]]:
    """`board_columns`, kept for COLUMNS_TTL seconds per account and board, until a login (forget_board_columns). They
    rarely change, and loading them takes two calls, one of which lists every status of the site. Needs the API token."""
    now = time.time() if now is None else now
    key = (email, board)
    kept = _columns.get(key)
    if kept and now - kept[0] < COLUMNS_TTL:
        return kept[1]
    found = board_columns(email, board)
    _columns[key] = (now, found)
    return found


_kinds: dict[tuple[str, str], str] = {}


def recent_board_kind(email: str, board: str) -> str:
    """The kind of the Jira board `board`: "scrum" (has sprints), "kanban" or "simple" (a team-managed board, which has none).
    A board does not change its kind, so it is asked once per account and board, until a login (forget_board_columns). Empty
    when Jira does not say, and then a refresh asks again. Needs the API token."""
    key = (email, board)
    if key not in _kinds:
        try:
            _kinds[key] = json.loads(jira.rest(email, "GET", f"/rest/agile/1.0/board/{board}"))["type"]
        except (RuntimeError, ValueError, KeyError):
            return ""
    return _kinds[key]


def forget_board_columns() -> None:
    """Forgets the columns and kinds that this module kept, for a login to another site."""
    _columns.clear()
    _kinds.clear()


def active_sprints(email: str, board: str) -> list[dict[str, str]]:
    """The active sprints of a scrum board as {name, goal, end}. Empty for a board without sprints. Needs the API token."""
    try:
        values = json.loads(jira.rest(email, "GET", f"/rest/agile/1.0/board/{board}/sprint?state=active"))["values"]
    except (RuntimeError, ValueError, KeyError):
        return []
    return [{"name": v.get("name", ""), "goal": v.get("goal") or "", "end": (v.get("endDate") or "")[:10]} for v in values]
