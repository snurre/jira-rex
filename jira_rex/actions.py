"""Changes to tickets, made in the background."""

import curses
import json
import os
import re
import shlex
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any, TypeVar

from . import adf, agents, conf, images, jira, paint, popups, rexio, system, workboard

T = TypeVar("T")


def open_url(board: "workboard.Board", url: str) -> None:
    """Opens a web address in the browser. Only http and https: a ticket's text can hold any link, and `open` would also
    start apps for file:// or custom schemes."""
    if not re.match(r"https?://", url or ""):
        board.msg = f"Not opened: only http and https links open ({url[:40]})"
        return
    if not system.open_page(url):
        board.msg = "Could not open the browser"


def transition(
    screen: curses.window, board: "workboard.Board", moves: list[tuple[conf.Card, str]], record: bool = True, prefix: str = ""
) -> None:
    """Moves each card to its status, for `moves` as [(card, status)], in the background. The cards move on the board at
    once and show a spinner until Jira confirms; a move that Jira refuses goes back. With `record`, `U` can undo the moves
    that worked. `prefix` starts the message, such as "Undone: "."""
    waiting = [c for c, status in moves if c["key"] in board.busy]
    moves = [(c, status) for c, status in moves if c["status"] != status and c["key"] not in board.busy]
    if not moves:
        if waiting:
            board.msg = f"Jira is still working on {workboard.busy_names(waiting)}. Try again in a moment."
        return
    planned = [(c["key"], c["status"], status) for c, status in moves]
    for card, status in moves:
        card["status"] = status
        board.busy[card["key"]] = "move"
        board.overlay[card["key"]] = {"status": status, "until": 0}
    if len(moves) == 1:
        board.select(moves[0][0]["key"])
    board.msg = f"Moving {planned[0][0]} → {planned[0][2]}…" if len(planned) == 1 else f"Moving {len(planned)} tickets…"
    email = board.me or jira.my_email()

    def move(step: tuple[str, str, str]) -> tuple[str, str, str, str | None]:
        key, old, status = step
        try:
            jira.transition_ticket(email, key, status)
            return key, old, status, None
        except RuntimeError as e:
            return key, old, status, str(e)

    def work() -> None:
        board.finished.append(("transition", conf.side_by_side(move, planned), record, prefix))

    conf.background(work)
    board.apply_finished()


def allowed_moves(screen: curses.window, board: "workboard.Board", cards: list[conf.Card]) -> dict[str, set[str]] | None:
    """The statuses each card may move to, as {key: {status names}}: its own and those its workflow allows now. Without
    the API token, every status of the board, and Jira decides. Loads what `board.transitions` does not hold yet.
    Returns None when the load fails or is cancelled."""
    email = board.me or jira.my_email()
    if not jira.has_token(email):
        return {c["key"]: set(board.order()) for c in cards}
    # A busy card shows the status it moves to, so Jira's answer would be for another status. transition() skips it anyway.
    ready = [c for c in cards if c["key"] not in board.busy]
    missing = [(c["key"], c["status"]) for c in ready if (c["key"], c["status"]) not in board.transitions]
    if missing:
        try:
            loaded = wait_for(
                screen,
                board,
                "Loading transitions…",
                lambda: dict(zip(missing, conf.side_by_side(lambda pair: jira.allowed_statuses(email, pair[0]), missing), strict=True)),
            )
        except (RuntimeError, ValueError, KeyError) as e:
            board.msg = f"Could not load transitions: {e}"
            return None
        board.transitions.update(loaded)
    allowed = {c["key"]: set(board.order()) for c in cards}
    allowed.update({c["key"]: board.transitions[(c["key"], c["status"])] | {c["status"]} for c in ready})
    return allowed


def drop(screen: curses.window, board: "workboard.Board", card: conf.Card, ci: int) -> None:
    title, statuses, _ = board.columns()[ci]
    many = workboard.targets(board, card)
    allowed = allowed_moves(screen, board, many)
    if allowed is None:
        return
    statuses = [s for s in statuses if all(s in allowed[c["key"]] for c in many)]
    if not statuses:
        board.msg = f"The workflow does not allow a move to {title}"
        return
    status = statuses[0] if len(statuses) == 1 else popups.pick(screen, f"{card['key']} → {title}", [(x, x) for x in statuses])
    if status and status != card["status"]:
        transition(screen, board, [(card, status) for card in many])


def undo(screen: curses.window, board: "workboard.Board") -> None:
    """`U`: reverts the last move or assignment, also of several cards. There is one step of undo."""
    if not board.undo:
        board.msg = "Nothing to undo"
        return
    kind, items = board.undo
    board.undo = None
    cards = {c["key"]: c for c in board.cards}
    present = [(cards[key], old) for key, old in items if key in cards]
    if kind == "transition":
        transition(screen, board, present, record=False, prefix="Undone: ")
    else:
        for card, old in present:
            assign(screen, board, [card], old["accountId"] if old else None, old, record=False, prefix="Undone: ")


def change_in_background(
    board: "workboard.Board",
    cards: list[conf.Card],
    changes: dict[str, dict[str, Any]],
    work: Callable[[], object],
    message: str | None,
    failure: str,
    refresh: str = "never",
) -> None:
    """Changes tickets in Jira without making the user wait. `changes` ({key: {field: value}}) shows on the cards at once,
    and each card in `cards` shows a spinner until `work` has run in the background. When `work` raises RuntimeError, the
    cards get their old values back and the bottom line says `failure` failed and why; else it says `message`, or, when
    `message` is None, the text that `work` returns. `refresh` is "never", "always" or "on error"."""
    waiting = [c for c in cards if c["key"] in board.busy]
    cards = [c for c in cards if c["key"] not in board.busy]
    if not cards:
        board.msg = f"Jira is still working on {workboard.busy_names(waiting)}. Try again in a moment."
        return
    keys = [c["key"] for c in cards]
    by_key = {c["key"]: c for c in cards}
    before = {key: {field: by_key[key].get(field) for field in fields} for key, fields in changes.items() if key in by_key}
    for key, fields in changes.items():
        if key in by_key:
            conf.set_fields(by_key[key], fields)
            board.overlay[key] = {**fields, "until": 0}
    for key in keys:
        board.busy[key] = "update"
    board.msg = f"{failure}…"

    def run() -> None:
        try:
            said = work()
            error = None
        except RuntimeError as e:
            said, error = None, str(e)
        board.finished.append(("change", keys, before, changes, error, said if message is None else message, failure, refresh))

    conf.background(run)
    board.apply_finished()


def wait_for(screen: curses.window, board: "workboard.Board", note: str, work: Callable[[], T]) -> T:
    """Runs `work` in the background and returns what it returns, while the status line shows `note` after a turning
    spinner, so the board never looks frozen. Esc stops waiting: this raises RuntimeError("cancelled"), and the work
    finishes in the background with nobody using its result. An error in `work` is raised here."""
    result = []

    def run() -> None:
        try:
            result.append(("ok", work()))
        except Exception as e:
            result.append(("err", e))

    conf.background(run)
    animated = not result
    if animated:  # still running: animate until it ends
        screen.timeout(100)
        try:
            while not result:
                board.msg = f"{paint.spinner(time.monotonic())} {note}"
                paint.draw(screen, board)
                if screen.getch() == 27 and popups.read_mouse(screen) is None:
                    raise RuntimeError("cancelled")
        finally:
            screen.timeout(-1)
    kind, value = result[0]
    if kind == "err":
        raise value
    board.msg = ""
    if animated:  # a popup that opens next draws over the last frame, which still shows the spinner
        paint.draw(screen, board)
    return value


def run_acli(screen: curses.window, board: "workboard.Board", note: str, *args: str) -> str | None:
    """Runs acli under a status message with a spinner (see wait_for). Returns its output, or None after showing the
    error."""
    try:
        return wait_for(screen, board, note, lambda: jira.acli(*args))
    except RuntimeError as e:
        board.msg = f"{note.rstrip('…')} failed: {e}"
        return None


def assign(
    screen: curses.window,
    board: "workboard.Board",
    cards: list[conf.Card],
    who: str | None,
    person: dict[str, Any] | None,
    record: bool = True,
    prefix: str = "",
) -> None:
    """Assigns `cards`, a few side by side (see jira.assign_ticket), in the background. The cards show a spinner in place of their
    assignee until Jira confirms. `who` is an assignee (an account ID, @me, default or an email), or None to unassign;
    `person` is the record shown on the cards. With `record`, `U` can undo it. `prefix` starts the message, such as
    "Undone: "."""
    cards = [c for c in cards if c["key"] not in board.busy]
    if not cards:
        return
    keys = [c["key"] for c in cards]
    before = [(c["key"], c["assignee"]) for c in cards]
    for key in keys:
        board.busy[key] = "assign"
    label = ",".join(keys) if len(keys) < 4 else f"{len(keys)} tickets"
    board.msg = f"Assigning {label}…"
    email = board.me or jira.my_email()

    def work() -> None:
        try:
            each_key(keys, lambda key: jira.assign_ticket(email, key, who))
            error = None
        except RuntimeError as e:
            error = str(e)
        board.finished.append(("assign", keys, who, person, before, error, record, prefix))

    conf.background(work)
    board.apply_finished()


def assignee_entries(me_email: str, people: dict[str, Any], counts: dict[str, int], me_account: str = "") -> list[dict[str, Any]]:
    """The rows of the assignee pickers, in Jira's order: Unassigned, Automatic, Assign to me, then everyone else by name.

    `people` maps an account ID to a person; `counts` maps an account ID to the tickets that person holds on the board.
    The user is found by `me_account` when it is known, else by `me_email`, which Jira hides for some people.
    """
    mine = people.get(me_account) or next((p for p in people.values() if me_email and p.get("emailAddress") == me_email), None)
    entries = [
        {"value": "unassigned", "name": "Unassigned", "detail": "Remove the assignee"},
        {"value": "default", "name": "Automatic", "detail": "The project's default assignee"},
    ]
    if me_email:
        entries.append({"value": "@me", "name": "Assign to me", "email": me_email, "person": mine})
    for account, p in sorted(people.items(), key=lambda item: item[1]["displayName"].lower()):
        if p is mine:
            continue
        entries.append(
            {
                "value": account,
                "name": p["displayName"],
                "email": p.get("emailAddress", ""),
                "detail": f"{counts[account]} on board" if counts.get(account) else "",
                "person": p,
            }
        )
    return entries


def resolve_assignee(
    board: "workboard.Board", value: str | None, people: dict[str, Any]
) -> tuple[str | None, dict[str, Any] | None] | None:
    """Turns a picker's answer into (assignee, person record or None), where the assignee is as in assign(). None when nothing
    was chosen."""
    if value is None:
        return None
    if value == "unassigned":
        return (None, None)
    if value == "@me":
        return ("@me", person_with(board, emailAddress=board.me))
    if value == "default":
        return ("default", None)
    if value.startswith("text:"):
        text = value[5:].strip()
        return (text, None) if text else None
    return (value, people.get(value))


def choose_assignee(screen: curses.window, board: "workboard.Board", title: str) -> tuple[str | None, dict[str, Any] | None] | None:
    """Asks who to assign to. Returns (assignee as in assign(), person record or None), or None when cancelled.

    With JIRA_BOARD_PICKER=auto, the board's own list with avatars is used when the terminal shows images, and the Rex command
    palette otherwise. The palette is also the fallback when it is asked for but Rex cannot show it.
    """
    on_board = [c["assignee"] for c in board.cards if c["assignee"]]
    people = {p["accountId"]: p for p in [*(board.assignable or []), *on_board]}
    if board.people_error and not board.assignable:
        board.msg = f"Listing only people on the board ({board.people_error})"
    counts = {}
    for p in on_board:
        counts[p["accountId"]] = counts.get(p["accountId"], 0) + 1
    entries = assignee_entries(board.me, people, counts, board.account_id)
    if conf.PICKER == "tui" or (conf.PICKER == "auto" and images.KITTY):
        return resolve_assignee(board, popups.pick_person(screen, title, entries), people)
    try:
        picked = rexio.rex_pick(title, rexio.palette_items(entries), allow_other=True)
    except (RuntimeError, KeyError):
        return resolve_assignee(board, popups.pick_person(screen, title, entries), people)
    if isinstance(picked, dict):
        picked = "text:" + picked["text"]
    return resolve_assignee(board, picked, people) if picked else None


def person_with(board: "workboard.Board", **match: object) -> dict[str, Any] | None:
    return next(
        (c["assignee"] for c in board.cards if c["assignee"] and all(c["assignee"].get(k) == v for k, v in match.items())),
        None,
    )


def comment(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """`C`: adds a comment, in the background."""
    text = popups.ask(screen, f"{card['key']}: comment")
    if text:
        email = board.me or jira.my_email()
        work = lambda: jira.comment_ticket(email, card["key"], text)  # noqa: E731
        change_in_background(board, [card], {}, work, f"Comment added to {card['key']}", f"Commenting on {card['key']}")


def edit_summary(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """`E`: changes the summary, at once on the card and in the background in Jira."""
    text = popups.ask(screen, f"{card['key']}: summary", card["summary"])
    if text and text != card["summary"]:
        email = board.me or jira.my_email()
        work = lambda: jira.edit_ticket(email, card["key"], {"fields": {"summary": text}}, "--summary", text)  # noqa: E731
        change_in_background(
            board, [card], {card["key"]: {"summary": text}}, work, f"{card['key']} summary updated", f"Editing {card['key']}"
        )


def label_entries(board: "workboard.Board", cards: list[conf.Card]) -> list[dict[str, str]]:
    """The rows of the label picker: the labels the cards have first (choosing one removes it from them), then the other
    labels on the board, most used first (choosing one adds it to every card)."""
    counts = {}
    for card in board.cards:
        for label in card.get("labels") or []:
            counts[label] = counts.get(label, 0) + 1
    mine = list(dict.fromkeys(label for c in cards for label in c.get("labels") or []))
    where = "on this ticket" if len(cards) == 1 else "on some of these tickets"
    rows = [{"value": f"-{label}", "name": f"✓ {label}", "detail": f"{where} · Return removes it"} for label in mine]
    others = sorted((label for label in counts if label not in mine), key=lambda label: (-counts[label], label))
    rows += [{"value": f"+{label}", "name": label, "detail": f"{counts[label]} on the board · Return adds it"} for label in others]
    return rows


def edit_labels(screen: curses.window, board: "workboard.Board", cards: list[conf.Card]) -> None:
    """Adds or removes one label on `cards`. Typing a name that is not listed adds it as a new label."""
    title = f"{cards[0]['key']} labels" if len(cards) == 1 else f"Labels of {len(cards)} tickets"
    chosen = popups.pick_person(screen, title, label_entries(board, cards), typed=("Add the label “{}”", "A new label"))
    if not chosen:
        return
    label = chosen[5:].strip() if chosen.startswith("text:") else chosen[1:]
    remove = chosen.startswith("-")
    if not label or " " in label:
        board.msg = "A label cannot be empty or contain spaces"
        return
    changed = [c for c in cards if (label in (c.get("labels") or [])) == remove]
    if not changed:
        return
    keys = [c["key"] for c in changed]
    changes = {}
    for card in changed:
        labels = [x for x in card.get("labels") or [] if x != label]
        changes[card["key"]] = {"labels": labels if remove else [*labels, label]}
    email, body = board.me or jira.my_email(), {"update": {"labels": [{"remove" if remove else "add": label}]}}
    work = lambda: each_key(keys, lambda key: jira.edit_ticket(email, key, body, "--remove-labels" if remove else "--labels", label))  # noqa: E731
    who = ",".join(keys) if len(changed) < 4 else f"{len(changed)} tickets"
    change_in_background(board, changed, changes, work, f"{who}: {'removed' if remove else 'added'} the label {label}", f"Labelling {who}")


def move_to_sprint(screen: curses.window, board: "workboard.Board", cards: list[conf.Card]) -> None:
    """Moves the tickets into an active or future sprint of the project's board, or back to the backlog, in one call.
    Needs the API token."""
    card = cards[0]
    keys = ",".join(c["key"] for c in cards)
    board_id = board.cfg.get("BOARD") or conf.env("BOARD")
    if not board_id:
        board.msg = "Set the board option to move tickets between sprints"
        return
    try:
        sprints = wait_for(screen, board, "Loading sprints…", lambda: jira.board_sprints(board.me or jira.my_email(), board_id))
    except (RuntimeError, ValueError, KeyError) as e:
        board.msg = f"Could not load sprints: {e}"
        return
    # A sprint's name here matches the group headings of the backlog view, so the moved card shows under the right one.
    groups = {str(sp["id"]): f"{sp['name']} ({sp['state']})" for sp in sprints}
    title = f"{card['key']} → sprint" if len(cards) == 1 else f"{len(cards)} tickets → sprint"
    chosen = popups.pick(screen, title, [*((name, ident) for ident, name in groups.items()), ("Backlog (no sprint)", "backlog")])
    if not chosen:
        board.msg = ""
        return
    path = "/rest/agile/1.0/backlog/issue" if chosen == "backlog" else f"/rest/agile/1.0/sprint/{chosen}/issue"
    target = groups.get(chosen, "Backlog")
    email = board.me or jira.my_email()
    work = lambda: jira.rest(email, "POST", path, {"issues": [c["key"] for c in cards]})  # noqa: E731
    changes = {c["key"]: {"group": target} for c in cards if "group" in c}
    who = keys if len(cards) < 4 else f"{len(cards)} tickets"
    change_in_background(board, cards, changes, work, f"{who} moved to {target}", f"Moving {who} to {target}", refresh="always")


def toggle_watch(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """Starts or stops watching the ticket. Needs the API token, because acli cannot add a watcher."""
    me, key, known = board.me or jira.my_email(), card["key"], board.account_id

    def work() -> str:
        try:
            watching = json.loads(jira.rest(me, "GET", f"/rest/api/3/issue/{key}/watchers")).get("isWatching")
            account = known or json.loads(jira.rest(me, "GET", "/rest/api/3/myself"))["accountId"]
        except (ValueError, KeyError) as e:
            raise RuntimeError(f"unexpected answer from Jira ({e})") from e
        if watching:
            jira.rest(me, "DELETE", f"/rest/api/3/issue/{key}/watchers?accountId={urllib.parse.quote(account)}")
            return f"Stopped watching {key}"
        jira.rest(me, "POST", f"/rest/api/3/issue/{key}/watchers", account)
        return f"Watching {key}"

    change_in_background(board, [card], {}, work, None, f"Watching {key}")


def link_entries(types: list[str], key: str) -> list[dict[str, str]]:
    """The rows of the link picker: each link type in both directions, as "out|Type" (this ticket first) or "in|Type"."""
    rows = []
    for name in types:
        rows.append({"value": f"out|{name}", "name": f"{name}: {key} → other", "detail": f"{key} is the outward ticket"})
        rows.append({"value": f"in|{name}", "name": f"{name}: other → {key}", "detail": f"{key} is the inward ticket"})
    return rows


def link_ticket(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """Links the ticket to another one: choose the link type and direction, then type the other ticket's key."""
    if not board.link_types:
        out = run_acli(screen, board, "Loading link types…", "jira", "workitem", "link", "type", "--json")
        if out is None:
            return
        try:
            board.link_types = [t["name"] for t in json.loads(out)["issueLinkTypes"]]
        except (ValueError, KeyError, TypeError) as e:
            board.msg = f"Could not read the link types: {e}"
            return
        board.msg = ""
    chosen = popups.pick_person(screen, f"{card['key']}: link type", link_entries(board.link_types, card["key"]), allow_text=False)
    if not chosen:
        return
    direction, name = chosen.split("|", 1)
    other = (popups.ask(screen, f"{card['key']} {name}: the other ticket's key") or "").strip().upper()
    if not re.fullmatch(adf.KEY_PATTERN, other):
        board.msg = f"“{other}” is not a ticket key" if other else ""
        return
    out_key, in_key = (card["key"], other) if direction == "out" else (other, card["key"])
    work = lambda: jira.acli("jira", "workitem", "link", "create", "--out", out_key, "--in", in_key, "--type", name)  # noqa: E731
    change_in_background(board, [card], {}, work, f"Linked {out_key} → {in_key} ({name})", f"Linking {out_key} → {in_key}")


def edit_description(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """Edits the description in $EDITOR as plain text. Asks first when the description has formatting that plain text
    would lose."""
    out = run_acli(screen, board, f"Loading {card['key']}…", "jira", "workitem", "view", card["key"], "--fields", "description", "--json")
    if out is None:
        return
    try:
        description = (json.loads(out).get("fields") or {}).get("description")
    except ValueError as e:
        board.msg = f"Loading {card['key']} failed: {e}"
        return
    board.msg = ""
    if not adf.plain_adf(description):
        options = [("Edit it as plain text (formatting is lost)", "edit"), ("Cancel", "cancel")]
        if popups.pick(screen, f"{card['key']}: the description has formatting", options) != "edit":
            return
    before = "\n".join(adf.plain(line) for line in adf.adf_lines(description, 10**6))
    with tempfile.NamedTemporaryFile("w+", suffix=".txt", prefix=f"{card['key']}-", delete=False) as f:
        f.write(before + "\n")
        path = f.name
    try:
        curses.endwin()
        os.write(1, paint.MOUSE_OFF)
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or system.default_editor()
        try:
            subprocess.run([*shlex.split(editor), path], check=False)
        except (OSError, ValueError) as e:
            os.write(1, paint.MOUSE_ON)
            screen.refresh()
            board.msg = f"Could not start the editor {editor!r}: {e}"
            os.remove(path)
            return
        os.write(1, paint.MOUSE_ON)
        screen.refresh()
        with open(path) as f:
            after = f.read().rstrip("\n")
        if after == before:
            board.msg = "Description unchanged"
            os.remove(path)
            return
    except BaseException:
        os.remove(path)
        raise

    def work() -> None:
        try:
            jira.acli("jira", "workitem", "edit", "--key", card["key"], "--description-file", path, "--yes")
        finally:
            os.remove(path)

    change_in_background(board, [card], {}, work, f"{card['key']} description updated", f"Saving {card['key']}")
    if card["key"] not in board.busy and os.path.exists(path):  # refused, so work() never ran to remove the file
        os.remove(path)


def draft_rows(draft: dict[str, Any], board_id: str) -> list[tuple[str, str]]:
    """The rows of the new-ticket menu as (label, field): create, each field with its value, cancel."""
    rows = [("Create the ticket", "create")]
    rows.append((f"Description: {draft['description'][:40] or 'none'}", "description"))
    rows.append((f"Assignee: {draft['assignee'][1] if draft['assignee'] else 'automatic'}", "assignee"))
    rows.append((f"Priority: {draft['priority'] or 'default'}", "priority"))
    rows.append((f"Labels: {' '.join(draft['labels']) or 'none'}", "labels"))
    rows.append((f"Parent: {draft['parent'] or 'none'}", "parent"))
    if board_id:
        rows.append((f"Sprint: {draft['sprint'][1] if draft['sprint'] else 'backlog'}", "sprint"))
    rows.append((f"Status: {draft['status'] or 'as Jira creates it'}", "status"))
    return [*rows, ("Cancel", "cancel")]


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


def create_ticket(screen: curses.window, board: "workboard.Board", parent: str | None = None) -> None:
    """`N`: asks for the type and the summary, then shows a menu to add a description, assignee, priority, labels, parent,
    sprint and status before it creates the ticket. With `parent`, it creates a subtask of that ticket."""
    if not conf.PROJECT:
        board.msg = "Set the project option to create tickets"
        return
    if not board.project_info:
        out = run_acli(screen, board, "Loading ticket types…", "jira", "project", "view", "--key", conf.PROJECT, "--json")
        if out is None:
            return
        try:
            board.project_info = json.loads(out)
        except ValueError:
            board.project_info = {}
    types = jira.ticket_types(board.project_info, conf.DEFAULT_TYPE, subtasks=bool(parent))
    if not types:
        board.msg = f"{conf.PROJECT} has no subtask type"
        return
    what = f"subtask of {parent}" if parent else f"{conf.PROJECT} ticket"
    kind = types[0] if len(types) == 1 else popups.pick(screen, f"New {what}: type", [(name, name) for name in types])
    if not kind:
        board.msg = ""
        return
    summary = popups.ask(screen, f"New {kind}: summary")
    if not summary:
        return
    board_id = board.cfg.get("BOARD") or conf.env("BOARD")
    draft: dict[str, Any] = {
        "description": "",
        "assignee": None,
        "priority": None,
        "labels": [],
        "parent": parent,
        "sprint": None,
        "status": None,
    }
    while True:
        field = popups.pick(screen, f"New {kind}: {summary[:40]}", draft_rows(draft, board_id))
        if field in (None, "cancel"):
            board.msg = "Ticket not created"
            return
        if field == "create":
            break
        if field == "description":
            text = popups.ask(screen, "Description", draft["description"])
            draft["description"] = draft["description"] if text is None else text
        elif field == "assignee":
            chosen = choose_assignee(screen, board, f"New {kind}: assignee")
            if chosen and chosen[0]:
                draft["assignee"] = (chosen[0], (chosen[1] or {}).get("displayName") or chosen[0])
        elif field == "priority":
            draft["priority"] = choose_priority(screen, board, f"New {kind}: priority") or draft["priority"]
        elif field == "labels":
            text = popups.ask(screen, "Labels, separated by spaces", " ".join(draft["labels"]))
            draft["labels"] = draft["labels"] if text is None else text.split()
        elif field == "parent":
            text = (popups.ask(screen, "Parent ticket key", draft["parent"] or "") or "").strip().upper()
            draft["parent"] = text if adf.TICKET_KEY.fullmatch(text) else None
        elif field == "sprint":
            try:
                sprints = jira.board_sprints(board.me or jira.my_email(), board_id)
            except (RuntimeError, ValueError, KeyError) as e:
                board.msg = f"Could not load sprints: {e}"
                continue
            chosen = popups.pick(
                screen, "Sprint", [("Backlog (no sprint)", ""), *((f"{sp['name']} ({sp['state']})", str(sp["id"])) for sp in sprints)]
            )
            if chosen is not None:
                draft["sprint"] = next(((str(sp["id"]), sp["name"]) for sp in sprints if str(sp["id"]) == chosen), None)
        elif field == "status":
            draft["status"] = popups.pick(screen, "Status after creating", [(name, name) for name in board.order()]) or draft["status"]
    out = run_acli(screen, board, "Creating ticket…", *create_args(conf.PROJECT, kind, summary, draft))
    if out is None:
        return
    try:
        key = json.loads(out)["key"]
    except (ValueError, KeyError):
        board.msg = "Created a ticket, but acli did not say its key"
        board.start_fetch(board.msg, keep=True)
        return
    email = board.me or jira.my_email()

    def set_fields() -> list[str]:
        problems = []
        if draft["priority"]:
            try:
                jira.rest(email, "PUT", f"/rest/api/3/issue/{key}", {"fields": {"priority": {"name": draft["priority"]}}})
            except RuntimeError as e:
                problems.append(f"priority: {e}")
        if draft["sprint"]:
            try:
                jira.rest(email, "POST", f"/rest/agile/1.0/sprint/{draft['sprint'][0]}/issue", {"issues": [key]})
            except RuntimeError as e:
                problems.append(f"sprint: {e}")
        if draft["status"]:
            try:
                jira.transition_ticket(email, key, draft["status"])
            except RuntimeError as e:
                problems.append(f"status: {e}")
        return problems

    try:
        problems = (
            wait_for(screen, board, f"Setting the fields of {key}…", set_fields)
            if any(draft[f] for f in ("priority", "sprint", "status"))
            else []
        )
    except RuntimeError:
        problems = ["not waited for; they are being set"]
    board.msg = f"Created {key}" + (f" · not set: {'; '.join(problems)}" if problems else "")
    board.start_fetch(board.msg, keep=True)


def copy_menu(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """`y`: copies the ticket's key, URL, a branch name or a Markdown link, chosen from a menu. The key comes first, so
    `y` then Enter copies it."""
    url = f"{jira.site()}/browse/{card['key']}"
    choices = [card["key"], url, agents.branch_name(card), f"[{card['key']}: {card['summary']}]({url})"]
    names = ["Key", "URL", "Branch name", "Markdown link"]
    chosen = popups.pick(
        screen, f"Copy {card['key']}", [(f"{name:<14}{text}"[:70], text) for name, text in zip(names, choices, strict=True)]
    )
    if chosen:
        copy(board, chosen)


def copy(board: "workboard.Board", text: str) -> None:
    try:
        system.copy_text(text)
    except (OSError, subprocess.CalledProcessError) as e:
        board.msg = f"Could not copy: {e}"
        return
    board.msg = f"Copied {text}"


def search_board(screen: curses.window, board: "workboard.Board") -> None:
    """Edits the search on the status line and filters the board while you type. Enter keeps the search, Esc restores the old one."""
    before, text = board.search, board.search
    curses.curs_set(1)
    try:
        while True:
            board.search, board.msg = text, f"/{text}"
            paint.draw(screen, board, flush=False)
            h, w = screen.getmaxyx()
            screen.move(h - 2, min(len(board.msg), w - 1))
            paint.show(screen)
            screen.timeout(-1)
            keypress = popups.read_key(screen)
            if keypress in ("\n", "\r"):
                board.msg = ""
                return
            if keypress == "\x1b":
                if popups.read_mouse(screen) is None:
                    board.search, board.msg = before, ""
                    return
            elif keypress in ("\x7f", "\b", curses.KEY_BACKSPACE):
                text = text[:-1]
            elif keypress == "\x15":
                text = ""
            elif isinstance(keypress, str) and keypress.isprintable():
                text += keypress
    finally:
        curses.curs_set(0)


def choose_priority(screen: curses.window, board: "workboard.Board", title: str, current: str | None = None) -> str | None:
    """Asks for a priority, loading the site's priorities once. Returns the name, or None when cancelled or unavailable."""
    try:
        if not board.priorities:
            board.priorities = wait_for(screen, board, "Loading priorities…", lambda: jira.load_priorities(board.me or jira.my_email()))
    except (RuntimeError, ValueError, KeyError) as e:
        board.msg = f"Could not load priorities: {e}"
        return None
    board.msg = ""
    return popups.pick(screen, title, [(f"{name}  (current)" if name == current else name, name) for name in board.priorities])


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


def toggle_flag(board: "workboard.Board", cards: list[conf.Card]) -> None:
    """`!`: flags the tickets as an impediment, or removes the flag when all of them have it. Needs the API token."""
    flag = not all(c.get("flagged") for c in cards)
    todo = [c for c in cards if bool(c.get("flagged")) != flag]
    email, keys = board.me or jira.my_email(), [c["key"] for c in todo]
    work = lambda: each_key(keys, lambda key: jira.set_flagged(email, key, flag))  # noqa: E731
    who = keys[0] if len(keys) == 1 else f"{len(keys)} tickets"
    # When some tickets fail, the refresh shows which ones Jira did change.
    change_in_background(
        board,
        todo,
        {k: {"flagged": flag} for k in keys},
        work,
        f"{who} {'flagged' if flag else 'unflagged'}",
        f"{who} flag",
        refresh="on error",
    )


def set_priority(screen: curses.window, board: "workboard.Board", cards: list[conf.Card]) -> None:
    """Asks for a priority and sets it on `cards` through the Jira API, which acli cannot do."""
    title = f"{cards[0]['key']} priority" if len(cards) == 1 else f"Priority of {len(cards)} tickets"
    chosen = choose_priority(screen, board, title, cards[0]["priority"] if len(cards) == 1 else None)
    if not chosen:
        return
    todo = [c for c in cards if c["priority"] != chosen]
    if not todo:
        return
    email, keys = board.me or jira.my_email(), [c["key"] for c in todo]

    def work() -> None:
        each_key(keys, lambda key: jira.rest(email, "PUT", f"/rest/api/3/issue/{key}", {"fields": {"priority": {"name": chosen}}}))

    who = keys[0] if len(keys) == 1 else f"{len(keys)} tickets"
    done = f"{who} priority is {chosen}" if len(keys) == 1 else f"Priority {chosen} on {who}"
    # When some tickets fail, the refresh shows which ones Jira did change.
    change_in_background(board, todo, {k: {"priority": chosen} for k in keys}, work, done, f"{who} priority", refresh="on error")


def rank(screen: curses.window, board: "workboard.Board", card: conf.Card, neighbour: conf.Card, before: bool) -> None:
    """`J` and `K`: moves the card above or below `neighbour` at once, and ranks it in Jira in the background. When Jira
    refuses, a refresh brings back the order Jira has."""
    if card["key"] in board.busy:
        board.msg = f"Jira is still working on {card['key']}. Try again in a moment."
        return
    if card.get("group") != neighbour.get("group"):  # the backlog's sprints: a rank cannot move a ticket to another one
        board.msg = f"{neighbour['key']} is in {neighbour.get('group') or 'another group'}. Press S to move {card['key']} to that sprint."
        return
    board.cards.remove(card)
    board.cards.insert(board.cards.index(neighbour) + (0 if before else 1), card)
    board.select(card["key"])
    email, side = board.me or jira.my_email(), "above" if before else "below"
    work = lambda: jira.rank_api(email, card["key"], neighbour["key"], before)  # noqa: E731
    change_in_background(
        board, [card], {}, work, f"{card['key']} ranked {side} {neighbour['key']}", f"Rank {card['key']}", refresh="on error"
    )


def reorder(screen: curses.window, board: "workboard.Board", card: conf.Card, ci: int, target_row: int) -> None:
    items = board.columns()[ci].cards
    if card in items and target_row < len(items) and items[target_row] is not card:
        rank(screen, board, card, items[target_row], target_row < items.index(card))


def filter_menu(board: "workboard.Board") -> list[tuple[str, str]]:
    """The rows of the `f` menu as (label, kind): each filter with its values, then "Clear all filters" when one is on."""
    rows = []
    for kind, title in workboard.FACETS.items():
        values = board.facets.get(kind) or []
        shown = board.who() if kind == "assignee" else ", ".join(workboard.facet_label(board, kind, v) for v in values) or "any"
        rows.append((f"{title}: {shown}", kind))
    return rows + ([("Clear all filters", "clear")] if any(board.facets.values()) else [])


def choose_filter(screen: curses.window, board: "workboard.Board") -> None:
    """The `f` key: picks a filter, then its values from a checklist. Several values of one filter show the cards that
    have any of them; different filters work together."""
    kind = popups.pick(screen, "Filter", filter_menu(board))
    if kind == "clear":
        board.facets.clear()
    elif kind:
        values = popups.pick_many(screen, workboard.FACETS[kind], workboard.facet_options(board, kind), board.facets.get(kind) or [])
        if values is None:
            return
        if values:
            board.facets[kind] = values
        else:
            board.facets.pop(kind, None)
