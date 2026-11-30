"""Keys, the mouse and the main loop."""

import contextlib
import curses
import json
import locale
import os
import sys
import time
import traceback
from typing import Any, cast

from . import actions, adf, agents, cache, conf, details, images, jira, navigate, onboarding, paint, popups, rexio, workboard

KEYS = [
    ("", "Navigation"),
    ("arrows h j k l", "select a column / card"),
    ("enter v space", "ticket details (also a double-click)"),
    ("g", "go to a ticket by its key, such as ABC-123"),
    ("/", "search the key, summary and assignee; Esc clears"),
    ("f", "filter: assignee, type, priority, label, epic"),
    ("s", "swimlanes: none / by epic / by assignee"),
    ("b", "switch between the board and its backlog"),
    ("p", "projects: a board, my work or a saved filter"),
    ("Tab / S-Tab", "next / previous project"),
    ("x", "mark a card; M A P T S ! H L then change all"),
    ("Esc", "clear the marks, then the search, then hide the board"),
    ("y", "copy: key, URL, branch name, Markdown link"),
    ("u", "copy the URL"),
    ("o", "open in the browser"),
    ("i", "start a coding agent on the ticket"),
    ("r", f"refresh (also every {conf.REFRESH} s by itself)" if conf.REFRESH else "refresh"),
    ("rest on a card", "preview the ticket"),
    ("q", "hide the board, which keeps running (without Rex: quit)"),
    ("Q", "quit the board"),
    ("", ""),
    ("", "Actions"),
    ("H L  S-← →", "move to the previous / next status (or drag)"),
    ("J K  S-↓ ↑", "move down / up in the column (or drag)"),
    ("M", "move to any status"),
    ("A", "assign, or unassign"),
    ("P", "set the priority"),
    ("!", "flag as an impediment / remove the flag"),
    ("C", "comment"),
    ("E", "edit the summary"),
    ("D", "edit the description in $EDITOR"),
    ("T", "add or remove a label"),
    ("S", "move to a sprint or the backlog"),
    ("W", "watch / stop watching"),
    ("X", "link to another ticket"),
    ("N", "new ticket, with its fields"),
    ("U", "undo the last move or assignment"),
]


def mouse(screen: curses.window, board: "workboard.Board", kind: str, x: int, y: int) -> None:
    if kind == "move":
        board.moved = True
        target = board.at(x, y)
        items = board.columns()[target[0]].cards if target and target[1] is not None else []
        key = items[target[1]]["key"] if target and target[1] is not None and target[1] < len(items) else None
        if key is None:
            board.hover = None
        elif not board.hover or board.hover[0] != key:
            saved = cache.read_ticket(key)
            board.hover, board.hover_issue, board.hover_drawn = (key, x, y, time.monotonic()), saved[0] if saved else None, False
        return
    if kind in ("other", "drag"):
        return
    target = board.at(x, y)
    if kind == "release":
        press, board.press = board.press, None
        if press and target and target[0] != press[1]:
            actions.drop(screen, board, press[0], target[0])
        elif press and target and target[1] is not None:
            actions.reorder(screen, board, press[0], target[0], target[1])
        return
    if kind in ("left", "right"):
        board.ci = min(max(board.ci + (1 if kind == "right" else -1), 0), max(len(board.columns()) - 1, 0))
        return
    if target is None:
        return
    ci, row = target
    board.ci = ci
    if kind in ("up", "down"):
        n = len(board.columns()[ci].cards)
        board.row[ci] = min(max(board.row.get(ci, 0) + (1 if kind == "down" else -1), 0), max(n - 1, 0))
    else:
        board.press = None
        if row is not None:
            board.row[ci] = row
            card = cast("conf.Card", board.current())
            board.press = (card, ci)
            now = time.monotonic()
            if board.last_click[0] == card["key"] and now - board.last_click[1] < conf.DOUBLE_CLICK:
                board.press, board.last_click = None, ("", 0.0)  # the popup takes the release; no drag after it
                details.show_details(screen, board, card["key"])  # a double-click opens the card, as Enter does
                return
            board.last_click = (card["key"], now)


SHIFT_LEFT, SHIFT_RIGHT = curses.KEY_SLEFT, curses.KEY_SRIGHT
SHIFT_UP, SHIFT_DOWN = curses.KEY_SR, curses.KEY_SF
# The keys of `ticket_action`, which work on the board and in the details view; CHANGING_KEYS are the ones that change Jira.
CHANGING_KEYS = {ord(ch) for ch in "HLMAPTSCEDWX!"} | {SHIFT_LEFT, SHIFT_RIGHT}
MANY_KEYS = {ord(ch) for ch in "HLMAPTS!"} | {SHIFT_LEFT, SHIFT_RIGHT}  # the keys that change every marked card
TICKET_KEYS = CHANGING_KEYS | {ord(ch) for ch in "yuoi"}
# Keys that work while the board has no columns: refresh, filter, search, new ticket, undo, help, backlog, projects, Tab,
# hide, quit and Esc.
EMPTY_BOARD_KEYS = {ord(ch) for ch in "rf/gNU?bpqQ"} | {9, curses.KEY_BTAB, 27}


def handle_request(
    screen: curses.window, board: "workboard.Board", boards: "navigate.OpenBoards", request: dict[str, Any]
) -> "workboard.Board":
    """Acts on a request of the Rex plugin: "shown" says the board was hidden and is shown again, so it refreshes when its
    data is older than OPEN_REFRESH seconds; "select" selects a card (after the first refresh, when it is not loaded yet),
    "open" opens a ticket in the details view, also one that is not on the board, and "new" starts a new ticket. Returns
    the board on show."""
    if request.get("shown") and due_for_refresh(board, time.time(), conf.OPEN_REFRESH):
        board.start_fetch(board.msg, keep=True)
    key = str(request.get("open") or request.get("select") or "").upper()
    if key and not adf.TICKET_KEY.fullmatch(key):
        board.msg = f"Not a ticket key: {key[:30]}"
        return board
    if key and not board.select(key):
        board.wanted = key
    if request.get("open"):
        details.show_details(screen, board, key)
    elif request.get("new"):
        actions.new_ticket(screen, board)
    return board


def animating(board: "workboard.Board") -> bool:
    """Whether something on the board moves on its own: a spinner for a refresh, a card Jira works on, or the first load.
    A working agent's spinner turns with the redraw once a second: agents can work for hours, also while the board is
    hidden, and drawing the board 7 times a second all that time costs too much."""
    return bool(board.worker or board.busy)


def should_draw(dirty: bool, board: "workboard.Board", now: float, drawn_at: float) -> bool:
    """Whether the main loop draws this time: after a change (`dirty`), while something moves, and once a second for the
    age of the data. Drawing 7 times a second with nothing to show costs time on a large board."""
    return dirty or animating(board) or now - drawn_at >= 1.0 or (paint.hover_resting(board, now) and not board.hover_drawn)


def due_for_refresh(board: "workboard.Board", now: float, after: int | None = None) -> bool:
    """Whether the board on show should refresh by itself: `after` seconds (REFRESH by default) after its last refresh or
    try. Never when REFRESH is 0."""
    wait = conf.REFRESH if after is None else after
    return bool(
        conf.REFRESH and wait and board.query and board.fetched and not board.worker and now - max(board.fetched, board.tried) >= wait
    )


def ticket_action(screen: curses.window, board: "workboard.Board", card: conf.Card, many: list[conf.Card], keypress: int) -> bool:
    """The keys that act on a ticket, the same on the board and in the details view: copy (y, u), open in the browser (o),
    start the agent (i), and the uppercase keys that change it in Jira. `many` is what M, A, P, T, S, !, H and L change: the
    marked cards on the board, or just `card`. Returns whether `keypress` is one of these keys.

    A key that changes Jira does nothing while Jira still works on every card it would change, and says so, before it
    asks anything, so that no text the user types is thrown away."""
    changing = many if keypress in MANY_KEYS else [card]
    if keypress in CHANGING_KEYS and changing and all(c["key"] in board.busy for c in changing):
        board.msg = f"Jira is still working on {workboard.busy_names(changing)}. Try again in a moment."
        return True
    if keypress == ord("y"):
        actions.copy_menu(screen, board, card)
    elif keypress == ord("u"):
        actions.copy(board, f"{jira.site()}/browse/{card['key']}")
    elif keypress == ord("o"):
        actions.open_url(board, f"{jira.site()}/browse/{card['key']}")
    elif keypress == ord("i"):
        agents.start_agent(screen, board, card)
    elif keypress in (ord("H"), ord("L"), SHIFT_LEFT, SHIFT_RIGHT):
        order, step = board.order(), 1 if keypress in (ord("L"), SHIFT_RIGHT) else -1
        steps = [
            (card, order[order.index(card["status"]) + step])
            for card in many
            if card["status"] in order and 0 <= order.index(card["status"]) + step < len(order)
        ]
        allowed = actions.allowed_moves(screen, board, [card for card, _ in steps]) if steps else {}
        if allowed is None:
            return True
        moves = [(card, status) for card, status in steps if status in allowed[card["key"]]]
        if moves:
            actions.transition(screen, board, moves)
            board.marked.clear()
        elif steps:
            board.msg = f"The workflow does not allow {steps[0][0]['key']} → {steps[0][1]}. M shows the statuses it allows."
    elif keypress == ord("M"):
        allowed = actions.allowed_moves(screen, board, many)
        if allowed is None:
            return True
        options = [(o, o) for o in board.order() if all(o in allowed[c["key"]] for c in many)]
        if not options:
            board.msg = f"The workflow allows no status that all {len(many)} tickets can move to"
            return True
        status = popups.pick(screen, f"{card['key']} →" if len(many) == 1 else f"{len(many)} tickets →", options)
        if status:
            actions.transition(screen, board, [(card, status) for card in many])
            board.marked.clear()
    elif keypress == ord("A"):
        chosen = actions.choose_assignee(screen, board, f"{card['key']} assignee" if len(many) == 1 else f"Assignee of {len(many)} tickets")
        if chosen:
            actions.assign(screen, board, many, *chosen)
            board.marked.clear()
    elif keypress == ord("P"):
        actions.set_priority(screen, board, many)
        board.marked.clear()
    elif keypress == ord("!"):
        actions.toggle_flag(board, many)
        board.marked.clear()
    elif keypress == ord("T"):
        actions.edit_labels(screen, board, many)
        board.marked.clear()
    elif keypress == ord("S"):
        actions.move_to_sprint(screen, board, many)
        board.marked.clear()
    elif keypress == ord("C"):
        actions.comment(screen, board, card)
    elif keypress == ord("E"):
        actions.edit_summary(screen, board, card)
    elif keypress == ord("D"):
        actions.edit_description(screen, board, card)
    elif keypress == ord("W"):
        actions.toggle_watch(screen, board, card)
    elif keypress == ord("X"):
        actions.link_ticket(screen, board, card)
    else:
        return False
    return True


def go_to_ticket(screen: curses.window, board: "workboard.Board") -> None:
    """Asks for a ticket key and opens the ticket in the details view. A bare number takes the project on show."""
    answer = popups.ask(screen, "Go to ticket")
    if not answer:
        return
    key = answer.strip().upper()
    if key.isdigit() and conf.PROJECT:
        key = f"{conf.PROJECT}-{key}"
    if adf.TICKET_KEY.fullmatch(key):
        details.show_details(screen, board, key)
    else:
        board.msg = f"Not a ticket key: {answer[:30]}"


def hide_window(board: "workboard.Board") -> None:
    """Hides the board's window in Rex. The board keeps running. It says so on the status line when Rex cannot hide it."""
    try:
        rexio.hide_board()
    except RuntimeError as e:
        board.msg = f"Could not hide the board: {e}"


def handle_key(screen: curses.window, board: "workboard.Board", boards: "navigate.OpenBoards", keypress: int) -> "workboard.Board | None":
    """Applies `keypress` (a key code from getch) to `board`, drawn on the curses `screen`. `boards` holds the boards
    made so far, by project index (and (index, "backlog") for a backlog). Returns the board on show, which the keys
    `b`, `p`, Tab and the board list can change, or None when the key closes the board."""
    cols = board.columns()
    if not cols and keypress not in EMPTY_BOARD_KEYS:
        return board
    items = cols[min(board.ci, len(cols) - 1)].cards if cols else []
    card = board.current()
    many = workboard.targets(board, card) if card else []
    # Lowercase keys: select, filter and views. Nothing here changes Jira.
    if keypress == ord("Q"):
        return None
    if keypress == ord("q"):
        if not os.environ.get("REX_BLOCK"):
            return None  # without Rex there is no window to hide
        hide_window(board)
        return board
    if keypress == 27:
        event = popups.read_mouse(screen)
        if event is not None:
            mouse(screen, board, *event)
        elif board.marked:
            board.marked.clear()
            board.msg = "Marks cleared"
        elif board.search:
            board.search = ""
        elif os.environ.get("REX_BLOCK"):
            hide_window(board)
    elif keypress == ord("/"):
        actions.search_board(screen, board)
    elif keypress in (ord("l"), curses.KEY_RIGHT):
        board.ci = min(board.ci + 1, len(cols) - 1)
    elif keypress in (ord("h"), curses.KEY_LEFT):
        board.ci = max(board.ci - 1, 0)
    elif keypress in (ord("j"), curses.KEY_DOWN):
        board.row[board.ci] = min(board.row.get(board.ci, 0) + 1, max(len(items) - 1, 0))
    elif keypress in (ord("k"), curses.KEY_UP):
        board.row[board.ci] = max(board.row.get(board.ci, 0) - 1, 0)
    elif keypress == ord("f"):
        actions.choose_filter(screen, board)
    elif keypress == ord("s"):
        if board.flat:
            board.msg = "The backlog has no swimlanes"
        else:
            board.lanes = workboard.LANES[(workboard.LANES.index(board.lanes) + 1) % len(workboard.LANES)]
            board.lane_top, board.msg = 0, f"Swimlanes by {board.lanes}" if board.lanes else "No swimlanes"
    elif keypress == ord("b"):
        if not board.flat and not (conf.PROJECT or conf.env("BACKLOG_JQL")):
            # Without a project the backlog query would be every open issue of the whole site.
            board.msg = "This view has no backlog: it is not one project (set backlog_jql for it)"
            return board
        return navigate.show_project(boards, conf.CURRENT, backlog=not board.flat)
    elif keypress == ord("p"):
        return navigate.browse_boards(screen, board, boards)
    elif keypress in (9, curses.KEY_BTAB) and len(conf.PROJECTS) > 1:
        return navigate.show_project(boards, (conf.CURRENT + (1 if keypress == 9 else -1)) % len(conf.PROJECTS))
    elif keypress == ord("?"):
        popups.show_help(screen)
    elif keypress == ord("r"):
        board.start_fetch()
    elif keypress == ord("g"):
        go_to_ticket(screen, board)
    elif keypress == ord("N"):
        actions.new_ticket(screen, board)
    elif keypress == ord("U"):  # needs no selected card: the moved cards may have left the column on show
        actions.undo(screen, board)
    elif not card:
        pass
    elif keypress == ord("x"):
        board.marked ^= {card["key"]}
        board.msg = f"{len(board.marked)} marked · M A P T S ! H L act on all of them · Esc clears" if board.marked else "No cards marked"
    elif keypress in (10, 13, ord("v"), ord(" ")):
        details.show_details(screen, board, card["key"])
    elif keypress in (ord("J"), ord("K"), SHIFT_DOWN, SHIFT_UP):
        step = 1 if keypress in (ord("J"), SHIFT_DOWN) else -1
        at = items.index(card) + step
        if 0 <= at < len(items):
            actions.rank(screen, board, card, items[at], step < 0)
    else:
        ticket_action(screen, board, card, many, keypress)
    seen = board.current()
    if seen:
        board.changed.discard(seen["key"])
    if json.dumps(board.cards) != board.saved:
        board.save_cache()
    return board


def run(screen: curses.window) -> None:
    curses.curs_set(0)
    curses.use_default_colors()
    for pair, color in enumerate(
        [
            curses.COLOR_YELLOW,
            curses.COLOR_RED,
            curses.COLOR_MAGENTA,
            curses.COLOR_GREEN,
            curses.COLOR_CYAN,
            curses.COLOR_BLUE,
        ],
        1,
    ):
        curses.init_pair(pair, color, -1)
    if curses.COLORS >= 256 and paint.LABEL_PAIR + len(paint.LABEL_PALETTE) < curses.COLOR_PAIRS:
        for n, color in enumerate(paint.LABEL_PALETTE):
            curses.init_pair(paint.LABEL_PAIR + n, color, -1)
        paint.LABEL_COLORS[:] = [paint.LABEL_PAIR + n for n in range(len(paint.LABEL_PALETTE))]
    paint.style_attr.cache_clear()
    boards: navigate.OpenBoards = {}
    configured = [dict(cfg) for cfg in conf.PROJECTS]
    first_run = not os.path.exists(os.path.join(cache.cache_dir(), "last-project"))
    conf.background(cache.prune_cache)
    conf.background(adf.load_project_keys)
    conf.background(cache.remember_site)
    board = navigate.show_project(boards, navigate.last_project(), backlog=navigate.last_backlog())
    navigate.start_board_list()
    title = navigate.start_menu_title(first_run, conf.PROJECTS[conf.CURRENT])
    request = cache.take_request()
    if title and not (request or {}).get("open"):
        paint.draw(screen, board)
        board = navigate.browse_boards(screen, board, boards, title)
    if request:
        paint.draw(screen, board)
        board = handle_request(screen, board, boards, request)
    seen = cache.clear_marker()
    dirty, drawn_at = True, 0.0
    while True:
        popups.LIVE_BOARD[:] = [board]  # for the idle work while a popup is open
        if should_draw(dirty, board, time.monotonic(), drawn_at):
            paint.draw(screen, board)
            dirty, drawn_at = False, time.monotonic()
            board.hover_drawn = paint.hover_resting(board, drawn_at)
        due = board.hover is not None and not board.hover_drawn
        wait = int((conf.HOVER_DELAY - (time.monotonic() - board.hover[3])) * 1000) + 1 if due and board.hover else conf.POLL_MS
        screen.timeout(max(1, min(conf.POLL_MS, wait)))  # wake up when a card's preview is due
        keypress = screen.getch()
        if cache.clear_marker() != seen:
            seen = cache.clear_marker()
            board = navigate.forget(boards, configured)
            navigate.start_board_list()
            dirty = True
            continue
        dirty |= board.poll()
        rexio.report_status(*rexio.board_status(board))
        if board.failed:
            board.failed = False
            auth = jira.auth_kind(board.msg) or jira.check_login()
            title = f"{board.name} did not load. {'Log in, or choose' if auth else 'Choose'} a board"
            if not jira.login_available():
                title = "Log in to start"
            board = navigate.browse_boards(screen, board, boards, title, auth)
            dirty = True
            continue
        if keypress == -1:
            if due_for_refresh(board, time.time()):
                board.start_fetch(board.msg, keep=True)
            rexio.start_agent_look(board, time.time())
            request = cache.take_request()
            if request:
                board = handle_request(screen, board, boards, request)
                dirty = True
            continue
        hovered, board.moved = board.hover, False
        before, board = board, handle_key(screen, board, boards, keypress)
        if not before.moved:  # a mouse move changes no view, and comes many times a second
            navigate.save_view(before)  # the window can close at any moment (cmd+shift+j), so the view is saved after every key
        if board is None:
            return
        if not before.moved:
            navigate.save_view(board)
        if before.moved:  # a mouse move changes the screen only when it reaches another card
            dirty = dirty or board is not before or board.hover != hovered
        else:
            dirty, before.hover = True, None


def main() -> None:
    """Runs a subcommand (login, logout, my-tickets, clear-cache), or the board."""
    if sys.argv[1:] == ["login"]:
        code = onboarding.login()
        if code == 0:
            onboarding.switch_login()
        sys.exit(code)
    if sys.argv[1:] == ["logout"]:
        sys.exit(onboarding.logout())
    if sys.argv[1:] == ["my-tickets"]:
        try:
            print(json.dumps(jira.my_tickets()))
        except (RuntimeError, ValueError, KeyError) as e:
            print(e, file=sys.stderr)
            sys.exit(1)
        sys.exit(0)
    if sys.argv[1:] == ["clear-cache"]:
        removed = cache.clear_cache()
        print(f"Cleared {removed} saved file{'' if removed == 1 else 's'}" if removed else "Nothing was saved")
        sys.exit(0)
    if conf.CONFIG_ERROR:
        print(conf.CONFIG_ERROR, file=sys.stderr)
        sys.exit(1)
    try:  # everything that starts the board, so an error never closes the window with nothing on it
        alone, other = cache.take_board_lock()
        if not alone:
            print("The Jira board is already running" + (" in another Rex session." if other else "."))
            if other:
                try:
                    if input("Press Enter to go there, or close this window. ") is not None:
                        rexio.select_session(other)
                except (EOFError, KeyboardInterrupt, RuntimeError, KeyError, ValueError):
                    pass
            sys.exit(0)
        images.KITTY = images.kitty_supported()
        paint.SYNC = os.isatty(1)
        rexio.STATUS = paint.SYNC and bool(os.environ.get("REX_BLOCK"))
        locale.setlocale(locale.LC_ALL, "")
        os.write(1, paint.MOUSE_ON)
        curses.wrapper(run)
    except Exception:  # the floating window would close and take the traceback with it
        log = cache.crash_log()
        os.write(1, paint.MOUSE_OFF)
        last = traceback.format_exc().splitlines()[-1]
        rexio.report_status("error", f"The board stopped: {last}"[:200])
        print(f"\nThe board stopped because of an error. The details are in {log}.\n{last}")
        with contextlib.suppress(EOFError, KeyboardInterrupt):
            input("Press Enter to close.")
        sys.exit(3)  # tells the plugin's start step that the error was shown already
    finally:
        os.write(1, paint.MOUSE_OFF)
        rexio.report_status("idle")
