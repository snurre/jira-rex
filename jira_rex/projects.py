"""Which board is on show: the projects, the board list, the saved filters, and the view saved with each board."""

import contextlib
import json
import os
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from . import cache, conf, humanize, jira, reads, workboard

AVATAR_FETCHER: Callable[[dict[str, Any]], None] | None = None  # set by a frontend that shows avatars; each new board gets it

OpenBoards = dict[int | tuple[int, str], "workboard.Board"]  # the boards made so far, by project index or (index, "backlog")


def board_entries(boards: list[dict[str, Any]], open_ids: set[str | None]) -> list[dict[str, str]]:
    """Rows for the board list, by where the board lives and then its name. `open_ids` are the boards already open."""
    entries = [
        {
            "value": str(b["id"]),
            "name": b["name"],
            "email": b.get("location", ""),
            "detail": f"{b['type']} · id {b['id']}" + ("  ✓ open" if str(b["id"]) in open_ids else ""),
        }
        for b in boards
    ]
    return sorted(entries, key=lambda e: (e["email"].lower(), e["name"].lower()))


def refresh_boards() -> list[dict[str, Any]]:
    """Reads the board list and your saved filters again and saves them, keeping the saved board settings. Returns the
    board list."""
    boards = reads.load_boards()
    try:
        filters = reads.load_filters()
    except (RuntimeError, ValueError):
        filters = []
    data = cache.read_boards_cache()
    cache.write_boards_cache({**data, "boards": boards, "filters": filters, "fetched": time.time()})
    return boards


MY_WORK = [
    ("Assigned to me", "assignee = currentUser() AND statusCategory != Done ORDER BY updated DESC"),
    ("Watching", "watcher = currentUser() AND statusCategory != Done ORDER BY updated DESC"),
    (
        "Recently updated",
        "(assignee = currentUser() OR reporter = currentUser() OR watcher = currentUser()) AND updated >= -7d ORDER BY updated DESC",
    ),
]


def view_entries(filters: list[dict[str, str]]) -> list[dict[str, str]]:
    """Rows for the board list: the "my work" views over every project, then your saved filters."""
    rows = [{"value": f"view:{n}", "name": name, "email": "My work", "detail": "every project"} for n, (name, _) in enumerate(MY_WORK)]
    return rows + [{"value": f"filter:{f['id']}", "name": f["name"], "email": "Saved filters", "detail": f["jql"][:60]} for f in filters]


def view_settings(chosen: str, filters: list[dict[str, str]]) -> conf.Settings | None:
    """The project settings for a chosen "my work" view or saved filter: its name and query. None for other rows."""
    if chosen.startswith("view:"):
        name, query = MY_WORK[int(chosen[5:])]
    elif chosen.startswith("filter:"):
        found = next((f for f in filters if f["id"] == chosen[7:]), None)
        if not found:
            return None
        name, query = found["name"], found["jql"]
    else:
        return None
    return {"NAME": name, "JQL": query, "ADDED": "1"}


def start_board_list() -> threading.Thread | None:
    """Brings the saved board list up to date in the background when it is old, so `p` opens at once. Returns the thread, if any."""
    if time.time() - cache.read_boards_cache().get("fetched", 0) < cache.BOARDS_TTL:
        return None

    def work() -> None:
        with contextlib.suppress(Exception):
            refresh_boards()

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread


def cached_board_settings(email: str, board_id: str, done_days: str = "") -> conf.Settings:
    """`board_settings`, saved for a day, because it takes two API calls."""
    data = cache.read_boards_cache()
    entry = (data.get("settings") or {}).get(str(board_id))
    if entry and time.time() - entry["fetched"] < cache.SETTINGS_TTL:
        return entry["settings"]
    settings = reads.board_settings(email, board_id, done_days)
    data, now = cache.read_boards_cache(), time.time()
    # Settings older than SETTINGS_TTL would be fetched again anyway, so they leave the file here.
    fresh = {key: entry for key, entry in (data.get("settings") or {}).items() if now - entry.get("fetched", 0) < cache.SETTINGS_TTL}
    cache.write_boards_cache({**data, "settings": {**fresh, str(board_id): {"fetched": now, "settings": settings}}})
    return settings


def has_query(cfg: conf.Settings) -> bool:
    """Whether a project's settings give the board a query to load, that is a project key or a JQL query."""
    return bool(conf.ProjectSettings(cfg).jql())


def project_entries() -> list[dict[str, str]]:
    """Rows for the board list for the projects in your settings that are not a board of their own."""
    return [
        {"value": f"project:{i}", "name": conf.project_name(cfg), "email": "Your settings", "detail": "✓ open" if i == conf.CURRENT else ""}
        for i, cfg in enumerate(conf.PROJECTS)
        if not cfg.get("BOARD") and has_query(cfg)
    ]


def listed_settings(board: dict[str, Any]) -> conf.Settings | None:
    """Settings from a board list row alone, without the API token: the board's name and the project key in its location,
    such as "Web (WEB)". The board then shows the project's open issues instead of the board's own filter. None when the
    location names no project."""
    found = re.search(r"\(([A-Z][A-Z0-9_]+)\)\s*$", str(board.get("location") or ""))
    return {"NAME": board["name"], "PROJECT": found.group(1)} if found else None


def start_menu_title(first_run: bool, cfg: conf.Settings) -> str | None:
    """The title of the board list to show when the board starts, or None to show the project at once. The list opens on
    the very first start, when there is no login and when the settings name no project."""
    if not jira.login_available():
        return "Welcome. Log in to start"
    if not has_query(cfg):
        return "No project is set. Choose a board"
    return "Welcome. Choose a board to start with" if first_run else None


SAVED_BOARD_KEYS = {"NAME", "PROJECT", "JQL", "BACKLOG_JQL", "BOARD", "ADDED"}


def last_project() -> int:
    """The index in PROJECTS of the project that was on show when the board last closed, else 0.

    A board that was added with `p` (its settings have BOARD or ADDED) is added to PROJECTS again, from the settings saved
    with it.
    """
    try:
        with open(os.path.join(cache.cache_dir(), "last-project")) as f:
            saved = json.load(f)
        name, settings = saved["name"], saved.get("settings") or {}
    except (OSError, ValueError, KeyError, TypeError):
        return 0
    found = next((i for i, cfg in enumerate(conf.PROJECTS) if conf.project_name(cfg) == name), None)
    if found is not None:
        return found
    if (settings.get("BOARD") or settings.get("ADDED")) and conf.project_name(settings) == name:
        # Only what says which board it is: options such as AGENT or REPO come from the user's settings, not the cache.
        conf.PROJECTS.append({key: value for key, value in settings.items() if key in SAVED_BOARD_KEYS})
        return len(conf.PROJECTS) - 1
    return 0


def last_backlog() -> bool:
    """Whether the backlog was on show when the board last closed."""
    try:
        with open(os.path.join(cache.cache_dir(), "last-project")) as f:
            return bool(json.load(f).get("backlog"))
    except (OSError, ValueError, AttributeError):
        return False


def save_view(board: "workboard.Board") -> None:
    """Saves the view of `board`, so that it looks the same when the board opens again. Writes only when it changed."""
    state = board.view_state()
    if state == board.saved_view:
        return
    data = cache.read_views()
    # The view of a board whose cards prune_cache removed is old too, so it leaves the file here.
    data = {name: view for name, view in data.items() if os.path.exists(os.path.join(cache.cache_dir(), name))}
    data[os.path.basename(board.cache_file)] = state
    path = os.path.join(cache.cache_dir(), "views.json")
    try:
        cache.private_dir()
        with open(path + ".tmp", "w") as f:
            json.dump(data, f)
        os.replace(path + ".tmp", path)
        board.saved_view = state
    except OSError:
        pass


def show_project(boards: OpenBoards, index: int, backlog: bool = False) -> "workboard.Board":
    """Puts project `index` on show, or its backlog, and returns its board. A board is made once, from its cache with a
    refresh behind it, and with the view it had when the board last closed."""
    conf.CURRENT = index
    conf.use_project(conf.PROJECTS[index])
    key = (index, "backlog") if backlog else index
    if key not in boards:
        settings = conf.ProjectSettings(conf.PROJECTS[index])
        board = workboard.Board(
            columns=None if backlog else conf.parse_columns(settings.env("COLUMNS")) or None, backlog=backlog, settings=settings
        )
        if backlog:
            board.sibling = boards.get(index)
        board.fetch_avatar = AVATAR_FETCHER
        cached = board.load_cache()
        board.apply_view(cache.read_views().get(os.path.basename(board.cache_file)))
        board.start_fetch(f"Showing the cache from {humanize.age(time.time() - board.fetched)} ago, refreshing…" if cached else "")
        board.start_people()
        boards[key] = board
    try:
        cache.private_dir()
        with open(os.path.join(cache.cache_dir(), "last-project"), "w") as f:
            json.dump({"name": conf.project_name(conf.PROJECTS[index]), "settings": conf.PROJECTS[index], "backlog": backlog}, f)
    except OSError:
        pass
    return boards[key]


def reset(boards: OpenBoards, configured: list[conf.Settings]) -> "workboard.Board":
    """After the cache was cleared: drops the boards added during the session and every project's state, then starts the
    project on show again from nothing. Returns its board."""
    conf.PROJECTS[:] = [dict(cfg) for cfg in configured]
    boards.clear()
    return show_project(boards, conf.CURRENT if len(conf.PROJECTS) > conf.CURRENT else 0)


def open_choice(boards: OpenBoards, chosen: str, filters: list[dict[str, str]]) -> "workboard.Board | None":
    """The board for a row of the board list that needs no loading: a project from the settings, a "my work" view or saved
    filter (added as a project for this session), or a board that the settings already name. None for another row."""
    if chosen.startswith("project:"):
        return show_project(boards, int(chosen[8:]))
    view = view_settings(chosen, filters)
    if view:
        index = next((i for i, cfg in enumerate(conf.PROJECTS) if cfg.get("JQL") == view["JQL"]), None)
        if index is None:
            conf.PROJECTS.append(view)
            index = len(conf.PROJECTS) - 1
        return show_project(boards, index)
    index = next((i for i, cfg in enumerate(conf.PROJECTS) if cfg.get("BOARD") == chosen), None)
    return show_project(boards, index) if index is not None else None


def settings_without_token(listed: list[dict[str, Any]], chosen: str, error: Exception) -> tuple[conf.Settings, str] | None:
    """When the settings of board `chosen` could not load, the settings that the board list alone gives (see
    listed_settings) and a hint that says why they are less. None when the board list names no project."""
    settings = listed_settings(next((x for x in listed if str(x["id"]) == chosen), {}) or {"name": chosen})
    if not settings:
        return None
    return settings, f"without the API token ({error}), this shows the open issues of {settings['PROJECT']}, not the board's own filter"


def add_board(boards: OpenBoards, settings: conf.Settings, hint: str) -> "workboard.Board":
    """Adds a board that is not in the settings as another project for this session, and returns its board with `hint` on
    the bottom line."""
    conf.PROJECTS.append({**settings, "ADDED": "1"})
    shown = show_project(boards, len(conf.PROJECTS) - 1)
    shown.notify(f"{settings['NAME']}: {hint}")
    return shown
