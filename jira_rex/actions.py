"""The keys that change a ticket: what they ask. The changes themselves are in `changes`."""

import curses
import os
import shlex
import subprocess
import tempfile
import time
from collections.abc import Callable
from typing import Any, TypeVar

from . import adf, changes, conf, images, jira, paint, popups, reads, rexio, system, workboard, writes

T = TypeVar("T")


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
        board.transitions.update(loaded)
    return changes.permitted_moves(board, cards)


def drop(screen: curses.window, board: "workboard.Board", card: conf.Card, ci: int) -> None:
    title, statuses, _ = board.columns()[ci]
    many = workboard.targets(board, card)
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
    chosen = popups.pick_person(screen, title, changes.label_entries(board, cards), typed=("Add the label “{}”", "A new label"))
    if chosen:
        changes.change_labels(board, cards, chosen)


def move_to_sprint(screen: curses.window, board: "workboard.Board", cards: list[conf.Card]) -> None:
    """Asks for an active or future sprint of the project's board, or the backlog, and moves the tickets there. Needs the
    API token."""
    card = cards[0]
    board_id = board.settings.env("BOARD")
    if not board_id:
        board.msg = "Set the board option to move tickets between sprints"
        return
    try:
        sprints = wait_for(screen, board, "Loading sprints…", lambda: reads.board_sprints(board.me or jira.my_email(), board_id))
    except (RuntimeError, ValueError, KeyError) as e:
        board.msg = f"Could not load sprints: {e}"
        return
    groups = changes.sprint_groups(sprints)
    title = f"{card['key']} → sprint" if len(cards) == 1 else f"{len(cards)} tickets → sprint"
    chosen = popups.pick(screen, title, [*((name, ident) for ident, name in groups.items()), ("Backlog (no sprint)", "backlog")])
    if not chosen:
        board.msg = ""
        return
    changes.send_to_sprint(board, cards, groups, chosen)


def link_ticket(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """Links the ticket to another one: choose the link type and direction, then type the other ticket's key."""
    if not board.link_types:
        link_types = try_wait_for(screen, board, "Loading link types…", reads.load_link_types)
        if link_types is None:
            return
        board.link_types = link_types
    chosen = popups.pick_person(screen, f"{card['key']}: link type", changes.link_entries(board.link_types, card["key"]), allow_text=False)
    if not chosen:
        return
    name = chosen.split("|", 1)[1]
    other = popups.ask(screen, f"{card['key']} {name}: the other ticket's key") or ""
    changes.add_link(board, card, chosen, other)


def edit_description(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """Edits the description in $EDITOR as plain text. Asks first when the description has formatting that plain text
    would lose."""
    key = card["key"]
    try:
        description = wait_for(screen, board, f"Loading {key}…", lambda: reads.load_description(key))
    except RuntimeError as e:
        board.msg = f"Loading {key} failed: {e}"
        return
    keeps_all, before = changes.description_text(description)
    if not keeps_all:
        options = [("Edit it as plain text (formatting is lost)", "edit"), ("Cancel", "cancel")]
        if popups.pick(screen, f"{key}: the description has formatting", options) != "edit":
            return
    after = edit_text(screen, board, key, before)
    if after is None:
        return
    if after == before:
        board.msg = "Description unchanged"
        return
    changes.change_description(board, card, after)


def edit_text(screen: curses.window, board: "workboard.Board", name: str, text: str) -> str | None:
    """Opens `text` in $EDITOR and returns what the user saved, without the newlines at the end. Returns None after it shows
    the error when the editor does not start. `name` starts the temporary file's name."""
    with tempfile.NamedTemporaryFile("w+", suffix=".txt", prefix=f"{name}-", delete=False) as f:
        f.write(text + "\n")
    try:
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or system.default_editor()
        with paint.outside_curses(screen):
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
    if not board.settings.project:
        board.msg = "Set the project option to create tickets"
        return
    if not board.project_info:
        project = board.settings.project
        info = try_wait_for(screen, board, "Loading ticket types…", lambda: reads.load_project(project))
        if info is None:
            return
        board.project_info = info
    types = reads.ticket_types(board.project_info, board.settings.default_type, subtasks=bool(parent))
    if not types:
        board.msg = f"{board.settings.project} has no subtask type"
        return
    what = f"subtask of {parent}" if parent else f"{board.settings.project} ticket"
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
                sprints = reads.board_sprints(board.me or jira.my_email(), board_id)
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
    project = board.settings.project
    try:
        key = wait_for(screen, board, "Creating ticket…", lambda: writes.create_ticket(project, kind, summary, draft))
    except RuntimeError as e:
        board.msg = f"Creating ticket failed: {e}"
        return
    problems = []
    if key is not None:
        try:
            problems = wait_for(screen, board, f"Setting the fields of {key}…", lambda: changes.finish_created(board, key, draft))
        except RuntimeError:
            problems = ["not waited for; they are being set"]
    changes.note_created(board, key, problems)


def copy_menu(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """`y`: copies the ticket's key, URL, a branch name or a Markdown link, chosen from a menu. The key comes first, so
    `y` then Enter copies it."""
    chosen = popups.pick(screen, f"Copy {card['key']}", [(f"{name:<14}{text}"[:70], text) for name, text in workboard.copy_choices(card)])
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
            board.priorities = wait_for(screen, board, "Loading priorities…", lambda: reads.load_priorities(board.me or jira.my_email()))
    except (RuntimeError, ValueError, KeyError) as e:
        board.msg = f"Could not load priorities: {e}"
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
    kind = popups.pick(screen, "Filter", workboard.filter_menu(board))
    if kind == "clear":
        board.facets.clear()
    elif kind:
        values = popups.pick_many(screen, workboard.FACETS[kind], workboard.facet_options(board, kind), board.facets.get(kind) or [])
        if values is not None:
            workboard.set_facet(board, kind, values)
