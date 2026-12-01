"""Projects, boards, saved filters and views: what the board shows."""

import curses
import time

from . import actions, cache, conf, humanize, images, jira, logins, onboarding, popups, projects, workboard


def forget(boards: projects.OpenBoards, configured: list[conf.Settings]) -> "workboard.Board":
    """After the cache was cleared: forgets the images that were sent to the terminal, and the boards and projects added
    during the session. Returns the board of the project on show, started again from nothing."""
    images._uploaded.clear()
    if images.KITTY:
        images.kitty_clear()
    return projects.reset(boards, configured)


def browse_boards(
    screen: curses.window, board: "workboard.Board", boards: projects.OpenBoards, title: str = "Boards you can see", auth: str | None = None
) -> "workboard.Board":
    """Lists the projects in your settings and the boards you can see, and shows the chosen one. A board that is not in
    your settings is added as another project for this session. Returns the board on show.

    With `auth` ("acli" or "token"), or when listing the boards fails because acli is logged out, the list starts with
    an entry that runs that login. After a login that works, the board refreshes and the list opens again.
    """
    saved = cache.read_boards_cache()
    listed = saved.get("boards")
    note, before = "", board.msg
    if listed is None:
        try:
            listed = actions.wait_for(screen, board, "Loading boards…", projects.refresh_boards)
        except (RuntimeError, ValueError) as e:
            auth = auth or jira.auth_kind(str(e)) or jira.check_login()
            if not auth:
                board.msg = f"{before}. Could not list boards either: {e}" if before else f"Could not list boards: {e}"
                return board
            listed, note = [], " · log in to see your boards"
        board.msg = before
    else:
        note = f" · saved {humanize.age(time.time() - saved.get('fetched', 0))} ago"
        projects.start_board_list()
    needed = logins.needed_logins(board, auth)
    login_rows = [logins.login_entry(kind) for kind, optional in needed if not optional]
    later = [logins.login_entry(kind) for kind, optional in needed if optional]
    filters = cache.read_boards_cache().get("filters") or []
    views = projects.view_entries(filters) if listed or not auth else []
    entries = (
        login_rows
        + projects.project_entries()
        + views
        + projects.board_entries(listed, {cfg.get("BOARD") for cfg in conf.PROJECTS})
        + later
    )
    if not jira.login_available():  # no board opens without a login, so the steps that give one are the only choice
        entries = login_rows
    chosen = popups.pick_person(screen, f"{title}{note}", entries, allow_text=False)
    if chosen is None:
        return board
    if chosen.startswith("login:"):
        if not onboarding.run_login(screen, chosen[6:]):
            board.msg = "The login did not finish"
            return board
        board.msg = "Logged in"
        board.start_fetch("Logged in")
        return browse_boards(screen, board, boards, title)
    shown = projects.open_choice(boards, chosen, filters)
    if shown:
        return shown
    hint = f"to keep this board, add `board = {chosen}` to your projects"
    try:
        settings = actions.wait_for(
            screen,
            board,
            "Loading the board…",
            lambda: projects.cached_board_settings(board.me or jira.my_email(), chosen, board.settings.done_days),
        )
    except (RuntimeError, ValueError, KeyError) as e:
        fallback = projects.settings_without_token(listed, chosen, e)
        if not fallback:
            board.msg = f"Could not load board {chosen}: {e}"
            return board
        settings, hint = fallback
    return projects.add_board(boards, settings, hint)
