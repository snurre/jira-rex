"""The context menu of a card: its commands, and for some of them a menu of the choices beside it."""

import curses
from collections.abc import Callable, Iterable
from typing import TypeVar

from . import actions, available, boardcolumns, cache, changes, conf, details, keymap, measure, paint, popups, ticketkeys, workboard

T = TypeVar("T")
Action = Callable[[], None]
Row = popups.MenuRow[Action]
Children = Callable[[], list[Row] | None]

HINT_WIDTH = 30  # the most cells of a copied text that its row shows
MAX_LABELS = 12  # the labels a menu lists before "Other label…"
LOAD_ERRORS = (LookupError, RuntimeError, ValueError, KeyError)


def preloaded(work: Callable[[], T]) -> Callable[[], T | None]:
    """Starts `work` in the background now. The function it returns gives the result once it is ready, and None before.
    It raises what `work` raised."""
    done: list[T] = []
    failed: list[Exception] = []

    def run() -> None:
        try:
            done.append(work())
        except Exception as e:
            failed.append(e)

    conf.background(run)

    def ready() -> T | None:
        if failed:
            raise failed[0]
        return done[0] if done else None

    return ready


def when_loaded(load: Callable[[], T | None], rows_of: Callable[[T], list[Row]], what: str) -> Children:
    """The rows of a menu whose choices come from `load`: None while they load, `rows_of` them when they are ready, and one
    row that says why when they could not load."""

    def children() -> list[Row] | None:
        try:
            loaded = load()
        except LOAD_ERRORS as e:
            return [popups.MenuRow(str(e) if isinstance(e, LookupError) else f"Could not load {what}: {e}")]
        return None if loaded is None else rows_of(loaded)

    return children


def changing(board: "workboard.Board", cards: list[conf.Card], change: Action) -> Action:
    """The action that makes `change` unless Jira still works on every one of `cards`, and then clears the marks."""

    def run() -> None:
        if not changes.refuse_while_busy(board, cards):
            change()
            board.marked.clear()

    return run


def press(screen: curses.window, board: "workboard.Board", card: conf.Card, many: list[conf.Card], command: str) -> Action:
    """The action that does what the key of `command` does on `card`, with the marked cards `many`."""

    def run() -> None:
        ticketkeys.ticket_action(screen, board, card, many, keymap.BINDINGS[command][0][0])

    return run


def copy_rows(board: "workboard.Board", card: conf.Card) -> list[Row]:
    """The rows of the copy menu: what each choice copies is on its row. The site, which the URL needs, may take a moment to find,
    so a menu loads these like any other."""
    return [
        popups.MenuRow(name, measure.clip(text, HINT_WIDTH), lambda text=text: actions.copy(board, text))
        for name, text in workboard.copy_choices(card)
    ]


def status_children(board: "workboard.Board", many: list[conf.Card]) -> Children:
    """The statuses that every card of `many` may move to. It loads the moves that the board does not hold yet."""
    current = many[0]["status"] if len(many) == 1 else None

    def rows_of(allowed: dict[str, set[str]]) -> list[Row]:
        statuses = changes.common_statuses(many, allowed, board.order())
        rows = [
            popups.MenuRow(
                status,
                "current" if status == current else "",
                None
                if status == current
                else changing(board, many, lambda status=status: changes.transition(board, [(c, status) for c in many])),
            )
            for status in statuses
        ]
        return rows or [popups.MenuRow("The workflow allows no status for all of them")]

    missing = changes.transitions_to_load(board, many)
    if not missing:
        return lambda: rows_of(changes.permitted_moves(board, many))

    def keep(loaded: dict[cache.TransitionGroup, set[str]]) -> list[Row]:
        changes.remember_transitions(board, loaded)
        return rows_of(changes.permitted_moves(board, many))

    return when_loaded(preloaded(lambda: changes.load_transitions(board, missing)), keep, "transitions")


def priority_children(board: "workboard.Board", many: list[conf.Card]) -> Children:
    """The priorities of the site. It loads them when the board does not hold them yet."""
    current = many[0]["priority"] if len(many) == 1 else None

    def rows_of(names: list[str]) -> list[Row]:
        board.priorities = names
        return [
            popups.MenuRow(
                name,
                "current" if name == current else "",
                None if name == current else changing(board, many, lambda name=name: changes.change_priority(board, many, name)),
            )
            for name in names
        ]

    if board.priorities:
        return lambda: rows_of(board.priorities)
    return when_loaded(preloaded(lambda: changes.load_priority_names(board)), rows_of, "priorities")


def assign_children(screen: curses.window, board: "workboard.Board", card: conf.Card, many: list[conf.Card]) -> Children:
    """Unassigned, automatic, me and the people who hold a ticket on the board, with their avatars, then "Someone else…", which
    asks as the `A` key does."""
    entries, people = changes.assignee_choices(board)

    def assign(value: str) -> Action:
        def run() -> None:
            chosen = changes.resolve_assignee(board, value, people)
            if chosen:
                changes.assign(board, many, *chosen)

        return changing(board, many, run)

    def account(value: str) -> str:
        """The account ID whose avatar a row shows: a person's own, the user's for "Assign to me", and none for the others."""
        return board.account_id if value == "@me" else "" if value in ("unassigned", "default") else value

    rows = [
        popups.MenuRow(entry["name"], entry.get("detail", ""), assign(entry["value"]), avatar=account(entry["value"]))
        for entry in entries
        if entry["value"] in ("unassigned", "default", "@me") or entry.get("detail")
    ]
    rows.append(popups.MenuRow("Someone else…", "", press(screen, board, card, many, "assign")))
    return lambda: rows


def label_children(screen: curses.window, board: "workboard.Board", card: conf.Card, many: list[conf.Card]) -> Children:
    """The labels that the cards have, which a click removes, then the most used labels of the board, which a click adds, and
    "Other label…", which asks as the `T` key does."""
    rows = [
        popups.MenuRow(entry["name"], "", changing(board, many, lambda value=entry["value"]: changes.change_labels(board, many, value)))
        for entry in changes.label_entries(board, many)[:MAX_LABELS]
    ]
    rows.append(popups.MenuRow("Other label…", "", press(screen, board, card, many, "labels")))
    return lambda: rows


def sprint_children(board: "workboard.Board", many: list[conf.Card]) -> Children:
    """The active and future sprints of the board, and the backlog. It loads them now, because Jira does not hold them."""

    def rows_of(sprints: list[dict]) -> list[Row]:
        groups = changes.sprint_groups(sprints)
        return [
            *(
                popups.MenuRow(name, "", changing(board, many, lambda ident=ident: changes.send_to_sprint(board, many, groups, ident)))
                for ident, name in groups.items()
            ),
            popups.MenuRow(
                "Backlog (no sprint)", "", changing(board, many, lambda: changes.send_to_sprint(board, many, groups, "backlog"))
            ),
        ]

    return when_loaded(preloaded(lambda: changes.load_sprints(board)), rows_of, "sprints")


def lanes_children(board: "workboard.Board") -> Children:
    """The swimlane choices: none, by epic and by assignee. The one on show is marked and cannot be chosen again."""
    titles = {"": "No swimlanes", "epic": "By epic", "assignee": "By assignee"}

    def show(lanes: str) -> Action:
        return lambda: boardcolumns.set_lanes(board, lanes)

    rows = [
        popups.MenuRow(titles[lanes], "current" if lanes == board.lanes else "", None if lanes == board.lanes else show(lanes))
        for lanes in boardcolumns.LANES
    ]
    return lambda: rows


def facet_children(board: "workboard.Board", kind: str) -> Children:
    """The values of the filter `kind` with their card counts. A click adds the value to the filter, or takes it out when the
    filter has it already, and the menu stays open for the next value. The ones in the filter are marked."""

    def toggle(value: str) -> Action:
        def run() -> None:
            chosen = board.facets.get(kind) or []
            boardcolumns.set_facet(board, kind, [v for v in chosen if v != value] if value in chosen else [*chosen, value])

        return run

    def rows() -> list[Row]:
        chosen, people = board.facets.get(kind) or [], boardcolumns.facet_people(board, kind)
        listed = [
            popups.MenuRow(label, "✓" if value in chosen else "", avatar=people.get(value, ""), stay=toggle(value))
            for label, value in boardcolumns.facet_options(board, kind)
        ]
        return listed or [popups.MenuRow("No values on this board")]

    return rows


def filter_children(board: "workboard.Board") -> Children:
    """The filters of the board, as the `f` key lists them, each with a menu of its values beside it, then "Clear all filters"
    when one is on."""

    def rows() -> list[Row]:
        return [
            popups.MenuRow(label, "", lambda: board.facets.clear())
            if kind == "clear"
            else popups.MenuRow(label, "", None, facet_children(board, kind))
            for label, kind in boardcolumns.filter_menu(board)
        ]

    return rows


def nested_menus(screen: curses.window, board: "workboard.Board", card: conf.Card | None, names: Iterable[str]) -> dict[str, Children]:
    """The menus that open beside the commands in `names` that have choices, as {command name: rows}. The filters and the
    swimlanes are the board's. The others are for `card` and the marked cards, and there are none without a card. Only these
    menus start loading what Jira holds."""
    builders: dict[str, Callable[[], Children]] = {"filter": lambda: filter_children(board), "lanes": lambda: lanes_children(board)}
    if card is not None:
        many = boardcolumns.targets(board, card)
        builders |= {
            "copy_menu": lambda: when_loaded(preloaded(lambda: copy_rows(board, card)), lambda rows: rows, "the copy menu"),
            "move_status": lambda: status_children(board, many),
            "assign": lambda: assign_children(screen, board, card, many),
            "priority": lambda: priority_children(board, many),
            "labels": lambda: label_children(screen, board, card, many),
        }
        if "sprint" not in available.unavailable(board):
            builders["sprint"] = lambda: sprint_children(board, many)
    wanted = set(names)
    return {name: build() for name, build in builders.items() if name in wanted}


def card_rows(screen: curses.window, board: "workboard.Board", card: conf.Card) -> list[Row]:
    """The rows of the context menu of `card`. A command with choices opens a menu of them beside it, and the choices that
    Jira holds are loading by the time the menu is on the screen."""
    many = boardcolumns.targets(board, card)
    nested = nested_menus(screen, board, card, [name for _, _, name in keymap.menu_rows()])
    problems = available.unavailable(board)  # a busy ticket still lists its commands: choosing one says Jira is working

    def command(name: str) -> Action:
        if name == "open_details":
            return lambda: details.show_details(screen, board, card["key"])
        return press(screen, board, card, many, name)

    return [
        popups.MenuRow(label, problems[name]) if problems.get(name) else popups.MenuRow(label, key, command(name), nested.get(name))
        for label, key, name in keymap.menu_rows()
    ]


def open_menu(screen: curses.window, board: "workboard.Board", x: int, y: int) -> None:
    """Selects the card at the cell (x, y) and opens its menu there. A right click while the menu is open closes it and opens
    the menu of what is under that click, and nothing opens when that is no card. The board is drawn without a card preview
    before each menu, which also takes the closed menu off the screen."""
    while (target := board.view.at(x, y)) and target[1] is not None:
        board.ci, board.row[target[0]] = target[0], target[1]
        board.view.hover = None
        paint.draw(screen, board)
        card = board.current()
        if card is None:
            return
        try:
            action = popups.menu_popup(screen, card["key"], card_rows(screen, board, card), (x, y))
        except popups.ContextClickError as click:
            x, y = click.x, click.y
            continue
        if action:
            action()
        return
