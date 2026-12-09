"""The keys that change a ticket: what they ask. The changes themselves are in `changes`."""

import curses
import os
import shlex
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from typing import Any, TypeVar

from . import (
    adfmarkdown,
    boardcolumns,
    changes,
    conf,
    images,
    jira,
    keyhints,
    launch,
    measure,
    paint,
    popups,
    reads,
    rexio,
    system,
    term,
    workboard,
)

T = TypeVar("T")


class CancelledError(RuntimeError):
    """The user pressed Esc while `wait_for` waited. The work goes on in the background."""


def reload_models(screen: curses.window, board: "workboard.Board") -> None:
    """Loads the opencode models again, which the model question of `i` offers, and says how many there are."""
    try:
        count = wait_for(screen, board, "Loading the opencode models…", launch.reload_opencode_models)
    except CancelledError:
        board.msg = "Still loading the opencode models"
    except RuntimeError as e:
        board.msg = f"Could not load the opencode models: {e}"
    else:
        board.msg = f"{count} opencode models loaded"


def ticket_address(board: "workboard.Board", key: str) -> str | None:
    """The address of ticket `key` on the Jira site, or None after saying on the bottom line why the site is not known."""
    try:
        return jira.ticket_url(key)
    except RuntimeError as e:
        board.msg = str(e)
        return None


def open_ticket(board: "workboard.Board", key: str) -> None:
    """Opens ticket `key` in the browser, or says on the bottom line why it did not open."""
    url = ticket_address(board, key)
    if url:
        open_url(board, url)


def copy_ticket_url(board: "workboard.Board", key: str) -> None:
    """Copies the address of ticket `key`, or says on the bottom line why it could not."""
    url = ticket_address(board, key)
    if url:
        copy(board, url)


def open_url(board: "workboard.Board", url: str) -> None:
    """Opens a web address in the browser, or says on the bottom line why it did not open."""
    problem = system.open_link(url)
    if problem:
        board.msg = problem


def allowed_moves(screen: curses.window, board: "workboard.Board", cards: list[conf.Card]) -> dict[str, set[str]] | None:
    """The statuses each card may move to, as {key: {status names}}: its own and those its workflow allows now. Without
    the API token, every status of the board, and Jira decides. Loads what `board.transitions` does not hold yet.
    Returns None when the load fails or is cancelled."""
    missing = changes.transitions_to_load(board, cards)
    if missing:
        try:
            loaded = wait_for(screen, board, "Loading transitions…", lambda: changes.load_transitions(board, missing))
        except (RuntimeError, ValueError, KeyError) as e:
            board.msg = f"Could not load transitions: {e}"
            return None
        changes.remember_transitions(board, loaded)
    return changes.permitted_moves(board, cards)


def drop(screen: curses.window, board: "workboard.Board", card: conf.Card, ci: int) -> None:
    title, statuses, _ = board.columns()[ci]
    many = boardcolumns.targets(board, card)
    allowed = allowed_moves(screen, board, many)
    if allowed is None:
        return
    statuses = changes.common_statuses(many, allowed, statuses)
    if not statuses:
        board.msg = f"The workflow does not allow a move to {title}"
        return
    status = statuses[0] if len(statuses) == 1 else popups.pick(screen, f"{card['key']} → {title}", [(x, x) for x in statuses])
    if status and status != card["status"]:
        changes.transition(board, [(card, status) for card in many])


def wait_for(screen: curses.window, board: "workboard.Board", note: str, work: Callable[[], T]) -> T:
    """Runs `work` in the background and returns what it returns, while the status line shows `note` after a turning
    spinner, so the board never looks frozen. Esc stops waiting: this raises CancelledError("cancelled"), and the work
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
        keyhints.push(keyhints.fixed(" esc stops waiting"))
        try:
            while not result:
                screen.timeout(100)  # again on every turn: reading a mouse report puts the screen back to blocking
                board.msg = f"{term.spinner(time.monotonic())} {note}"
                paint.draw(screen, board)
                if screen.getch() == 27 and popups.read_mouse(screen) is None:
                    raise CancelledError("cancelled")
        finally:
            keyhints.pop()
            screen.timeout(-1)
    kind, value = result[0]
    if kind == "err":
        raise value
    board.msg = ""
    if animated:  # a popup that opens next draws over the last frame, which still shows the spinner
        paint.draw(screen, board)
    return value


def load_failed(board: "workboard.Board", what: str, error: Exception) -> None:
    """Says on the bottom line why `what` did not load. A LookupError already holds the text to show."""
    board.msg = str(error) if isinstance(error, LookupError) else f"Could not load {what}: {error}"


def try_wait_for(screen: curses.window, board: "workboard.Board", note: str, work: Callable[[], T]) -> T | None:
    """Runs `work` as wait_for does. Returns what it returns, or None after it shows the error on the status line."""
    try:
        return wait_for(screen, board, note, work)
    except RuntimeError as e:
        board.msg = f"{note.rstrip('…')} failed: {e}"
        return None


def choose_assignee(screen: curses.window, board: "workboard.Board", title: str) -> tuple[str | None, dict[str, Any] | None] | None:
    """Asks who to assign to. Returns (assignee as in changes.assign(), person record or None), or None when cancelled.

    With JIRA_BOARD_PICKER=auto, the board's own list with avatars is used when the terminal shows images or the board runs
    outside Rex, and the Rex command palette otherwise. The palette is also the fallback when it is asked for but Rex cannot show it.
    """
    entries, people = changes.assignee_choices(board)
    if conf.PICKER == "tui" or (conf.PICKER == "auto" and (images.KITTY or not os.environ.get("REX_BLOCK"))):
        return changes.resolve_assignee(board, popups.pick_person(screen, title, entries), people)
    try:
        picked = rexio.rex_pick(title, rexio.palette_items(entries), allow_other=True)
    except (RuntimeError, KeyError):
        return changes.resolve_assignee(board, popups.pick_person(screen, title, entries), people)
    if isinstance(picked, dict):
        picked = "text:" + picked["text"]
    return changes.resolve_assignee(board, picked, people) if picked else None


def comment(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """`C`: asks for a comment and adds it."""
    text = popups.ask(screen, f"{card['key']}: comment")
    if text:
        changes.post_comment(board, card, text)


def edit_summary(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """`E`: asks for a new summary and changes it."""
    text = popups.ask(screen, f"{card['key']}: summary", card["summary"])
    if text:
        changes.change_summary(board, card, text)


def edit_labels(screen: curses.window, board: "workboard.Board", cards: list[conf.Card]) -> None:
    """Adds or removes one label on `cards`. Typing a name that is not listed adds it as a new label."""
    title = f"{cards[0]['key']} labels" if len(cards) == 1 else f"Labels of {len(cards)} tickets"
    entries = changes.label_entries(board, cards)
    colors = lambda value: term.label_style(changes.label_of(value))  # noqa: E731
    chosen = popups.pick_person(screen, title, entries, typed=("Add the label “{}”", "A new label"), colors=colors)
    if chosen:
        changes.change_labels(board, cards, chosen)


def move_to_sprint(screen: curses.window, board: "workboard.Board", cards: list[conf.Card]) -> None:
    """Asks for an active or future sprint of the project's board, or the backlog, and moves the tickets there. Needs the
    API token."""
    try:
        sprints = wait_for(screen, board, "Loading sprints…", lambda: changes.load_sprints(board))
    except (LookupError, RuntimeError) as e:
        load_failed(board, "sprints", e)
        return
    groups = changes.sprint_groups(sprints)
    title = f"{cards[0]['key']} → sprint" if len(cards) == 1 else f"{len(cards)} tickets → sprint"
    chosen = popups.pick(screen, title, [*((name, ident) for ident, name in groups.items()), ("Backlog (no sprint)", "backlog")])
    if not chosen:
        board.msg = ""
        return
    changes.send_to_sprint(board, cards, groups, chosen)


def link_ticket(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """Links the ticket to another one in two steps: search the tickets of the board, or type a key that is not on it, then
    search the link types and directions between the two tickets."""
    if not board.link_types:
        link_types = try_wait_for(screen, board, "Loading link types…", lambda: changes.load_link_kinds(board))
        if link_types is None:
            return
        board.link_types = link_types
    if not board.link_types:
        board.notify("The site has no link types")
        return
    others = [(f"{c['key']}  {c['summary']}", c["key"]) for c in board.cards if c["key"] != card["key"]]
    other = popups.pick(screen, f"{card['key']}: link to", others, typed=("Link to “{}”", "A ticket key"))
    if not other:
        return
    other = other.removeprefix("text:").strip().upper()
    if not changes.is_ticket_key(other):
        board.notify(f"“{other}” is not a ticket key")
        return
    kinds = changes.link_entries(board.link_types, card["key"], other)
    chosen = popups.pick(screen, f"{card['key']} and {other}: link type", [(kind["name"], kind["value"]) for kind in kinds])
    if chosen:
        changes.add_link(board, card, chosen, other)


def unlink_ticket(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """Removes one link of the ticket: lists its links as Jira words them ("blocks B-2") and removes the one chosen."""
    key = card["key"]
    links = try_wait_for(screen, board, f"Loading the links of {key}…", lambda: reads.load_issue_links(key))
    if links is None:
        return
    if not links:
        board.notify(f"{key} has no links")
        return
    rows = [(f"{link['verb']} {link['key']}  {link['summary']}".rstrip(), link["id"]) for link in links]
    chosen = popups.pick(screen, f"{key}: remove a link", rows)
    if chosen:
        changes.remove_link(board, card, next(link for link in links if link["id"] == chosen))


def edit_description(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """Edits the description in $EDITOR as Markdown. What Markdown cannot show appears as a marker, `<!-- adf:N -->`, that
    keeps its original block; blocks that are not edited keep their formatting. When the Markdown cannot be read, it shows
    why and offers to open the editor again with the edited text."""
    key = card["key"]
    try:
        description = wait_for(screen, board, f"Loading {key}…", lambda: reads.load_description(key))
    except RuntimeError as e:
        board.msg = f"Loading {key} failed: {e}"
        return
    before, originals = adfmarkdown.to_markdown(description)
    text = before
    while True:
        edited = edit_text(screen, board, key, text, ".md")
        if edited is None:
            return
        try:
            new_doc = adfmarkdown.from_markdown(edited, originals, description)
        except ValueError as error:
            board.msg = f"{key}: {error}"
            options = [("Edit again", "again"), ("Cancel", "cancel")]
            if popups.pick(screen, f"{key}: {error}", options) != "again":
                board.msg = "Description not saved"
                return
            text = edited
            continue
        break
    if new_doc == description or (new_doc is None and before == ""):
        board.msg = "Description unchanged"
        return
    changes.change_description(board, card, new_doc)


def edit_text(screen: curses.window, board: "workboard.Board", name: str, text: str, suffix: str = ".txt") -> str | None:
    """Opens `text` in the `editor` option, else $VISUAL, else $EDITOR, and returns what the user saved, without the newlines
    at the end. Returns None after it shows the error when the editor does not start. `name` starts the temporary file's
    name, and `suffix` ends it, so the editor can pick a syntax."""
    with tempfile.NamedTemporaryFile("w+", suffix=suffix, prefix=f"{name}-", delete=False) as f:
        f.write(text + "\n")
    try:
        editor = conf.env("EDITOR") or os.environ.get("VISUAL") or os.environ.get("EDITOR") or system.default_editor()
        with term.outside_curses(screen):
            try:
                subprocess.run([*shlex.split(editor), f.name], check=False)
            except (OSError, ValueError) as e:
                board.msg = f"Could not start the editor {editor!r}: {e}"
                return None
        with open(f.name) as saved:
            return saved.read().rstrip("\n")
    finally:
        os.remove(f.name)


def new_ticket(screen: curses.window, board: "workboard.Board", parent: str | None = None) -> None:
    """`N`: asks for the type and the summary, then shows a menu to add a description, assignee, priority, labels, parent,
    sprint and status before it creates the ticket. With `parent`, it creates a subtask of that ticket."""
    problem = changes.new_ticket_problem(board)
    if problem:
        board.msg = problem
        return
    project = board.settings.project
    if not board.project_info:
        info = try_wait_for(screen, board, "Loading ticket types…", lambda: changes.load_project_info(board))
        if info is None:
            return
        board.project_info = info
    types = changes.ticket_kinds(board, parent)
    if not types:
        board.msg = f"{project} has no subtask type"
        return
    what = f"subtask of {parent}" if parent else f"{project} ticket"
    kind = types[0] if len(types) == 1 else popups.pick(screen, f"New {what}: type", [(name, name) for name in types])
    if not kind:
        board.msg = ""
        return
    summary = popups.ask(screen, f"New {kind}: summary")
    if not summary:
        return
    board_id = board.settings.env("BOARD")
    draft = changes.new_draft(parent)
    while True:
        field = popups.pick(screen, f"New {kind}: {summary[:40]}", changes.draft_rows(draft, board_id))
        if field in (None, "cancel"):
            board.msg = "Ticket not created"
            return
        if field == "create":
            break
        if field == "description":
            text = popups.ask(screen, "Description", draft["description"])
            draft["description"] = draft["description"] if text is None else text
        elif field == "assignee":
            changes.set_draft_assignee(draft, choose_assignee(screen, board, f"New {kind}: assignee"))
        elif field == "priority":
            draft["priority"] = choose_priority(screen, board, f"New {kind}: priority") or draft["priority"]
        elif field == "labels":
            changes.set_draft_labels(draft, popups.ask(screen, "Labels, separated by spaces", " ".join(draft["labels"])))
        elif field == "parent":
            changes.set_draft_parent(draft, popups.ask(screen, "Parent ticket key", draft["parent"] or ""))
        elif field == "sprint":
            try:
                sprints = wait_for(screen, board, "Loading sprints…", lambda: changes.load_sprints(board))
            except (LookupError, RuntimeError) as e:
                load_failed(board, "sprints", e)
                continue
            changes.set_draft_sprint(draft, sprints, popups.pick(screen, "Sprint", changes.sprint_rows(sprints)))
        elif field == "status":
            draft["status"] = popups.pick(screen, "Status after creating", [(name, name) for name in board.order()]) or draft["status"]
    created = create_and_wait(screen, board, kind, summary, draft)
    if created is None:
        return
    key = created[0]
    problems = []
    if key is not None:
        try:
            problems = wait_for(screen, board, f"Setting the fields of {key}…", lambda: changes.finish_created(board, key, draft))
        except RuntimeError:
            problems = ["not waited for; they are being set"]
    changes.note_created(board, key, problems)


def create_and_wait(
    screen: curses.window, board: "workboard.Board", kind: str, summary: str, draft: dict[str, Any]
) -> tuple[str | None] | None:
    """Creates the ticket and waits for Jira. Returns (key, or None when Jira did not say it), or None after it said on the
    bottom line why there is no key. When the user presses Esc, the call goes on: the board says that the ticket is still
    being made, and hands the result to the board when it ends, so the ticket is never lost or made twice."""
    lock = threading.Lock()
    state: dict[str, Any] = {"gave_up": False, "outcome": None}
    unset = [name for name in ("priority", "sprint", "status") if draft[name]]

    def create() -> str | None:
        try:
            key = changes.create_new_ticket(board, kind, summary, draft)
        except Exception as e:
            with lock:
                if not state["gave_up"]:
                    state["outcome"] = ("err", str(e))
                    raise
                board.finished.append(("created", None, [], str(e)))
            return None
        with lock:
            if state["gave_up"]:
                board.finished.append(("created", key, unset, None))
            else:
                state["outcome"] = ("ok", key)
        return key

    try:
        return (wait_for(screen, board, "Creating ticket…", create),)
    except CancelledError:
        with lock:
            outcome = state["outcome"]
            state["gave_up"] = outcome is None
        if outcome is None:
            board.msg = "Still creating the ticket; it appears after the refresh"
            board.refresh_soon(None, keep=True)
            return None
        if outcome[0] == "ok":  # the call ended as Esc was pressed
            return (outcome[1],)
        board.msg = f"Creating ticket failed: {outcome[1]}"
        return None
    except RuntimeError as e:
        board.msg = f"Creating ticket failed: {e}"
        return None


def copy_menu(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """`y`: copies the ticket's key, URL, a branch name or a Markdown link, chosen from a menu. The key comes first, so
    `y` then Enter copies it."""
    try:
        choices = workboard.copy_choices(card)
    except RuntimeError as e:
        board.msg = str(e)
        return
    chosen = popups.pick(screen, f"Copy {card['key']}", [(f"{name:<14}{text}"[:70], text) for name, text in choices])
    if chosen:
        copy(board, chosen)


def copy(board: "workboard.Board", text: str) -> None:
    try:
        system.copy_text(text)
    except (OSError, subprocess.CalledProcessError) as e:
        board.msg = f"Could not copy: {e}"
        return
    board.msg = f"Copied {text}"


def search_board(screen: curses.window, board: "workboard.Board") -> tuple[str, int, int] | None:
    """Edits the search on the status line and filters the board while you type. Enter keeps the search, Esc restores the old
    one. A click keeps the search too, and is returned as (kind, x, y) for the caller to act on, so a ticket on the filtered
    board can be clicked while the search is open."""
    before, text = board.search, board.search
    cursor = len(text)
    keyhints.push(keyhints.fixed(" type to filter the board · enter keeps the search · esc restores the old one · click a ticket"))
    curses.curs_set(1)
    try:
        while True:
            board.search, board.msg = text, f"/{text}"
            paint.draw(screen, board, flush=False)
            h, w = screen.getmaxyx()
            screen.move(h - 2, min(1 + measure.text_width(text[:cursor]), w - 1))
            term.show(screen)
            screen.timeout(-1)
            keypress = popups.read_key(screen)
            if keypress in ("\n", "\r"):
                board.msg = ""
                return None
            if keypress == "\x1b":
                event = popups.read_escape(screen)
                if event is None:
                    board.search, board.msg = before, ""
                    return None
                if isinstance(event, str):
                    text, cursor = popups.edit_line(text, cursor, event) or (text, cursor)
                elif event[0] == "press" and event[2] == h - 2:  # a click in the search line moves the cursor
                    cursor = popups.click_cursor(text, 0, event[1] - 1)
                elif event[0] in ("press", "context"):
                    board.msg = ""
                    return event
            elif (edited := popups.edit_line(text, cursor, keypress)) is not None:
                text, cursor = edited
    finally:
        keyhints.pop()
        curses.curs_set(0)


def choose_priority(screen: curses.window, board: "workboard.Board", title: str, current: str | None = None) -> str | None:
    """Asks for a priority, loading the site's priorities once. Returns the name, or None when cancelled or unavailable."""
    try:
        if not board.priorities:
            board.priorities = wait_for(screen, board, "Loading priorities…", lambda: changes.load_priority_names(board))
    except RuntimeError as e:
        load_failed(board, "priorities", e)
        return None
    board.msg = ""
    return popups.pick(screen, title, [(f"{name}  (current)" if name == current else name, name) for name in board.priorities])


def set_priority(screen: curses.window, board: "workboard.Board", cards: list[conf.Card]) -> None:
    """Asks for a priority and sets it on `cards`."""
    title = f"{cards[0]['key']} priority" if len(cards) == 1 else f"Priority of {len(cards)} tickets"
    chosen = choose_priority(screen, board, title, cards[0]["priority"] if len(cards) == 1 else None)
    if chosen:
        changes.change_priority(board, cards, chosen)


def choose_filter(screen: curses.window, board: "workboard.Board") -> None:
    """The `f` key: picks a filter, then its values from a checklist. Several values of one filter show the cards that
    have any of them; different filters work together."""
    kind = popups.pick(screen, "Filter", boardcolumns.filter_menu(board))
    if kind == "clear":
        board.facets.clear()
    elif kind:
        options, chosen = boardcolumns.facet_options(board, kind), board.facets.get(kind) or []
        values = popups.pick_many(screen, boardcolumns.FACETS[kind], options, chosen, boardcolumns.facet_people(board, kind))
        if values is not None:
            boardcolumns.set_facet(board, kind, values)
