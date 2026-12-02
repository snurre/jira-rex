"""The ticket details view."""

import curses
import re
import struct
import time
from typing import Any

from . import (
    actions,
    adf,
    attachments,
    available,
    changes,
    conf,
    humanize,
    images,
    jira,
    keyhints,
    keymap,
    logins,
    measure,
    onboarding,
    paint,
    popups,
    previewdata,
    previews,
    term,
    textlayout,
    ticket,
    ticketfiles,
    ticketkeys,
    webpreviews,
    workboard,
)

Selection = tuple[tuple[int, int], tuple[int, int]]  # two (line, column) points
FILES: dict[
    str, tuple[str, str]
] = {}  # what each attachment that has loaded shows, by ID: ("image", PNG file), ("text", text) or ("error", reason)
LOADING: set[str] = set()  # the IDs of the attachments that are loading
PREVIEW_ROWS = 12  # the most lines in the preview of an attachment


def section(title: str, width: int) -> list["adf.Line"]:
    """A blank line, then a heading with a rule that fills the rest of the line."""
    return [[], [(title + " ", "heading"), ("─" * max(width - len(title) - 1, 0), "dim")]]


def trimmed(lines: list["adf.Line"]) -> list["adf.Line"]:
    """`lines` without blank lines at the start and the end."""
    while lines and not adf.plain(lines[0]).strip() and not images.in_picture(lines[0]):
        lines = lines[1:]
    while lines and not adf.plain(lines[-1]).strip() and not images.in_picture(lines[-1]):
        lines = lines[:-1]
    return lines


def detail_lines(issue: dict[str, Any], width: int) -> list["adf.Line"]:
    """The lines of the details view for an issue from reads.load_issue (the REST or the `acli jira workitem view` form).
    Each line is a list of (text, style) spans."""
    return ticket_lines(ticket.of_issue(issue), width)


def fetch_avatars(board: "workboard.Board", people: list[dict[str, Any]]) -> None:
    """Downloads the avatars of `people` that the cache does not hold yet, in the background. The view shows them on its
    next frame. Does nothing when the terminal cannot show images."""
    fetch = board.fetch_avatar
    if not fetch or not people:
        return

    def work() -> None:
        for person in people:
            fetch(person)

    conf.background(work)


def fetch_files(board: "workboard.Board", wanted: list[dict[str, Any]]) -> None:
    """Loads the attachments in `wanted` that have not loaded yet into the cache, in the background, and notes what each shows
    in `FILES`. The view shows them on its next frame."""
    wanted = [a for a in wanted if str(a["id"]) not in FILES and str(a["id"]) not in LOADING]
    if not wanted:
        return
    email = board.me
    LOADING.update(str(a["id"]) for a in wanted)

    def load(attachment: dict[str, Any]) -> None:
        ident = str(attachment["id"])
        try:
            FILES[ident] = attachments.load(email or jira.my_email(), attachment)
        except (RuntimeError, OSError) as e:
            FILES[ident] = ("error", str(e))
        finally:
            LOADING.discard(ident)

    conf.background(lambda: conf.side_by_side(load, wanted))


def fetch_pictures(board: "workboard.Board", item: "ticket.Ticket") -> None:
    """Loads the pictures in the description and comments of `item`. A picture that cannot load, or is bigger than
    `ticketfiles.AUTO_BYTES`, stays a caption. Does nothing when the terminal cannot show images."""
    if images.KITTY:
        fetch_files(board, [a for a in ticket.picture_files(item) if (a.get("size") or 0) <= ticketfiles.AUTO_BYTES])


def place_pictures(rows: list[int], lines: list["adf.Line"], y0: int, x0: int) -> set[int]:
    """Asks for the pictures that the details lines on show hold, as many as show whole, and returns the numbers of the
    lines that they cover. `rows` are the numbers of the lines on show, from the top row at screen row `y0` + 1, and `x0` is
    the left edge of the popup."""
    covered: set[int] = set()
    for n, index in enumerate(rows):
        x = 2
        for text, style in lines[index]:
            picture = images.picture_of(style)
            whole = picture and rows[n : n + picture[1]] == list(range(index, index + picture[1]))
            kind, path = FILES.get(picture[0] if picture else "", ("", ""))
            if picture and whole and kind == "image" and images.want_picture(path, y0 + 1 + n, x0 + x, (picture[2], picture[1])):
                covered.update(range(index, index + picture[1]))
            x += measure.text_width(text)
    return covered


def ticket_lines(item: "ticket.Ticket", width: int) -> list["adf.Line"]:
    """The lines of the details view for a ticket, wrapped to `width`."""
    head = term.key_line(item.key, item.type, item.status, item.priority, item.flagged)
    lines = [head, [], *textlayout.wrap_spans(adf.linked_spans(item.summary, "bold"), width), []]

    parent = item.parent
    # (label, value, the blank for an avatar before the value)
    facts = [
        ("Assignee", [(item.assignee, "bold")] if item.assignee else [("Unassigned", "dim")], images.avatar_gap(item.assignee_id)),
        ("Reporter", [(item.reporter, "")] if item.reporter else [], images.avatar_gap(item.reporter_id)),
        ("Labels", [span for label in item.labels for span in ((label, term.label_style(label)), ("  ", ""))][:-1], []),
        ("Parent", [adf.ticket_span(parent["key"], "bold"), ("  ", ""), (parent["summary"], "")] if parent else [], []),
        ("Created", [(item.created, ""), ("   updated ", "dim"), (item.updated, "")] if item.created else [], []),
    ]
    for label, value, avatar in facts:
        if value:
            indent = 10 + sum(len(text) for text, _ in avatar)
            lines += textlayout.wrap_spans(value, width, [(label.ljust(10), "dim"), *avatar], [(" " * indent, "")])

    lines += section("Description", width)
    lines += trimmed(textlayout.layout(item.description, width)) or [[("No description.", "dim")]]

    if item.subtasks:
        lines += section(f"Subtasks ({len(item.subtasks)})", width)
        for task in item.subtasks:
            icon, color = term.STATUS_ICONS.get(task.category, term.STATUS_ICONS["new"])
            spans = [
                adf.ticket_span(task.key, "bold"),
                ("  ", ""),
                (task.summary, "dim" if task.category == "done" else ""),
                ("  ", ""),
            ]
            lines += textlayout.wrap_spans([*spans, term.status_lozenge(task.status)], width, [(icon + " ", color)], [("  ", "")])

    if item.links:
        lines += section("Links", width)
        for link in item.links:
            spans = [(link.verb, "dim"), (" ", ""), adf.ticket_span(link.key, "bold"), ("  ", ""), (link.summary, ""), ("  ", "")]
            lines += textlayout.wrap_spans([*spans, term.status_lozenge(link.status)] if link.status else spans, width, rest=[("  ", "")])

    if item.web_links:
        lines += section(f"Web links ({len(item.web_links)})", width)
        for title, url in item.web_links:
            lines += textlayout.wrap_spans([adf.url_span(title, url)], width, rest=[("  ", "")])

    if item.pulls or item.branches:
        lines += section("Development", width)
        for pr in item.pulls:
            spans = [adf.lozenge(pr.status.lower(), adf.PR_COLORS.get(pr.status, "")), (" ", ""), adf.url_span(pr.id, pr.url, "bold")]
            spans += [("  ", ""), (pr.name, ""), ("  ", ""), (pr.repository, "dim")]
            lines += textlayout.wrap_spans(spans, width, rest=[("  ", "")])
        for branch in item.branches:
            spans = [("branch ", "dim"), adf.url_span(branch.name, branch.url, "code"), ("  ", "")]
            lines += textlayout.wrap_spans([*spans, (branch.repository, "dim")], width, rest=[("  ", "")])

    if item.attachments:
        lines += section(f"Attachments ({len(item.attachments)})", width)
        for a in item.attachments:
            spans = [adf.attachment_span(a), ("  ", ""), (humanize.size_text(a.get("size") or 0), "dim")]
            spans += [("  ", ""), (f"{ticket.person_name(a.get('author'))} · {(a.get('created') or '')[:10]}", "dim")]
            lines += textlayout.wrap_spans(spans, width, rest=[("  ", "")])

    lines += section(f"Comments ({item.comment_total})", width)
    if not item.comments:
        lines.append([("No comments.", "dim")])
    for n, comment in enumerate(item.comments):
        lines += [[]] if n else []
        lines.append([*images.avatar_gap(comment.author_id), (comment.author, "bold"), ("  ", ""), (comment.created, "dim")])
        lines += textlayout.prefixed(trimmed(textlayout.layout(comment.body, width - 2)) or [[]], [("│ ", "dim")], [("│ ", "dim")])
    if item.comment_total > len(item.comments):
        lines += [[], [(f"{item.comment_total - len(item.comments)} older comments are only in the browser", "dim")]]
    return lines


def pinned_rows(lines: list["adf.Line"], page: int) -> int:
    """How many lines at the top of the details view stay in place while the rest scrolls: the key line, the summary
    and the blank line under it. None stay when they would take more than half of the `page` rows."""
    try:
        pin = lines.index([], 2) + 1 if lines and lines[0] and not lines[1] else 0
    except ValueError:
        pin = 0
    return pin if pin <= page // 2 else 0


def view_rows(count: int, pin: int, top: int, page: int) -> list[int]:
    """The line numbers that the `page` rows of the details view show: the `pin` pinned lines, then the lines from
    pin + top on."""
    return list(range(min(pin, count))) + list(range(pin + top, min(top + page, count)))


def ticket_at(hits: list[tuple[int, int, int, str | None]], x: int, y: int) -> str | None:
    """The link (ticket key or "url:<address>") of the clickable span at screen cell (x, y), from the hits of the details
    view, or None."""
    return next((key for row, x0, x1, key in hits if row == y and x0 <= x < x1), None)


def line_links(lines: list["adf.Line"]) -> list[tuple[int, int, int, str | None]]:
    """Every link in the details lines, in reading order, as (line, column, width, target)."""
    links = []
    for n, line in enumerate(lines):
        x = 0
        for text, style in line:
            if adf.link_of(style):
                links.append((n, x, measure.text_width(text), adf.link_of(style)))
            x += measure.text_width(text)
    return links


def find_matches(lines: list["adf.Line"], query: str) -> list[tuple[int, int, int]]:
    """Where `query` occurs in the details lines, ignoring case, as (line, start, end) in characters of the line's text, in
    reading order. A match is found within one line only, so a phrase that wraps is not found."""
    if not query:
        return []
    needle = re.compile(re.escape(query), re.IGNORECASE)
    return [(n, hit.start(), hit.end()) for n, line in enumerate(lines) for hit in needle.finditer(adf.plain(line))]


def scroll_to(line: int, pin: int, top: int, page: int) -> int:
    """The scroll position (`top`) that shows details line `line` when it is not on show now, a third of a page from the top.
    The first `pin` lines never scroll."""
    if line < pin or pin + top <= line < top + page:
        return top
    return max(0, line - pin - page // 3)


def detail_keys(selected: tuple[int, int, int, str | None] | None, has_links: bool, find: str, found: int, hits: int) -> list[str]:
    """The keys of the bottom line of the details view that matter for what is active: the selected link and what Enter does
    with it, else Tab for the links; and the search, with its match, when there is one."""
    target = (selected[3] or "") if selected else ""
    if selected:
        opens = "view file" if target.startswith("file:") else "open link" if target.startswith("url:") else "open ticket"
        link = [f"enter {opens}", "tab next"]
    else:
        link = ["tab links"] if has_links else []
    if hits:
        found_keys = [f"/{find} {found + 1}/{hits}", "n next", "b prev", "Esc ends find"]
    elif find:
        found_keys = [f"/{find} no match", "Esc ends find"]
    else:
        found_keys = ["/ find"]
    return [*link, *found_keys]


def details_row(
    selected: tuple[int, int, int, str | None] | None, has_links: bool, find: str, found: int, hits: int, said: str, at: int, last: int
) -> str:
    """The keys of the bottom row of the details view for its state now: what `said` (a message, or what the ticket is
    doing), the selected link and the search (see detail_keys), then help, close and the history. `at` is the place in the
    history of tickets and `last` its end."""
    nav = [
        *detail_keys(selected, has_links, find, found, hits),
        "? keys",
        "q close",
        "[ back" if at else "",
        "] forward" if at < last else "",
    ]
    return " " + " · ".join(filter(None, [said, *nav]))


def ticket_key_of(target: str) -> str:
    """The ticket key of a link target of the details lines, or "" for a web link or an attachment."""
    return "" if target.startswith(("url:", "file:")) else target


def selection_span(lines: list["adf.Line"], selection: Selection | None, n: int) -> tuple[int, int] | None:
    """The characters [a, b) of details line `n` inside `selection`, a pair of (line, column) points in either order, both
    included. None when line `n` is outside it."""
    if not selection:
        return None
    (l1, c1), (l2, c2) = sorted(selection)
    if not l1 <= n <= l2 or n >= len(lines):
        return None
    text = adf.plain(lines[n])
    start = len(measure.clip(text, c1)) if n == l1 else 0
    end = min(len(measure.clip(text, c2)) + 1, len(text)) if n == l2 else len(text)
    return (start, end) if start < end else None


def selected_text(lines: list["adf.Line"], selection: Selection) -> str:
    """The text inside `selection` (see selection_span), one line per details line, without trailing spaces."""
    (l1, _), (l2, _) = sorted(selection)
    out = []
    for n in range(l1, min(l2, len(lines) - 1) + 1):
        span = selection_span(lines, selection, n)
        out.append(adf.plain(lines[n])[span[0] : span[1]].rstrip() if span else "")
    return "\n".join(out).strip("\n")


def waiting_lines(tickets: "ticket.Tickets", key: str, now: float, width: int, page: int) -> list["adf.Line"]:
    """The lines the details view shows before a ticket has loaded, for a window of `width` by `page` cells: a spinner in the
    middle, or the reason it failed."""
    if key in tickets.errors:
        return [
            [(f"Could not load {key}", "bold red")],
            [],
            *textlayout.wrap_spans([(tickets.errors[key], "")], 80),
            [],
            [("[ goes back · q closes", "dim")],
        ]
    return [*[[]] * ((page - 1) // 2), [(" " * ((width - 1) // 2), ""), (term.spinner(now), "bold")]]


def previewable(attachment: dict[str, Any] | None) -> bool:
    """Whether the hover preview can show an attachment: a text file, or an image when the terminal shows images."""
    kind = ticketfiles.kind_of(attachment) if attachment else None
    return kind == "text" or (kind == "image" and images.KITTY)


def attachment_tip(board: "workboard.Board", attachment: dict[str, Any], x: int, y: int, h: int, w: int) -> curses.window:
    """The preview window of an attachment: an image scaled to fit, or the start of a Markdown or text file as styled lines.
    The file loads in the background, and the window shows a spinner or the reason it failed until it has."""
    ident, width = str(attachment["id"]), popups.preview_width(w)
    fetch_files(board, [attachment])
    kind, content = FILES.get(ident, ("", ""))
    size = (0, 0)
    if kind == "image":
        try:
            size = images.fit_image(*attachments.png_size(content), width, PREVIEW_ROWS)
        except (OSError, struct.error):
            kind, content = "error", "this image could not be read"
    rows: list[adf.Span | adf.Line]
    if kind == "image":
        rows = [[] for _ in range(size[1])]
    elif kind == "text":
        lines = attachments.markdown_lines(content, width)
        rows = [*lines[:PREVIEW_ROWS], *([[("…", "dim")]] if len(lines) > PREVIEW_ROWS else [])]
    else:
        rows = previews.loading_rows(f"could not load: {content}" if kind == "error" else term.spinner(time.monotonic()), width)
    tip = popups.preview_window(attachment.get("filename", "file"), rows, x, y, h, w)
    if kind == "image":
        top, left = tip.getbegyx()
        images.want_picture(content, top + 1, left + 2, size)
    return tip


def details_tip(
    board: "workboard.Board", tickets: "ticket.Tickets", issue: dict[str, Any] | None, hover: tuple[str, int, int, float], h: int, w: int
) -> curses.window:
    """The preview window of the link under the mouse in the details view, for `hover` as (link, x, y, since). A ticket
    link previews the ticket; a web link previews its Confluence page or pull request; an attachment previews its image or
    text. The data loads in the background (through `tickets`), and the window shows a spinner or the error until it has."""
    link, x, y, _ = hover
    if link.startswith("file:"):
        return attachment_tip(board, ticketfiles.find(issue or {}, link[5:]) or {"id": 0}, x, y, h, w)
    if link.startswith("url:"):
        url = link[4:]
        tickets.open_preview(url)
        pull = webpreviews.preview_kind(url) == "pull"
        failed = tickets.preview_errors.get(url)
        note = f"could not load: {failed}" if failed else term.spinner(time.monotonic())
        rows = (previews.pull_preview_lines if pull else previews.page_preview_lines)(
            tickets.previews.get(url), popups.preview_width(w), note
        )
        return popups.preview_window("GitHub" if pull else "Confluence", rows, x, y, h, w)
    tickets.open(link)  # shows the saved copy at once and brings it up to date, so a click opens it at once
    note = f"could not load: {tickets.errors[link]}" if link in tickets.errors else term.spinner(time.monotonic())
    return popups.preview_window(
        link,
        previews.preview_lines(previewdata.preview_card(board, tickets, link), popups.preview_width(w), note, board.agents.get(link)),
        x,
        y,
        h,
        w,
    )


def show_details(screen: curses.window, board: "workboard.Board", ticket_key: str, fill: bool = False) -> None:
    """Shows the ticket `ticket_key`: its fields, description, subtasks, links, development, attachments and comments in a popup you can
    scroll. The popup opens at once: a ticket opened before shows from the cache while it refreshes in the background, and
    a new one shows a spinner until it has loaded.

    Dragging over text copies it (highlighted while you drag). Resting the mouse on a ticket link previews that ticket
    (preview_lines), and on a link to a Confluence page or a GitHub pull request previews it (page_preview_lines, needs the API
    token; pull_preview_lines, needs gh).
    Clicking a link opens it: a ticket key opens that ticket in the same popup, a pull request, branch, attachment or
    Confluence page opens in the browser. Tab and Shift-Tab move between the links and Enter opens the selected one.
    `[` goes back and `]` goes forward through the tickets opened, like a browser. Each ticket keeps its scroll
    position. The key line and the summary stay on top while the rest scrolls (pinned_rows). `N` creates a subtask.

    The ticket keys of the board work here too, on the ticket on show: M, A, P, C, E, D, T, S, W, X, H, L and U change
    it, and y, u, o and i copy, open or start the agent. After a change the popup loads the ticket again; after a move or an
    assignment it waits for Jira first. `?` lists the keys of this view.

    With `fill`, the view takes the whole screen and draws no board behind it.
    """
    tickets = ticket.Tickets(board.me)
    tickets.open(ticket_key)
    history, at, tops, focus, note = [ticket_key], 0, {}, None, ""
    anchor, selection = None, None  # where a drag started, and the (start, end) points it covers
    pressed_link = None  # the link under the mouse when the button went down
    hover = None  # (ticket key, x, y, since when) of the ticket link under the mouse
    waiting = set()  # tickets to load again once Jira finished moving or assigning them
    # The lines of the ticket on show, as (issue, width, lines). Tickets.apply puts a new dict in place of a ticket that
    # changed, so the lines are rendered again only then, not on every mouse move.
    rendered: tuple[dict[str, Any] | None, int, list[adf.Line]] = (None, 0, [])
    # The view draws after a key or a change, while a spinner turns, when a preview is due, and once a second for the
    # board under it, not on every mouse move or idle wake-up.
    dirty, drawn_at, tip_drawn, was_loading = True, 0.0, False, False
    hits: list[tuple[int, int, int, str | None]] = []  # the links drawn last, as (y, x0, x1, link)
    find, found = "", 0  # the text searched for in the ticket, and which of its matches is the current one
    keyhints.push(
        lambda width: details_row(
            selected, bool(links), find, found, len(matches), note or tickets.problem(history[at]), at, len(history) - 1
        )
    )
    while True:
        if board.apply_finished():
            dirty = True
            for done in [key for key in waiting if key not in board.busy]:
                waiting.discard(done)
                tickets.reload(done)
        failed_previews = len(tickets.preview_errors)
        dirty = dirty or bool(tickets.arrived or tickets.previews_arrived or tickets.links_arrived)
        for key in tickets.apply():
            # A ticket that was clicked and could not load at all: go back to where the click came from.
            if key == history[at] and key not in tickets.issues and at:
                del history[at]
                at, note = at - 1, f"{key} failed: {tickets.errors[key]}"
        if len(tickets.preview_errors) > failed_previews:  # a preview just failed: offer the step that fixes it
            offer_fix(screen, board, tickets)
            dirty = True
        key = history[at]
        h, w = screen.getmaxyx()
        if fill:
            ph, pw, y0, x0 = h, w, 0, 0
        else:
            ph, pw = max(h - 2, 5), max(min(w - 2, 100), 20)
            y0, x0 = (h - ph) // 2, (w - pw) // 2
        issue = tickets.issues.get(key)
        if issue and (rendered[0] is not issue or rendered[1] != pw - 4):
            rendered = (issue, pw - 4, detail_lines(issue, pw - 4))
            item = ticket.of_issue(issue)
            fetch_avatars(board, item.people)
            fetch_pictures(board, item)
            linked = (ticket_key_of(target) for _, _, _, target in line_links(rendered[2]) if target)
            tickets.preload([other for other in linked if other and other != key])
        lines = rendered[2] if issue else waiting_lines(tickets, key, time.monotonic(), pw - 4, ph - 3)
        links = line_links(lines)
        page = ph - 3
        pin = pinned_rows(lines, page) if issue else 0
        if focus is not None:
            focus = min(focus, len(links) - 1) if links else None
        if focus is not None and links[focus][0] >= pin:
            row = links[focus][0]
            tops[key] = min(max(tops.get(key, 0), row - page + 1), row - pin)
        top = tops[key] = max(0, min(tops.get(key, 0), len(lines) - page))
        rows = view_rows(len(lines), pin, top, page)
        selected = links[focus] if focus is not None else None
        matches = find_matches(lines, find) if issue else []
        found = min(found, len(matches) - 1) if matches else 0
        now = time.monotonic()
        resting = hover is not None and now - hover[3] >= conf.HOVER_DELAY
        files_loading = bool(LOADING)
        dirty = dirty or (was_loading and not files_loading)  # a file just loaded
        was_loading = files_loading
        loading = tickets.loading or tickets.links_loading or tickets.preview_loading or files_loading
        if dirty or loading or (resting and not tip_drawn) or paint.animating(board) or now - drawn_at >= 1.0:
            if fill:
                screen.erase()
                screen.noutrefresh()
                images.begin_avatars()
            else:
                paint.draw(screen, board, flush=False)
            win = popups.popup(h, w, ph, pw, y0, x0)
            win.box()
            position = f" {at + 1}/{len(history)}" if len(history) > 1 else ""
            busy = f" {term.spinner(now)}" if (key in tickets.loading or key in tickets.links_loading) and issue else ""
            term.put(win, 0, 2, popups.frame_title(f"{key}{position}{busy}", pw), curses.A_BOLD)
            hits = []
            covered = place_pictures(rows, lines, y0, x0)
            for n, index in enumerate(rows):
                line = lines[index]
                if index in covered:
                    continue
                if top and index == pin - 1:  # the blank line under the pinned title becomes a rule while the rest is scrolled
                    term.put(win, 1 + n, 2, "─" * (pw - 4), curses.A_DIM)
                x = 2
                for text, style in line:
                    focused = selected is not None and selected[0] == index and selected[1] == x - 2
                    term.put(win, 1 + n, x, text, term.style_attr(style) | (curses.A_REVERSE if focused else 0))
                    images.want_avatar(images.avatar_of(style), y0 + 1 + n, x0 + x)
                    if adf.link_of(style):
                        hits.append((y0 + 1 + n, x0 + x, x0 + x + measure.text_width(text), adf.link_of(style)))
                    x += measure.text_width(text)
                span = selection_span(lines, selection, index)
                if span:
                    text = adf.plain(line)
                    term.put(win, 1 + n, 2 + measure.text_width(text[: span[0]]), text[span[0] : span[1]], curses.A_REVERSE)
                for number, (match_line, start, end) in enumerate(matches):
                    if match_line == index:
                        text = adf.plain(line)
                        attr = curses.A_REVERSE if number == found else curses.A_BOLD | curses.A_UNDERLINE
                        term.put(win, 1 + n, 2 + measure.text_width(text[:start]), text[start:end], attr)
            more = f" {pin + top + 1 if top else 1}-{rows[-1] + 1} of {len(lines)} " if len(lines) > page else ""
            age = tickets.refreshing(key)
            if age:  # the age of the saved copy is at the bottom right of the view, not among the keys
                term.put(win, ph - 1, max(pw - 3 - len(age), 2), f" {age} ", curses.A_DIM)
            if fill:  # no board under it: the bottom row of the screen is the bottom edge of the view
                room = pw - 5 - (len(age) + 3 if age else 0)
                term.put(win, ph - 1, 2, f"{keyhints.row(room + 1)} {more}"[:room], curses.A_DIM)
            else:
                term.put(win, ph - 1, 2, more[: pw - 4 - (len(age) + 3 if age else 0)], curses.A_DIM)
                keyhints.paint(screen)
            windows = [win]
            if hover is not None and resting:
                windows.append(details_tip(board, tickets, issue, hover, h, w))
            term.show(*windows)
            images.keep_avatars()
            dirty, drawn_at, tip_drawn = False, now, resting
        if hover is not None and not resting:  # wake up when the preview is due
            screen.timeout(max(1, min(conf.POLL_MS, int((conf.HOVER_DELAY - (time.monotonic() - hover[3])) * 1000) + 1)))
        else:
            screen.timeout(conf.POLL_MS if loading or board.busy else popups.IDLE_MS)
        keypress = screen.getch()
        if keypress == -1:
            dirty = popups.idle_work(board)  # the board goes on refreshing and reporting to Rex behind the details view
            continue
        dirty, note, target = True, "", None
        if keypress != 27:
            anchor, selection, hover = None, None, None
        if keypress == ord("q"):
            break
        if keypress in (ord(" "), curses.KEY_NPAGE):
            tops[key], focus = top + page - pin, None
        elif keypress == curses.KEY_PPAGE:
            tops[key], focus = top - page + pin, None
        elif keypress in (ord("j"), curses.KEY_DOWN):
            tops[key], focus = top + 1, None
        elif keypress in (ord("k"), curses.KEY_UP):
            tops[key], focus = top - 1, None
        elif keypress == ord("/"):
            answer = popups.ask(screen, "Find in the ticket", find)
            if answer is not None:
                find, found = answer, 0
                matches = find_matches(lines, find)
                found = next((i for i, hit in enumerate(matches) if hit[0] >= pin + top), 0)
                if matches:
                    tops[key] = scroll_to(matches[found][0], pin, top, page)
        elif keypress in (ord("n"), ord("b")) and matches:
            found = (found + (1 if keypress == ord("n") else -1)) % len(matches)
            tops[key], focus = scroll_to(matches[found][0], pin, top, page), None
        elif keypress in (ord("n"), ord("b")):
            note = f"No match for {find}" if find else "Press / to find text in the ticket"
        elif keypress == curses.KEY_HOME:
            tops[key], focus = 0, None
        elif keypress == curses.KEY_END:
            tops[key], focus = len(lines), None  # the clamp above puts it at the last page
        elif keypress in (9, curses.KEY_BTAB) and links:
            step = 1 if keypress == 9 else -1
            if focus is None:
                visible = [i for i, link in enumerate(links) if link[0] in rows] or [0]
                focus = visible[0] if step > 0 else visible[-1]
            else:
                focus = (focus + step) % len(links)
        elif keypress == ord("[") and at:
            at, focus = at - 1, None
        elif keypress == ord("]") and at < len(history) - 1:
            at, focus = at + 1, None
        elif keypress in (10, 13) and selected:
            target = selected[3]
        elif keypress in (10, 13):
            actions.open_url(board, jira.ticket_url(key))
        elif keypress == ord("?"):
            target = (selected[3] or "") if selected else ""
            kind = "file" if target.startswith("file:") else "url" if target.startswith("url:") else "ticket" if target else ""
            popups.show_help(screen, keymap.detail_help(kind, bool(links), bool(find), frozenset(available.unavailable(board))))
        elif keypress == ord("U"):
            changes.undo(board)
            note = board.msg
            waiting |= set(board.busy)
        elif keypress in keymap.TICKET_KEYS and not issue:
            note = f"{key} is still loading"
        elif keypress in keymap.TICKET_KEYS:
            before = board.msg
            ticketkeys.ticket_action(
                screen, board, workboard.card_for(board, key, issue), [workboard.card_for(board, key, issue)], keypress
            )
            note = board.msg if board.msg != before else ""  # a cancelled action says nothing, not the board's old message
            if keypress in keymap.CHANGING_KEYS:
                if key in board.busy:
                    waiting.add(key)
                else:
                    tickets.reload(key)
        elif keypress == ord("N"):
            actions.new_ticket(screen, board, parent=key)
            note = board.msg
            tickets.reload(key)
        elif keypress == 27:
            event = popups.read_mouse(screen)
            if event is None and find:
                find = ""  # Esc ends the search first, then it closes the view
                continue
            if event is None:
                break
            kind, mx, my = event
            # The text point under the mouse. A drag past the top or bottom edge scrolls.
            point = (rows[max(0, min(my - y0 - 1, len(rows) - 1))] if rows else 0, max(mx - x0 - 2, 0))
            if kind == "move":
                hovered = hover
                over = ticket_at(hits, mx, my)
                if over and over.startswith("file:"):
                    over = over if previewable(ticketfiles.find(issue or {}, over[5:])) else None  # an attachment the preview cannot show
                elif over and over.startswith("url:") and not webpreviews.preview_kind(over[4:]):
                    over = None  # a web link with no kind of preview
                over = over if over != key else None
                if not over:
                    hover = None
                elif not hover or hover[0] != over:
                    hover = (over, mx, my, time.monotonic())
                dirty = hover != hovered  # a move draws only when it reaches another link
                continue
            hover = None
            if kind == "press":
                if not (x0 <= mx < x0 + pw and y0 <= my < y0 + ph):
                    break
                anchor, selection, pressed_link = point, None, ticket_at(hits, mx, my)
            elif kind == "drag" and anchor:
                selection = (anchor, point)
                tops[key] = top + (-1 if my <= y0 else 1 if my >= y0 + ph - 1 else 0)
            elif kind == "release" and anchor:
                # A click may move the mouse a little: a release on the link it pressed, or one cell away, is a click.
                nudged = anchor[0] == point[0] and abs(anchor[1] - point[1]) <= 1
                clicked = nudged or (pressed_link is not None and ticket_at(hits, mx, my) == pressed_link)
                if not clicked:
                    selection = (anchor, point)
                    copied = selected_text(lines, selection)
                    actions.copy(board, copied)
                    if board.msg.startswith("Copied"):
                        board.msg = f"Copied {len(copied)} characters"
                    note = board.msg
                else:
                    target, selection = pressed_link or ticket_at(hits, mx, my), None
                anchor, pressed_link = None, None
            tops[key] = tops[key] + {"up": -3, "down": 3}.get(kind, 0)
        if target and target.startswith("file:"):
            clicked_file = ticketfiles.find(issue or {}, target[5:])
            if clicked_file:
                attachments.show_attachment(screen, board, clicked_file)
                note = board.msg
        elif target and target.startswith("url:"):
            actions.open_url(board, target[4:])
            note = board.msg if board.msg.startswith("Not opened") else note
        elif target and target != key:
            tickets.open(target)
            del history[at + 1 :]
            history.append(target)
            at, focus = at + 1, None
    keyhints.pop()
    screen.timeout(-1)
    first = ticket_key
    if first in tickets.errors and first not in tickets.issues:
        board.msg = f"Loading {first} failed: {tickets.errors[first]}"


OFFERED: set[str] = set()  # the setup steps a preview has offered in this run, so a "Not now" is not asked again


def fix_for(error: str) -> str | None:
    """The setup step (see LOGINS) that fixes a preview that failed with `error`, or None."""
    if error in (webpreviews.GH_MISSING, webpreviews.GH_LOGGED_OUT):
        return "gh"
    return "token" if jira.auth_kind(error) == "token" else None


def offer_fix(screen: curses.window, board: "workboard.Board", tickets: "ticket.Tickets") -> bool:
    """Asks once per run to run the setup step that fixes a failed web preview, such as installing gh for pull
    requests, and runs it on a yes. After it works, the failed previews load again. Returns whether it ran a step."""
    for error in list(tickets.preview_errors.values()):
        kind = fix_for(error)
        if not kind or kind in OFFERED:
            continue
        OFFERED.add(kind)
        if kind == "gh":
            what, action = "Pull request previews need gh", logins.login_entry("gh")["name"][2:]
            question = f"{what}. {'Log in now?' if error == webpreviews.GH_LOGGED_OUT else 'Install it now?'}"
        else:
            question, action = "Confluence previews need a Jira API token. Store one now?", logins.LOGINS["token"][0]
        paint.draw(screen, board, flush=False)
        if popups.pick(screen, question, [(action, "yes"), ("Not now", "no")]) != "yes":
            return False
        ok = onboarding.run_login(screen, kind)
        board.msg = "Done" if ok else "The step did not finish"
        if ok:
            tickets.preview_errors.clear()  # load the failed previews again, now that the step worked
        return ok
    return False
