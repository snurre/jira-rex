"""Drawing the board, the cards and their colours."""

import collections
import curses
import datetime
import functools
import os
import time
from typing import Any

from . import agents, available, boardcolumns, conf, humanize, images, keyhints, measure, menubar, popups, previews, term, workboard

TOP = menubar.BAR_ROW + 1  # the row of the header, under the menu bar


def visible_columns(total: int, width: int, wanted: int) -> int:
    """How many columns to show: `wanted` when set, else as many as fit at MIN_COL each. Never fewer than MIN_WIDTH wide."""
    fit = max(1, width // (conf.MIN_WIDTH if wanted else conf.MIN_COL))
    return max(1, min(total, wanted or fit, fit))


HELP = " ? keys · v pane · g key · / search · f filter · s lanes · b backlog · i agent · M move · A assign · C comment · N new"


def summary_lines(card: conf.Card, width: int) -> list[str]:
    return wrapped_summary(card["summary"], width)


@functools.lru_cache(maxsize=4096)
def wrapped_summary(summary: str, width: int) -> list[str]:
    """`summary` wrapped to `width`. Kept, because each frame measures the height of every card in the visible columns."""
    return measure.wrap_text(summary, width) or [""]


def shows_assignee(card: conf.Card) -> bool:
    """Whether a card has a row for its assignee: not an unassigned card when the board hides "unassigned"."""
    return bool(card["assignee"]) or not conf.HIDE_UNASSIGNED


def card_height(card: conf.Card, width: int) -> int:
    """Rows a card takes: the key line, the whole title, the labels (with the labels option), the assignee and a blank
    row."""
    return len(summary_lines(card, width)) + 2 + shows_assignee(card) + (1 if conf.SHOW_LABELS and card.get("labels") else 0)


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


def loading_text(board: "workboard.Board", now: float) -> str:
    """The throbber of a board that is fetching with nothing to show yet, neither cached nor refreshed. Else empty."""
    return term.spinner(now) if board.worker and not board.fetched else ""


def draw_loading(screen: curses.window, board: "workboard.Board", h: int, w: int) -> bool:
    """Centres the spinner on the screen while the first load runs."""
    text = loading_text(board, time.monotonic())
    if text:
        term.put(screen, h // 2, max((w - len(text)) // 2, 0), text, curses.A_BOLD)
    return bool(text)


def draw_list(screen: curses.window, board: "workboard.Board", column: "boardcolumns.Column", h: int, w: int) -> None:
    """The backlog: one row per issue, with a heading above the first row of each group (a sprint, then the backlog)."""
    _, _, items = column
    counts = {}
    groups = [c.get("group", "") for c in items]
    for g in groups:
        counts[g] = counts.get(g, 0) + 1
    headings = len(counts) > 1
    heights = [2 if headings and (k == 0 or g != groups[k - 1]) else 1 for k, g in enumerate(groups)]
    top, avail = TOP + 3, h - TOP - 5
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
            term.put(screen, y, 1, f"{groups[row]} ({counts[groups[row]]})"[: w - 2], curses.A_BOLD | curses.A_UNDERLINE)
            y += 1
        attr = curses.A_REVERSE if row == sel else 0
        glyph, type_color = term.TYPES.get(card["type"], ("•", 0))
        if conf.ICONS == "ascii":
            glyph = card["type"][:1].upper()
        if card["key"] in board.marked:
            glyph, type_color = "✓", 4
        elif card["key"] in board.changed:
            glyph, type_color = "●", 1
        symbol, prio_color = term.PRIORITIES.get(card["priority"], ("", 0))
        term.put(screen, y, 0, " " * (w - 1), attr)
        term.put(screen, y, 1, glyph, attr | curses.color_pair(type_color) | curses.A_BOLD)
        term.put(screen, y, 3, card["key"][:key_width], attr | curses.A_BOLD)
        room = max(w - text_x - 1 - right - 3, 10)
        flag_width = 2 if card.get("flagged") else 0
        if flag_width:
            term.put(screen, y, text_x, term.FLAG, attr | curses.color_pair(2) | curses.A_BOLD)
        summary = measure.clip(card["summary"], room - flag_width)
        term.put(screen, y, text_x + flag_width, summary, attr)
        if conf.SHOW_LABELS and card.get("labels") and room - flag_width - measure.text_width(summary) > 6:
            lx = text_x + flag_width + measure.text_width(summary) + 2
            for text, style in term.label_spans(card["labels"], room - flag_width - measure.text_width(summary) - 2):
                term.put(screen, y, lx, text, attr | term.style_attr(style))
                lx += measure.text_width(text)
        if symbol:
            term.put(screen, y, text_x + room + 1, symbol, attr | curses.color_pair(prio_color) | curses.A_BOLD)
        who = (card["assignee"] or {}).get("displayName", "" if conf.HIDE_UNASSIGNED else "unassigned")
        status = card["status"]
        busy = board.busy.get(card["key"], "")
        if busy:  # a spinner in the field that Jira is changing
            turning = term.spinner(time.monotonic())
            status, who = (status, f"{turning} assigning…") if busy == "assign" else (f"{turning} {status}", who)
        indent = images.avatar_indent()
        name = " " * indent + measure.clip(who, 17 - indent) if wide else ""
        term.put(screen, y, w - right - 1, measure.fit(status, 16) + " " + name, attr | curses.A_DIM)
        if wide and card["assignee"] and busy != "assign":
            images.want_avatar(card["assignee"]["accountId"], y, w - right + 16)
        board.view.hits.append((0, w, y, y + 1, 0, row))
        y += 1
        end = row + 1
    marks = scroll_marks(off, end, len(items))
    label = f" {len(items)} issues" if headings else f" Backlog ({len(items)})"
    term.put(screen, TOP + 2, 0, label.ljust(w - 1 - len(marks)) + marks, curses.A_REVERSE)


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
    agent_app: str = "",
) -> None:
    """Draws one card at (x, y): type icon, key, priority, the whole summary and the assignee. A marked card shows a green
    ✓ instead of its type icon, and a card that a refresh changed shows a yellow ● after its key. While Jira moves the
    card (`busy` "move") or changes it ("update"), a spinner turns after its key; while Jira assigns it ("assign"), in
    place of the assignee. The
    state of the ticket's agent session (`agent`) shows as a mark after the key, see agent_mark.
    `agent_app` is the program that reports it."""
    turning = term.spinner(time.monotonic())
    if busy in ("move", "update"):
        tag, changed = f"{tag} {turning}", False
    glyph, type_color = term.TYPES.get(card["type"], ("•", 0))
    if conf.ICONS == "ascii":
        glyph = card["type"][:1].upper()
    if marked:
        glyph, type_color = "✓", 4
    symbol, prio_color = term.PRIORITIES.get(card["priority"], ("", 0))
    mark, mark_color = agents.agent_mark(agent, time.monotonic(), agent_app)
    term.put(screen, y, x + 1, " " * width, attr)
    term.put(screen, y, x + 1, glyph, attr | curses.color_pair(type_color) | curses.A_BOLD)
    flagged = bool(card.get("flagged"))
    room = width - 2 - (len(symbol) + 1 if symbol else 0) - (2 if changed else 0) - (2 if mark else 0) - (2 if flagged else 0)
    head = measure.clip(card["key"] + tag, room)
    term.put(screen, y, x + 3, head, attr | curses.A_BOLD)
    after = x + 4 + measure.text_width(head)
    if flagged:
        term.put(screen, y, after, term.FLAG, attr | curses.color_pair(2) | curses.A_BOLD)
        after += 2
    if mark:
        term.put(screen, y, after, mark, attr | curses.color_pair(mark_color) | curses.A_BOLD)
        after += 2
    if changed:
        term.put(screen, y, after, "●", attr | curses.color_pair(1) | curses.A_BOLD)
    if symbol:
        term.put(screen, y, x + 1 + width - len(symbol), symbol, attr | curses.color_pair(prio_color) | curses.A_BOLD)
    lines = [(t, attr) for t in summary_lines(card, width)]
    if conf.SHOW_LABELS and card.get("labels"):
        lines.append(("", attr))  # drawn below, in the colours of the labels
    indent = images.avatar_indent()
    if busy == "assign":
        who = (f"{turning} assigning…", attr | curses.color_pair(6) | curses.A_BOLD)
    else:
        who = ((card["assignee"] or {}).get("displayName", "unassigned"), attr | curses.A_DIM)
        if card["assignee"]:
            images.want_avatar(card["assignee"]["accountId"], y + len(lines) + 1, x + 1)
    for n, (text, a) in enumerate(lines, 1):
        term.put(screen, y + n, x + 1, measure.fit(text, width), a)
    if shows_assignee(card):
        term.put(screen, y + len(lines) + 1, x + 1, " " * indent + measure.fit(who[0], width - indent), who[1])
    if conf.SHOW_LABELS and card.get("labels"):
        lx = x + 1
        for text, style in term.label_spans(card["labels"], width):
            term.put(screen, y + 1 + len(summary_lines(card, width)), lx, text, attr | term.style_attr(style))
            lx += measure.text_width(text)


def sprint_text(sprints: list[dict[str, Any]], today: datetime.date | None = None) -> str:
    """The sprint line under the header: each active sprint's name, the days left and its goal. Empty without sprints."""
    parts = []
    for sp in sprints:
        left = boardcolumns.days_left(sp.get("end", ""), today)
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
    board: "workboard.Board", cols: list["boardcolumns.Column"], first: int, count: int, width: int
) -> list[tuple[str, int, int, dict[int, list[tuple[int, conf.Card, int]]]]]:
    """The rows of the swimlanes over the visible columns: [(lane, top, height, {column: [(row, card, top)]})]. A lane has a
    title row, then as many rows as its tallest column needs."""
    # Each visible column's cards by lane, as {column: {lane: [(row, card)]}}, so each card's lane is worked out once.
    by_lane: dict[int, dict[str, list[tuple[int, conf.Card]]]] = {}
    for idx in range(first, first + count):
        groups = by_lane[idx] = {}
        for row, card in enumerate(cols[idx].cards):
            groups.setdefault(board.lane(card), []).append((row, card))
    layout, y = [], 0
    for lane in board.lane_order():
        cells, tallest = {}, 0
        for idx in range(first, first + count):
            cy, placed = y + 1, []
            for row, card in by_lane[idx].get(lane, []):
                placed.append((row, card, cy))
                cy += card_height(card, width)
            cells[idx] = placed
            tallest = max(tallest, cy - y - 1)
        layout.append((lane, y, 1 + max(tallest, 1), cells))
        y += 1 + max(tallest, 1)
    return layout


def draw_lanes(
    screen: curses.window, board: "workboard.Board", cols: list["boardcolumns.Column"], nvis: int, cw: int, h: int, w: int
) -> str:
    """The board in swimlanes: a title row for each lane across all columns, its cards below in their columns. One
    scroll moves all lanes and keeps the selected card in view."""
    width, top, bottom = cw - 3, TOP + 4, h - 2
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
    counts = collections.Counter(board.lane(card) for col in cols for card in col.cards)  # every column, also the ones out of view
    for lane, y, _, cells in layout:
        ly = top + y - board.view.lane_top
        if top <= ly < bottom:
            term.put(
                screen,
                ly,
                0,
                f" ▾ {lane} ({counts[lane]})"[: w - 1].ljust(w - 1),
                curses.color_pair(5) | curses.A_BOLD | curses.A_UNDERLINE,
            )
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
                    board.agents.get(card["key"], {}).get("state", ""),
                    board.agents.get(card["key"], {}).get("app", ""),
                )
    return " ".join(m for m in ("▲" if board.view.lane_top else "", "▼" if board.view.lane_top + (bottom - top) < total else "") if m)


def board_keys(board: "workboard.Board") -> str:
    """The keys of the bottom line for what is active on the board, the ones that matter most for it first, because a narrow
    window cuts the line at the end. With nothing to select: the keys that work. With marked tickets: what changes them all.
    With a ticket: whether `A` assigns or reassigns it, whether `!` flags or unflags it, what `i` does with its agent, and the
    search when one is on. The status of the ticket is not there, because its column shows it. A key whose command cannot run
    now (see available.unavailable) is left out."""
    card = board.current() if board.columns() else None
    off = available.unavailable(board, card)

    def keys(entries: list[tuple[str, str]]) -> list[str]:
        return [text for command, text in entries if command not in off]

    if not board.columns():
        return " " + " · ".join(
            keys(
                [
                    ("", "? keys"),
                    ("refresh", "r refresh"),
                    ("", "/ search"),
                    ("filter", "f filter"),
                    ("projects", "p projects"),
                    ("backlog", "b backlog"),
                ]
            )
        )
    if board.marked:
        marked = [("", f"{len(board.marked)} marked"), ("step_status", "M move"), ("assign", "A assign"), ("priority", "P priority")]
        marked += [
            ("labels", "T labels"),
            ("sprint", "S sprint"),
            ("flag", "! flag"),
            ("mark", "x mark"),
            ("", "Esc unmark"),
            ("", "? keys"),
        ]
        return " " + " · ".join(keys(marked))
    entries = [("", "? keys")] + ([("", "Esc clear search")] if board.search else [])
    if card:
        agent = board.agents.get(card["key"])
        entries += [("step_status", "H L move"), ("assign", "A reassign" if card["assignee"] else "A assign")]
        entries += [("flag", "! unflag" if card.get("flagged") else "! flag")]
        entries += [
            ("start_agent", "i answer the agent" if agent and agent["state"] == "waiting" else "i go to agent" if agent else "i agent")
        ]
    entries += [("open_details", "enter details"), ("comment", "C comment"), ("open_in_browser", "o open"), ("open_in_pane", "v pane")]
    entries += [("", "/ search"), ("filter", "f filter"), ("go_to_ticket", "g key")]
    entries += [("sprint", "S sprint"), ("backlog", "b board")] if board.flat else [("lanes", "s lanes"), ("backlog", "b backlog")]
    return " " + " · ".join(keys([*entries, ("new_ticket", "N new")]))


def key_help(board: "workboard.Board | None" = None) -> str:
    """The keys of the bottom line, for what is active on `board` (see board_keys), or the general ones without a board. In
    Rex, q hides the window and Q ends the board; without Rex, q quits."""
    return (HELP if board is None else board_keys(board)) + (" · q hide · Q quit" if os.environ.get("REX_BLOCK") else " · q quit")


def help_line(w: int, updated: str = "", board: "workboard.Board | None" = None) -> str:
    """The board's row of keys, `w` cells wide: the key help, cut after the last whole entry that fits, and `updated` (how
    old the data is) at the right, at least two spaces away."""
    room = w - 1 - (len(updated) + 2 if updated else 0)
    keys = keyhints.cut(key_help(board), room + 1)
    return (keys.ljust(room) + ("  " + updated if updated else ""))[: max(w - 1, 0)]


def draw(screen: curses.window, board: "workboard.Board", flush: bool = True) -> None:
    """Draws the board. With `flush` false it only prepares the screen, for a popup that is drawn over it; the popup's
    `show` call then puts both on the screen at once. The avatars of the cards come on the screen only with `flush`: a
    popup that is drawn over the board must not have them over it."""
    screen.erase()
    images.begin_avatars()
    h, w = screen.getmaxyx()
    cols = board.columns()
    menubar.draw_bar(screen, board)
    if not cols:
        if not draw_loading(screen, board, h, w):
            term.put(screen, TOP, 1, board.msg or "No tickets match the query.")
        keyhints.set_base(lambda width, board=board: help_line(width, board=board))
        keyhints.paint(screen)
        screen.noutrefresh()
        if flush:
            term.show()
            images.keep_avatars()
        return
    board.ci = min(board.ci, len(cols) - 1)
    nvis = visible_columns(len(cols), w, conf.VISIBLE)
    cw = w // nvis
    # A saved view's first column can be past the last page when fewer columns fit now.
    board.h0 = max(min(max(board.h0, board.ci - nvis + 1), board.ci, len(cols) - nvis), 0)
    if len(cols) > nvis:
        span = f"◀ {board.h0 + 1}-{board.h0 + nvis} of {len(cols)} ▶ "
        term.put(screen, TOP, max(w - len(span), 0), span, curses.A_DIM)
    updated = f"updated {humanize.age(time.time() - board.fetched)} ago " if board.fetched else ""
    facets = "".join(
        f" · {' / '.join(boardcolumns.facet_label(board, kind, v) for v in values)}"
        for kind, values in board.facets.items()
        if kind != "assignee" and values
    )
    search = f" · /{board.search}" if board.search else ""
    lanes = f" · lanes by {board.lanes}" if board.lanes and not board.flat else ""
    busy = f" · {term.spinner(time.monotonic())}" if board.worker else ""
    header = f" {project_tabs(board.flat)}{board.who()}{facets}{search}{lanes} · {sum(len(col.cards) for col in cols)} open{busy}"
    room = w - 1 - (len(span) + 1 if len(cols) > nvis else 0)
    term.put(screen, TOP, 0, measure.clip(header, max(room, 0)), curses.color_pair(1) | curses.A_BOLD)
    if not board.flat and board.sprints:
        term.put(screen, TOP + 1, 1, sprint_text(board.sprints)[: w - 2], curses.color_pair(5))
    avail = h - TOP - 6
    width = cw - 3
    board.view.hits = []
    if board.flat:
        draw_list(screen, board, cols[0], h, w)
    for j in range(0 if board.flat else nvis):
        board.view.hits.append((j * cw, (j + 1) * cw, TOP + 2, h - 2, board.h0 + j, None))
        for y in range(TOP + 2, h - 2):
            term.put(screen, y, (j + 1) * cw - 1, "│", curses.A_DIM)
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
            y, end = TOP + 4, off
            for row in range(off, len(items)):
                if row > off and y + heights[row] > TOP + 4 + avail:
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
                    board.agents.get(key, {}).get("state", ""),
                    board.agents.get(key, {}).get("app", ""),
                )
                y += heights[row]
                end = row + 1
            marks = scroll_marks(off, end, len(items))
        label, color = column_title(board, title, statuses, items, cw - 1, marks)
        term.put(screen, TOP + 2, x, label, color | (curses.A_REVERSE if idx == board.ci else curses.A_BOLD))
    draw_loading(screen, board, h, w)
    term.put(screen, h - 2, 0, board.msg[: w - 1], curses.A_BOLD)
    keyhints.set_base(lambda width, board=board, updated=updated: help_line(width, updated, board))
    keyhints.paint(screen)
    screen.noutrefresh()
    if flush:
        tip = board_tip(board, h, w)
        term.show(*([tip] if tip else []))
        images.keep_avatars()


def animating(board: "workboard.Board") -> bool:
    """Whether something on the board moves on its own: a spinner for a refresh, a card Jira works on, the first load, or
    the spinner of a working agent."""
    return bool(board.worker or board.busy or any(info["state"] == "working" for info in board.agents.values()))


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
    return popups.preview_window(
        key, previews.board_preview_lines(card, board.view.hover_issue, popups.preview_width(w), board.agents.get(key)), x, y, h, w
    )
