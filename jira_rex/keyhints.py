"""The keys on the bottom row of the screen: the keys that work in the state of the interface now.

The row is one for every view. The board gives it a base, which it computes from what is selected, marked or searched. Each
view or popup that opens over it is a mode: it pushes a hint while it is open and pops it when it closes, and the row shows
the innermost one. A hint is a function of the width, so that it reads the live state of its view whenever the row is drawn.
Nothing else writes to the bottom row."""

import contextlib
import curses
from collections.abc import Callable

from . import measure

Hint = Callable[[int], str]  # the text of the row for a screen that many cells wide
_modes: list[Hint] = []
_base: list[Hint] = []  # the hint of the board, which a frame of the board sets, for when no view or popup is open


def fixed(text: str) -> Hint:
    """A hint that is always `text`, for a popup whose keys do not change while it is open."""
    return lambda width: text


def set_base(hint: Hint) -> None:
    """Sets the hint of the row when no mode is open: the board's. Every frame of the board sets it again."""
    _base[:] = [hint]


def push(hint: Hint) -> None:
    """Opens a mode: until `pop`, the row shows `hint`."""
    _modes.append(hint)


def pop() -> None:
    """Closes the innermost mode, which brings back the one under it, or the board's."""
    if _modes:
        _modes.pop()


def cut(text: str, width: int) -> str:
    """`text` cut after the last whole entry that fits in `width` - 1 cells, with " …" for what is left out."""
    room = max(width - 1, 0)
    if measure.text_width(text) <= room:
        return text
    return text[: max(text.rfind(" · ", 0, room - 2), 0)] + " …"


def row(width: int) -> str:
    """The text of the bottom row for a screen `width` cells wide: the innermost mode's hint, else the board's."""
    hint = _modes[-1] if _modes else _base[0] if _base else None
    return cut(hint(width), width) if hint else ""


def paint(screen: curses.window) -> None:
    """Writes the bottom row on `screen` and prepares it for the next update, which the caller does with `term.show`."""
    h, w = screen.getmaxyx()
    with contextlib.suppress(curses.error):
        screen.addstr(h - 1, 0, measure.fit(row(w), max(w - 1, 0)), curses.A_DIM)
    screen.noutrefresh()
