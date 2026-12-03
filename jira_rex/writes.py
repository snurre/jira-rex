"""Changes to tickets in Jira, by acli or the REST API: moves, assignments, comments, labels, ranks, links and new tickets."""

import json
import os
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any, TypeVar

from . import conf, jira, reads

T = TypeVar("T")


def set_flagged(email: str, key: str, flagged: bool) -> None:
    """Flags a ticket as an impediment, or removes its flag. Needs the API token."""
    value = [{"value": reads.FLAG_VALUE}] if flagged else []
    jira.rest(email, "PUT", f"/rest/api/3/issue/{key}", {"fields": {reads.flag_field(email): value}})


def transition_ticket(email: str, key: str, status: str) -> None:
    """Moves a ticket to `status`. Through the REST API, which takes the id of the workflow's transition to that status
    (0.8 to 1.3 s, where `acli` takes 4 to 8 s), or through `acli` when there is no API token."""
    if not jira.has_token(email):
        jira.acli("jira", "workitem", "transition", "--key", key, "--status", status, "--yes")
        return
    path = f"/rest/api/3/issue/{urllib.parse.quote(key)}/transitions"
    try:
        moves = json.loads(jira.rest(email, "GET", path)).get("transitions", [])
        move = next((m for m in moves if m["to"]["name"].lower() == status.lower()), None)
        transition_id = move["id"] if move else ""
    except (ValueError, KeyError) as e:
        raise RuntimeError(f"unexpected answer from Jira ({e})") from e
    if not transition_id:
        raise RuntimeError(f"the workflow does not allow {key} → {status}")
    jira.rest(email, "POST", path, {"transition": {"id": transition_id}})


def assign_ticket(email: str, key: str, who: str | None) -> None:
    """Assigns a ticket to `who`: an account ID, "@me", "default" (the project's automatic assignee), or None to remove
    the assignee. Through the REST API, or through `acli` without the API token and for an email address, which only
    `acli` accepts."""
    token = jira.has_token(email)
    account = {"@me": jira.my_account(email) if token else "", "default": "-1"}.get(who or "", who)
    if token and (who is None or (account and "@" not in account)):
        jira.rest(email, "PUT", f"/rest/api/3/issue/{urllib.parse.quote(key)}/assignee", {"accountId": account})
    else:
        jira.acli("jira", "workitem", "assign", "--key", key, *(["--remove-assignee"] if who is None else ["--assignee", who]), "--yes")


def edit_ticket(email: str, key: str, body: dict[str, Any], *acli_args: str) -> None:
    """Edits a ticket with the REST `body` ({"fields": ...} or {"update": ...}), or with `acli … edit` and `acli_args`
    when there is no API token."""
    if jira.has_token(email):
        jira.rest(email, "PUT", f"/rest/api/3/issue/{urllib.parse.quote(key)}", body)
    else:
        jira.acli("jira", "workitem", "edit", "--key", key, *acli_args, "--yes")


def comment_ticket(email: str, key: str, text: str) -> None:
    """Adds a comment of plain text, as `acli` does, through the REST API or, without the API token, through `acli`."""
    if not jira.has_token(email):
        jira.acli("jira", "workitem", "comment", "create", "--key", key, "--body", text)
        return
    doc = {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]}
    jira.rest(email, "POST", f"/rest/api/3/issue/{urllib.parse.quote(key)}/comment", {"body": doc})


def rank_api(email: str, key: str, neighbour: str, before: bool) -> None:
    jira.rest(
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
        except Exception as e:  # an error of any kind must not stop the other keys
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
    jira.rest(email, "PUT", f"/rest/api/3/issue/{key}", {"fields": {"priority": {"name": priority}}})


def sprint_tickets(email: str, keys: list[str], sprint: str | None) -> None:
    """Moves the tickets into the sprint with this id, or to the backlog when `sprint` is None, in one call. Needs the API
    token."""
    path = "/rest/agile/1.0/backlog/issue" if sprint is None else f"/rest/agile/1.0/sprint/{sprint}/issue"
    jira.rest(email, "POST", path, {"issues": keys})


def watch_ticket(email: str, key: str, account: str = "") -> bool:
    """Starts watching the ticket, or stops when the user watches it already. Returns whether the user watches it now.
    `account` is the user's account ID, loaded when empty. Needs the API token, because acli cannot add a watcher."""
    try:
        watching = json.loads(jira.rest(email, "GET", f"/rest/api/3/issue/{key}/watchers")).get("isWatching")
        account = account or json.loads(jira.rest(email, "GET", "/rest/api/3/myself"))["accountId"]
    except (ValueError, KeyError) as e:
        raise RuntimeError(f"unexpected answer from Jira ({e})") from e
    if watching:
        jira.rest(email, "DELETE", f"/rest/api/3/issue/{key}/watchers?accountId={urllib.parse.quote(account)}")
        return False
    jira.rest(email, "POST", f"/rest/api/3/issue/{key}/watchers", account)
    return True


def link_tickets(out_key: str, in_key: str, link_type: str) -> None:
    """Links two tickets with the link type, `out_key` as the outward ticket. Through the REST API or `acli`, see
    write_via_rest()."""
    if not jira.write_via_rest():
        jira.acli("jira", "workitem", "link", "create", "--out", out_key, "--in", in_key, "--type", link_type)
        return
    body = {"type": {"name": link_type}, "outwardIssue": {"key": out_key}, "inwardIssue": {"key": in_key}}
    jira.rest(jira.my_email(), "POST", "/rest/api/3/issueLink", body)


def delete_link(link_id: str) -> None:
    """Removes the link with the id `link_id`. Through the REST API or `acli`, see write_via_rest()."""
    if not jira.write_via_rest():
        jira.acli("jira", "workitem", "link", "delete", "--id", link_id, "--yes")
        return
    jira.rest(jira.my_email(), "DELETE", f"/rest/api/3/issueLink/{urllib.parse.quote(link_id)}")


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


def save_description(key: str, doc: dict[str, Any] | None) -> None:
    """Replaces a ticket's description with an ADF document, or clears it for None. Through the REST API or `acli`, see write_via_rest()."""
    if jira.write_via_rest():
        jira.rest(jira.my_email(), "PUT", f"/rest/api/3/issue/{urllib.parse.quote(key)}", {"fields": {"description": doc}})
        return
    # An empty text file leaves a paragraph that holds a newline, so acli clears the description with an empty document.
    file_doc = doc if doc is not None else {"type": "doc", "version": 1, "content": []}
    with tempfile.NamedTemporaryFile("w", suffix=".json", prefix=f"{key}-", delete=False) as f:
        json.dump(file_doc, f)
    try:
        jira.acli("jira", "workitem", "edit", "--key", key, "--description-file", f.name, "--yes")
    finally:
        os.remove(f.name)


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
        who = jira.my_account(email)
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
    if jira.write_via_rest():
        email = jira.my_email()
        out = jira.rest(email, "POST", "/rest/api/3/issue", {"fields": create_fields(email, project, kind, summary, draft)})
    else:
        out = jira.acli(*create_args(project, kind, summary, draft))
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
