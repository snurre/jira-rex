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

from . import (
    actions,
    adf,
    available,
    boardcolumns,
    cache,
    changes,
    conf,
    contextmenu,
    details,
    images,
    jira,
    keyhints,
    keymap,
    launch,
    logins,
    menubar,
    navigate,
    onboarding,
    paint,
    popups,
    projects,
    reads,
    rexio,
    term,
    ticketkeys,
    workboard,
)

QUIT_WAIT_SECONDS = 90  # the longest that quitting waits for writes that Jira has not confirmed (an acli write can take over a minute)
PRUNE_CHECK_EVERY = 3600  # seconds between looks at whether the cache is due to be pruned (see cache.prune_daily)


def mouse(screen: curses.window, board: "workboard.Board", kind: str, x: int, y: int) -> None:
    if kind == "move":
        board.view.moved = True
        target = board.view.at(x, y)
        items = board.columns()[target[0]].cards if target and target[1] is not None else []
        key = items[target[1]]["key"] if target and target[1] is not None and target[1] < len(items) else None
        if key is None:
            board.view.hover = None
        elif not board.view.hover or board.view.hover[0] != key:
            saved = cache.read_ticket(key)
            board.view.hover, board.view.hover_issue = (key, x, y, time.monotonic()), saved[0] if saved else None
            board.view.hover_drawn = False
        return
    if kind in ("other", "drag"):
        return
    if kind == "context":
        contextmenu.open_menu(screen, board, x, y)
        return
    target = board.view.at(x, y)
    if kind == "release":
        press, board.view.press = board.view.press, None
        if press and target and target[0] != press[1]:
            actions.drop(screen, board, press[0], target[0])
        elif press and target and target[1] is not None:
            changes.reorder(board, press[0], target[0], target[1])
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
        board.view.press = None
        if row is not None:
            board.row[ci] = row
            card = cast("conf.Card", board.current())
            board.view.press = (card, ci)
            now = time.monotonic()
            if board.view.last_click[0] == card["key"] and now - board.view.last_click[1] < conf.DOUBLE_CLICK:
                board.view.press, board.view.last_click = None, ("", 0.0)  # the popup takes the release; no drag after it
                details.show_details(screen, board, card["key"])  # a double-click opens the card, as Enter does
                return
            board.view.last_click = (card["key"], now)


def beside_commands(screen: curses.window, board: "workboard.Board") -> menubar.Nested:
    """What the menu bar asks for the menus beside its commands with choices: the ones of the right-click menu, for the selected ticket."""

    def nested(names: set[str]) -> dict[str, menubar.Rows]:
        card = board.current() if board.columns() else None
        # The rows of these menus hold actions, which are a kind of what a bar row gives back. Nothing writes to the lists.
        return cast("dict[str, menubar.Rows]", contextmenu.nested_menus(screen, board, card, names))

    return nested


def handle_request(
    screen: curses.window, board: "workboard.Board", boards: "projects.OpenBoards", request: dict[str, Any]
) -> "workboard.Board":
    """Acts on a request of the Rex plugin (see rexio.apply_request): opens a ticket in the details view, also one that is
    not on the board, or starts a new ticket. Returns the board on show."""
    key, new = rexio.apply_request(board, request, time.time())
    if key:
        details.show_details(screen, board, key)
    elif new:
        actions.new_ticket(screen, board)
    return board


def should_draw(dirty: bool, board: "workboard.Board", now: float, drawn_at: float) -> bool:
    """Whether the main loop draws this time: after a change (`dirty`), while something moves, and once a second for the
    age of the data. Drawing 7 times a second with nothing to show costs time on a large board. A hidden window
    (`conf.HIDDEN`) draws only after a change."""
    if dirty:
        return True
    if conf.HIDDEN:
        return False
    return paint.animating(board) or now - drawn_at >= 1.0 or (paint.hover_resting(board, now) and not board.view.hover_drawn)


def go_to_ticket(screen: curses.window, board: "workboard.Board") -> None:
    """Asks for a ticket key and opens the ticket in the details view. A bare number takes the project on show."""
    answer = popups.ask(screen, "Go to ticket")
    if not answer:
        return
    key = answer.strip().upper()
    if key.isdigit() and board.settings.project:
        key = f"{board.settings.project}-{key}"
    if adf.TICKET_KEY.fullmatch(key):
        details.show_details(screen, board, key)
    else:
        board.msg = f"Not a ticket key: {answer[:30]}"


def wait_for_writes(screen: curses.window, board: "workboard.Board", boards: "projects.OpenBoards") -> None:
    """Before the board ends, waits while Jira still works on changes that the user made, because ending the process stops the
    threads that send them. The status line shows a spinner and what is pending. Esc ends the wait, and so does `QUIT_WAIT_SECONDS`."""
    open_boards = [board, *(other for other in boards.values() if other is not board)]
    deadline = time.monotonic() + QUIT_WAIT_SECONDS
    shown = False
    try:
        while time.monotonic() < deadline:
            for open_board in open_boards:
                open_board.apply_finished()
            pending = [key for open_board in open_boards for key in open_board.busy]
            if not pending:
                return
            screen.timeout(100)  # again on every turn: reading a mouse report puts the screen back to blocking
            if not shown:
                keyhints.push(keyhints.fixed(" esc quits without waiting"))
                shown = True
            board.msg = f"{term.spinner(time.monotonic())} Waiting for Jira to finish: {', '.join(pending)}"
            paint.draw(screen, board)
            if screen.getch() == 27 and popups.read_mouse(screen) is None:
                return
    finally:
        if shown:
            keyhints.pop()
            screen.timeout(-1)


def hide_window(board: "workboard.Board") -> None:
    """Hides the board's window in Rex. The board keeps running. It says so on the status line when Rex cannot hide it."""
    try:
        rexio.hide_board()
    except RuntimeError as e:
        board.msg = f"Could not hide the board: {e}"


def handle_key(screen: curses.window, board: "workboard.Board", boards: "projects.OpenBoards", keypress: int) -> "workboard.Board | None":
    """Applies `keypress` (a key code from getch) to `board`, drawn on the curses `screen`. `boards` holds the boards
    made so far, by project index (and (index, "backlog") for a backlog). Returns the board on show, which the keys
    `b`, `p`, Tab and the board list can change, or None when the key closes the board."""
    command = keymap.COMMAND_OF_KEY.get(keypress)
    name = command.name if command else ""
    cols = board.columns()
    if not cols and (command is None or command.needs_card):
        return board
    items = cols[min(board.ci, len(cols) - 1)].cards if cols else []
    card = board.current()
    many = boardcolumns.targets(board, card) if card else []
    # Commands that select, filter and show views change nothing in Jira.
    if name == "quit":
        wait_for_writes(screen, board, boards)
        board.forget_search()
        return None
    if name == "hide":
        if not os.environ.get("REX_BLOCK"):
            wait_for_writes(screen, board, boards)
            board.forget_search()
            return None  # without Rex there is no window to hide
        hide_window(board)
        return board
    if name == "escape":
        event = popups.read_mouse(screen)
        if event is not None:
            title = menubar.title_at(board, event[1]) if event[0] == "press" and event[2] == menubar.BAR_ROW else None
            if title is None:
                mouse(screen, board, *event)
            elif (chosen := menubar.open_bar_menu(screen, board, title, beside_commands(screen, board))) is not None:
                if callable(chosen):
                    chosen()
                else:
                    return handle_key(screen, board, boards, chosen)
        elif board.marked:
            board.marked.clear()
            board.msg = "Marks cleared"
        elif board.search:
            board.search = ""
        elif os.environ.get("REX_BLOCK"):
            hide_window(board)
    elif name == "search":
        clicked = actions.search_board(screen, board)
        if clicked:
            mouse(screen, board, *clicked)
    elif name == "right":
        board.ci = min(board.ci + 1, len(cols) - 1)
    elif name == "left":
        board.ci = max(board.ci - 1, 0)
    elif name == "down":
        board.row[board.ci] = min(board.row.get(board.ci, 0) + 1, max(len(items) - 1, 0))
    elif name == "up":
        board.row[board.ci] = max(board.row.get(board.ci, 0) - 1, 0)
    elif name == "first":
        board.row[board.ci] = 0
    elif name == "last":
        board.row[board.ci] = max(len(items) - 1, 0)
    elif name == "filter":
        actions.choose_filter(screen, board)
    elif name == "lanes":
        if board.flat:
            board.msg = "The backlog has no swimlanes"
        else:
            board.lanes = boardcolumns.LANES[(boardcolumns.LANES.index(board.lanes) + 1) % len(boardcolumns.LANES)]
            board.view.lane_top, board.msg = 0, f"Swimlanes by {board.lanes}" if board.lanes else "No swimlanes"
    elif name == "backlog":
        if not board.flat and not (board.settings.project or board.settings.env("BACKLOG_JQL")):
            # Without a project the backlog query would be every open issue of the whole site.
            board.msg = "This view has no backlog: it is not one project (set backlog_jql for it)"
            return board
        return projects.show_project(boards, conf.CURRENT, backlog=not board.flat)
    elif name == "projects":
        return navigate.browse_boards(screen, board, boards)
    elif name in ("next_project", "previous_project") and len(conf.PROJECTS) > 1:
        return projects.show_project(boards, (conf.CURRENT + (1 if name == "next_project" else -1)) % len(conf.PROJECTS))
    elif name == "help":
        agent = bool(card and board.agents.get(card["key"]))
        popups.show_help(
            screen,
            keymap.board_help(
                bool(card), len(board.marked), bool(board.search), board.flat, agent, frozenset(available.unavailable(board, card))
            ),
        )
    elif name == "refresh":
        board.start_fetch()
    elif name == "toggle_unassigned":
        board.toggle_unassigned()
    elif name == "reload_models":
        actions.reload_models(screen, board)
    elif name == "go_to_ticket":
        go_to_ticket(screen, board)
    elif name == "new_ticket":
        actions.new_ticket(screen, board)
    elif name == "undo":  # needs no selected card: the moved cards may have left the column on show
        changes.undo(board)
    elif not card:
        pass
    elif name == "mark":
        board.marked ^= {card["key"]}
        board.msg = f"{len(board.marked)} marked · M A P T S ! H L act on all of them · Esc clears" if board.marked else "No cards marked"
    elif name == "open_details":
        details.show_details(screen, board, card["key"])
    elif name == "rank":
        step = 1 if keypress in (ord("J"), keymap.SHIFT_DOWN) else -1
        at = items.index(card) + step
        if 0 <= at < len(items):
            changes.rank(board, card, items[at], step < 0)
    else:
        ticketkeys.ticket_action(screen, board, card, many, keypress)
    seen = board.current()
    if seen:
        board.changed.discard(seen["key"])
    # A mouse move changes no card, and comes many times a second.
    if not board.view.moved and json.dumps(board.cards) != board.saved:
        board.save_cache()
    return board


def setup_screen(screen: curses.window) -> None:
    """Hides the cursor and sets up the colours."""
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
    if curses.COLORS >= 256 and term.LABEL_PAIR + len(term.LABEL_PALETTE) < curses.COLOR_PAIRS:
        for n, color in enumerate(term.LABEL_PALETTE):
            curses.init_pair(term.LABEL_PAIR + n, color, -1)
        term.LABEL_COLORS[:] = [term.LABEL_PAIR + n for n in range(len(term.LABEL_PALETTE))]
    term.style_attr.cache_clear()


def run_details(screen: curses.window, ticket_key: str) -> None:
    """The `view` mode: the details of `ticket_key`, filling the screen, until `q` closes them. It takes no
    board lock and reports nothing to Rex, so it runs beside the board."""
    setup_screen(screen)
    board = projects.show_project({}, projects.last_project(), backlog=projects.last_backlog())
    details.show_details(screen, board, ticket_key, fill=True)


def run(screen: curses.window) -> None:
    setup_screen(screen)
    boards: projects.OpenBoards = {}
    configured = [dict(cfg) for cfg in conf.PROJECTS]
    first_run = not os.path.exists(os.path.join(cache.cache_dir(), "last-project"))
    conf.background(cache.prune_daily)
    conf.background(cache.load_project_keys)
    conf.background(cache.remember_site)
    conf.background(launch.prefetch_opencode_models)
    board = projects.show_project(boards, projects.last_project(), backlog=projects.last_backlog())
    projects.start_board_list()
    title = projects.start_menu_title(first_run, conf.PROJECTS[conf.CURRENT])
    request = rexio.take_request()
    if title and not (request or {}).get("open"):
        paint.draw(screen, board)
        board = navigate.browse_boards(screen, board, boards, title)
    if request:
        paint.draw(screen, board)
        board = handle_request(screen, board, boards, request)
    seen = cache.clear_marker()
    dirty, drawn_at, prune_at = True, 0.0, time.monotonic() + PRUNE_CHECK_EVERY
    while True:
        popups.LIVE_BOARD[:] = [board]  # for the idle work while a popup is open
        if should_draw(dirty, board, time.monotonic(), drawn_at):
            paint.draw(screen, board)
            dirty, drawn_at = False, time.monotonic()
            board.view.hover_drawn = paint.hover_resting(board, drawn_at)
        hover = board.view.hover
        wait = conf.POLL_MS
        if hover and not board.view.hover_drawn:
            wait = int((conf.HOVER_DELAY - (time.monotonic() - hover[3])) * 1000) + 1
        screen.timeout(max(1, min(conf.POLL_MS, wait)))  # wake up when a card's preview is due
        keypress = screen.getch()
        if cache.clear_marker() != seen:
            seen = cache.clear_marker()
            board = navigate.forget(boards, configured)
            projects.start_board_list()
            dirty = True
            continue
        dirty |= board.tick(time.time())
        if time.monotonic() >= prune_at:  # a board that stays open for days prunes too
            prune_at = time.monotonic() + PRUNE_CHECK_EVERY
            conf.background(cache.prune_daily)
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
            request = rexio.take_request()
            if request:
                board = handle_request(screen, board, boards, request)
                dirty = True
            continue
        conf.HIDDEN = False  # a key comes only from a window on show
        hovered, board.view.moved = board.view.hover, False
        before, board = board, handle_key(screen, board, boards, keypress)
        if not before.view.moved:  # a mouse move changes no view, and comes many times a second
            projects.save_view(before)  # the window can close at any moment (cmd+shift+j), so the view is saved after every key
        if board is None:
            return
        if not before.view.moved:
            projects.save_view(board)
        if before.view.moved:  # a mouse move changes the screen only when it reaches another card
            dirty = dirty or board is not before or board.view.hover != hovered
        else:
            dirty, before.view.hover = True, None


def hard_exit(status: int) -> None:
    """Ends the process now, without waiting for the threads that are still talking to Jira. A normal exit joins the pools of
    `conf.side_by_side`, so closing the board would wait for the network for as long as a slow call takes. The board
    writes its files to a temporary file and moves it into place, so a write that this cuts short leaves nothing half written."""
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(OSError, ValueError):
            stream.flush()
    os._exit(status)


def main() -> None:
    """Runs a subcommand (login, logout, my-tickets, clear-cache, view KEY), or the board."""
    if sys.argv[1:] == ["login"]:
        code = onboarding.login()
        if code == 0:
            logins.switch_login()
        sys.exit(code)
    if sys.argv[1:] == ["logout"]:
        sys.exit(onboarding.logout())
    if sys.argv[1:] == ["my-tickets"]:
        try:
            print(json.dumps(reads.my_tickets()))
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
    viewed = sys.argv[2] if len(sys.argv) == 3 and sys.argv[1] == "view" else ""
    if viewed and not cache.ticket_file(viewed):
        print(f"{viewed} is not a ticket key", file=sys.stderr)
        sys.exit(1)
    status = 0
    try:  # everything that starts the board, so an error never closes the window with nothing on it
        alone, other = (True, "") if viewed else cache.take_board_lock(rexio.own_session, rexio.rex_binary() if rexio.in_rex() else "")
        if not alone:
            print("The Jira board is already running" + (" in another Rex session." if other else "."))
            if other:
                try:
                    if input("Press Enter to go there, or close this window. ") is not None:
                        rexio.select_session(other)
                except (EOFError, KeyboardInterrupt, RuntimeError, KeyError, ValueError):
                    pass
            sys.exit(0)
        images.KITTY = not viewed and images.kitty_supported()  # a pane can lose its images when the focus moves to another pane
        projects.AVATAR_FETCHER = images.fetch_avatar if images.KITTY else None
        jira.SITE_FALLBACK = cache.cached_site
        term.SYNC = os.isatty(1)
        workboard.TICK_HOOKS[:] = [] if viewed else [rexio.on_tick]
        rexio.STATUS = term.SYNC and bool(os.environ.get("REX_BLOCK")) and not viewed
        locale.setlocale(locale.LC_ALL, "")
        os.write(1, term.MOUSE_ON)
        curses.wrapper(run_details, viewed) if viewed else curses.wrapper(run)
    except KeyboardInterrupt:
        status = 130
    except Exception:  # the floating window would close and take the traceback with it
        log = cache.crash_log()
        os.write(1, term.MOUSE_OFF)
        last = traceback.format_exc().splitlines()[-1]
        rexio.report_status("error", f"The board stopped: {last}"[:200])
        print(f"\nThe board stopped because of an error. The details are in {log}.\n{last}")
        with contextlib.suppress(EOFError, KeyboardInterrupt):
            input("Press Enter to close.")
        status = 3  # tells the plugin's start step that the error was shown already
    finally:
        images.kitty_clear()
        os.write(1, term.MOUSE_OFF)
        if not viewed:
            rexio.report_status("idle")
        hard_exit(status)
