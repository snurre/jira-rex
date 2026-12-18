"""The menu bar on the top row of the board. Its menus list every command with its key at the right, so that the mouse reaches
all of them. A click on a title opens its menu, and the pointer moves from one open menu to the next along the bar."""

import curses
import os
from collections.abc import Callable
from typing import TYPE_CHECKING, NamedTuple

from . import available, commands, keymap, measure, popups, term

if TYPE_CHECKING:
    from . import workboard

BAR_ROW = 0

Action = Callable[[], None]
Choice = int | Action  # what a row gives back: the key code of its command, or the action of a row in the menu beside it
Rows = Callable[[], list[popups.MenuRow[Choice]] | None]
Nested = Callable[[set[str]], dict[str, Rows]]  # the menus beside the commands with choices, for the names of some commands

KEY_NAMES = {
    9: "Tab",
    curses.KEY_BTAB: "S-Tab",
    10: "Enter",
    13: "Enter",
    27: "Esc",
    32: "Space",
    curses.KEY_HOME: "Home",
    curses.KEY_END: "End",
    curses.KEY_LEFT: "←",
    curses.KEY_RIGHT: "→",
    curses.KEY_UP: "↑",
    curses.KEY_DOWN: "↓",
    keymap.SHIFT_LEFT: "S-←",
    keymap.SHIFT_RIGHT: "S-→",
    keymap.SHIFT_UP: "S-↑",
    keymap.SHIFT_DOWN: "S-↓",
}


class Entry(NamedTuple):
    """A row of a menu: a command, and the key that runs it. `code` 0 means the first key of the command."""

    label: str
    command: str
    code: int = 0


def menus() -> list[tuple[str, list[Entry]]]:
    """The menus of the bar, as (title, rows). In Rex `q` hides the window and `Q` ends the board; without Rex both end it."""
    leave = [Entry("Hide the board", "hide"), Entry("Quit the board", "quit")] if os.environ.get("REX_BLOCK") else [Entry("Quit", "hide")]
    return [
        (
            "Board",
            [
                Entry("Refresh", "refresh"),
                Entry("Backlog / board", "backlog"),
                Entry("Projects…", "projects"),
                Entry("Next project", "next_project"),
                Entry("Previous project", "previous_project"),
                Entry("Go to a ticket…", "go_to_ticket"),
                Entry("Load the opencode models again", "reload_models"),
                *leave,
            ],
        ),
        (
            "View",
            [
                Entry("Search…", "search"),
                Entry("Filter…", "filter"),
                Entry("Swimlanes", "lanes"),
                Entry("Show / hide the unassigned line", "toggle_unassigned"),
                Entry("Keys", "help"),
            ],
        ),
        (
            "Ticket",
            [
                Entry("Open details", "open_details"),
                Entry("Show in a pane", "open_in_pane"),
                Entry("Open in the browser", "open_in_browser"),
                Entry("Copy…", "copy_menu"),
                Entry("Copy the URL", "copy_url"),
                Entry("Mark / unmark", "mark"),
                Entry("Start a coding agent", "start_agent"),
                Entry("Review the pull request", "review_pr"),
            ],
        ),
        (
            "Move",
            [
                Entry("Move to a status…", "move_status"),
                Entry("Move to the previous status", "step_status", ord("H")),
                Entry("Move to the next status", "step_status", ord("L")),
                Entry("Move up in the column", "rank", ord("K")),
                Entry("Move down in the column", "rank", ord("J")),
                Entry("Move to a sprint…", "sprint"),
            ],
        ),
        (
            "Edit",
            [
                Entry("Assign…", "assign"),
                Entry("Set the priority…", "priority"),
                Entry("Flag / remove the flag", "flag"),
                Entry("Add or remove a label…", "labels"),
                Entry("Watch / stop watching", "watch"),
                Entry("Comment…", "comment"),
                Entry("Edit the summary…", "summary"),
                Entry("Edit the description…", "description"),
                Entry("Link to another ticket…", "link"),
                Entry("Remove a link…", "unlink"),
                Entry("New ticket…", "new_ticket"),
                Entry("Undo", "undo"),
            ],
        ),
    ]


def key_name(code: int) -> str:
    """The name of a key on a menu row: the character itself, or a word or arrow for the others."""
    return KEY_NAMES.get(code) or chr(code)


def key_text(entry: Entry) -> str:
    """The keys that run `entry`, at the right of its row: the one it presses, or all the keys of its command."""
    codes = (entry.code,) if entry.code else keymap.BINDINGS[entry.command][0]
    return " ".join(dict.fromkeys(key_name(code) for code in codes))


def rows_of(board: "workboard.Board", index: int, nested: Nested | None = None) -> list[popups.MenuRow[Choice]]:
    """The rows of menu `index`. A row's value is the key code that runs its command, and a command that cannot run now (see
    `available.unavailable`), or needs a ticket when none is selected, has none, so its row is dim and cannot be chosen. A
    command with choices opens a menu of them beside its row: `nested` gives these for the commands of the menu."""
    card = board.current() if board.columns() else None
    off = available.unavailable(board, card)
    entries = menus()[index][1]
    beside = nested({entry.command for entry in entries}) if nested else {}
    rows = []
    for entry in entries:
        usable = entry.command not in off and (card is not None or not commands.BY_NAME[entry.command].needs_card)
        code = (entry.code or keymap.BINDINGS[entry.command][0][0]) if usable else None
        rows.append(popups.MenuRow(entry.label, key_text(entry), code, beside.get(entry.command) if usable else None))
    return rows


def draw_bar(screen: curses.window, board: "workboard.Board", opened: int | None = None) -> None:
    """Draws the bar on its row, and keeps where each title is in `board.view.bar`. The title of menu `opened` stands out."""
    w = screen.getmaxyx()[1]
    board.view.bar = []
    x = 1
    for number, (title, _) in enumerate(menus()):
        text = f" {title} "
        if x + measure.text_width(text) > w - 1:
            break
        term.put(screen, BAR_ROW, x, text, curses.A_REVERSE if number == opened else curses.A_NORMAL)
        board.view.bar.append((x, x + measure.text_width(text)))
        x += measure.text_width(text) + 1


def title_at(board: "workboard.Board", x: int) -> int | None:
    """The number of the menu whose title is at column `x` of the bar, or None."""
    return next((number for number, (x0, x1) in enumerate(board.view.bar) if x0 <= x < x1), None)


def open_bar_menu(screen: curses.window, board: "workboard.Board", index: int, nested: Nested | None = None) -> Choice | None:
    """Opens menu `index` under its title and returns what the user chooses, or None: the key code of a command, or the action
    of a row in a menu beside a command. The pointer on another title opens that menu instead."""
    while True:
        bar = popups.MenuBar(BAR_ROW, lambda target, n=index: draw_bar(target, board, n), lambda x: title_at(board, x), index)
        try:
            return popups.menu_popup(screen, "", rows_of(board, index, nested), (board.view.bar[index][0], BAR_ROW + 1), bar)
        except popups.SwitchMenuError as switch:
            index = switch.index
