"""The Board: cards, columns, filters, the overlay of changes in flight."""

import datetime
import json
import os
import re
import threading
import time
from collections.abc import Callable, Collection
from concurrent.futures import ThreadPoolExecutor
from typing import Any, NamedTuple

from . import cache, conf, jira, reads


class Column(NamedTuple):
    """A column of the board: its title, the statuses it holds and the cards it shows."""

    title: str
    statuses: list[str]
    cards: list[conf.Card]


LANES = ["", "epic", "assignee"]  # what `s` cycles through: no swimlanes, by epic, by assignee


def card_signature(card: conf.Card) -> tuple[Any, ...]:
    """What a refresh compares to tell that a card changed: its status, assignee, summary, priority, labels, flag and epic."""
    return (
        card["status"],
        (card["assignee"] or {}).get("accountId"),
        card["summary"],
        card["priority"],
        tuple(card.get("labels") or []),
        bool(card.get("flagged")),
        str(card.get("parent")),
    )


def changed_keys(before: list[conf.Card], after: list[conf.Card]) -> set[str]:
    """The keys of the cards in `after` that are new or changed since `before`."""
    old = {c["key"]: card_signature(c) for c in before}
    return {c["key"] for c in after if old.get(c["key"]) != card_signature(c)}


def derived_columns(cards: list[conf.Card]) -> list[tuple[str, list[str]]]:
    """One column per status found, to do before in progress, then by name. A fallback for when no columns are configured."""
    seen = {c["status"]: c["category"] for c in cards}
    return [(s, [s]) for s in sorted(seen, key=lambda status: (conf.CATEGORY_ORDER.get(seen[status], 1), status))]


OVERLAY_SECONDS = 30  # how long a confirmed move or assignment wins over what a refresh says


def with_overlay(cards: list[conf.Card], overlay: dict[str, dict[str, Any]], busy: dict[str, str], now: float) -> list[conf.Card]:
    """`cards` from a refresh, with the fields of `overlay` laid over them: for cards Jira is still moving or assigning
    (`busy`), and for OVERLAY_SECONDS after Jira confirmed. Removes the entries that expired from `overlay`."""
    for key in [k for k, o in overlay.items() if k not in busy and o.get("until", 0) < now]:
        del overlay[key]
    for card in cards:
        conf.set_fields(card, {field: value for field, value in (overlay.get(card["key"]) or {}).items() if field != "until"})
    return cards


def wip_state(count: int, limit: list[int | None] | None) -> str:
    """ "over" when `count` is above the column's maximum, "under" when below its minimum, else ""."""
    low, high = (limit or [None, None])[:2]
    if high is not None and count > high:
        return "over"
    return "under" if low is not None and count < low else ""


def days_left(end: str, today: datetime.date | None = None) -> int | None:
    """Whole days from `today` (a date, default now) to `end` (YYYY-MM-DD), or None when `end` is not a date."""
    try:
        return (datetime.date.fromisoformat(end) - (today or datetime.date.today())).days
    except ValueError:
        return None


# Run at the end of every Board.tick(board, now). A frontend or an integration, such as Rex, sets them.
TICK_HOOKS: list[Callable[["Board", float], None]] = []


def due_for_refresh(board: "Board", now: float, after: int | None = None) -> bool:
    """Whether the board on show should refresh by itself: `after` seconds (REFRESH by default) after its last refresh or
    try. Never when REFRESH is 0."""
    wait = conf.REFRESH if after is None else after
    return bool(
        conf.REFRESH and wait and board.query and board.fetched and not board.worker and now - max(board.fetched, board.tried) >= wait
    )


class TerminalView:
    """What the terminal frontend remembers about the screen: how far each column is scrolled, where each card was drawn,
    and the mouse. The board's data and logic never read it, so another frontend leaves it alone or replaces it."""

    def __init__(self) -> None:
        self.scroll: dict[int, int] = {}  # column: the first row in view
        self.lane_top = 0  # the first line in view of the swimlane layout
        self.hits: list[tuple[int, int, int, int, int, int | None]] = []  # (x0, x1, y0, y1, column, card row or None) drawn last
        self.press: tuple[conf.Card, int] | None = None  # the card under the left button and its column, for a drag
        self.last_click = ("", 0.0)  # the key of the last clicked card and when, for a double click
        self.hover: tuple[str, int, int, float] | None = None  # (key, x, y, since when) of the card under the mouse
        self.hover_issue: dict[str, Any] | None = None  # the saved ticket of that card, for the description in its preview
        self.hover_drawn = False  # whether the preview of the hovered card is on the screen
        self.moved = False  # whether the last input was only a mouse move

    def at(self, x: int, y: int) -> tuple[int, int | None] | None:
        """Returns (column, card row or None) under the screen cell, or None."""
        for x0, x1, y0, y1, ci, row in reversed(self.hits):
            if x0 <= x < x1 and y0 <= y < y1:
                return ci, row
        return None


class Board:
    def __init__(
        self,
        me: str = "",
        columns: list[tuple[str, list[str]]] | None = None,
        backlog: bool = False,
        settings: conf.ProjectSettings | None = None,
    ) -> None:
        self.cards = []
        self.flat = backlog
        self.sibling = None
        self.me = me
        self.layout = columns
        self.settings = settings or conf.ProjectSettings(conf.ACTIVE)  # this board's project, whatever other boards are open
        self.name = self.settings.name + (" backlog" if backlog else "")
        self.query = self.settings.backlog_jql() if backlog else self.settings.jql()
        self.backlog_id = self.settings.env("BOARD") if backlog and not self.settings.env("BACKLOG_JQL") else ""
        self.cache_file = cache.cache_path(self.query + (f"#board{self.backlog_id}" if self.backlog_id else ""))
        self.own_columns = backlog or bool(self.settings.env("COLUMNS"))
        self.board_id = "" if backlog else self.settings.env("BOARD")
        self.project = self.settings.project
        self.project_info = {}  # `acli jira project view`, for the ticket types `N` offers
        self.marked = set()  # keys marked with `x`; actions then change all of them
        self.changed = set()  # keys a refresh changed, shown with a dot until you select the card
        self.undo = None  # the last move or assignment, for `U`
        self.busy = {}  # key: "move", "assign" or "update" while Jira works on that card; the card shows a spinner
        # key: {field: value, "until": time}: what a move or assignment set. A refresh lays it over the cards while Jira
        # works ("until" 0) and for a while after, because Jira's search can still return the old value for a moment.
        self.overlay = {}
        self.agents = {}  # key: the state of the ticket's agent session (see agent_state), from the last look
        self.agents_pending = None  # a finished look at the agent sessions, for poll()
        self.agents_at = 0.0  # when the last look started
        self.account_id = ""  # the user's Jira account ID, for "Mine" when Jira hides email addresses
        self.finished = []  # moves and assignments that Jira finished, for apply_finished
        self.priorities = []
        self.transitions = {}  # (key, status): the statuses Jira allows that ticket to move to from that status
        self.link_types = []
        self.assignable = None
        self.people_worker = None
        self.people_pending = None
        self.people_error = ""
        self.avatar_worker = None
        self.fetch_avatar: Callable[[dict[str, Any]], None] | None = None  # set by a frontend that shows avatars
        self.worker = None
        self.pending = None
        self.snapshot = ""
        self.saved = ""
        self.fetched = 0.0
        self.limits = {}
        self.sprints = []
        self.failed = False
        self.tried = 0.0  # when the last refresh started, so a failing one is not tried again at once
        self.refresh_due = 0.0  # when the refresh that a change asked for (refresh_soon) starts, or 0 when none is waiting
        self.refresh_asked: tuple[str | None, bool] = (None, False)  # the note of that refresh (None: the status line then) and keep
        self.wanted = ""  # a card to select after the first refresh, from the view saved when the board last closed
        self.saved_view = None  # the view as last saved, so it is written only when it changes
        self.facets = {}
        self.lanes: str = ""
        self.search = ""
        self.ci = 0  # the selected column, and in `row` the selected card of each column: the board's cursor
        self.row = {}
        self.h0 = 0  # the first column in view, saved with the view
        self.msg = ""  # the status line: the last thing a change or a refresh said
        self.on_notify: Callable[[str], None] | None = None  # set by a frontend that shows a message in its own way
        self.error = ""  # the last refresh error, kept apart from msg, which any action changes
        self.fetch_note = None  # the note of the refresh that runs, which it clears when it lands
        self.view = TerminalView()

    def start_fetch(self, note: str = "Refreshing…", keep: bool = False) -> None:
        """Refreshes in the background. Does nothing while a refresh is already running, or when no project is set.

        `note` shows on the status line while the refresh runs, and the refresh clears it when it lands. With `keep`, the
        note is a message for the user, such as why a change failed, and stays after the refresh."""
        if not self.query:
            self.notify("No project is set. Press p to choose a board.")
            return
        if self.worker:
            return
        self.refresh_due = 0.0  # this refresh answers a request that was waiting
        self.tried = time.time()
        self.snapshot = json.dumps(self.cards)
        self.msg, self.fetch_note = note, None if keep else note

        def work() -> None:
            try:
                self.pending = ("ok", reads.fetch_all(self.me, self.query, self.own_columns, self.board_id, self.backlog_id))
            except Exception as e:
                self.pending = ("err", str(e))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def refresh_soon(self, note: str | None = "Refreshing…", keep: bool = False) -> None:
        """Asks for a refresh that starts REFRESH_DEBOUNCE seconds after the last such request, so that several changes in a
        row cause one refresh, after the last of them. While a refresh runs, the new one waits for it to end. `poll()` starts
        it. `note` and `keep` are those of start_fetch(); a `note` of None is the status line as it is when the refresh
        starts, for a message that a later change may have replaced."""
        self.refresh_due = time.time() + conf.REFRESH_DEBOUNCE
        self.refresh_asked = (note, keep)

    def start_people(self) -> None:
        """Loads the people a ticket can be assigned to in the background. Does nothing while a load is running."""
        if self.people_worker or not self.project:
            return

        def work() -> None:
            try:
                self.people_pending = ("ok", reads.load_assignable(self.me or jira.my_email(), self.project))
            except Exception as e:
                self.people_pending = ("err", str(e))

        self.people_worker = threading.Thread(target=work, daemon=True)
        self.people_worker.start()

    def start_avatars(self) -> None:
        """Downloads the avatars of everyone known into the cache with `fetch_avatar`, in the background. Does nothing
        without `fetch_avatar`, as when the terminal cannot show images."""
        fetch = self.fetch_avatar
        if not fetch or (self.avatar_worker and self.avatar_worker.is_alive()):
            return
        people = {p["accountId"]: p for p in [*(self.assignable or []), *(c["assignee"] for c in self.cards if c["assignee"])]}

        def work() -> None:
            with ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(fetch, people.values()))

        self.avatar_worker = threading.Thread(target=work, daemon=True)
        self.avatar_worker.start()

    def apply_finished(self) -> bool:
        """Applies the moves and assignments that Jira finished: sets the outcome on the cards on show (a refresh may have
        replaced them meanwhile), puts back what failed, records the undo and says what happened. Returns whether any
        finished."""
        if not self.finished:
            return False
        while self.finished:
            kind, *rest = self.finished.pop(0)
            cards = {c["key"]: c for c in self.cards}
            if kind == "change":
                keys, before, changes, error, message, failure, refresh = rest
                for key in keys:
                    self.busy.pop(key, None)
                if error:
                    for key, fields in before.items():
                        if key in cards:
                            cards[key].update(fields)
                        self.overlay.pop(key, None)
                    self.notify(f"{failure} failed: {error}")
                else:
                    for key, fields in changes.items():
                        if fields:
                            self.overlay[key] = {**fields, "until": time.time() + OVERLAY_SECONDS}
                    self.notify(message)
                if self.query and (refresh == "always" or (refresh == "on error" and error)):
                    self.refresh_soon(None, keep=True)
                continue
            if kind == "transition":
                results, record, prefix = rest
                done, failed = [], []
                for key, old, status, error in results:
                    self.busy.pop(key, None)
                    if key in cards:
                        cards[key]["status"] = old if error else status
                    if error:
                        self.overlay.pop(key, None)
                    else:
                        self.overlay[key] = {"status": status, "until": time.time() + OVERLAY_SECONDS}
                    if error:
                        failed.append(f"{key}: {error}")
                    else:
                        done.append((key, old))
                if record and done:
                    self.undo = ("transition", done)
                moved = (
                    f"{results[0][0]} → {results[0][2]}" if len(results) == 1 and done else f"Moved {len(done)} of {len(results)} tickets"
                )
                self.notify(prefix + (f"{moved} · failed: {'; '.join(failed)}" if failed else moved))
            else:
                keys, who, person, before, error, record, prefix = rest
                for key in keys:
                    self.busy.pop(key, None)
                label = ",".join(keys) if len(keys) < 4 else f"{len(keys)} tickets"
                if error:
                    self.notify(f"{prefix}Assigning {label} failed: {error}")
                    continue
                if record:
                    self.undo = ("assign", before)
                if who is not None and person is None:
                    self.refresh_soon()  # an email or account ID typed in: the refresh brings the person's name
                else:
                    for key in keys:
                        if key in cards:
                            cards[key]["assignee"] = person
                        self.overlay[key] = {**self.overlay.get(key, {}), "assignee": person, "until": time.time() + OVERLAY_SECONDS}
                target = person["displayName"] if person else {None: "nobody", "@me": "you"}.get(who, who)
                self.notify(f"{prefix}{label} assigned to {target}")
        return True

    def poll(self) -> bool:
        """Applies finished background work: moves and assignments, people, and refreshes. Returns True when something
        changed."""
        changed = self.apply_finished()
        if self.refresh_due and self.query and not self.worker and time.time() >= self.refresh_due:
            note, keep = self.refresh_asked
            self.start_fetch(self.msg if note is None else note, keep=keep)
            changed = True
        if self.agents_pending is not None:
            changed = changed or self.agents != self.agents_pending
            self.agents, self.agents_pending = self.agents_pending, None
        if self.people_pending:
            kind, value = self.people_pending
            self.people_pending = self.people_worker = None
            if kind == "ok":
                self.assignable, self.people_error = value, ""
                self.save_cache()
                self.start_avatars()
            else:
                self.people_error = value
            changed = True
        if not self.pending:
            return changed
        kind, value = self.pending
        self.pending = self.worker = None
        if kind == "err":
            self.error = f"Refresh failed: {value}"
            self.notify(self.error)
            self.failed = not self.cards  # nothing to show: the main loop offers other boards
            return True
        self.error = ""
        if json.dumps(self.cards) != self.snapshot:
            self.refresh_soon(None, keep=self.fetch_note is None)
            return True
        key = (self.current() or {}).get("key")
        if self.fetched:
            self.changed |= changed_keys(self.cards, value["cards"])
        self.cards, self.me = with_overlay(value["cards"], self.overlay, self.busy, time.time()), value["me"]
        self.account_id = value.get("account") or self.account_id
        self.limits, self.sprints = value.get("limits") or {}, value.get("sprints") or []
        if value["layout"]:
            self.layout = value["layout"]
        elif not self.layout or not (self.own_columns or self.board_id):
            self.layout = derived_columns(self.cards)
        self.fetched = time.time()
        if value["note"]:
            self.notify(value["note"])
        elif self.msg == self.fetch_note:  # the refresh's own note, such as "Refreshing…"; other messages stay
            self.notify("")
        if self.wanted:  # the card selected when the board last closed; the cache did not have it
            key, self.wanted = self.wanted, ""
        if key:
            self.select(key)
        self.save_cache()
        self.start_avatars()
        return True

    def tick(self, now: float, popup_open: bool = False) -> bool:
        """What a board does by itself, for a frontend to call every few hundred milliseconds: applies the finished writes,
        refreshes and agent states, starts a refresh when one is due, and runs the TICK_HOOKS. `now` is the wall-clock time.
        Returns whether something changed that
        the frontend should draw.

        With `popup_open`, a refresh that landed waits until the popup closes, because the popup may hold cards that it
        would replace."""
        if popup_open:
            changed = self.apply_finished()
            if self.agents_pending is not None:
                self.agents, self.agents_pending = self.agents_pending, None
        else:
            changed = self.poll()
        if due_for_refresh(self, now):
            self.start_fetch(self.msg, keep=True)
        for hook in TICK_HOOKS:
            hook(self, now)
        return changed

    def save_cache(self) -> None:
        self.saved = json.dumps(self.cards)
        state = {
            "v": conf.CACHE_VERSION,
            "fetched": self.fetched,
            "me": self.me,
            "account": self.account_id,
            "layout": self.layout,
            "limits": self.limits,
            "sprints": self.sprints,
            "cards": self.cards,
            "assignable": self.assignable,
        }
        path = self.cache_file
        try:
            cache.private_dir(os.path.dirname(path))
            with open(path + ".tmp", "w") as f:
                json.dump(state, f)
            os.replace(path + ".tmp", path)
        except OSError:
            pass

    def load_cache(self) -> bool:
        """Fills the board from the last refresh. Returns False when there is no usable cache."""
        try:
            with open(self.cache_file) as f:
                state = json.load(f)
            if state["v"] != conf.CACHE_VERSION:
                return False
            self.cards, self.me, self.fetched = state["cards"], state["me"], state["fetched"]
            self.account_id = state.get("account") or ""
            self.layout = self.layout or state["layout"] or derived_columns(self.cards)
        except (OSError, ValueError, KeyError, TypeError):
            return False
        self.assignable = state.get("assignable")
        self.limits, self.sprints = state.get("limits") or {}, state.get("sprints") or []
        self.saved = json.dumps(self.cards)
        return True

    def notify(self, text: str) -> None:
        """Says `text` on the status line, and tells `on_notify` when a frontend has set it. Core code reports through this,
        so a frontend can show the message its own way."""
        self.msg = text
        if text and self.on_notify:
            self.on_notify(text)

    def matches(self, card: conf.Card) -> bool:
        """Whether `card` passes the search (every word in its key, summary or assignee, ignoring case) and the filters
        (`facets`: assignee, type, priority, label, epic). A filter with several values lets a card through when it has
        any of them, such as Mine or Unassigned; different filters must all let it through."""
        a = card["assignee"]
        if self.search:
            text = f"{card['key']} {card['summary']} {(a or {}).get('displayName', '')}".lower()
            if not all(word in text for word in self.search.lower().split()):
                return False
        for kind, values in self.facets.items():
            if values and not set(values) & set(facet_values(card, kind, self.identity()) or [NONE]):
                return False
        return True

    def lane(self, card: conf.Card) -> str:
        """The swimlane of `card` when swimlanes are on: its epic (parent) or its assignee."""
        if self.lanes == "epic":
            p = card.get("parent")
            return f"{p['key']}  {p['summary']}" if p else "No epic"
        return (card["assignee"] or {}).get("displayName") or "Unassigned"

    def lane_order(self) -> list[str]:
        """The swimlanes in board order. Epics come in the rank order of their first card, people by name. The lane of cards
        without an epic or an assignee comes last."""
        names = list(dict.fromkeys(self.lane(c) for c in self.cards if self.matches(c)))
        rest = "No epic" if self.lanes == "epic" else "Unassigned"
        names = sorted(names, key=str.lower) if self.lanes == "assignee" else names
        return [n for n in names if n != rest] + ([rest] if rest in names else [])

    def wip(self, title: str, statuses: list[str]) -> tuple[str, str]:
        """The WIP limit text of a column, such as "max 3", and its state: "over", "under" or ""."""
        limit = (self.limits.get("columns") or {}).get(title)
        if not limit:
            return "", ""
        count = sum(1 for c in self.cards if c["status"] in statuses and (self.limits.get("subtasks") or not c.get("subtask")))
        low, high = limit[:2]
        text = " ".join(x for x in (f"min {low}" if low is not None else "", f"max {high}" if high is not None else "") if x)
        return text, wip_state(count, limit)

    def identity(self) -> set[str]:
        """What identifies the user on a card: their account ID, and their email for when the ID is not known yet."""
        return {x for x in (self.account_id, self.me) if x}

    def who(self) -> str:
        """Whose cards the board shows, for the header: Everyone, or the chosen people joined with +, such as Mine + Unassigned."""
        return " + ".join(facet_label(self, "assignee", v) for v in self.facets.get("assignee") or []) or "Everyone"

    def order(self) -> list[str]:
        """Every status in board order, finished ones last. The backlog uses the order of the board it belongs to."""
        layout = [*((self.sibling.layout if self.sibling else None) or []), *(self.layout or [])]
        return list(dict.fromkeys([s for _, statuses in layout for s in statuses] + self.settings.done))

    def columns(self) -> list[Column]:
        if self.flat:
            shown = [c for c in self.cards if self.matches(c)]
            seen = list(dict.fromkeys(c["status"] for c in shown))
            rank = {status: i for i, status in enumerate(self.order())}
            return [Column("Backlog", sorted(seen, key=lambda status: rank.get(status, len(rank))), shown)] if shown or self.fetched else []
        cols = [Column(title, statuses, []) for title, statuses in self.layout or []]
        by_status = {s: col for col in cols for s in col.statuses}
        for card in (c for c in self.cards if self.matches(c)):
            col = by_status.get(card["status"])
            if col is None:
                if card["status"] in self.settings.done:
                    continue
                col = Column(card["status"], [card["status"]], [])
                cols.append(col)
                by_status[card["status"]] = col
            col.cards.append(card)
        if self.lanes:
            rank = {name: i for i, name in enumerate(self.lane_order())}
            for col in cols:
                col.cards.sort(key=lambda card: rank.get(self.lane(card), len(rank)))
        return cols

    def current(self) -> conf.Card | None:
        cols = self.columns()
        if not cols:
            return None
        self.ci = min(self.ci, len(cols) - 1)
        items = cols[self.ci].cards
        return items[min(self.row.get(self.ci, 0), len(items) - 1)] if items else None

    def select(self, key: str) -> bool:
        """Selects the card with `key`. Returns whether the board shows it."""
        for i, col in enumerate(self.columns()):
            for j, card in enumerate(col.cards):
                if card["key"] == key:
                    self.ci, self.row[i] = i, j
                    return True
        return False

    def view_state(self) -> dict[str, Any]:
        """What makes the board look the same when it opens again: the selected card, the first column in view, the
        filters, the search and the swimlanes."""
        current = self.current()
        return {
            "key": current["key"] if current else "",
            "h0": self.h0,
            "facets": self.facets,
            "search": self.search,
            "lanes": self.lanes,
        }

    def apply_view(self, state: object) -> None:
        """Restores a view saved by `view_state`. A selected card that the cards loaded so far do not have is selected
        after the first refresh, if it has it then."""
        if not isinstance(state, dict):
            return
        self.facets = facets_from(state)
        self.search = state.get("search") or ""
        self.lanes = state.get("lanes", "") if state.get("lanes") in LANES and not self.flat else ""
        self.h0 = state.get("h0") or 0
        key = state.get("key") or ""
        if key and not self.select(key):
            self.wanted = key
        self.saved_view = self.view_state()


def targets(board: Board, card: conf.Card) -> list[conf.Card]:
    """The cards an action changes: every marked card (`x`) when some are marked, else `card`."""
    marked = [card for card in board.cards if card["key"] in board.marked]
    return marked or [card]


def busy_names(cards: list[conf.Card]) -> str:
    """The keys of `cards` for a message: one key, a few, or a count."""
    keys = [c["key"] for c in cards]
    return ", ".join(keys) if len(keys) < 4 else f"{len(keys)} tickets"


NONE = ""  # a filter value: a card without a label or an epic
FACETS = {"assignee": "Assignee", "type": "Type", "priority": "Priority", "label": "Label", "epic": "Epic"}


def facets_from(state: dict[str, Any]) -> dict[str, list[str]]:
    """The filters of a saved view as {kind: [values]}. Reads views saved before filters took several values too: a
    single value per kind, and the assignee filter on its own under "filt"."""
    facets = {}
    for kind, value in (state.get("facets") or {}).items():
        values = value if isinstance(value, list) else [value]
        if kind in FACETS and values:
            facets[kind] = list(values)
    old = state.get("filt")
    if isinstance(old, str) and old and old != "all" and "assignee" not in facets:
        facets["assignee"] = [old]
    return facets


def facet_values(card: conf.Card, kind: str, me: Collection[str] = ()) -> list[str]:
    """The values `card` has for a filter kind: "me" or "unassigned" and its assignee's account ID, its type, its
    priority, its labels or its epic's key. `me` holds what identifies the user (`Board.identity`), for "me"."""
    if kind == "assignee":
        a = card["assignee"]
        if not a:
            return ["unassigned"]
        mine = bool(set(me) & {a.get("accountId"), a.get("emailAddress")} - {None, ""})
        return [a.get("accountId", ""), *(["me"] if mine else [])]
    if kind == "type":
        return [card["type"]]
    if kind == "priority":
        priority = card.get("priority")
        return [priority] if priority else []
    if kind == "label":
        return list(card.get("labels") or [])
    parent = card.get("parent")
    return [parent["key"]] if parent else []


def facet_label(board: Board, kind: str, value: str) -> str:
    """How a filter value reads: Mine, Unassigned or a person's name; an epic as its key and summary; a missing label or
    epic as "no label" or "no epic"."""
    if kind == "assignee":
        if value in ("me", "unassigned"):
            return {"me": "Mine", "unassigned": "Unassigned"}[value]
        return next((person["displayName"] for c in board.cards if (person := c["assignee"]) and person.get("accountId") == value), value)
    if value == NONE:
        return f"no {FACETS[kind].lower()}"
    if kind == "epic":
        summary = next((parent["summary"] for c in board.cards if (parent := c.get("parent")) and parent.get("key") == value), "")
        return f"{value}  {summary}".strip()
    return value


def facet_options(board: Board, kind: str) -> list[tuple[str, str]]:
    """The rows of one filter's checklist as (label, value), each with its card count. For the assignee: Mine,
    Unassigned, then everyone on the board by name. For the others: each value, most cards first, then "none" when some
    cards have no value."""
    counts, missing = {}, 0
    for card in board.cards:
        values = facet_values(card, kind, board.identity())
        missing += not values
        for v in values:
            counts[v] = counts.get(v, 0) + 1
    if kind == "assignee":
        mine = {(c["assignee"] or {}).get("accountId") for c in board.cards if "me" in facet_values(c, "assignee", board.identity())}
        # "Mine" already stands for the user, so their own name is left out of the people.
        others = (v for v in counts if v not in ("me", "unassigned") and v not in mine)
        people = sorted(others, key=lambda v: facet_label(board, kind, v).lower())
        order = [v for v in ("me", "unassigned") if v in counts or v == "me"] + people
        return [(f"{facet_label(board, kind, v)}  ({counts.get(v, 0)})", v) for v in order]
    rows = [(f"{facet_label(board, kind, v)}  ({n})", v) for v, n in sorted(counts.items(), key=lambda t: (-t[1], t[0]))]
    return rows + ([(f"{facet_label(board, kind, NONE)}  ({missing})", NONE)] if missing else [])


def filter_menu(board: Board) -> list[tuple[str, str]]:
    """The rows of the filter menu as (label, kind): each filter with its values, then "Clear all filters" when one is on."""
    rows = []
    for kind, title in FACETS.items():
        values = board.facets.get(kind) or []
        shown = board.who() if kind == "assignee" else ", ".join(facet_label(board, kind, v) for v in values) or "any"
        rows.append((f"{title}: {shown}", kind))
    return rows + ([("Clear all filters", "clear")] if any(board.facets.values()) else [])


def set_facet(board: Board, kind: str, values: list[str]) -> None:
    """Shows the cards that have any of `values` for the filter `kind`, or stops filtering by `kind` when `values` is empty."""
    if values:
        board.facets[kind] = values
    else:
        board.facets.pop(kind, None)


def branch_name(card: conf.Card) -> str:
    """A git branch name for a ticket: its key and summary in lower case, joined by hyphens, such as abc-12-fix-the-login."""
    slug = re.sub(r"[^a-z0-9]+", "-", card["summary"].lower()).strip("-")[:50].rstrip("-")
    return f"{card['key'].lower()}-{slug}" if slug else card["key"].lower()


def copy_choices(card: conf.Card) -> list[tuple[str, str]]:
    """What the copy menu offers for a ticket, as (name, text): its key, address, branch name and a Markdown link."""
    url = jira.ticket_url(card["key"])
    return [
        ("Key", card["key"]),
        ("URL", url),
        ("Branch name", branch_name(card)),
        ("Markdown link", f"[{card['key']}: {card['summary']}]({url})"),
    ]


def card_for(board: "Board", key: str, issue: dict[str, Any] | None) -> conf.Card:
    """The card of ticket `key` for the keys of the details view: the board's own card when the board shows the ticket,
    so a change shows on the board too, else a card made from the loaded issue."""
    return next((c for c in board.cards if c["key"] == key), None) or reads.to_card(
        {"key": key, "flagged": (issue or {}).get("flagged"), "fields": (issue or {}).get("fields") or {}}
    )
