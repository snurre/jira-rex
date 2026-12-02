"""The terminal: writing text and colours to the screen, the throbber, the mouse reports, and the labels, icons and
glyphs that cards and details share."""

import contextlib
import curses
import functools
import os
import zlib
from collections.abc import Generator
from typing import Any

from . import adf, conf, images, measure

# Colour pairs: 1 yellow, 2 red, 3 magenta, 4 green, 5 cyan, 6 blue. Glyphs are Nerd Font (Font Awesome) icons.
TYPES = {
    "Bug": ("", 2),
    "Epic": ("", 3),
    "Story": ("", 4),
    "Task": ("", 5),
    "Tech debt": ("", 1),
}


FLAG = "⚑"  # marks a ticket that Jira shows as flagged


PRIORITIES = {"Highest": ("▲▲", 2), "High": ("▲", 2), "Low": ("▼", 6), "Lowest": ("▼▼", 6)}


# 1002 reports drags (text selection), 1003 also moves without a button (previews on hover). 2004 wraps pasted text in
# markers, so a paste is not taken for keys.
MOUSE_ON = b"\033[?1000h\033[?1002h\033[?1003h\033[?1006h\033[?2004h"


MOUSE_OFF = b"\033[?2004l\033[?1006l\033[?1003l\033[?1002l\033[?1000l"


@contextlib.contextmanager
def outside_curses(screen: curses.window) -> Generator[None]:
    """Hands the terminal to another program, such as an editor: ends curses and the mouse reports, and brings both
    back after."""
    images.kitty_clear()
    curses.endwin()
    os.write(1, MOUSE_OFF)
    try:
        yield
    finally:
        os.write(1, MOUSE_ON)
        screen.refresh()


def areas(*windows: curses.window | None) -> list[tuple[int, int, int, int]]:
    """The screen areas of `windows` as (row, column, height, width), for images that must not show under them. A window
    that is None, such as a preview that is not open, adds none."""
    return [(*win.getbegyx(), *win.getmaxyx()) for win in windows if win is not None] if images.KITTY else []


def put(screen: curses.window, y: int, x: int, text: str, attr: int = 0) -> None:
    with contextlib.suppress(curses.error):
        screen.addstr(y, x, text, attr)


SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def spinner(now: float) -> str:
    """The frame of the throbber at time `now`."""
    return SPINNER[int(now * 10) % len(SPINNER)]


SYNC: bool = False  # set when the board runs in a terminal; the markers below then wrap each frame


SYNC_ON, SYNC_OFF = b"\x1b[?2026h", b"\x1b[?2026l"  # synchronized output: the terminal shows the frame only when it is complete


def show(*windows: curses.window) -> None:
    """Puts `windows` on the screen in one update, in this order, so a popup never flickers over the board under it.

    Each window is prepared with noutrefresh and the screen changes once, in a synchronized-output frame. A terminal
    without synchronized output ignores the markers.
    """
    for win in windows:
        win.noutrefresh()
    if SYNC:
        os.write(1, SYNC_ON)
    try:
        curses.doupdate()
    finally:
        if SYNC:
            os.write(1, SYNC_OFF)
    images.show_avatars()


# The details view draws lines of (text, style) spans. A style is a space-separated list of the names in `style_attr`.
COLOR_NAMES = {0: "", 1: "yellow", 2: "red", 3: "magenta", 4: "green", 5: "cyan", 6: "blue"}


LABEL_PALETTE = [33, 37, 71, 136, 166, 168, 134, 30, 100, 131, 61, 172]  # xterm-256 colours that read on dark and light


LABEL_PAIR = 16  # the first curses colour pair of the label colours


LABEL_COLORS: list[int] = []  # the colour pairs of the labels, set when curses starts


def label_style(label: str) -> str:
    """The style of a label: a colour picked from its name, so a label has the same colour everywhere."""
    return f"label{zlib.crc32(label.encode()) % len(LABEL_PALETTE)}"


def label_spans(labels: list[str], width: int) -> list[tuple[str, str]]:
    """The labels as coloured spans in at most `width` cells, with "+N" for the labels that do not fit."""
    spans, used = [], 0
    for n, label in enumerate(labels):
        rest = len(labels) - n - 1
        need = measure.text_width(label) + (1 if spans else 0) + (len(f" +{rest}") if rest else 0)
        if used + need > width:
            more = f"+{len(labels) - n}"
            return spans + ([(" " + more if spans else more, "dim")] if used + len(more) + 1 <= width else [])
        spans += [(" ", "")] if spans else []
        spans.append((label, label_style(label)))
        used += measure.text_width(label) + (1 if used else 0)
    return spans


STATUS_COLORS = {"new": "", "indeterminate": "blue", "done": "green"}


STATUS_ICONS = {"new": ("○", "dim"), "indeterminate": ("◐", "blue"), "done": ("✓", "green")}


@functools.cache
def style_attr(style: str) -> int:
    """The curses attribute of a style such as "bold red". Needs curses to be started, for the colours, and is kept per
    style, so `run()` forgets the kept ones after it sets the colours."""
    attrs = {
        "bold": curses.A_BOLD,
        "dim": curses.A_DIM,
        "italic": getattr(curses, "A_ITALIC", 0),
        "underline": curses.A_UNDERLINE,
        "lozenge": curses.A_REVERSE | curses.A_BOLD,
        "heading": curses.color_pair(1) | curses.A_BOLD,
        "code": curses.color_pair(5),
        "link": curses.color_pair(6) | curses.A_UNDERLINE,
        "mention": curses.color_pair(5) | curses.A_BOLD,
        **{color: curses.color_pair(pair) for pair, color in COLOR_NAMES.items() if color},
        **{f"label{n}": curses.color_pair(LABEL_COLORS[n] if LABEL_COLORS else n % 6 + 1) for n in range(len(LABEL_PALETTE))},
    }
    value = 0
    for name in style.split():
        value |= attrs.get(name, 0)
    return value


def key_line(
    key: str, type_name: str, status: dict[str, Any] | None, priority: str, flagged: bool, brief: bool = False
) -> list[tuple[str, str]]:
    """The first line of a ticket as spans: the icon of its type, its key, its type, the status lozenge, the priority and
    the flag. A `brief` line is the way a card shows them: it leaves out the key and the name of the type, for a window that
    has the key in its title, and shows the priority and the flag as icons, with no icon for a priority that has none."""
    glyph, type_color = TYPES.get(type_name, ("•", 0))
    if conf.ICONS == "ascii":
        glyph = type_name[:1].upper() or "•"
    spans = [(glyph, f"bold {COLOR_NAMES[type_color]}".strip()), (" ", "")]
    spans += [] if brief else [(key, "bold"), (f"  {type_name}  ", "dim")]
    spans.append(status_lozenge(status))
    symbol, color = PRIORITIES.get(priority, ("", 0))
    if priority and (symbol or not brief):
        spans += [
            ("  ", ""),
            (symbol if brief else f"{symbol} {priority}".strip(), f"bold {COLOR_NAMES[color]}".strip() if brief else COLOR_NAMES[color]),
        ]
    if flagged:
        spans += [("  ", ""), (FLAG if brief else f"{FLAG} Flagged", "bold red")]
    return spans


def status_lozenge(status: dict[str, Any] | None) -> tuple[str, str]:
    """The lozenge of a Jira status, coloured by its category: blue in progress, green done."""
    status = status or {}
    return adf.lozenge(status.get("name") or "", STATUS_COLORS.get((status.get("statusCategory") or {}).get("key"), ""))
