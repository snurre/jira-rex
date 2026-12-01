"""Jira access: acli, the REST API with the API token, the site and the login."""

import base64
import concurrent.futures
import contextlib
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any, TypeVar

from . import conf, system

T = TypeVar("T")

TOOL_TIMEOUT = 120  # seconds a command-line tool may take; a hung one must not stop refreshes for good


def run_tool(name: str, *args: str) -> str:
    """Runs a command-line tool and returns its output. Raises RuntimeError with the tool's last line of output when it
    fails, when it takes longer than TOOL_TIMEOUT, and when it is not installed, so callers need to handle only one kind
    of error. The tool gets no input: a tool that asks a question fails at once instead of reading the board's keys."""
    try:
        r = subprocess.run([name, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=TOOL_TIMEOUT, check=False)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"{os.path.basename(name)} did not answer within {TOOL_TIMEOUT} seconds") from e
    except OSError as e:
        raise RuntimeError(f"cannot run {os.path.basename(name)} ({e.strerror or e}); is it installed?") from e
    if r.returncode:
        out = (r.stdout + r.stderr).strip()
        raise RuntimeError(out.splitlines()[-1] if out else f"{os.path.basename(name)} failed")
    return r.stdout


def acli(*args: str) -> str:
    """Runs acli. Raises RuntimeError without running it when the `auth` option turns acli off, so a fallback to acli fails
    at once."""
    if not acli_allowed():
        raise RuntimeError("acli is turned off by the auth option")
    return run_tool("acli", *args)


def fetch(query: str) -> list[conf.Card]:
    raw = json.loads(
        acli(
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
        data = json.loads(rest(email, "GET", f"/rest/api/3/search/jql?jql={urllib.parse.quote(query)}&fields=parent&maxResults=500{page}"))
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
        data = json.loads(rest(email, "GET", f"/rest/api/3/search/jql?jql={urllib.parse.quote(query)}&fields=key&maxResults={FLAG_BATCH}"))
        flagged |= {issue["key"] for issue in data.get("issues") or []}
    return flagged


def mark_flagged(email: str, cards: list[conf.Card]) -> None:
    """Sets `flagged` on each card. Without the API token, no card shows as flagged."""
    with contextlib.suppress(RuntimeError, ValueError, KeyError):
        flagged = fetch_flagged(email, [card["key"] for card in cards])
        for card in cards:
            card["flagged"] = card["key"] in flagged


_flag_field: list[str] = []  # the id of the site's "Flagged" field, found once per run


def flag_field(email: str) -> str:
    """The id of the "Flagged" field, which differs between sites. Found once per run. Needs the API token."""
    if not _flag_field:
        for field in json.loads(rest(email, "GET", "/rest/api/3/field")):
            if field.get("name") == "Flagged" and str(field.get("id", "")).startswith("customfield_"):
                _flag_field.append(field["id"])
                break
        else:
            raise RuntimeError("this site has no Flagged field")
    return _flag_field[0]


def rest_card_fields(email: str) -> str:
    """The fields of a REST card search: CARD_FIELDS and the "Flagged" field, so the flags come with the cards and need
    no search of their own. Without the "Flagged" field, CARD_FIELDS alone. Needs the API token."""
    try:
        return f"{CARD_FIELDS},{flag_field(email)}"
    except (RuntimeError, ValueError, KeyError, TypeError, AttributeError):  # cards without flags, rather than no cards
        return CARD_FIELDS


def set_flagged(email: str, key: str, flagged: bool) -> None:
    """Flags a ticket as an impediment, or removes its flag. Needs the API token."""
    value = [{"value": FLAG_VALUE}] if flagged else []
    rest(email, "PUT", f"/rest/api/3/issue/{key}", {"fields": {flag_field(email): value}})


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
        "flagged": bool(issue.get("flagged") or (_flag_field and fields.get(_flag_field[0]))),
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
        return json.loads(rest(email, "GET", f"{path}?startAt={start}&maxResults=100&fields={fields}&jql={query}"))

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
            sprints = json.loads(rest(email, "GET", f"/rest/agile/1.0/board/{board}/sprint?state=active,future&maxResults=50"))["values"]
        except RuntimeError:  # a kanban board has no sprints
            sprints = []

        def sprint_issues(sprint: dict[str, Any]) -> list[conf.Card]:
            return agile_issues(email, f"/rest/agile/1.0/sprint/{sprint['id']}/issue", f"{sprint['name']} ({sprint['state']})")

        return [card for cards in conf.side_by_side(sprint_issues, sprints) for card in cards] + backlog.result()


NO_LOGIN = "no Jira login: press p and choose Store a Jira API token"


def acli_allowed() -> bool:
    """Whether the `auth` option leaves acli on. With "token", the board never runs acli, for example where policy forbids it."""
    return os.environ.get("JIRA_BOARD_AUTH", "").strip().lower() != "token"


def uses_acli() -> bool:
    """Whether the board runs acli: the `auth` option allows it and it is installed."""
    return acli_allowed() and system.installed("acli")


def login_file() -> str:
    return os.path.join(system.config_base(), "jira-rex", "login.json")


def stored_login() -> dict[str, str]:
    """The email and site that `login` stored when acli could not tell them, or {}."""
    try:
        with open(login_file()) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return {name: data[name] for name in ("email", "site") if isinstance(data.get(name), str)} if isinstance(data, dict) else {}


def store_login(email: str, site_url: str) -> None:
    """Keeps the email and site of a login without acli, so that the next run finds the API token."""
    path = login_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(f"{path}.tmp", "w") as f:
        json.dump({"email": email, "site": site_url}, f)
    os.replace(f"{path}.tmp", path)


def normalize_site(text: str) -> str:
    """The https address of the Jira site that the user typed, such as "acme.atlassian.net", or "" when it has no host."""
    host = urllib.parse.urlsplit(text if "//" in text else f"//{text.strip()}").hostname
    return f"https://{host}" if host else ""


def configured_email() -> str:
    """The email that needs no acli: the `email` option, else the one `login` stored."""
    return os.environ.get("JIRA_BOARD_EMAIL", "").strip() or stored_login().get("email", "")


def token_ready() -> bool:
    """Whether an API token is stored for the email that needs no acli."""
    return has_token(configured_email())


def write_via_rest() -> bool:
    """Whether a write that has both ways goes through the REST API: when the board does not run acli, or an API token is
    stored. Decided before the write starts and never again after a failure, so a write is not done twice."""
    if not uses_acli():
        return True
    try:
        return has_token(my_email())
    except RuntimeError:
        return False


def login_available() -> bool:
    """Whether the board has a login to use: acli, or an API token for a known email."""
    return uses_acli() or token_ready()


def use_login(email: str, site_url: str) -> None:
    """Makes `email` and `site_url` the login of this run, before they are stored."""
    _email[:] = [email]
    _site[:] = [site_url]


def login_field(name: str) -> str:
    """A field of `acli jira auth status`, such as Email or Site. Raises RuntimeError when the board does not run acli."""
    if not uses_acli():
        raise RuntimeError(NO_LOGIN)
    for line in acli("jira", "auth", "status").splitlines():
        if line.strip().startswith(f"{name}:"):
            return line.split(":", 1)[1].strip()
    return ""


_email = []  # the email of the acli login, found once per run: each `acli jira auth status` takes over a second


def my_email() -> str:
    """The email of the account: the `email` option, else the one `login` stored, else the acli login. Found once per run,
    until reset_login()."""
    if not _email:
        _email.append(configured_email() or login_field("Email"))
    return _email[0]


def reset_login() -> None:
    """Forgets what the board found about the login: the email, the site, the account ID and the API token. After a
    login, the next call finds them again, so a login to another site or account takes effect at once."""
    for found in (_email, _site, _account, _flag_field, GH_LOGIN):
        found.clear()
    _token.clear()
    _no_token.clear()


_account = []  # the user's Jira account ID, found once per run


def my_account(email: str) -> str:
    """The user's Jira account ID, or "" when it cannot be found. From the REST API when the token works, else from one of
    the user's own tickets through acli. Found once per run."""
    if _account:  # found, or known not to be findable (""), in this run
        return _account[0]
    found = ""
    try:
        found = json.loads(rest(email, "GET", "/rest/api/3/myself")).get("accountId") or ""
    except (RuntimeError, ValueError):
        try:
            issues = json.loads(
                acli("jira", "workitem", "search", "--jql", "assignee = currentUser()", "--fields", "assignee", "--limit", "1", "--json")
            )
            found = ((issues[0].get("fields") or {}).get("assignee") or {}).get("accountId", "") if issues else ""
        except (RuntimeError, ValueError, IndexError, AttributeError):
            pass
    _account.append(found)  # also "": an account with no ticket of its own, so a search on every refresh finds nothing
    return found


def my_name(email: str) -> str:
    """The user's display name, from the REST API. Needs the API token, so it also checks that Jira accepts the token."""
    try:
        return json.loads(rest(email, "GET", "/rest/api/3/myself"))["displayName"]
    except (ValueError, KeyError) as e:
        raise RuntimeError(f"unexpected answer from Jira ({e})") from e


def auth_kind(message: str) -> str | None:
    """Which login an error message asks for: "acli" when acli is logged out, "token" when the API token is missing or
    rejected or the account is unknown without acli, else None."""
    text = message.lower()
    if "no api token" in text or "no jira login" in text or "http 401" in text:  # a REST error; its text can say "Unauthorized" too
        return "token"
    return "acli" if "unauthorized" in text or "auth login" in text else None


def check_login() -> str | None:
    """ "acli" when acli is not logged in, else None. Some acli errors, such as "failed to fetch work item details", do not
    say that the login is the cause, so this asks acli directly. None when the board does not run acli."""
    if not uses_acli():
        return None
    try:
        acli("jira", "auth", "status")
    except RuntimeError:
        return "acli"
    return None


_site = []


def site() -> str:
    """The Jira site URL: JIRA_BOARD_SITE, else the one `login` stored, else the site of the acli login. The site is one
    option for all projects, so this reads the environment, not the project on show, and threads may call it."""
    if not _site:
        url = os.environ.get("JIRA_BOARD_SITE") or stored_login().get("site") or f"https://{login_field('Site')}"
        _site.append(re.sub(r"^http://", "https://", url))  # the API token goes to this site, so never over plain http
    return _site[0].rstrip("/")


def ticket_url(key: str) -> str:
    """The address of ticket `key` on the Jira site."""
    return f"{site()}/browse/{key}"


def on_site(host: str) -> bool:
    """Whether `host` is the Jira site's host. Before the site is known, any atlassian.net site counts."""
    site_host = urllib.parse.urlsplit(_site[0]).hostname if _site else None
    return host == site_host or (not site_host and host.endswith(".atlassian.net"))


def fetch_rest(email: str, query: str) -> list[conf.Card]:
    """The cards of `query`, with their epics and flags, through the REST API. About five times faster than `acli`. Needs
    the API token."""
    cards, token, fields = [], "", rest_card_fields(email)
    while True:
        page = f"&nextPageToken={urllib.parse.quote(token)}" if token else ""
        data = json.loads(
            rest(email, "GET", f"/rest/api/3/search/jql?jql={urllib.parse.quote(query)}&fields={fields}&maxResults=100{page}")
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
    unavailable, its WIP limits and its active sprints, as the keys of fetch_all's result. The columns and the sprints load
    side by side."""
    extras: dict[str, Any] = {"limits": {}}
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        sprints = pool.submit(active_sprints, email, board)
        try:
            layout, extras["limits"] = board_columns(email, board)
            if not own_columns:
                extras["layout"] = layout
        except (RuntimeError, ValueError, KeyError) as e:
            if not own_columns:
                extras["note"] = f"Board columns unavailable ({e}); showing the statuses found"
        extras["sprints"] = sprints.result()
    return extras


def fetch_all(me: str, query: str, own_columns: bool, board: str, backlog: str = "") -> dict[str, Any]:
    """Everything a refresh brings in: the cards of `query`, the columns of the Jira board when `board` is set and the
    columns are not (`own_columns`), the board's WIP limits and active sprints, and the user's email. With a `backlog` board
    id, the cards are what Jira's backlog page of that board shows. The independent calls run side by side. Takes its
    settings as arguments because it runs in a thread while the board on show may change."""
    result = {"me": me or my_email(), "cards": [], "layout": None, "note": "", "limits": {}, "sprints": []}
    with concurrent.futures.ThreadPoolExecutor() as pool:
        account = pool.submit(my_account, result["me"])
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
    users = json.loads(rest(email, "GET", f"/rest/api/3/user/assignable/search?project={project}&maxResults=200"))
    return [u for u in users if u.get("accountType") == "atlassian" and u.get("active", True)]


def board_sprints(email: str, board: str) -> list[dict[str, Any]]:
    """The active and future sprints of a board, active first, as {id, name, state}. Needs the API token."""
    values = json.loads(rest(email, "GET", f"/rest/agile/1.0/board/{board}/sprint?state=active,future&maxResults=50"))["values"]
    return [{"id": v["id"], "name": v["name"], "state": v["state"]} for v in values]


def ticket_types(project: dict[str, Any], default: str, subtasks: bool = False) -> list[str]:
    """The issue types a ticket can be created as, `default` first. Only subtask types with `subtasks`, else none of them.
    `project` is `acli jira project view --json`."""
    names = [t["name"] for t in project.get("issueTypes", []) if bool(t.get("subtask")) == subtasks]
    return sorted(names, key=lambda name: name != default) or ([] if subtasks else [default])


def fetch_development(email: str, issue_id: str) -> dict[str, list[Any]]:
    """The pull requests and branches linked to an issue, from Jira's development panel, as {"pulls": [...], "branches":
    [...]}. Needs the API token. The panel's API (dev-status) is not public, so the board treats a failure as no data."""
    summary = json.loads(rest(email, "GET", f"/rest/dev-status/latest/issue/summary?issueId={issue_id}")).get("summary") or {}
    kinds = {kind for part in ("pullrequest", "branch") for kind in ((summary.get(part) or {}).get("byInstanceType") or {})}

    def details(kind: str) -> list[dict[str, Any]]:
        query = f"issueId={issue_id}&applicationType={urllib.parse.quote(kind)}&dataType=pullrequest"
        return json.loads(rest(email, "GET", f"/rest/dev-status/latest/issue/detail?{query}")).get("detail") or []

    found = [detail for each in conf.side_by_side(details, sorted(kinds)) for detail in each]
    return {
        "pulls": [pull for detail in found for pull in detail.get("pullRequests") or []],
        "branches": [branch for detail in found for branch in detail.get("branches") or []],
    }


def fetch_remote_links(email: str, key: str) -> list[dict[str, str]]:
    """The web links of a ticket, from the Links panel of its Jira page (a Confluence page, a pull request or any
    address), as [{"title", "url"}] in Jira's order. Needs the API token."""
    links = json.loads(rest(email, "GET", f"/rest/api/3/issue/{key}/remotelink"))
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
    email = email or my_email()
    with concurrent.futures.ThreadPoolExecutor() as pool:
        flagged = pool.submit(fetch_flagged, email, [key])
        development = pool.submit(fetch_development, email, issue_id) if issue_id else None
        try:
            issue = json.loads(rest(email, "GET", f"/rest/api/3/issue/{key}?fields={DETAIL_FIELDS}"))
        except (RuntimeError, ValueError):
            issue = json.loads(acli("jira", "workitem", "view", key, "--fields", DETAIL_FIELDS, "--json"))
        with contextlib.suppress(RuntimeError, ValueError, KeyError):
            same = development is not None and str(issue["id"]) == issue_id  # a key can move to another ticket
            issue["development"] = development.result() if same and development else fetch_development(email, issue["id"])
        with contextlib.suppress(RuntimeError, ValueError, KeyError):
            issue["flagged"] = key in flagged.result()
    return issue


_token: dict[str, str] = {}  # email: the API token of that account, read from the Keychain once per run
NO_TOKEN = "no API token: press p and choose Store a Jira API token"  # noqa: S105 (a message, not a token)


_no_token: dict[str, float] = {}  # email: when the Keychain last had no token for it


def api_token(email: str) -> str:
    """The API token of the account `email`, from the system's secret store (system.read_secret: the Keychain on macOS).
    Read once, because each read starts a process. The token is stored per account (`login` stores it with the email),
    so another account's token is never sent. When there is none, that answer holds for a minute, so features that need
    a token do not ask every time."""
    if email in _no_token and time.monotonic() - _no_token[email] < 60:
        raise RuntimeError(NO_TOKEN)
    if email not in _token:
        try:
            token = system.read_secret("rex-jira", email)
        except OSError as e:
            raise RuntimeError(f"cannot read {system.SECRET_STORE} ({e})") from e
        if not token:
            _no_token[email] = time.monotonic()
            raise RuntimeError(NO_TOKEN)
        _token[email] = token
    return _token[email]


def has_token(email: str) -> bool:
    """Whether the Keychain holds an API token for `email`."""
    try:
        return bool(email and api_token(email))
    except RuntimeError:
        return False


RETRIES = 3  # extra tries after HTTP 429 (too many requests) or 503 (unavailable)
RETRY_WAIT_MAX = 10.0  # seconds; a longer Retry-After gives up instead of freezing the board


def retry_wait(error: urllib.error.HTTPError, attempt: int) -> float | None:
    """Seconds to wait before trying again after `error`, or None to give up: Jira's Retry-After when it sends one, else
    1, 2, 4 seconds. Only HTTP 429 and 503 are tried again, at most RETRIES times."""
    if error.code not in (429, 503) or attempt >= RETRIES:
        return None
    try:
        wait = float(error.headers.get("Retry-After") or 2**attempt)
    except ValueError:
        wait = 2.0**attempt
    return wait if wait <= RETRY_WAIT_MAX else None


def rest(email: str, method: str, path: str, body: dict[str, Any] | str | None = None) -> bytes:
    """Calls the Jira REST API and returns the response body. `body` is sent as JSON: an object, or a string for the
    endpoints that take one. Tries again when Jira says it is busy (HTTP 429 or 503), and once with the token in the
    Keychain when Jira rejects the one read before (HTTP 401), because `login` may have stored a new one meanwhile."""
    token = api_token(email)
    auth = base64.b64encode(f"{email}:{token}".encode()).decode()
    attempt, reread = 0, False
    while True:
        req = urllib.request.Request(  # noqa: S310 (the URL is the user's Jira site)
            f"{site()}{path}",
            data=json.dumps(body).encode() if body else None,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        req.add_unredirected_header("Authorization", f"Basic {auth}")  # urllib copies other headers to a redirect, maybe to another host
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 401 and not reread:
                reread = True
                _token.pop(email, None)
                try:
                    fresh = api_token(email)
                except RuntimeError:
                    fresh = token
                if fresh != token:
                    token, auth = fresh, base64.b64encode(f"{email}:{fresh}".encode()).decode()
                    continue
            wait = retry_wait(e, attempt)
            if wait is None:
                raise RuntimeError(f"HTTP {e.code} {e.read()[:150].decode(errors='replace')}") from e
            time.sleep(wait)
            attempt += 1
        except urllib.error.URLError as e:
            raise RuntimeError(str(e.reason)) from e


def allowed_statuses(email: str, key: str) -> set[str]:
    """The statuses that the ticket `key` can move to now, from the transitions its workflow allows. Needs the API token."""
    answer = json.loads(rest(email, "GET", f"/rest/api/3/issue/{urllib.parse.quote(key)}/transitions"))
    return {t["to"]["name"] for t in answer.get("transitions", [])}


def transition_ticket(email: str, key: str, status: str) -> None:
    """Moves a ticket to `status`. Through the REST API, which takes the id of the workflow's transition to that status
    (0.8 to 1.3 s, where `acli` takes 4 to 8 s), or through `acli` when there is no API token."""
    if not has_token(email):
        acli("jira", "workitem", "transition", "--key", key, "--status", status, "--yes")
        return
    path = f"/rest/api/3/issue/{urllib.parse.quote(key)}/transitions"
    try:
        moves = json.loads(rest(email, "GET", path)).get("transitions", [])
        move = next((m for m in moves if m["to"]["name"].lower() == status.lower()), None)
        transition_id = move["id"] if move else ""
    except (ValueError, KeyError) as e:
        raise RuntimeError(f"unexpected answer from Jira ({e})") from e
    if not transition_id:
        raise RuntimeError(f"the workflow does not allow {key} → {status}")
    rest(email, "POST", path, {"transition": {"id": transition_id}})


def assign_ticket(email: str, key: str, who: str | None) -> None:
    """Assigns a ticket to `who`: an account ID, "@me", "default" (the project's automatic assignee), or None to remove
    the assignee. Through the REST API, or through `acli` without the API token and for an email address, which only
    `acli` accepts."""
    token = has_token(email)
    account = {"@me": my_account(email) if token else "", "default": "-1"}.get(who or "", who)
    if token and (who is None or (account and "@" not in account)):
        rest(email, "PUT", f"/rest/api/3/issue/{urllib.parse.quote(key)}/assignee", {"accountId": account})
    else:
        acli("jira", "workitem", "assign", "--key", key, *(["--remove-assignee"] if who is None else ["--assignee", who]), "--yes")


def edit_ticket(email: str, key: str, body: dict[str, Any], *acli_args: str) -> None:
    """Edits a ticket with the REST `body` ({"fields": ...} or {"update": ...}), or with `acli … edit` and `acli_args`
    when there is no API token."""
    if has_token(email):
        rest(email, "PUT", f"/rest/api/3/issue/{urllib.parse.quote(key)}", body)
    else:
        acli("jira", "workitem", "edit", "--key", key, *acli_args, "--yes")


def comment_ticket(email: str, key: str, text: str) -> None:
    """Adds a comment of plain text, as `acli` does, through the REST API or, without the API token, through `acli`."""
    if not has_token(email):
        acli("jira", "workitem", "comment", "create", "--key", key, "--body", text)
        return
    doc = {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]}
    rest(email, "POST", f"/rest/api/3/issue/{urllib.parse.quote(key)}/comment", {"body": doc})


def load_priorities(email: str) -> list[str]:
    """The priority names of the site, highest first. Needs the API token."""
    return [p["name"] for p in json.loads(rest(email, "GET", "/rest/api/3/priority"))]


def rank_api(email: str, key: str, neighbour: str, before: bool) -> None:
    rest(
        email,
        "PUT",
        "/rest/agile/1.0/issue/rank",
        {"issues": [key], "rankBeforeIssue" if before else "rankAfterIssue": neighbour},
    )


def each_key(keys: list[str], change: Callable[[str], object]) -> None:
    """Runs `change` for each key, a few side by side. Raises one RuntimeError that names every key that failed, after
    trying all of them."""

    def attempt(key: str) -> str:
        try:
            change(key)
            return ""
        except RuntimeError as e:
            return f"{key}: {e}" if len(keys) > 1 else str(e)

    failed = [error for error in conf.side_by_side(attempt, keys) if error]
    if failed:
        raise RuntimeError("; ".join(failed))


def label_ticket(email: str, key: str, label: str, remove: bool) -> None:
    """Adds the label to a ticket, or removes it with `remove`."""
    body = {"update": {"labels": [{"remove" if remove else "add": label}]}}
    edit_ticket(email, key, body, "--remove-labels" if remove else "--labels", label)


def set_ticket_priority(email: str, key: str, priority: str) -> None:
    """Sets a ticket's priority by its name. Needs the API token."""
    rest(email, "PUT", f"/rest/api/3/issue/{key}", {"fields": {"priority": {"name": priority}}})


def sprint_tickets(email: str, keys: list[str], sprint: str | None) -> None:
    """Moves the tickets into the sprint with this id, or to the backlog when `sprint` is None, in one call. Needs the API
    token."""
    path = "/rest/agile/1.0/backlog/issue" if sprint is None else f"/rest/agile/1.0/sprint/{sprint}/issue"
    rest(email, "POST", path, {"issues": keys})


def watch_ticket(email: str, key: str, account: str = "") -> bool:
    """Starts watching the ticket, or stops when the user watches it already. Returns whether the user watches it now.
    `account` is the user's account ID, loaded when empty. Needs the API token, because acli cannot add a watcher."""
    try:
        watching = json.loads(rest(email, "GET", f"/rest/api/3/issue/{key}/watchers")).get("isWatching")
        account = account or json.loads(rest(email, "GET", "/rest/api/3/myself"))["accountId"]
    except (ValueError, KeyError) as e:
        raise RuntimeError(f"unexpected answer from Jira ({e})") from e
    if watching:
        rest(email, "DELETE", f"/rest/api/3/issue/{key}/watchers?accountId={urllib.parse.quote(account)}")
        return False
    rest(email, "POST", f"/rest/api/3/issue/{key}/watchers", account)
    return True


def load_link_types() -> list[str]:
    """The names of the site's link types, such as "Blocks"."""
    try:
        answer = either(
            lambda: acli("jira", "workitem", "link", "type", "--json"),
            lambda: rest(my_email(), "GET", "/rest/api/3/issueLinkType"),
        )
        return [t["name"] for t in json.loads(answer)["issueLinkTypes"]]
    except (ValueError, KeyError, TypeError) as e:
        raise RuntimeError(f"could not read the link types: {e}") from e


def link_tickets(out_key: str, in_key: str, link_type: str) -> None:
    """Links two tickets with the link type, `out_key` as the outward ticket. Through the REST API or `acli`, see
    write_via_rest()."""
    if not write_via_rest():
        acli("jira", "workitem", "link", "create", "--out", out_key, "--in", in_key, "--type", link_type)
        return
    body = {"type": {"name": link_type}, "outwardIssue": {"key": out_key}, "inwardIssue": {"key": in_key}}
    rest(my_email(), "POST", "/rest/api/3/issueLink", body)


def load_description(key: str) -> dict[str, Any] | None:
    """A ticket's description as ADF, or None when it has none."""
    out = either(
        lambda: acli("jira", "workitem", "view", key, "--fields", "description", "--json"),
        lambda: rest(my_email(), "GET", f"/rest/api/3/issue/{urllib.parse.quote(key)}?fields=description"),
    )
    try:
        return (json.loads(out).get("fields") or {}).get("description")
    except ValueError as e:
        raise RuntimeError(str(e)) from e


def text_doc(text: str) -> dict[str, Any] | None:
    """Plain text as an ADF document: a paragraph for each block between blank lines, and a hard break for each line break
    inside a block, as the details view draws a description. None for empty text, which clears the description."""
    paragraphs = []
    for block in re.split(r"\n\s*\n", text.strip("\n")):
        if not block.strip():
            continue
        content: list[dict[str, Any]] = []
        for n, line in enumerate(block.split("\n")):
            content += ([{"type": "hardBreak"}] if n else []) + ([{"type": "text", "text": line}] if line else [])
        paragraphs.append({"type": "paragraph", "content": content})
    return {"type": "doc", "version": 1, "content": paragraphs} if paragraphs else None


def save_description(key: str, text: str) -> None:
    """Replaces a ticket's description with plain text. Through the REST API or `acli`, see write_via_rest()."""
    if write_via_rest():
        rest(my_email(), "PUT", f"/rest/api/3/issue/{urllib.parse.quote(key)}", {"fields": {"description": text_doc(text)}})
        return
    with tempfile.NamedTemporaryFile("w", suffix=".txt", prefix=f"{key}-", delete=False) as f:
        f.write(text + "\n")
    try:
        acli("jira", "workitem", "edit", "--key", key, "--description-file", f.name, "--yes")
    finally:
        os.remove(f.name)


def load_project(project: str) -> dict[str, Any]:
    """The project as `acli jira project view` or the REST API describes it, with its ticket types (`issueTypes`). Empty
    when the answer is not JSON."""
    out = either(
        lambda: acli("jira", "project", "view", "--key", project, "--json"),
        lambda: rest(my_email(), "GET", f"/rest/api/3/project/{urllib.parse.quote(project)}"),
    )
    try:
        return json.loads(out)
    except ValueError:
        return {}


def load_projects() -> list[dict[str, Any]]:
    """Every project the user can see, as dicts with a `key`, from `acli jira project list` or the REST API."""

    def with_acli() -> list[dict[str, Any]]:
        data = json.loads(acli("jira", "project", "list", "--paginate", "--json"))
        return data if isinstance(data, list) else []

    return either(with_acli, lambda: get_pages(my_email(), "/rest/api/3/project/search"))


def create_args(project: str, kind: str, summary: str, draft: dict[str, Any]) -> list[str]:
    """The `acli jira workitem create` arguments for a new ticket. Priority, sprint and status are set after creating it."""
    args = ["jira", "workitem", "create", "--project", project, "--type", kind, "--summary", summary]
    if draft["description"]:
        args += ["--description", draft["description"]]
    if draft["assignee"]:
        args += ["--assignee", draft["assignee"][0]]
    if draft["labels"]:
        args += ["--label", ",".join(draft["labels"])]
    if draft["parent"]:
        args += ["--parent", draft["parent"]]
    return [*args, "--json"]


def create_fields(email: str, project: str, kind: str, summary: str, draft: dict[str, Any]) -> dict[str, Any]:
    """The REST `fields` of a new ticket, from the same draft as create_args(). Raises RuntimeError when the assignee
    cannot be turned into an account ID, before anything is created. "default" leaves the assignee to the project."""
    fields: dict[str, Any] = {"project": {"key": project}, "issuetype": {"name": kind}, "summary": summary}
    if draft["description"]:
        fields["description"] = text_doc(draft["description"])
    who = draft["assignee"][0] if draft["assignee"] else ""
    if who == "@me":
        who = my_account(email)
        if not who:
            raise RuntimeError("could not find your account ID to assign the ticket to you")
    if "@" in who:
        raise RuntimeError(f"cannot assign to {who}: without acli, choose the person from the list")
    if who and who != "default":
        fields["assignee"] = {"accountId": who}
    if draft["labels"]:
        fields["labels"] = draft["labels"]
    if draft["parent"]:
        fields["parent"] = {"key": draft["parent"]}
    return fields


def create_ticket(project: str, kind: str, summary: str, draft: dict[str, Any]) -> str | None:
    """Creates a ticket from the draft (see create_args) and returns its key, or None when Jira does not say it. Through the
    REST API or `acli`, see write_via_rest()."""
    if write_via_rest():
        email = my_email()
        out = rest(email, "POST", "/rest/api/3/issue", {"fields": create_fields(email, project, kind, summary, draft)})
    else:
        out = acli(*create_args(project, kind, summary, draft))
    try:
        return json.loads(out)["key"]
    except (ValueError, KeyError):
        return None


def finish_new_ticket(email: str, key: str, draft: dict[str, Any]) -> list[str]:
    """Sets the draft's priority, sprint and status on a new ticket, which acli cannot set when it creates one. Returns a
    problem for each one that failed, such as "sprint: HTTP 400"."""
    problems = []
    if draft["priority"]:
        try:
            set_ticket_priority(email, key, draft["priority"])
        except RuntimeError as e:
            problems.append(f"priority: {e}")
    if draft["sprint"]:
        try:
            sprint_tickets(email, [key], draft["sprint"][0])
        except RuntimeError as e:
            problems.append(f"sprint: {e}")
    if draft["status"]:
        try:
            transition_ticket(email, key, draft["status"])
        except RuntimeError as e:
            problems.append(f"status: {e}")
    return problems


def either(with_acli: Callable[[], T], with_rest: Callable[[], T]) -> T:
    """Reads through `with_acli` when the board runs acli, else through `with_rest`, which needs the API token. When acli
    fails and a token is stored, `with_rest` runs instead, so a logged-out acli does not stop a read. For reads only: a
    write that fails must not run twice."""
    if not uses_acli():
        return with_rest()
    try:
        return with_acli()
    except RuntimeError:
        try:
            usable = has_token(my_email())
        except RuntimeError:
            usable = False
        if not usable:
            raise
        return with_rest()


def get_pages(email: str, path: str) -> list[Any]:
    """Every item of a paged REST list, one request per page, that answers {"values": [...], "isLast": bool}. Needs the
    API token."""
    items: list[Any] = []
    while True:
        page = json.loads(rest(email, "GET", f"{path}?maxResults=50&startAt={len(items)}"))
        found = page.get("values") or []
        items += found
        if page.get("isLast", True) or not found:
            return items


def load_boards() -> list[dict[str, Any]]:
    """Every board the user can see, as {id, name, type, location}, from `acli jira board search` or, with the API
    token, the agile REST API."""

    def with_rest() -> list[dict[str, Any]]:
        found = get_pages(my_email(), "/rest/agile/1.0/board")
        return [{**b, "location": (b.get("location") or {}).get("displayName", "")} for b in found]  # acli's location is the text

    def with_acli() -> list[dict[str, Any]]:
        data = json.loads(acli("jira", "board", "search", "--paginate", "--json"))
        return data.get("values", []) if isinstance(data, dict) else data

    return either(with_acli, with_rest)


def board_jql(kind: str, filter_id: str | int, sub_query: str = "") -> str:
    """What a board shows: its filter and the board's extra query (`sub_query`, which a Kanban board can have), limited to
    the open sprint on a scrum board, and what finished recently."""
    current = "sprint in openSprints()" if kind == "scrum" else "statusCategory != Done"
    scope = f"filter = {filter_id}" + (f" AND ({sub_query})" if sub_query else "")
    return f"{scope} AND ({current} OR (statusCategory = Done AND resolved >= -{conf.DONE_DAYS or 7}d))"


def get_all(email: str, paths: list[str]) -> list[Any]:
    """The JSON answers to GET requests of `paths`, which do not depend on each other, loaded side by side. Needs the API
    token."""
    return conf.side_by_side(lambda path: json.loads(rest(email, "GET", path)), paths)


def board_settings(email: str, board_id: str) -> conf.Settings:
    """Settings for a project that shows one Jira board: its name, columns, query and project key. Needs the API token."""
    info, config = get_all(email, [f"/rest/agile/1.0/board/{board_id}", f"/rest/agile/1.0/board/{board_id}/configuration"])
    sub_query = (config.get("subQuery") or {}).get("query") or ""
    settings = {"NAME": info["name"], "BOARD": str(board_id), "JQL": board_jql(info["type"], config["filter"]["id"], sub_query)}
    key = (info.get("location") or {}).get("projectKey")
    return {**settings, "PROJECT": key} if key else settings


def load_filters() -> list[dict[str, str]]:
    """Your own and your favourite saved Jira filters, as {id, name, jql}, from `acli jira filter list` or, with the API
    token, the REST API, both lists side by side."""

    def with_acli() -> list[list[dict[str, Any]]]:
        answers = conf.side_by_side(lambda flag: json.loads(acli("jira", "filter", "list", flag, "--json")), ["--my", "--favourite"])
        return [found.get("values") or [] for found in answers]

    def with_rest() -> list[list[dict[str, Any]]]:
        return get_all(my_email(), ["/rest/api/3/filter/my", "/rest/api/3/filter/favourite"])

    filters = {}
    for found in either(with_acli, with_rest):
        for f in found:
            if f.get("jql"):
                filters[str(f["id"])] = {"id": str(f["id"]), "name": f.get("name") or f"Filter {f['id']}", "jql": f["jql"]}
    return list(filters.values())


def my_tickets() -> list[dict[str, str]]:
    """The user's open tickets in every project, newest change first, as [{key, summary, status}], for the plugin's
    "Jira: My Tickets" action."""
    query = "assignee = currentUser() AND statusCategory != Done ORDER BY updated DESC"

    def with_acli() -> list[dict[str, Any]]:
        return json.loads(acli("jira", "workitem", "search", "--jql", query, "--fields", "key,summary,status", "--limit", "100", "--json"))

    def with_rest() -> list[dict[str, Any]]:
        path = f"/rest/api/3/search/jql?jql={urllib.parse.quote(query)}&fields=summary,status&maxResults=100"
        return json.loads(rest(my_email(), "GET", path)).get("issues") or []

    issues = either(with_acli, with_rest)
    return [{"key": i["key"], "summary": i["fields"]["summary"], "status": i["fields"]["status"]["name"]} for i in issues]


def board_columns(email: str, board: str) -> tuple[list[tuple[str, list[str]]], dict[str, Any]]:
    """The columns of a Jira board as [(title, [status names])], and its WIP limits. Needs the API token.

    The limits are {"columns": {title: [min, max]}, "subtasks": whether subtasks count}. They are empty when a classic board
    does not enforce them (constraint type "none"), even when columns have numbers set. A team-managed board (type "simple")
    has no constraint type and always says "none", so its numbers count: someone set them.
    """
    config, statuses = get_all(email, [f"/rest/agile/1.0/board/{board}/configuration", "/rest/api/3/status"])
    names = {s["id"]: s["name"] for s in statuses}
    columns = config["columnConfig"]["columns"]
    layout = [(c["name"], [names[s["id"]] for s in c["statuses"] if s["id"] in names]) for c in columns]
    constraint = config["columnConfig"].get("constraintType") or "none"
    limits = {c["name"]: [c.get("min"), c.get("max")] for c in columns if c.get("min") is not None or c.get("max") is not None}
    enforced = constraint != "none" or config.get("type") == "simple"
    return layout, {"columns": limits, "subtasks": constraint == "issueCount"} if enforced and limits else {}


def active_sprints(email: str, board: str) -> list[dict[str, str]]:
    """The active sprints of a scrum board as {name, goal, end}. Empty for a board without sprints. Needs the API token."""
    try:
        values = json.loads(rest(email, "GET", f"/rest/agile/1.0/board/{board}/sprint?state=active"))["values"]
    except (RuntimeError, ValueError, KeyError):
        return []
    return [{"name": v.get("name", ""), "goal": v.get("goal") or "", "end": (v.get("endDate") or "")[:10]} for v in values]


GH_LOGIN = []  # set when gh said it is logged out, so the board list offers to log in again

PAGE_URL = re.compile(
    r"https://([^/?#]+)/wiki/(?:spaces/[^/?#]+/pages/(?:edit-v2/)?(\d+)|x/([\w-]+)|pages/viewpage\.action\?pageId=(\d+))(?:[/?#&].*)?"
)
PULL_URL = re.compile(r"https://github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)(?:[/?#].*)?")
PULL_FIELDS = "title,state,isDraft,author,updatedAt,reviewDecision,additions,deletions,headRefName,baseRefName,body,statusCheckRollup"
GH_MISSING, GH_LOGGED_OUT = "gh is not installed", "gh is logged out"


def page_id(url: str) -> str | None:
    """The id of a Confluence page that `url` links to on the Atlassian site, or None. It reads the long form
    (https://acme.atlassian.net/wiki/spaces/ENG/pages/123/Title), the edit form, the short form (/wiki/x/kIINxQ, which
    encodes the id) and the old viewpage.action?pageId=123 form. Before the site is known, any atlassian.net site
    counts."""
    match = PAGE_URL.fullmatch(url)
    if not match or not on_site(match.group(1)):
        return None
    if match.group(3):
        try:
            return str(int.from_bytes(base64.urlsafe_b64decode(match.group(3) + "=" * (-len(match.group(3)) % 4)), "little"))
        except ValueError:
            return None
    return match.group(2) or match.group(4)


def load_page(email: str, page: str | None) -> dict[str, Any]:
    """A Confluence page for a hover preview, as {title, space, updated, body}: its title, the name of its space, the
    date of its last version and the first blocks of its body (ADF). Needs the API token."""
    data = json.loads(rest(email, "GET", f"/wiki/api/v2/pages/{page}?body-format=atlas_doc_format&include-version=true"))
    try:
        space = json.loads(rest(email, "GET", f"/wiki/api/v2/spaces/{data['spaceId']}")).get("name", "")
    except (RuntimeError, ValueError, KeyError):
        space = ""
    try:
        body = json.loads(((data.get("body") or {}).get("atlas_doc_format") or {}).get("value") or "{}")
    except ValueError:
        body = {}
    return {
        "title": data.get("title", ""),
        "space": space,
        "updated": ((data.get("version") or {}).get("createdAt") or "")[:10],
        "body": {"type": "doc", "content": (body.get("content") or [])[:8]},  # enough for a preview, cheap to draw
    }


def load_pull(url: str) -> dict[str, Any]:
    """A GitHub pull request for a hover preview, from `gh pr view`, with the fields in PULL_FIELDS and its "name",
    such as acme/web#12. When gh is missing or logged out, the error says how to fix it from the board."""
    match = PULL_URL.fullmatch(url)
    if not match:
        raise RuntimeError("not a pull request link")
    owner, repo, number = match.groups()
    if not system.installed("gh"):
        raise RuntimeError(GH_MISSING)
    try:
        pull = json.loads(run_tool("gh", "pr", "view", number, "-R", f"{owner}/{repo}", "--json", PULL_FIELDS))
    except RuntimeError as e:
        if "auth login" in str(e) or "not logged" in str(e).lower() or "HTTP 401" in str(e):
            GH_LOGIN[:] = [True]
            raise RuntimeError(GH_LOGGED_OUT) from e
        raise
    return {**pull, "name": f"{owner}/{repo}#{number}"}


def preview_kind(url: str) -> str | None:
    """The kind of web preview a link has: "page" for a Confluence page, "pull" for a GitHub pull request, else None."""
    return "page" if page_id(url) else "pull" if PULL_URL.fullmatch(url) else None


def load_preview(email: str, url: str) -> dict[str, Any]:
    """The data of the web preview of `url`: a Confluence page (needs the API token) or a GitHub pull request (needs
    `gh`)."""
    return load_page(email, page_id(url)) if preview_kind(url) == "page" else load_pull(url)
