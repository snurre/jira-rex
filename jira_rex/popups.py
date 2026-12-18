"""Popups: lists, people, text input, help, previews, and waiting for keys."""

import contextlib
import curses
import os
import shlex
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any, Generic, Literal, NamedTuple, TypeVar, cast, overload

from . import conf, images, keyhints, keymap, measure, system, term

if TYPE_CHECKING:
    from . import workboard

T = TypeVar("T")

CURSES_ERROR = curses.error  # the real class, kept for read_key, because tests replace the curses module with a mock
IDLE_MS = 500  # how long a popup waits for a key before the board does its idle work
REDRAW_MS = 100  # the same for a popup that asks to redraw, such as one with a spinner
LIVE_BOARD: list = []  # the board on show, for the idle work while a popup is open


def idle_work(board: "workboard.Board") -> bool:
    """What the board does while it waits for a key, also behind a popup (see Board.tick). A refresh that lands while a
    popup is open waits until the popup closes. Returns whether something changed that the screen should show."""
    return board.tick(time.time(), popup_open=True)


def word_start(text: str, cursor: int) -> int:
    """Where the word before `cursor` starts: the blanks before the cursor are skipped, then the letters."""
    start = cursor
    while start > 0 and text[start - 1].isspace():
        start -= 1
    while start > 0 and not text[start - 1].isspace():
        start -= 1
    return start


def word_end(text: str, cursor: int) -> int:
    """Where the word after `cursor` ends: the blanks after the cursor are skipped, then the letters."""
    end = cursor
    while end < len(text) and text[end].isspace():
        end += 1
    while end < len(text) and not text[end].isspace():
        end += 1
    return end


def edit_line(text: str, cursor: int, keypress: str | int) -> tuple[str, int] | None:
    """The line of text, with the cursor in it, after an editing key. None when the key edits nothing. Keys: a printable
    character inserts at the cursor; Left, Right, Home, End (or Ctrl-B, Ctrl-F, Ctrl-A, Ctrl-E) move; Alt or Ctrl with
    Left or Right (or Alt-b, Alt-f) move by a word; Backspace and Delete (Ctrl-D) delete a character; Ctrl-W or
    Alt-Backspace delete the word before the cursor, Alt-D the word after it, Ctrl-U everything before it and Ctrl-K
    everything after it. The names that `read_escape` gives for the keys that follow an ESC work too, and so does "paste:<text>",
    which inserts the text on one line: a line break or other control character becomes a space."""
    before, after = text[:cursor], text[cursor:]
    if keypress in (curses.KEY_LEFT, "\x02", "left"):
        return text, max(cursor - 1, 0)
    if keypress in (curses.KEY_RIGHT, "\x06", "right"):
        return text, min(cursor + 1, len(text))
    if keypress in (curses.KEY_HOME, "\x01", "home"):
        return text, 0
    if keypress in (curses.KEY_END, "\x05", "end"):
        return text, len(text)
    if keypress in (curses.KEY_SLEFT, "word_left"):
        return text, word_start(text, cursor)
    if keypress in (curses.KEY_SRIGHT, "word_right"):
        return text, word_end(text, cursor)
    if keypress in ("\x7f", "\b", curses.KEY_BACKSPACE):
        return before[:-1] + after, max(cursor - 1, 0)
    if keypress in (curses.KEY_DC, "\x04", "delete"):
        return before + after[1:], cursor
    if keypress in ("\x17", "delete_word_left"):
        start = word_start(text, cursor)
        return text[:start] + after, start
    if keypress == "delete_word_right":
        return before + text[word_end(text, cursor) :], cursor
    if keypress == "\x15":
        return after, 0
    if keypress == "\x0b":
        return before, cursor
    if isinstance(keypress, str) and keypress.startswith("paste:"):
        pasted = "".join(ch if ch.isprintable() else " " for ch in keypress[6:].replace("\r\n", " ").replace("\n", " ").replace("\r", " "))
        return before + pasted + after, cursor + len(pasted)
    if isinstance(keypress, str) and keypress.isprintable():
        return before + keypress + after, cursor + len(keypress)
    return None


def view_text(text: str, cursor: int, room: int) -> tuple[str, int, int]:
    """The part of `text` that fits in `room` cells with the cursor in view, the cell of the cursor in it, and where in `text`
    the part starts. A line that is too long shows its end up to the cursor, and what follows the cursor as far as it fits."""
    before = measure.clip_end(text[:cursor], room)
    start = cursor - len(before)
    return before + measure.clip(text[cursor:], room - measure.text_width(before)), measure.text_width(before), start


def click_cursor(text: str, start: int, cells: int) -> int:
    """The place in `text` that a click `cells` cells into the shown part, which starts at character `start`, points to."""
    return start + len(measure.clip(text[start:], max(cells, 0)))


def read_key(screen: curses.window, wide: bool = True, redraw: bool = False) -> str | int:
    """Waits for a key in a popup and returns it: a str or a key code from get_wch, or a key code from getch when not
    `wide`. Every IDLE_MS without a key, the board does its idle work, so it never stops refreshing behind a popup. With
    `redraw`, it also returns -1 after each idle wait, which is shorter, so that a popup can show something that moves."""
    screen.timeout(REDRAW_MS if redraw else IDLE_MS)
    while True:
        try:
            keypress = screen.get_wch() if wide else screen.getch()
        except CURSES_ERROR:  # get_wch says "no input" this way
            keypress = -1
        if keypress != -1:
            conf.HIDDEN = False  # a key comes only from a window on show
            return keypress
        if LIVE_BOARD:
            idle_work(LIVE_BOARD[0])
        if redraw:
            return -1


def fitted_window(h: int, w: int, height: int, width: int, y: int, x: int) -> curses.window:
    """A curses window of `height` by `width` at (y, x), made to fit on an `h` by `w` screen, so that a window in a tiny
    pane is cut instead of failing: curses cannot make a window that starts off the screen."""
    height, width = max(1, min(height, h)), max(1, min(width, w))
    return curses.newwin(height, width, max(0, min(y, h - height)), max(0, min(x, w - width)))


class ContextClickError(Exception):
    """Raised by a menu popup when the user right-clicks again. It holds the cell (x, y) that was clicked, so that the caller
    can close the menu and open a new one there."""

    def __init__(self, x: int, y: int) -> None:
        super().__init__(x, y)
        self.x, self.y = x, y


def popup(h: int, w: int, height: int, width: int, y: int, x: int) -> curses.window:
    """A popup window, made like `fitted_window`. The avatars of the screen under it go off the screen, those around it stay."""
    win = fitted_window(h, w, height, width, y, x)
    images.under_popup(*term.areas(win))
    return win


def rule(win: curses.window, y: int, width: int) -> None:
    """The line under a popup's search row, when the popup is tall enough to have one."""
    with contextlib.suppress(CURSES_ERROR):
        win.hline(y, 1, curses.ACS_HLINE, max(width - 2, 0))


def frame_title(text: str, width: int) -> str:
    """`text` as the title in the top border of a popup `width` cells wide, cut with "…" when it does not fit, so it
    never runs past the frame."""
    room = max(width - 6, 1)
    return f" {text if measure.text_width(text) <= room else measure.clip(text, room - 1) + '…'} "


def search_options(options: list[tuple[str, T]], query: str) -> list[tuple[str, T]]:
    """The (label, value) options whose label fuzzily matches `query`, best first. All of them, in order, without a query."""
    return fuzzy_sort(options, query, lambda option: option[0])


@overload
def list_popup(
    screen: curses.window,
    title: str,
    options: list[tuple[str, T]],
    multi: Literal[False] = False,
    chosen: Iterable[T] = (),
    avatars: Mapping[T, str] | None = None,
    typed: tuple[str, str] | None = None,
    colors: Callable[[T], str] | None = None,
) -> T | None: ...


@overload
def list_popup(
    screen: curses.window,
    title: str,
    options: list[tuple[str, T]],
    multi: Literal[True],
    chosen: Iterable[T] = (),
    avatars: Mapping[T, str] | None = None,
    typed: tuple[str, str] | None = None,
    colors: Callable[[T], str] | None = None,
) -> list[T] | None: ...


def list_popup(
    screen: curses.window,
    title: str,
    options: list[tuple[str, T]],
    multi: bool = False,
    chosen: Iterable[T] = (),
    avatars: Mapping[T, str] | None = None,
    typed: tuple[str, str] | None = None,
    colors: Callable[[T], str] | None = None,
) -> T | list[T] | None:
    """The list popup that every list on the board uses. Type to search (fuzzy, best match first), move with the arrow
    keys, Ctrl-N/Ctrl-P, Page Up/Down or the mouse wheel. Esc clears the search, and a second Esc cancels.

    A single choice (`multi` false) returns the value chosen with Enter or a click, or None. A checklist (`multi`) ticks
    rows with Space or a click and returns the ticked values in the order of `options` on Enter, or None when cancelled.

    `avatars` maps option values to account IDs. When it has any and the terminal shows images, every row leaves room before
    its label, and the rows of those people show their avatar there.

    `typed` is the label and the detail of a last row that offers the typed text itself, while there is any, as "text:<typed
    text>", with {} in the label for the text. For a list that also takes what is not in it, such as a new label.
    """
    query, cursor, idx, ticked = "", 0, 0, set(chosen)
    indent = images.avatar_indent() if avatars else 0
    marks = 4 if multi else 0
    action = "space ticks · enter applies" if multi else "enter chooses"
    keyhints.push(keyhints.fixed(f" type to search · ↑↓ move · {action} · esc"))
    screen.timeout(-1)
    curses.curs_set(1)
    try:
        while True:
            shown = search_options(options, query)
            if query and typed:
                shown = [*shown, cast("tuple[str, T]", (f"{typed[0].format(query)}  {typed[1]}".rstrip(), f"text:{query}"))]
            idx = max(0, min(idx, len(shown) - 1))
            h, w = screen.getmaxyx()
            rows = [(f"[{'x' if value in ticked else ' '}] " if multi else "") + " " * indent + label for label, value in shown]
            # The size comes from every option, not the matches, so the popup keeps its size while you type and no old frame shows.
            ph = min(max(len(options) + (1 if typed else 0), 1) + 4, h - 2)
            widest = [measure.text_width(label) + marks + indent for label, _ in options]
            pw = min(max([*widest, measure.text_width(title) + 10, 24]) + 4, w - 2)
            y0, x0 = (h - ph) // 2, (w - pw) // 2
            page = max(ph - 4, 1)
            top = max(0, idx - page + 1)
            win = popup(h, w, ph, pw, y0, x0)
            win.box()
            count = f" {len(shown)}/{len(options)}" if query else ""
            term.put(win, 0, 2, frame_title(f"{title}{count}", pw))
            line, column, line_start = view_text(query, cursor, pw - 6)
            term.put(win, 1, 2, "> " + line)
            rule(win, 2, pw)
            for n, row in enumerate(rows[top : top + page]):
                attr = curses.A_REVERSE if top + n == idx else 0
                if colors:
                    attr |= term.style_attr(colors(shown[top + n][1]))
                term.put(win, 3 + n, 2, measure.fit(row, pw - 4), attr)
                if avatars and (account_id := avatars.get(shown[top + n][1])) and images.KITTY:
                    win_top, win_left = win.getbegyx()
                    images.want_avatar(account_id, win_top + 3 + n, win_left + 2 + marks)
            if not rows:
                term.put(win, 3, 2, "no match", curses.A_DIM)
            keyhints.paint(screen)
            win.move(1, min(4 + column, pw - 2))
            term.show(win)
            keypress = read_key(screen)
            if keypress in ("\n", "\r"):
                if multi:
                    return [value for _, value in options if value in ticked]
                return shown[idx][1] if shown else None
            if keypress == "\x1b":
                event = read_escape(screen)
                if event is None:
                    if not query:
                        return None
                    query, cursor, idx = "", 0, 0
                    continue
                if event in ("first", "last"):
                    idx = 0 if event == "first" else max(len(shown) - 1, 0)
                    continue
                if isinstance(event, str):
                    query, cursor = edit_line(query, cursor, event) or (query, cursor)
                    idx = 0
                    continue
                kind, mx, my = event
                if kind in ("up", "down"):
                    idx += 1 if kind == "down" else -1
                elif kind == "press" and my == y0 + 1 and x0 + 4 <= mx < x0 + pw:
                    cursor = click_cursor(query, line_start, mx - x0 - 4)
                elif kind == "press":
                    if not (y0 <= my < y0 + ph and x0 <= mx < x0 + pw):
                        return None
                    row = top + my - y0 - 3
                    if 3 <= my - y0 < 3 + page and 0 <= row < len(shown):
                        if not multi:
                            return shown[row][1]
                        idx = row
                        ticked ^= {shown[row][1]}
            elif keypress in (curses.KEY_DOWN, "\x0e"):
                idx += 1
            elif keypress in (curses.KEY_UP, "\x10"):
                idx -= 1
            elif keypress == curses.KEY_NPAGE:
                idx += page
            elif keypress == curses.KEY_PPAGE:
                idx -= page
            elif keypress == " " and multi:
                if shown:
                    ticked ^= {shown[idx][1]}
            elif (edited := edit_line(query, cursor, keypress)) is not None:
                (query, cursor), idx = edited, 0
    finally:
        keyhints.pop()
        curses.curs_set(0)


class MenuRow(NamedTuple, Generic[T]):
    """A row of a menu popup. `hint` is dim at the right edge, such as the key of a command. A row with `children` opens a menu
    beside it instead: `children()` returns its rows, or None while they still load. A row with neither `value` nor
    `children` cannot be chosen. When any row of a menu has an `avatar`, every label of that menu leaves room for one."""

    label: str
    hint: str = ""
    value: T | None = None
    children: "Callable[[], list[MenuRow[T]] | None] | None" = None
    avatar: str = ""  # the account ID of the person it stands for, whose avatar shows before the label when the terminal can
    stay: Callable[[], None] | None = None  # runs when the row is chosen, and the menus stay open, for choosing several rows


class _MenuLevel:
    """One menu of a menu popup, with where its last frame was drawn."""

    def __init__(self, parent: MenuRow | None = None, parent_row: int = 0) -> None:
        self.parent, self.parent_row = parent, parent_row  # the row that opened it, and that row's number
        self.rows: list[MenuRow] = []
        self.idx = self.top = self.x0 = self.y0 = self.pw = self.ph = 0

    def page(self) -> int:
        """How many rows the frame shows."""
        return max(self.ph - 2, 1)

    def row_at(self, x: int, y: int) -> int | None:
        """The number of the row at the screen cell (x, y), or None."""
        row = self.top + y - self.y0 - 1
        inside = self.x0 < x < self.x0 + self.pw - 1 and 1 <= y - self.y0 <= self.page()
        return row if inside and 0 <= row < len(self.rows) else None

    def contains(self, x: int, y: int) -> bool:
        """Whether the cell (x, y) is on the menu, also on its frame."""
        return self.y0 <= y < self.y0 + self.ph and self.x0 <= x < self.x0 + self.pw


class SwitchMenuError(Exception):
    """Raised by a menu popup when the pointer reaches another title of the menu bar above it. It holds the number of that title."""

    def __init__(self, index: int) -> None:
        super().__init__(index)
        self.index = index


class MenuBar(NamedTuple):
    """The menu bar above a menu popup, which the popup keeps drawn and lets the pointer move along."""

    row: int  # the screen row of the bar
    draw: Callable[[curses.window], None]  # draws the bar on the screen, with the title of the open menu marked
    title_at: Callable[[int], int | None]  # the number of the title at a column, or None
    current: int  # the number of the title whose menu is open


MENU_MAX_WIDTH = 50


def menu_rows(level: _MenuLevel, root: list[MenuRow]) -> tuple[list[MenuRow], bool]:
    """The rows of `level`, and whether they still load. A menu that loads has one row that says so."""
    if level.parent is None:
        return root, False
    loaded = level.parent.children() if level.parent.children else []
    if loaded is None:
        return [MenuRow(f"{term.spinner(time.monotonic())} Loading…")], True
    return loaded, False


def row_mark(row: MenuRow) -> str:
    """What a row shows at its right edge: its hint, and "▸" after it when it opens a menu beside it."""
    return f"{row.hint} ▸" if row.hint and row.children else "▸" if row.children else row.hint


def menu_indent(level: _MenuLevel) -> int:
    """The cells before each label of `level` that leave room for avatars: none unless a row has one and the terminal shows them."""
    return images.avatar_indent() if any(row.avatar for row in level.rows) else 0


def place_menu(level: _MenuLevel, beside: _MenuLevel | None, at: tuple[int, int], title: str, h: int, w: int) -> None:
    """Sizes `level` for its rows and puts it at `at` (x, y), or at the right of the row of `beside` that opened it, or at the
    left when there is no room. It always stays on the screen."""
    marks = [measure.text_width(row_mark(row)) for row in level.rows]
    indent = menu_indent(level)
    widest = max(
        [indent + measure.text_width(row.label) + (mark + 3 if mark else 0) for row, mark in zip(level.rows, marks, strict=True)], default=0
    )
    level.pw = min(max(widest, measure.text_width(title) + 2 if title else 0, 12) + 4, MENU_MAX_WIDTH, w - 2)
    level.ph = min(len(level.rows) + 2, h - 2)
    if beside is None:
        x, y = at
    else:
        x = beside.x0 + beside.pw - 1
        if x + level.pw > w:
            x = beside.x0 - level.pw + 1
        y = beside.y0 + beside.idx - beside.top
    level.x0, level.y0 = max(0, min(x, w - level.pw)), max(0, min(y, h - level.ph))
    level.idx = max(0, min(level.idx, len(level.rows) - 1))
    level.top = max(0, min(max(level.top, level.idx - level.page() + 1), level.idx, len(level.rows) - level.page()))


def draw_menu(level: _MenuLevel, title: str, win: curses.window) -> None:
    """Draws `level` in `win`, and asks for the avatars of its rows. The caller has left the avatars under the windows of the menus
    off the screen already, so that the ones asked for here stay."""
    win.box()
    indent = menu_indent(level)
    if title:
        term.put(win, 0, 2, frame_title(title, level.pw))
    for n, row in enumerate(level.rows[level.top : level.top + level.page()]):
        attr = curses.A_REVERSE if level.top + n == level.idx else 0
        dim = attr if row.value is not None or row.children or row.stay else attr | curses.A_DIM
        mark = row_mark(row)
        room = level.pw - 4 - indent - (measure.text_width(mark) + 2 if mark else 0)
        term.put(win, 1 + n, 1, " " * (level.pw - 2), attr)
        term.put(win, 1 + n, 2 + indent, measure.clip(row.label, room), dim)
        images.want_avatar(row.avatar, level.y0 + 1 + n, level.x0 + 2)
        if mark:
            term.put(win, 1 + n, level.pw - 2 - measure.text_width(mark), mark, attr | curses.A_DIM)


def menu_popup(screen: curses.window, title: str, rows: list[MenuRow[T]], at: tuple[int, int], bar: MenuBar | None = None) -> T | None:
    """A context menu with its top left corner at the cell `at` (x, y), moved as far as it needs to stay on the screen. It has no
    search row. A row with `children` opens a menu beside it, and the menus it came from stay on the screen. A menu whose rows
    still load shows a spinner and fills in when they are ready.

    The arrow keys, j and k, and the mouse wheel move, and so does the pointer, which also opens the menu of the row under it.
    A menu beside a row closes when the pointer moves to another row or off the menus. Enter or a click chooses a row and
    returns its value, or opens its menu. The right arrow and `l` open it, and the left arrow, `h` and Esc close it, or close the
    menu when it is the only one. A click outside the menus returns None. A right click raises `ContextClickError`. With a `bar`,
    the pointer on another title of it raises `SwitchMenuError`, and a click on the title of this menu closes it."""
    keyhints.push(keyhints.fixed(" ↑↓ move · → open a menu beside · enter chooses · esc closes · right-click elsewhere moves it"))
    try:
        return run_menus(screen, title, rows, at, bar)
    finally:
        keyhints.pop()


def run_menus(screen: curses.window, title: str, rows: list[MenuRow[T]], at: tuple[int, int], bar: MenuBar | None = None) -> T | None:
    """The loop of `menu_popup`: draws the menus and reads the keys until a row is chosen or the menus close."""
    levels = [_MenuLevel()]
    screen.timeout(-1)
    while True:
        h, w = screen.getmaxyx()
        loading, windows = False, []
        screen.touchwin()  # puts the board back under the menus, which takes a menu that closed off the screen
        if bar:
            bar.draw(screen)
        keyhints.paint(screen)
        for depth, level in enumerate(levels):
            level.rows, waiting = menu_rows(level, rows)
            loading |= waiting
            place_menu(level, levels[depth - 1] if depth else None, at, title if not depth else "", h, w)
            windows.append(fitted_window(h, w, level.ph, level.pw, level.y0, level.x0))
        images.under_popup(
            *term.areas(*windows), repaint=True
        )  # all the menus at once: one at a time, each would bring back the avatars under the last
        for depth, (level, win) in enumerate(zip(levels, windows, strict=True)):
            draw_menu(level, title if not depth else "", win)
        term.show(*windows)
        keypress = read_key(screen, redraw=loading)
        deepest = levels[-1]
        row = deepest.rows[deepest.idx] if deepest.rows else MenuRow("")
        if keypress == -1:
            continue
        if keypress in ("\n", "\r") or keypress in (curses.KEY_RIGHT, "l"):
            if row.children:
                levels.append(_MenuLevel(row, deepest.idx))
            elif keypress in ("\n", "\r") and row.stay:
                row.stay()
            elif keypress in ("\n", "\r") and row.value is not None:
                return row.value
        elif keypress in (curses.KEY_LEFT, "h"):
            if len(levels) > 1:
                levels.pop()
        elif keypress == "\x1b":
            event = read_mouse(screen)
            if event is None:
                if len(levels) == 1:
                    return None
                levels.pop()
                continue
            kind, mx, my = event
            if kind == "context":
                raise ContextClickError(mx, my)
            title_hit = bar.title_at(mx) if bar and my == bar.row and not any(level.contains(mx, my) for level in levels) else None
            if bar and title_hit is not None and kind in ("move", "press"):
                if title_hit != bar.current:
                    raise SwitchMenuError(title_hit)
                if kind == "press":
                    return None
                continue
            hit = next(
                ((depth, number) for depth, level in reversed(list(enumerate(levels))) if (number := level.row_at(mx, my)) is not None),
                None,
            )
            if kind in ("up", "down"):
                deepest.idx += 1 if kind == "down" else -1
            elif kind in ("move", "press") and hit:
                depth, number = hit
                target = levels[depth].rows[number]
                opened = len(levels) > depth + 1 and levels[depth + 1].parent_row == number
                if levels[depth].idx != number or not opened:
                    levels[depth].idx = number
                    del levels[depth + 1 :]
                    if target.children:
                        levels.append(_MenuLevel(target, number))
                if kind == "press" and target.stay:
                    target.stay()
                elif kind == "press" and not target.children and target.value is not None:
                    return target.value
            elif not any(level.contains(mx, my) for level in levels):
                if kind == "press":
                    return None
                if kind == "move":
                    del levels[1:]
        elif keypress in (curses.KEY_DOWN, "j", "\x0e"):
            deepest.idx += 1
        elif keypress in (curses.KEY_UP, "k", "\x10"):
            deepest.idx -= 1


def pick(
    screen: curses.window,
    title: str,
    options: list[tuple[str, T]],
    avatars: Mapping[T, str] | None = None,
    typed: tuple[str, str] | None = None,
    colors: Callable[[T], str] | None = None,
) -> T | None:
    """A list popup with one choice: returns the chosen option's value, or None. See `list_popup`."""
    return list_popup(screen, title, options, avatars=avatars, typed=typed, colors=colors)


def fuzzy_score(query: str, text: str) -> int | None:
    """None when `query` is not a subsequence of `text` (ignoring case). Otherwise higher means a better match."""
    haystack, score, pos, previous = text.lower(), 0, 0, -2
    for ch in query.lower():
        i = haystack.find(ch, pos)
        if i < 0:
            return None
        score += 10 if i == previous + 1 else 0
        score += 8 if i == 0 or haystack[i - 1] in " .@-_" else 0
        score -= i - pos
        previous, pos = i, i + 1
    return score


def fuzzy_sort(items: Iterable[T], query: str, text_of: Callable[[T], str]) -> list[T]:
    """The `items` whose text (`text_of(item)`) fuzzily matches `query`, best first, equal ones in their own order. All
    of them, in order, without a query."""
    if not query:
        return list(items)
    scored = [(score, n, item) for n, item in enumerate(items) if (score := fuzzy_score(query, text_of(item))) is not None]
    return [item for _, _, item in sorted(scored, key=lambda t: (-t[0], t[1]))]


def fuzzy_filter(entries: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    """The people or board entries that match `query` by name or email, best first."""
    return fuzzy_sort(entries, query, lambda e: f"{e['name']} {e.get('email', '')}")


PERSON_ROWS, PERSON_STRIDE, AVATAR_COLS = 3, 4, 6  # rows a person fills, rows per person including the gap, avatar width in cells


def pick_person(
    screen: curses.window,
    title: str,
    entries: list[dict[str, Any]],
    allow_text: bool = True,
    typed: tuple[str, str] = ("Assign to “{}”", "Use this as an email or account ID"),
    colors: Callable[[str], str] | None = None,
) -> str | None:
    """Popup for choosing who to assign to (or any other fuzzy list): three rows and an avatar per entry, fuzzy search as
    you type.

    Returns an entry's value, "text:<typed text>" for the last entry offered while typing, or None when cancelled. `typed`
    is the name and detail of that last entry, with {} for the text. Keys: type to search, up/down or Ctrl-N/Ctrl-P to
    move, Return to choose, Esc to clear the search and then to cancel.

    The tall rows are for people: when no entry has a `person`, there is no avatar to make room for, so the entries are
    one line each, as in any other list: the name, then the email and the detail.
    """
    if not any(entry.get("person") for entry in entries):
        options: list[tuple[str, str]] = [
            ("  ".join(filter(None, (e["name"], e.get("email"), e.get("detail")))), e["value"]) for e in entries
        ]
        return list_popup(screen, title, options, typed=typed if allow_text else None, colors=colors)
    query, cursor, idx, top = "", 0, 0, 0
    keyhints.push(keyhints.fixed(" type to search · ↑↓ move · enter chooses · esc"))
    screen.timeout(-1)
    curses.curs_set(1)
    try:
        while True:
            shown = fuzzy_filter(entries, query)
            if query and allow_text:
                shown.append({"value": f"text:{query}", "name": typed[0].format(query), "detail": typed[1]})
            idx = min(idx, len(shown) - 1)
            h, w = screen.getmaxyx()
            per = max(1, min((h - 2 - 4) // PERSON_STRIDE, 7))
            top = min(max(top, idx - per + 1), idx, max(0, len(shown) - per))
            ph, pw = min(4 + per * PERSON_STRIDE, max(h - 2, 3)), min(72, w - 2)  # a pane too short for one entry still fits the popup
            y0, x0 = (h - ph) // 2, (w - pw) // 2
            screen.touchwin()
            win = popup(h, w, ph, pw, y0, x0)
            win.box()
            term.put(win, 0, 2, frame_title(title, pw))
            line, column, line_start = view_text(query, cursor, pw - 6)
            term.put(win, 1, 2, "> " + line)
            rule(win, 2, pw)
            text_x = 2 + AVATAR_COLS + 1
            visible = shown[top : top + per]
            for n, e in enumerate(visible):
                y = 3 + n * PERSON_STRIDE
                attr = curses.A_REVERSE if top + n == idx else 0
                for row in range(PERSON_ROWS):
                    term.put(win, y + row, 1, " " * (pw - 2), attr)
                room = pw - text_x - 2
                term.put(win, y, text_x, measure.clip(e["name"], room), attr | curses.A_BOLD)
                for row, line in enumerate(filter(None, (e.get("email"), e.get("detail"))), 1):
                    term.put(win, y + row, text_x, measure.clip(line, room), attr | curses.A_DIM)
                if e.get("person") and images.KITTY:
                    win_top, win_left = win.getbegyx()
                    images.want_avatar(e["person"]["accountId"], win_top + y, win_left + 2, (AVATAR_COLS, PERSON_ROWS))
            keyhints.paint(screen)
            win.move(1, min(4 + column, pw - 2))
            term.show(screen, win)
            keypress = read_key(screen)
            if keypress in ("\n", "\r"):
                return shown[idx]["value"] if shown else None
            if keypress == "\x1b":
                event = read_escape(screen)
                if event is None:
                    if not query:
                        return None
                    query, cursor, idx, top = "", 0, 0, 0
                    continue
                if event in ("first", "last"):
                    idx = 0 if event == "first" else max(len(shown) - 1, 0)
                    continue
                if isinstance(event, str):
                    query, cursor = edit_line(query, cursor, event) or (query, cursor)
                    idx, top = 0, 0
                    continue
                kind, mx, my = event
                if kind == "up":
                    idx = max(idx - 1, 0)
                elif kind == "down":
                    idx = min(idx + 1, len(shown) - 1)
                elif kind == "press" and my == y0 + 1 and x0 + 4 <= mx < x0 + pw:
                    cursor = click_cursor(query, line_start, mx - x0 - 4)
                elif kind == "press":
                    row = (my - y0 - 3) // PERSON_STRIDE
                    on_person = (my - y0 - 3) % PERSON_STRIDE < PERSON_ROWS
                    if not (y0 + 3 <= my < y0 + ph - 1 and x0 <= mx < x0 + pw and 0 <= row < len(visible) and on_person):
                        if not (y0 <= my < y0 + ph and x0 <= mx < x0 + pw):
                            return None
                    else:
                        return visible[row]["value"]
            elif keypress in (curses.KEY_DOWN, "\x0e"):
                idx = min(idx + 1, len(shown) - 1)
            elif keypress in (curses.KEY_UP, "\x10"):
                idx = max(idx - 1, 0)
            elif keypress in (curses.KEY_NPAGE, curses.KEY_PPAGE):  # as in every other list
                idx = max(0, min(idx + (per if keypress == curses.KEY_NPAGE else -per), len(shown) - 1))
            elif (edited := edit_line(query, cursor, keypress)) is not None:
                (query, cursor), idx, top = edited, 0, 0
    finally:
        keyhints.pop()
        curses.curs_set(0)
        images.hide_avatars()  # the avatars of the list go; the next frame of the screen under it shows its own again


def context_lines(context: str, width: int, limit: int) -> list[str]:
    """`context` wrapped to `width` cells, with its line breaks kept, in at most `limit` lines. The last line ends with "…"
    when some text is left out."""
    lines = [line for paragraph in context.split("\n") for line in (measure.wrap_text(paragraph, width) or [""])]
    if len(lines) <= limit:
        return lines
    return [*lines[: limit - 1], "…"]


def ask(screen: curses.window, title: str, initial: str = "", context: str = "", edit: Callable[[], str] | None = None) -> str | None:
    """Single-line input popup. Returns the text, or None when cancelled. `context` shows above the input line, as text that
    the user cannot change. With `edit`, Tab calls it and shows the text that it returns as the new context."""
    text, cursor = initial, len(initial)
    hint = " type · tab edits the text above · enter sends · esc cancels" if edit else " type · enter sends · esc cancels"
    keyhints.push(keyhints.fixed(hint))
    screen.timeout(-1)
    curses.curs_set(1)
    try:
        while True:
            h, w = screen.getmaxyx()
            pw = min(max(70, len(title) + 6), w - 2)
            above = context_lines(context, pw - 4, max(h - 8, 1)) if context else []
            height = 3 + (len(above) + 1 if above else 0)
            input_row = height - 2
            y0, x0 = (h - height) // 2, (w - pw) // 2
            win = popup(h, w, height, pw, y0, x0)
            win.box()
            term.put(win, 0, 2, frame_title(title, pw))
            for row, line in enumerate(above, 1):
                term.put(win, row, 2, line)
            if above:
                rule(win, input_row - 1, pw)
            shown, column, shown_start = view_text(text, cursor, pw - 6)
            term.put(win, input_row, 2, "> " + shown)
            keyhints.paint(screen)
            win.move(input_row, 4 + column)
            term.show(win)
            keypress = read_key(screen)
            if keypress in ("\n", "\r"):
                return text.strip()
            if keypress == "\t" and edit:
                context = edit()
                screen.timeout(-1)
                curses.curs_set(1)
            elif keypress == "\x1b":
                event = read_escape(screen)
                if event is None:
                    return None
                if isinstance(event, str):
                    text, cursor = edit_line(text, cursor, event) or (text, cursor)
                elif event[0] == "press" and event[2] == y0 + input_row and event[1] >= x0 + 4:
                    cursor = click_cursor(text, shown_start, event[1] - x0 - 4)
            elif (edited := edit_line(text, cursor, keypress)) is not None:
                text, cursor = edited
    finally:
        keyhints.pop()
        curses.curs_set(0)


def edit_text(screen: curses.window, board: "workboard.Board", name: str, text: str, suffix: str = ".txt") -> str | None:
    """Opens `text` in the `editor` option, else $VISUAL, else $EDITOR, and returns what the user saved, without the newlines
    at the end. Returns None after it shows the error when the editor does not start. `name` starts the temporary file's
    name, and `suffix` ends it, so the editor can pick a syntax."""
    with tempfile.NamedTemporaryFile("w+", suffix=suffix, prefix=f"{name}-", delete=False) as f:
        f.write(text + "\n")
    try:
        editor = conf.env("EDITOR") or os.environ.get("VISUAL") or os.environ.get("EDITOR") or system.default_editor()
        with term.outside_curses(screen):
            try:
                subprocess.run([*shlex.split(editor), f.name], check=False)
            except (OSError, ValueError) as e:
                board.msg = f"Could not start the editor {editor!r}: {e}"
                return None
        with open(f.name) as saved:
            return saved.read().rstrip("\n")
    finally:
        os.remove(f.name)


def help_columns(width: int, keys: list[tuple[str, str]] | None = None) -> list[list[tuple[str, str]]]:
    """A key list (KEYS by default) as columns of rows for the `?` popup: one column, or navigation and actions side by
    side when two columns of `width` cells fit."""
    keys = keymap.KEYS if keys is None else keys
    split = keys.index(("", ""))
    return [keys[:split], keys[split + 1 :]] if width else [keys]


def show_help(screen: curses.window, keys: list[tuple[str, str]] | None = None) -> None:
    """The `?` popup for the view it opens from: the board's KEYS, or another list such as DETAIL_KEYS. It shows
    navigation and actions side by side when they fit, and scrolls with j/k when they are taller than the window. Any
    other key or click closes it. Mouse moves and the wheel do not, because the details view reports every move."""
    keys = keymap.KEYS if keys is None else keys
    top = 0
    scrolling = [False]
    keyhints.push(lambda width: " j k scroll · any other key closes" if scrolling[0] else " any key closes")
    screen.timeout(-1)
    try:
        show_keys(screen, keys, top, scrolling)
    finally:
        keyhints.pop()


def show_keys(screen: curses.window, keys: list[tuple[str, str]], top: int, scrolling: list[bool]) -> None:
    """The loop of `show_help`. `scrolling` tells the bottom row whether the list is taller than the popup."""
    while True:
        h, w = screen.getmaxyx()
        label = max(len(k) for k, _ in keys) + 2  # the key column fits the longest key label
        column = max(len(d) for _, d in keys) + label + 2
        groups = help_columns(column if 2 * column + 4 <= w - 2 else 0, keys)
        tallest = max(len(g) for g in groups)
        width = min(column * len(groups) + 4, w - 2)
        height = min(tallest + 2, h - 2)
        page = height - 2
        top = max(0, min(top, tallest - page))
        win = popup(h, w, height, width, (h - height) // 2, (w - width) // 2)
        win.box()
        term.put(win, 0, 2, " Keys ")
        for g, rows in enumerate(groups):
            x = 2 + g * column
            for n, (shortcut, text) in enumerate(rows[top : top + page]):
                if shortcut:
                    term.put(win, 1 + n, x, shortcut, curses.A_BOLD)
                    term.put(win, 1 + n, x + label, text[: max(width - x - label - 2, 0)])
                else:
                    term.put(win, 1 + n, x, text[: width - x - 2], curses.A_UNDERLINE)
        scrolls = tallest > page
        scrolling[0] = scrolls
        keyhints.paint(screen)
        term.show(win)
        keypress = read_key(screen, wide=False)
        if scrolls and keypress in (ord("j"), curses.KEY_DOWN, ord("k"), curses.KEY_UP):
            top += 1 if keypress in (ord("j"), curses.KEY_DOWN) else -1
            continue
        if keypress == 27:
            mouse = read_mouse(screen)
            if mouse and mouse[0] in ("move", "drag", "release", "up", "down", "left", "right"):
                top = max(0, top + {"up": -1, "down": 1}.get(mouse[0], 0))
                continue
        return


def preview_width(w: int) -> int:
    """The text width of a hover preview on a screen `w` cells wide."""
    return max(min(56, w - 6), 10)


def preview_window(title: str, rows: list[tuple[str, str] | list[tuple[str, str]]], x: int, y: int, h: int, w: int) -> curses.window:
    """A box titled `title` with the (text, style) `rows`, under screen cell (x, y), or above it when there is no room."""
    width = preview_width(w)
    tall, wide = min(len(rows) + 2, h), width + 4
    ty = y + 1 if y + 1 + tall <= h else max(y - tall, 0)
    tip = fitted_window(h, w, tall, wide, ty, max(min(x - 2, w - wide), 0))
    tip.box()
    term.put(tip, 0, 2, frame_title(title, wide), curses.A_BOLD)
    images.drop_avatars_under(term.areas(tip))
    top, left = tip.getbegyx() if images.KITTY else (0, 0)
    for n, row in enumerate(rows[: tall - 2]):
        x = 2
        for text, style in row if isinstance(row, list) else [row]:  # a row is one (text, style) or a list of spans
            shown = measure.clip(text, width + 2 - x)
            term.put(tip, 1 + n, x, shown, term.style_attr(style))
            images.want_avatar(images.avatar_of(style), top + 1 + n, left + x)
            x += measure.text_width(shown)
    return tip


ESCAPE_KEYS = {  # what follows an ESC (after "[" for the second table), by the name of the editing key it is
    "b": "word_left",
    "f": "word_right",
    "d": "delete_word_right",
    "\x7f": "delete_word_left",
}
CSI_KEYS = {  # (parameters, last byte) of an ESC [ sequence, by the name of the editing key it is
    ("1;5", "D"): "word_left",
    ("1;3", "D"): "word_left",
    ("1;5", "C"): "word_right",
    ("1;3", "C"): "word_right",
    ("3;5", "~"): "delete_word_right",
    ("3", "~"): "delete",
    ("1", "~"): "home",
    ("7", "~"): "home",
    ("4", "~"): "end",
    ("8", "~"): "end",
    ("1;5", "H"): "first",
    ("1;5", "F"): "last",
    ("", "H"): "home",
    ("", "F"): "end",
    ("", "D"): "left",
    ("", "C"): "right",
}


PASTE_END = "\x1b[201~"
PASTE_MOST = 100_000  # the most characters of one paste that the board reads; the rest is dropped


def read_paste(screen: curses.window) -> str:
    """After the marker that starts a paste, reads the pasted text up to the marker that ends it, and returns it as
    "paste:<text>" for `edit_line`. A paste that ends without its marker, or runs past `PASTE_MOST`, ends there."""
    screen.timeout(500)
    text = ""
    try:
        while not text.endswith(PASTE_END):
            try:
                ch = screen.get_wch()
            except CURSES_ERROR:  # no more input
                break
            if isinstance(ch, str) and len(text) < PASTE_MOST + len(PASTE_END):
                text += ch
    finally:
        screen.timeout(-1)
    return "paste:" + text.removesuffix(PASTE_END)


def read_escape(screen: curses.window) -> tuple[str, int, int] | str | None:
    """After an ESC, reads what follows. Returns None for a plain Esc, which nothing followed; a mouse event as (kind, x, y)
    (see read_mouse); the name of an editing key for Alt or Ctrl with a letter or an arrow, such as "word_left" (see
    edit_line); or ("other", 0, 0) for any other sequence, which is read to its end."""
    screen.timeout(30)
    try:
        first = screen.getch()
        if first == -1:
            return None
        if first != ord("["):
            return ESCAPE_KEYS.get(chr(first) if isinstance(first, int) and 0 <= first < 256 else "", ("other", 0, 0))
        params = ""
        while True:
            ch = screen.getch()
            if ch == -1 or len(params) > 16:
                return ("other", 0, 0)
            if 0x40 <= ch <= 0x7E:  # the last byte of a CSI sequence
                break
            params += chr(ch)
    finally:
        screen.timeout(-1)
    final = chr(ch)
    if (params, final) == ("200", "~"):
        return read_paste(screen)
    if not params.startswith("<"):
        return CSI_KEYS.get((params, final), ("other", 0, 0))
    try:
        button, x, y = (int(v) for v in params[1:].split(";"))
    except ValueError:
        return ("other", 0, 0)
    kind = {32: "drag", 35: "move", 64: "up", 65: "down", 66: "left", 67: "right"}.get(button) or {
        (0, "M"): "press",
        (0, "m"): "release",
        (2, "M"): "context",
    }.get((button, final))
    return (kind or "other", x - 1, y - 1)


def read_mouse(screen: curses.window) -> tuple[str, int, int] | None:
    """After an ESC, reads an SGR mouse report (ESC [ < button ; x ; y M|m).

    Returns None for a plain Esc, which nothing followed. Otherwise (kind, x, y) with 0-based cells, where kind is press,
    release, context (a right click), drag (a move with the left button held), move (a move without a button), up, down, left or
    right, or "other" for a report or key sequence that nothing here uses (Alt plus a key).
    """
    event = read_escape(screen)
    return ("other", 0, 0) if isinstance(event, str) else event


def pick_many(
    screen: curses.window, title: str, options: list[tuple[str, T]], chosen: Iterable[T], avatars: Mapping[T, str] | None = None
) -> list[T] | None:
    """A checklist popup: Space or a click ticks a row, Enter applies, Esc cancels. Returns the ticked values in the
    order of `options`, or None when cancelled. No ticked value means no filter. See `list_popup`."""
    return list_popup(screen, title, options, multi=True, chosen=chosen, avatars=avatars)
