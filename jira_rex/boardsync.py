"""A board's work with Jira in the background: refreshes, the people it can assign to, and the avatars."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from . import boardcolumns, conf, inflight, jira, reads

if TYPE_CHECKING:
    from . import workboard


def due_for_refresh(board: "workboard.Board", now: float, after: int | None = None) -> bool:
    """Whether the board on show should refresh by itself: `after` seconds (REFRESH by default) after its last refresh or
    try. Never when REFRESH is 0 or the window is hidden (`conf.HIDDEN`)."""
    wait = conf.REFRESH if after is None else after
    return bool(
        conf.REFRESH
        and not conf.HIDDEN
        and wait
        and board.query
        and board.fetched
        and not board.worker
        and now - max(board.fetched, board.tried) >= wait
    )


def start_fetch(board: "workboard.Board", note: str = "Refreshing…", keep: bool = False) -> None:
    """Refreshes in the background. Does nothing while a refresh is already running, or when no project is set.

    `note` shows on the status line while the refresh runs, and the refresh clears it when it lands. With `keep`, the
    note is a message for the user, such as why a change failed, and stays after the refresh."""
    if not board.query:
        board.notify("No project is set. Press p to choose a board.")
        return
    if board.worker:
        return
    board.refresh_due = 0.0  # this refresh answers a request that was waiting
    board.tried = time.time()
    board.snapshot = json.dumps(board.cards)
    board.msg, board.fetch_note = note, None if keep else note

    def work() -> None:
        try:
            board.pending = ("ok", reads.fetch_all(board.me, board.query, board.own_columns, board.board_id, board.backlog_id))
        except Exception as e:
            board.pending = ("err", str(e))

    board.worker = threading.Thread(target=work, daemon=True)
    board.worker.start()


def refresh_soon(board: "workboard.Board", note: str | None = "Refreshing…", keep: bool = False) -> None:
    """Asks for a refresh that starts REFRESH_DEBOUNCE seconds after the last such request, so that several changes in a
    row cause one refresh, after the last of them. While a refresh runs, the new one waits for it to end. `poll()` starts
    it. `note` and `keep` are those of start_fetch(); a `note` of None is the status line as it is when the refresh
    starts, for a message that a later change may have replaced."""
    board.refresh_due = time.time() + conf.REFRESH_DEBOUNCE
    board.refresh_asked = (note, keep)


def start_people(board: "workboard.Board") -> None:
    """Loads the people a ticket can be assigned to in the background. Does nothing while a load is running."""
    if board.people_worker or not board.project:
        return

    def work() -> None:
        try:
            board.people_pending = ("ok", reads.load_assignable(board.me or jira.my_email(), board.project))
        except Exception as e:
            board.people_pending = ("err", str(e))

    board.people_worker = threading.Thread(target=work, daemon=True)
    board.people_worker.start()


def start_avatars(board: "workboard.Board") -> None:
    """Downloads the avatars of everyone known into the cache with `fetch_avatar`, in the background. Does nothing
    without `fetch_avatar`, as when the terminal cannot show images."""
    fetch = board.fetch_avatar
    if not fetch or (board.avatar_worker and board.avatar_worker.is_alive()):
        return
    people = {p["accountId"]: p for p in [*(board.assignable or []), *(c["assignee"] for c in board.cards if c["assignee"])]}

    def work() -> None:
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(fetch, people.values()))

    board.avatar_worker = threading.Thread(target=work, daemon=True)
    board.avatar_worker.start()


def poll(board: "workboard.Board") -> bool:
    """Applies finished background work: moves and assignments, people, and refreshes. Returns True when something
    changed."""
    changed = board.apply_finished()
    if board.refresh_due and board.query and not board.worker and time.time() >= board.refresh_due:
        note, keep = board.refresh_asked
        board.start_fetch(board.msg if note is None else note, keep=keep)
        changed = True
    if board.agents_pending is not None:
        changed = changed or board.agents != board.agents_pending
        board.agents, board.agents_pending = board.agents_pending, None
    if board.people_pending:
        kind, value = board.people_pending
        board.people_pending = board.people_worker = None
        if kind == "ok":
            board.assignable, board.people_error = value, ""
            board.save_cache()
            board.start_avatars()
        else:
            board.people_error = value
        changed = True
    if not board.pending:
        return changed
    kind, value = board.pending
    board.pending = board.worker = None
    if kind == "err":
        board.error = f"Refresh failed: {value}"
        board.notify(board.error)
        board.failed = not board.cards  # nothing to show: the main loop offers other boards
        return True
    board.error = ""
    if json.dumps(board.cards) != board.snapshot:
        board.refresh_soon(None, keep=board.fetch_note is None)
        return True
    key = (board.current() or {}).get("key")
    if board.fetched:
        board.changed |= inflight.changed_keys(board.cards, value["cards"])
    board.cards, board.me = inflight.with_overlay(value["cards"], board.overlay, board.busy, time.time()), value["me"]
    board.account_id = value.get("account") or board.account_id
    board.limits, board.sprints = value.get("limits") or {}, value.get("sprints") or []
    board.kind = value.get("kind") or board.kind
    if value["layout"]:
        board.layout = value["layout"]
    elif not board.layout or not (board.own_columns or board.board_id):
        board.layout = boardcolumns.derived_columns(board.cards)
    board.fetched = time.time()
    if value["note"]:
        board.notify(value["note"])
    elif board.msg == board.fetch_note:  # the refresh's own note, such as "Refreshing…"; other messages stay
        board.notify("")
    if board.wanted:  # the card selected when the board last closed; the cache did not have it
        key, board.wanted = board.wanted, ""
    if key:
        board.select(key)
    board.save_cache()
    board.start_avatars()
    return True
