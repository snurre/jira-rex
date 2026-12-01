"""Drawing the board, the cards and their colours."""

import contextlib
import curses
import datetime
import functools
import os
import time
import zlib
from collections.abc import Generator
from typing import Any

from . import adf, agents, conf, measure, popups, previews, workboard


def visible_columns(total: int, width: int, wanted: int) -> int:
    """How many columns to show: `wanted` when set, else as many as fit at MIN_COL each. Never fewer than MIN_WIDTH wide."""
    fit = max(1, width // (conf.MIN_WIDTH if wanted else conf.MIN_COL))
    return max(1, min(total, wanted or fit, fit))


HELP = " ? keys · v details · g key · / search · f filter · s lanes · b backlog · i agent · M move · A assign · C comment · N new"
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
# 1002 reports drags (text selection), 1003 also moves without a button (previews on hover).
MOUSE_ON = b"\033[?1000h\033[?1002h\033[?1003h\033[?1006h"
MOUSE_OFF = b"\033[?1006l\033[?1003l\033[?1002l\033[?1000l"


@contextlib.contextmanager
def outside_curses(screen: curses.window) -> Generator[None]:
    """Hands the terminal to another program, such as an editor: ends curses and the mouse reports, and brings both
    back after."""
    curses.endwin()
    os.write(1, MOUSE_OFF)
    try:
        yield
    finally:
        os.write(1, MOUSE_ON)
        screen.refresh()


def put(screen: curses.window, y: int, x: int, text: str, attr: int = 0) -> None:
    with contextlib.suppress(curses.error):
        screen.addstr(y, x, text, attr)


def summary_lines(card: conf.Card, width: int) -> list[str]:
    return wrapped_summary(card["summary"], width)


@functools.lru_cache(maxsize=4096)
def wrapped_summary(summary: str, width: int) -> list[str]:
    """`summary` wrapped to `width`. Kept, because each frame measures the height of every card in the visible columns."""
    return measure.wrap_text(summary, width) or [""]


def card_height(card: conf.Card, width: int) -> int:
    """Rows a card takes: the key line, the whole title, the labels (with the labels option), the assignee and a blank
    row."""
    return len(summary_lines(card, width)) + 3 + (1 if conf.SHOW_LABELS and card.get("labels") else 0)


def scroll_offset(heights: list[int], sel: int, off: int, avail: int) -> int:
    """The first card to draw so that card `sel` is fully visible. Keeps `off` when it already is."""
    off = min(off, sel)
    while off < sel and sum(heights[off : sel + 1]) > avail:
        off += 1
    return off


def project_tabs(backlog: bool = False) -> str:
    """The name of the project on show, for the header. Empty with a single project, unless the backlog is on show."""
    if len(conf.PROJECTS) < 2 and not backlog:
        return ""
    return f"{conf.project_name(conf.PROJECTS[conf.CURRENT])}{' backlog' if backlog else ''}  ▸ "


def scroll_marks(off: int, end: int, total: int) -> str:
    """Arrows for a column header: ▲n cards above the view, ▼n below. Empty when the column fits."""
    return " ".join(m for m in (f"▲{off}" if off else "", f"▼{total - end}" if end < total else "") if m)


SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def spinner(now: float) -> str:
    """The frame of the throbber at time `now`."""
    return SPINNER[int(now * 10) % len(SPINNER)]


def loading_text(board: "workboard.Board", now: float) -> str:
    """The throbber of a board that is fetching with nothing to show yet, neither cached nor refreshed. Else empty."""
    return spinner(now) if board.worker and not board.fetched else ""


def draw_loading(screen: curses.window, board: "workboard.Board", h: int, w: int) -> bool:
    """Centres the spinner on the screen while the first load runs."""
    text = loading_text(board, time.monotonic())
    if text:
        put(screen, h // 2, max((w - len(text)) // 2, 0), text, curses.A_BOLD)
    return bool(text)


def draw_list(screen: curses.window, board: "workboard.Board", column: "workboard.Column", h: int, w: int) -> None:
    """The backlog: one row per issue, with a heading above the first row of each group (a sprint, then the backlog)."""
    _, _, items = column
    counts = {}
    groups = [c.get("group", "") for c in items]
    for g in groups:
        counts[g] = counts.get(g, 0) + 1
    headings = len(counts) > 1
    heights = [2 if headings and (k == 0 or g != groups[k - 1]) else 1 for k, g in enumerate(groups)]
    top, avail = 3, h - 5
    sel = min(board.row.get(0, 0), max(len(items) - 1, 0))
    off = scroll_offset(heights, sel, board.view.scroll.get(0, 0), avail)
    board.view.scroll[0] = off
    wide = w >= 100
    right = 36 if wide else 18
    key_width = min(max((len(c["key"]) for c in items), default=8), 16)  # a whole key, such as PLATFORM-1234
    text_x = 3 + key_width + 1
    y, end = top, off
    for row in range(off, len(items)):
        if row > off and y + heights[row] > top + avail:
            break
        card = items[row]
        if heights[row] == 2:
            put(screen, y, 1, f"{groups[row]} ({counts[groups[row]]})"[: w - 2], curses.A_BOLD | curses.A_UNDERLINE)
            y += 1
        attr = curses.A_REVERSE if row == sel else 0
        glyph, type_color = TYPES.get(card["type"], ("•", 0))
        if conf.ICONS == "ascii":
            glyph = card["type"][:1].upper()
        if card["key"] in board.marked:
            glyph, type_color = "✓", 4
        elif card["key"] in board.changed:
            glyph, type_color = "●", 1
        symbol, prio_color = PRIORITIES.get(card["priority"], ("", 0))
        put(screen, y, 0, " " * (w - 1), attr)
        put(screen, y, 1, glyph, attr | curses.color_pair(type_color) | curses.A_BOLD)
        put(screen, y, 3, card["key"][:key_width], attr | curses.A_BOLD)
        room = max(w - text_x - 1 - right - 3, 10)
        flag_width = 2 if card.get("flagged") else 0
        if flag_width:
            put(screen, y, text_x, FLAG, attr | curses.color_pair(2) | curses.A_BOLD)
        summary = measure.clip(card["summary"], room - flag_width)
        put(screen, y, text_x + flag_width, summary, attr)
        if conf.SHOW_LABELS and card.get("labels") and room - flag_width - measure.text_width(summary) > 6:
            lx = text_x + flag_width + measure.text_width(summary) + 2
            for text, style in label_spans(card["labels"], room - flag_width - measure.text_width(summary) - 2):
                put(screen, y, lx, text, attr | style_attr(style))
                lx += measure.text_width(text)
        if symbol:
            put(screen, y, text_x + room + 1, symbol, attr | curses.color_pair(prio_color) | curses.A_BOLD)
        who = (card["assignee"] or {}).get("displayName", "unassigned")
        status = card["status"]
        busy = board.busy.get(card["key"], "")
        if busy:  # a spinner in the field that Jira is changing
            turning = spinner(time.monotonic())
            status, who = (status, f"{turning} assigning…") if busy == "assign" else (f"{turning} {status}", who)
        put(screen, y, w - right - 1, measure.fit(status, 16) + " " + (measure.clip(who, 17) if wide else ""), attr | curses.A_DIM)
        board.view.hits.append((0, w, y, y + 1, 0, row))
        y += 1
        end = row + 1
    marks = scroll_marks(off, end, len(items))
    label = f" {len(items)} issues" if headings else f" Backlog ({len(items)})"
    put(screen, 2, 0, label.ljust(w - 1 - len(marks)) + marks, curses.A_REVERSE)


def draw_card(
    screen: curses.window,
    card: conf.Card,
    x: int,
    y: int,
    width: int,
    attr: int,
    tag: str = "",
    marked: bool = False,
    changed: bool = False,
    busy: str = "",
    agent: str = "",
) -> None:
    """Draws one card at (x, y): type icon, key, priority, the whole summary and the assignee. A marked card shows a green
    ✓ instead of its type icon, and a card that a refresh changed shows a yellow ● after its key. While Jira moves the
    card (`busy` "move") or changes it ("update"), a spinner turns after its key; while Jira assigns it ("assign"), in
    place of the assignee. The
    state of the ticket's agent session (`agent`) shows as a mark after the key, see agent_mark."""
    turning = spinner(time.monotonic())
    if busy in ("move", "update"):
        tag, changed = f"{tag} {turning}", False
    glyph, type_color = TYPES.get(card["type"], ("•", 0))
    if conf.ICONS == "ascii":
        glyph = card["type"][:1].upper()
    if marked:
        glyph, type_color = "✓", 4
    symbol, prio_color = PRIORITIES.get(card["priority"], ("", 0))
    mark, mark_color = agents.agent_mark(agent, time.monotonic())
    put(screen, y, x + 1, " " * width, attr)
    put(screen, y, x + 1, glyph, attr | curses.color_pair(type_color) | curses.A_BOLD)
    flagged = bool(card.get("flagged"))
    room = width - 2 - (len(symbol) + 1 if symbol else 0) - (2 if changed else 0) - (2 if mark else 0) - (2 if flagged else 0)
    head = measure.clip(card["key"] + tag, room)
    put(screen, y, x + 3, head, attr | curses.A_BOLD)
    after = x + 4 + measure.text_width(head)
    if flagged:
        put(screen, y, after, FLAG, attr | curses.color_pair(2) | curses.A_BOLD)
        after += 2
    if mark:
        put(screen, y, after, mark, attr | curses.color_pair(mark_color) | curses.A_BOLD)
        after += 2
    if changed:
        put(screen, y, after, "●", attr | curses.color_pair(1) | curses.A_BOLD)
    if symbol:
        put(screen, y, x + 1 + width - len(symbol), symbol, attr | curses.color_pair(prio_color) | curses.A_BOLD)
    lines = [(t, attr) for t in summary_lines(card, width)]
    if conf.SHOW_LABELS and card.get("labels"):
        lines.append(("", attr))  # drawn below, in the colours of the labels
    if busy == "assign":
        lines.append((f"{turning} assigning…", attr | curses.color_pair(6) | curses.A_BOLD))
    else:
        lines.append(((card["assignee"] or {}).get("displayName", "unassigned"), attr | curses.A_DIM))
    for n, (text, a) in enumerate(lines, 1):
        put(screen, y + n, x + 1, measure.fit(text, width), a)
    if conf.SHOW_LABELS and card.get("labels"):
        lx = x + 1
        for text, style in label_spans(card["labels"], width):
            put(screen, y + 1 + len(summary_lines(card, width)), lx, text, attr | style_attr(style))
            lx += measure.text_width(text)


def sprint_text(sprints: list[dict[str, Any]], today: datetime.date | None = None) -> str:
    """The sprint line under the header: each active sprint's name, the days left and its goal. Empty without sprints."""
    parts = []
    for sp in sprints:
        left = workboard.days_left(sp.get("end", ""), today)
        when = "" if left is None else f"{left} days left" if left > 1 else "last day" if left in (0, 1) else f"ended {-left} days ago"
        parts.append(" · ".join(x for x in (sp.get("name", ""), when, sp.get("goal", "")) if x))
    return "   ".join(parts)


def column_title(
    board: "workboard.Board", title: str, statuses: list[str], items: list[conf.Card], room: int, marks: str
) -> tuple[str, int]:
    """The column title with its card count and WIP limit, and its attribute: red over the maximum, yellow under the minimum."""
    limit, state = board.wip(title, statuses)
    label = measure.clip(f" {title} ({len(items)}){f' · {limit}' if limit else ''}", room - len(marks) - (1 if marks else 0))
    color = {"over": curses.color_pair(2), "under": curses.color_pair(1)}.get(state, 0)
    return measure.fit(label, room - len(marks)) + marks, color


def lane_layout(
    board: "workboard.Board", cols: list["workboard.Column"], first: int, count: int, width: int
) -> list[tuple[str, int, int, dict[int, list[tuple[int, conf.Card, int]]]]]:
    """The rows of the swimlanes over the visible columns: [(lane, top, height, {column: [(row, card, top)]})]. A lane has a
    title row, then as many rows as its tallest column needs."""
    order = board.lane_order()
    layout, y = [], 0
    for lane in order:
        cells, tallest = {}, 0
        for idx in range(first, first + count):
            cy, placed = y + 1, []
            for row, card in enumerate(cols[idx].cards):
                if board.lane(card) == lane:
                    placed.append((row, card, cy))
                    cy += card_height(card, width)
            cells[idx] = placed
            tallest = max(tallest, cy - y - 1)
        layout.append((lane, y, 1 + max(tallest, 1), cells))
        y += 1 + max(tallest, 1)
    return layout


def draw_lanes(screen: curses.window, board: "workboard.Board", cols: list["workboard.Column"], nvis: int, cw: int, h: int, w: int) -> str:
    """The board in swimlanes: a title row for each lane across all columns, its cards below in their columns. One
    scroll moves all lanes and keeps the selected card in view."""
    width, top, bottom = cw - 3, 4, h - 2
    layout = lane_layout(board, cols, board.h0, nvis, width)
    selected = next(
        (
            (cy, cy + card_height(card, width))
            for _, _, _, cells in layout
            for row, card, cy in cells.get(board.ci, [])
            if row == board.row.get(board.ci, 0)
        ),
        None,
    )
    if selected:
        board.view.lane_top = min(board.view.lane_top, selected[0] - 1)
        board.view.lane_top = max(board.view.lane_top, selected[1] - (bottom - top))
    total = layout[-1][1] + layout[-1][2] if layout else 0
    board.view.lane_top = max(0, min(board.view.lane_top, max(total - (bottom - top), 0)))
    for lane, y, _, cells in layout:
        ly = top + y - board.view.lane_top
        if top <= ly < bottom:
            count = sum(1 for col in cols for card in col.cards if board.lane(card) == lane)  # every column, also the ones out of view
            put(screen, ly, 0, f" ▾ {lane} ({count})"[: w - 1].ljust(w - 1), curses.color_pair(5) | curses.A_BOLD | curses.A_UNDERLINE)
        for idx, placed in cells.items():
            x = (idx - board.h0) * cw
            for row, card, cy in placed:
                sy, height = top + cy - board.view.lane_top, card_height(card, width)
                if sy < top or sy + height > bottom:
                    continue
                board.view.hits.append((x, x + cw, sy, sy + height, idx, row))
                tag = f" [{card['status']}]" if len(cols[idx].statuses) > 1 else ""
                attr = curses.A_REVERSE if idx == board.ci and row == board.row.get(idx, 0) else 0
                draw_card(
                    screen,
                    card,
                    x,
                    sy,
                    width,
                    attr,
                    tag,
                    card["key"] in board.marked,
                    card["key"] in board.changed,
                    board.busy.get(card["key"], ""),
                    board.agents.get(card["key"], ""),
                )
    return " ".join(m for m in ("▲" if board.view.lane_top else "", "▼" if board.view.lane_top + (bottom - top) < total else "") if m)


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


def key_help() -> str:
    """The keys of the bottom line. In Rex, q hides the window and Q ends the board; without Rex, q quits."""
    return HELP + (" · q hide · Q quit" if os.environ.get("REX_BLOCK") else " · q quit")


def help_line(w: int, updated: str = "") -> str:
    """The bottom line, `w` cells wide: the key help, cut after the last whole entry that fits, and `updated` (how old
    the data is) at the right, at least two spaces away."""
    room = w - 1 - (len(updated) + 2 if updated else 0)
    help_text = key_help()
    keys = help_text if len(help_text) <= room else help_text[: max(help_text.rfind(" · ", 0, room - 2), 0)] + " …"
    return (keys.ljust(room) + ("  " + updated if updated else ""))[: max(w - 1, 0)]


def draw(screen: curses.window, board: "workboard.Board", flush: bool = True) -> None:
    """Draws the board. With `flush` false it only prepares the screen, for a popup that is drawn over it; the popup's
    `show` call then puts both on the screen at once."""
    screen.erase()
    h, w = screen.getmaxyx()
    cols = board.columns()
    if not cols:
        if not draw_loading(screen, board, h, w):
            put(screen, 1, 1, board.msg or "No tickets match the query.")
        put(screen, h - 1, 0, help_line(w), curses.A_DIM)
        screen.noutrefresh()
        if flush:
            show()
        return
    board.ci = min(board.ci, len(cols) - 1)
    nvis = visible_columns(len(cols), w, conf.VISIBLE)
    cw = w // nvis
    # A saved view's first column can be past the last page when fewer columns fit now.
    board.h0 = max(min(max(board.h0, board.ci - nvis + 1), board.ci, len(cols) - nvis), 0)
    if len(cols) > nvis:
        span = f"◀ {board.h0 + 1}-{board.h0 + nvis} of {len(cols)} ▶ "
        put(screen, 0, max(w - len(span), 0), span, curses.A_DIM)
    updated = f"updated {measure.age(time.time() - board.fetched)} ago " if board.fetched else ""
    facets = "".join(
        f" · {' / '.join(workboard.facet_label(board, kind, v) for v in values)}"
        for kind, values in board.facets.items()
        if kind != "assignee" and values
    )
    search = f" · /{board.search}" if board.search else ""
    lanes = f" · lanes by {board.lanes}" if board.lanes and not board.flat else ""
    busy = f" · {spinner(time.monotonic())}" if board.worker else ""
    header = f" {project_tabs(board.flat)}{board.who()}{facets}{search}{lanes} · {sum(len(col.cards) for col in cols)} open{busy}"
    room = w - 1 - (len(span) + 1 if len(cols) > nvis else 0)
    put(screen, 0, 0, measure.clip(header, max(room, 0)), curses.color_pair(1) | curses.A_BOLD)
    if not board.flat and board.sprints:
        put(screen, 1, 1, sprint_text(board.sprints)[: w - 2], curses.color_pair(5))
    avail = h - 6
    width = cw - 3
    board.view.hits = []
    if board.flat:
        draw_list(screen, board, cols[0], h, w)
    for j in range(0 if board.flat else nvis):
        board.view.hits.append((j * cw, (j + 1) * cw, 2, h - 2, board.h0 + j, None))
        for y in range(2, h - 2):
            put(screen, y, (j + 1) * cw - 1, "│", curses.A_DIM)
    lane_marks = draw_lanes(screen, board, cols, nvis, cw, h, w) if board.lanes and not board.flat else None
    for j in range(0 if board.flat else nvis):
        idx = board.h0 + j
        title, statuses, items = cols[idx]
        x = j * cw
        marks = lane_marks if lane_marks is not None and j == nvis - 1 else ""
        if lane_marks is None:
            sel = min(board.row.get(idx, 0), max(len(items) - 1, 0))
            heights = [card_height(c, width) for c in items]
            off = scroll_offset(heights, sel, board.view.scroll.get(idx, 0), avail)
            board.view.scroll[idx] = off
            y, end = 4, off
            for row in range(off, len(items)):
                if row > off and y + heights[row] > 4 + avail:
                    break
                board.view.hits.append((x, x + cw, y, y + heights[row], idx, row))
                tag = f" [{items[row]['status']}]" if len(statuses) > 1 else ""
                attr = curses.A_REVERSE if idx == board.ci and row == sel else 0
                key = items[row]["key"]
                draw_card(
                    screen,
                    items[row],
                    x,
                    y,
                    width,
                    attr,
                    tag,
                    key in board.marked,
                    key in board.changed,
                    board.busy.get(key, ""),
                    board.agents.get(key, ""),
                )
                y += heights[row]
                end = row + 1
            marks = scroll_marks(off, end, len(items))
        label, color = column_title(board, title, statuses, items, cw - 1, marks)
        put(screen, 2, x, label, color | (curses.A_REVERSE if idx == board.ci else curses.A_BOLD))
    draw_loading(screen, board, h, w)
    put(screen, h - 2, 0, board.msg[: w - 1], curses.A_BOLD)
    put(screen, h - 1, 0, help_line(w, updated), curses.A_DIM)
    screen.noutrefresh()
    if flush:
        tip = board_tip(board, h, w)
        show(*([tip] if tip else []))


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


def status_lozenge(status: dict[str, Any] | None) -> tuple[str, str]:
    """The lozenge of a Jira status, coloured by its category: blue in progress, green done."""
    status = status or {}
    return adf.lozenge(status.get("name") or "", STATUS_COLORS.get((status.get("statusCategory") or {}).get("key"), ""))


def hover_resting(board: "workboard.Board", now: float) -> bool:
    """Whether the mouse has rested on a card long enough for its preview."""
    return board.view.hover is not None and now - board.view.hover[3] >= conf.HOVER_DELAY


def board_tip(board: "workboard.Board", h: int, w: int) -> curses.window | None:
    """The preview window of the card under the mouse, or None."""
    if board.view.hover is None or not hover_resting(board, time.monotonic()):
        return None
    key, x, y, _ = board.view.hover
    card = next((c for col in board.columns() for c in col.cards if c["key"] == key), None)
    if card is None:
        return None
    return popups.preview_window(key, previews.board_preview_lines(card, board.view.hover_issue, popups.preview_width(w)), x, y, h, w)
