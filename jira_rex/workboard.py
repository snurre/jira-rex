"""The Board: the cards of one project, what is selected, and the state that the other board modules work on."""

import re
from collections.abc import Callable
from typing import Any

from . import boardcolumns, boardstore, boardsync, cache, conf, inflight, jira, reads

# Run at the end of every Board.tick(board, now). A frontend or an integration, such as Rex, sets them.
TICK_HOOKS: list[Callable[["Board", float], None]] = []


class TerminalView:
    """What the terminal frontend remembers about the screen: how far each column is scrolled, where each card was drawn,
    and the mouse. The board's data and logic never read it, so another frontend leaves it alone or replaces it."""

    def __init__(self) -> None:
        self.scroll: dict[int, int] = {}  # column: the first row in view
        self.lane_top = 0  # the first line in view of the swimlane layout
        self.hits: list[tuple[int, int, int, int, int, int | None]] = []  # (x0, x1, y0, y1, column, card row or None) drawn last
        self.bar: list[tuple[int, int]] = []  # (x0, x1) of each title of the menu bar drawn last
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


class Board:
    """The state of one board: its cards, project settings and cursor. The work on that state is in `boardcolumns` (what it
    shows), `boardsync` (Jira in the background), `inflight` (changes Jira has not confirmed) and `boardstore` (what is saved).
    The methods here call them."""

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
        self.agents: dict[str, conf.AgentInfo] = {}  # key: the ticket's agent session (see rexio.look_at_agents), from the last look
        self.agents_pending = None  # a finished look at the agent sessions, for poll()
        self.agents_at = 0.0  # when the last look started
        self.agents_worker = None  # the look that runs, so a slow one is not started twice
        self.account_id = ""  # the user's Jira account ID, for "Mine" when Jira hides email addresses
        self.finished = []  # moves and assignments that Jira finished, for apply_finished
        self.priorities = []
        self.transitions = cache.read_transitions()  # (project, issue type, status): the statuses Jira allows such a ticket to move to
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
        self.kind = ""  # the kind of the Jira board: scrum, kanban or simple, or "" when it is not known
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
        if boardsync.due_for_refresh(self, now):
            self.start_fetch(self.msg, keep=True)
        for hook in TICK_HOOKS:
            hook(self, now)
        return changed

    def notify(self, text: str) -> None:
        """Says `text` on the status line, and tells `on_notify` when a frontend has set it. Core code reports through this,
        so a frontend can show the message its own way."""
        self.msg = text
        if text and self.on_notify:
            self.on_notify(text)

    def toggle_unassigned(self) -> None:
        """Hides the "unassigned" line of cards, the backlog list and previews, or shows it again, until the board ends."""
        conf.HIDE_UNASSIGNED = not conf.HIDE_UNASSIGNED
        self.notify('"unassigned" hidden' if conf.HIDE_UNASSIGNED else '"unassigned" shown')

    def current(self) -> conf.Card | None:
        cols = self.columns()
        if not cols:
            return None
        self.ci = min(self.ci, len(cols) - 1)
        items = cols[self.ci].cards
        return items[min(self.row.get(self.ci, 0), len(items) - 1)] if items else None

    def forget_search(self) -> None:
        """Clears the search, and keeps the selected card selected, which has another place in the unfiltered columns."""
        card = self.current() if self.search else None
        self.search = ""
        if card:
            self.select(card["key"])

    def select(self, key: str) -> bool:
        """Selects the card with `key`. Returns whether the board shows it."""
        for i, col in enumerate(self.columns()):
            for j, card in enumerate(col.cards):
                if card["key"] == key:
                    self.ci, self.row[i] = i, j
                    return True
        return False

    def start_fetch(self, note: str = "Refreshing…", keep: bool = False) -> None:
        """Refreshes in the background. Does nothing while a refresh is already running, or when no project is set.

        `note` shows on the status line while the refresh runs, and the refresh clears it when it lands. With `keep`, the
        note is a message for the user, such as why a change failed, and stays after the refresh."""
        boardsync.start_fetch(self, note, keep)

    def refresh_soon(self, note: str | None = "Refreshing…", keep: bool = False) -> None:
        """Asks for a refresh that starts REFRESH_DEBOUNCE seconds after the last such request, so that several changes in a
        row cause one refresh, after the last of them. While a refresh runs, the new one waits for it to end. `poll()` starts
        it. `note` and `keep` are those of start_fetch(); a `note` of None is the status line as it is when the refresh
        starts, for a message that a later change may have replaced."""
        boardsync.refresh_soon(self, note, keep)

    def start_people(self) -> None:
        """Loads the people a ticket can be assigned to in the background. Does nothing while a load is running."""
        boardsync.start_people(self)

    def start_avatars(self) -> None:
        """Downloads the avatars of everyone known into the cache with `fetch_avatar`, in the background. Does nothing
        without `fetch_avatar`, as when the terminal cannot show images."""
        boardsync.start_avatars(self)

    def apply_finished(self) -> bool:
        """Applies the moves and assignments that Jira finished: sets the outcome on the cards on show (a refresh may have
        replaced them meanwhile), puts back what failed, records the undo and says what happened. Returns whether any
        finished."""
        return inflight.apply_finished(self)

    def poll(self) -> bool:
        """Applies finished background work: moves and assignments, people, and refreshes. Returns True when something
        changed."""
        return boardsync.poll(self)

    def save_cache(self) -> None:
        boardstore.save_board(self)

    def load_cache(self) -> bool:
        """Fills the board from the last refresh. Returns False when there is no usable cache."""
        return boardstore.load_board(self)

    def matches(self, card: conf.Card) -> bool:
        """Whether `card` passes the search (every word in its key, summary or assignee, ignoring case) and the filters
        (`facets`: assignee, type, priority, label, epic). A filter with several values lets a card through when it has
        any of them, such as Mine or Unassigned; different filters must all let it through."""
        return boardcolumns.card_matches(self, card)

    def lane(self, card: conf.Card) -> str:
        """The swimlane of `card` when swimlanes are on: its epic (parent) or its assignee."""
        return boardcolumns.card_lane(self, card)

    def lane_order(self) -> list[str]:
        """The swimlanes in board order. Epics come in the rank order of their first card, people by name. The lane of cards
        without an epic or an assignee comes last."""
        return boardcolumns.lane_names(self)

    def wip(self, title: str, statuses: list[str]) -> tuple[str, str]:
        """The WIP limit text of a column, such as "max 3", and its state: "over", "under" or ""."""
        return boardcolumns.column_wip(self, title, statuses)

    def identity(self) -> set[str]:
        """What identifies the user on a card: their account ID, and their email for when the ID is not known yet."""
        return boardcolumns.user_identity(self)

    def who(self) -> str:
        """Whose cards the board shows, for the header: Everyone, or the chosen people joined with +, such as Mine + Unassigned."""
        return boardcolumns.who_shown(self)

    def order(self) -> list[str]:
        """Every status in board order, finished ones last. The backlog uses the order of the board it belongs to."""
        return boardcolumns.status_order(self)

    def columns(self) -> list[boardcolumns.Column]:
        return boardcolumns.columns_of(self)

    def view_state(self) -> dict[str, Any]:
        """What makes the board look the same when it opens again: the selected card, the first column in view, the
        filters, the search and the swimlanes."""
        return boardstore.board_view_state(self)

    def apply_view(self, state: object) -> None:
        """Restores a view saved by `view_state`. A selected card that the cards loaded so far do not have is selected
        after the first refresh, if it has it then."""
        boardstore.apply_board_view(self, state)
