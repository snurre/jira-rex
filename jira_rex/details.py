"""The ticket details view."""

import concurrent.futures
import curses
import time
from typing import TYPE_CHECKING, Any

from . import actions, adf, attachments, cache, conf, jira, mainloop, measure, paint, popups, previews

if TYPE_CHECKING:
    from . import workboard

Selection = tuple[tuple[int, int], tuple[int, int]]  # two (line, column) points

DETAIL_KEYS = [
    ("", "Navigation"),
    ("j k  ↑ ↓", "scroll a line"),
    ("space  PgDn PgUp", "scroll a page; space at the end closes"),
    ("Tab / S-Tab", "select the next / previous link"),
    ("enter", "open the selected link, else the browser"),
    ("click", "open a link: a ticket here, others in the browser"),
    ("click a file", "view an image or Markdown attachment here"),
    ("drag", "copy the text you drag over"),
    ("rest on a link", "preview a ticket, Confluence page or pull request"),
    ("[ / ]", "back / forward through the tickets opened"),
    ("y / u", "copy menu / copy the URL"),
    ("o", "open in the browser"),
    ("i", "start a coding agent on the ticket"),
    ("q v Esc", "close"),
    ("", ""),
    ("", "Actions on this ticket"),
    ("H L  S-← →", "move to the previous / next status"),
    ("M", "move to any status"),
    ("A", "assign, or unassign"),
    ("P", "set the priority"),
    ("!", "flag as an impediment / remove the flag"),
    ("C", "comment"),
    ("E / D", "edit the summary / the description"),
    ("T", "add or remove a label"),
    ("S", "move to a sprint or the backlog"),
    ("W", "watch / stop watching"),
    ("X", "link to another ticket"),
    ("N", "new subtask"),
    ("U", "undo the last move or assignment"),
]


def section(title: str, width: int) -> list["adf.Line"]:
    """A blank line, then a heading with a rule that fills the rest of the line."""
    return [[], [(title + " ", "heading"), ("─" * max(width - len(title) - 1, 0), "dim")]]


def trimmed(lines: list["adf.Line"]) -> list["adf.Line"]:
    """`lines` without blank lines at the start and the end."""
    while lines and not adf.plain(lines[0]).strip():
        lines = lines[1:]
    while lines and not adf.plain(lines[-1]).strip():
        lines = lines[:-1]
    return lines


def detail_lines(issue: dict[str, Any], width: int) -> list["adf.Line"]:
    """The lines of the details view for an issue from jira.load_issue (the REST or the `acli jira workitem view` form).
    Each line is a list of (text, style) spans."""
    f = issue.get("fields") or {}
    name = lambda value: (value or {}).get("displayName") or (value or {}).get("name") or ""  # noqa: E731
    kind = name(f.get("issuetype"))
    glyph, type_color = paint.TYPES.get(kind, ("•", 0))
    if conf.ICONS == "ascii":
        glyph = kind[:1].upper() or "•"
    head = [(glyph, f"bold {paint.COLOR_NAMES[type_color]}".strip()), (" ", ""), (issue.get("key", ""), "bold"), (f"  {kind}  ", "dim")]
    head.append(paint.status_lozenge(f.get("status")))
    priority = name(f.get("priority"))
    if priority:
        symbol, prio_color = paint.PRIORITIES.get(priority, ("", 0))
        head += [("  ", ""), (f"{symbol} {priority}".strip(), paint.COLOR_NAMES[prio_color])]
    if issue.get("flagged"):
        head += [("  ", ""), (f"{paint.FLAG} Flagged", "bold red")]
    lines = [head, [], *adf.wrap_spans(adf.linked_spans(f.get("summary") or "", "bold"), width), []]

    parent = f.get("parent") or {}
    facts = [
        ("Assignee", [(name(f.get("assignee")), "bold")] if f.get("assignee") else [("Unassigned", "dim")]),
        ("Reporter", [(name(f.get("reporter")), "")] if f.get("reporter") else []),
        ("Labels", [span for label in f.get("labels") or [] for span in ((label, paint.label_style(label)), ("  ", ""))][:-1]),
        (
            "Parent",
            [adf.ticket_span(parent.get("key", ""), "bold"), ("  ", ""), ((parent.get("fields") or {}).get("summary", ""), "")]
            if parent
            else [],
        ),
        (
            "Created",
            [((f.get("created") or "")[:10], ""), ("   updated ", "dim"), ((f.get("updated") or "")[:10], "")] if f.get("created") else [],
        ),
    ]
    for label, value in facts:
        if value:
            lines += adf.wrap_spans(value, width, [(label.ljust(10), "dim")], [(" " * 10, "")])

    lines += section("Description", width)
    lines += trimmed(adf.adf_lines(f.get("description"), width)) or [[("No description.", "dim")]]

    subtasks = f.get("subtasks") or []
    if subtasks:
        lines += section(f"Subtasks ({len(subtasks)})", width)
        for task in subtasks:
            tf = task.get("fields") or {}
            category = ((tf.get("status") or {}).get("statusCategory") or {}).get("key", "new")
            icon, color = paint.STATUS_ICONS.get(category, paint.STATUS_ICONS["new"])
            spans = [
                adf.ticket_span(task.get("key", ""), "bold"),
                ("  ", ""),
                (tf.get("summary", ""), "dim" if category == "done" else ""),
                ("  ", ""),
            ]
            lines += adf.wrap_spans([*spans, paint.status_lozenge(tf.get("status"))], width, [(icon + " ", color)], [("  ", "")])

    links = f.get("issuelinks") or []
    if links:
        lines += section("Links", width)
        for link in links:
            outward = "outwardIssue" in link
            other = link.get("outwardIssue" if outward else "inwardIssue") or {}
            of = other.get("fields") or {}
            verb = (link.get("type") or {}).get("outward" if outward else "inward", "relates to")
            spans = [
                (verb, "dim"),
                (" ", ""),
                adf.ticket_span(other.get("key", ""), "bold"),
                ("  ", ""),
                (of.get("summary", ""), ""),
                ("  ", ""),
            ]
            lines += adf.wrap_spans(
                [*spans, paint.status_lozenge(of.get("status"))] if of.get("status") else spans, width, rest=[("  ", "")]
            )

    web_links = issue.get("remotelinks") or []
    if web_links:
        lines += section(f"Web links ({len(web_links)})", width)
        for web in web_links:
            lines += adf.wrap_spans([adf.url_span(web["title"], web["url"])], width, rest=[("  ", "")])

    development = issue.get("development") or {}
    if development.get("pulls") or development.get("branches"):
        lines += section("Development", width)
        for pr in development.get("pulls") or []:
            status = (pr.get("status") or "").upper()
            spans = [
                paint.lozenge(status.lower(), adf.PR_COLORS.get(status, "")),
                (" ", ""),
                adf.url_span(pr.get("id", "PR"), pr.get("url", ""), "bold"),
            ]
            spans += [("  ", ""), (pr.get("name", ""), ""), ("  ", ""), (pr.get("repositoryName", ""), "dim")]
            lines += adf.wrap_spans(spans, width, rest=[("  ", "")])
        for branch in development.get("branches") or []:
            spans = [("branch ", "dim"), adf.url_span(branch.get("name", ""), branch.get("url", ""), "code"), ("  ", "")]
            lines += adf.wrap_spans([*spans, ((branch.get("repository") or {}).get("name", ""), "dim")], width, rest=[("  ", "")])

    attached = f.get("attachment") or []
    if attached:
        lines += section(f"Attachments ({len(attached)})", width)
        for a in attached:
            spans = [attachments.attachment_span(a), ("  ", ""), (measure.size_text(a.get("size") or 0), "dim")]
            spans += [("  ", ""), (f"{name(a.get('author'))} · {(a.get('created') or '')[:10]}", "dim")]
            lines += adf.wrap_spans(spans, width, rest=[("  ", "")])

    comment = f.get("comment") or {}
    comments = comment.get("comments") or []
    total = comment.get("total", len(comments))
    lines += section(f"Comments ({total})", width)
    if not comments:
        lines.append([("No comments.", "dim")])
    for n, card in enumerate(comments):
        lines += [[]] if n else []
        lines.append([(name(card.get("author")), "bold"), ("  ", ""), ((card.get("created") or "")[:10], "dim")])
        lines += adf.prefixed(trimmed(adf.adf_lines(card.get("body"), width - 2)) or [[]], [("│ ", "dim")], [("│ ", "dim")])
    if total > len(comments):
        lines += [[], [(f"{total - len(comments)} older comments are only in the browser", "dim")]]
    return lines


def card_for(board: "workboard.Board", key: str, issue: dict[str, Any] | None) -> conf.Card:
    """The card of ticket `key` for the keys of the details view: the board's own card when the board shows the ticket,
    so a change shows on the board too, else a card made from the loaded issue."""
    return next((c for c in board.cards if c["key"] == key), None) or jira.to_card(
        {"key": key, "flagged": (issue or {}).get("flagged"), "fields": (issue or {}).get("fields") or {}}
    )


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


class Tickets:
    """The tickets of one details popup. A ticket shows at once from the cache when it was opened before, and loads in
    the background once per popup to bring it up to date. Results arrive in `arrived`, which `apply` takes in the main
    loop, so the popup never waits for Jira."""

    def __init__(self, email: str) -> None:
        self.email = email
        self.issues = {}  # key: issue
        self.fetched = {}  # key: when the issue on show was fetched
        self.errors = {}  # key: why the last load failed
        self.loading = set()
        self.loaded = set()  # loaded during this popup, so not loaded again
        self.arrived = {}
        self.links_loading = set()  # tickets whose web links are still loading; the ticket itself shows before they arrive
        self.links_arrived = {}  # key: its web links, or None when they could not load
        self.previews = {}  # url: the data of its web preview (see load_preview); the saved copy shows until the load ends
        self.previews_loaded = set()  # loaded during this popup, so not loaded again
        self.preview_errors = {}
        self.preview_loading = set()
        self.previews_arrived = {}

    def open_preview(self, url: str) -> None:
        """Shows the saved web preview of `url` at once, and loads it in the background, once per popup."""
        if url not in self.previews:
            saved = cache.read_preview(url)
            if saved:
                self.previews[url] = saved
        if url in self.previews_loaded or url in self.preview_loading or url in self.preview_errors:
            return
        self.preview_loading.add(url)

        def work() -> None:
            try:
                preview = previews.load_preview(self.email or jira.my_email(), url)
                cache.write_preview(url, preview)
                self.previews_arrived[url] = ("ok", preview)
            except Exception as e:
                self.previews_arrived[url] = ("err", str(e))

        conf.background(work)

    def open(self, key: str) -> None:
        """Shows `key` from the cache if it is there, and loads it in the background unless this popup did already."""
        if key not in self.issues:
            saved = cache.read_ticket(key)
            if saved:
                self.issues[key], self.fetched[key] = saved
        if key not in self.loading and key not in self.loaded:
            self.loading.add(key)
            self.links_loading.add(key)
            self.errors.pop(key, None)

            saved_id = str((self.issues.get(key) or {}).get("id") or "")

            def work() -> None:
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    remote = pool.submit(jira.fetch_remote_links, self.email or jira.my_email(), key)  # needs only the key
                    try:
                        issue = jira.load_issue(key, self.email, saved_id)
                    except Exception as e:
                        self.arrived[key] = ("err", str(e))
                        self.links_arrived[key] = None
                        return
                    cache.write_ticket(key, issue)  # here, not in apply: a popup closed before the load ends still caches it
                    self.arrived[key] = ("ok", issue)
                    try:
                        links = remote.result()
                    except Exception:  # no API token, or Jira refused: the ticket stays as it is
                        self.links_arrived[key] = None
                        return
                cache.write_ticket(key, {**issue, "remotelinks": links})
                self.links_arrived[key] = links

            conf.background(work)

    def reload(self, key: str) -> None:
        """Loads `key` again, for example after a subtask was added to it."""
        self.loaded.discard(key)
        self.open(key)

    def apply(self) -> list[str]:
        """Takes the loads that finished. Returns the ticket keys that failed."""
        for url in list(self.previews_arrived):
            kind, value = self.previews_arrived.pop(url)
            self.preview_loading.discard(url)
            if kind == "ok":
                self.previews[url] = value
                self.previews_loaded.add(url)
            elif url in self.previews:  # the saved copy stays on show
                self.previews_loaded.add(url)
            else:
                self.preview_errors[url] = value
        failed = []
        for key in list(self.arrived):
            kind, value = self.arrived.pop(key)
            self.loading.discard(key)
            self.loaded.add(key)
            if kind == "ok":
                saved_links = (self.issues.get(key) or {}).get("remotelinks")  # kept until the new ones arrive
                self.issues[key] = value if saved_links is None else {**value, "remotelinks": saved_links}
                self.fetched[key] = time.time()
            else:
                self.errors[key] = value
                failed.append(key)
        for key in list(self.links_arrived):
            links = self.links_arrived.pop(key)
            self.links_loading.discard(key)
            if links is not None and key in self.issues:
                self.issues[key] = {**self.issues[key], "remotelinks": links}
        return failed

    def status(self, key: str) -> str:
        """The bottom line's note about `key`: how old the copy on show is while it refreshes, or why it failed."""
        if key in self.errors:
            return f"refresh failed: {self.errors[key]}" if key in self.issues else ""
        if key in self.loading and key in self.issues:
            return f"saved {measure.age(time.time() - self.fetched[key])} ago · refreshing…"
        return ""


def waiting_lines(tickets: Tickets, key: str, now: float) -> list["adf.Line"]:
    """The lines the details view shows before a ticket has loaded: a spinner, or the reason it failed."""
    if key in tickets.errors:
        return [
            [(f"Could not load {key}", "bold red")],
            [],
            *adf.wrap_spans([(tickets.errors[key], "")], 80),
            [],
            [("[ goes back · q closes", "dim")],
        ]
    return [[(paint.spinner(now), "bold")]]


def details_tip(board: "workboard.Board", tickets: Tickets, hover: tuple[str, int, int, float], h: int, w: int) -> curses.window:
    """The preview window of the link under the mouse in the details view, for `hover` as (link, x, y, since). A ticket
    link previews the ticket; a web link previews its Confluence page or pull request. The data loads in the background
    (through `tickets`), and the window shows a spinner or the error until it has."""
    link, x, y, _ = hover
    if link.startswith("url:"):
        url = link[4:]
        tickets.open_preview(url)
        pull = previews.preview_kind(url) == "pull"
        failed = tickets.preview_errors.get(url)
        note = f"could not load: {failed}" if failed else paint.spinner(time.monotonic())
        rows = (previews.pull_preview_lines if pull else previews.page_preview_lines)(
            tickets.previews.get(url), popups.preview_width(w), note
        )
        return popups.preview_window("GitHub" if pull else "Confluence", rows, x, y, h, w)
    tickets.open(link)  # shows the saved copy at once and brings it up to date, so a click opens it at once
    note = f"could not load: {tickets.errors[link]}" if link in tickets.errors else paint.spinner(time.monotonic())
    return popups.preview_window(
        link, previews.preview_lines(previews.preview_card(board, tickets, link), popups.preview_width(w), note), x, y, h, w
    )


def show_details(screen: curses.window, board: "workboard.Board", ticket_key: str) -> None:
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
    """
    tickets = Tickets(board.me)
    tickets.open(ticket_key)
    history, at, tops, focus, note = [ticket_key], 0, {}, None, ""
    anchor, selection = None, None  # where a drag started, and the (start, end) points it covers
    pressed_link = None  # the link under the mouse when the button went down
    hover = None  # (ticket key, x, y, since when) of the ticket link under the mouse
    waiting = set()  # tickets to load again once Jira finished moving or assigning them
    # The lines of the ticket on show, as (issue, width, lines). Tickets.apply puts a new dict in place of a ticket that
    # changed, so the lines are rendered again only then, not on every mouse move.
    rendered: tuple[dict[str, Any] | None, int, list[adf.Line]] = (None, 0, [])
    while True:
        if board.apply_finished():
            for done in [key for key in waiting if key not in board.busy]:
                waiting.discard(done)
                tickets.reload(done)
        failed_previews = len(tickets.preview_errors)
        for key in tickets.apply():
            # A ticket that was clicked and could not load at all: go back to where the click came from.
            if key == history[at] and key not in tickets.issues and at:
                del history[at]
                at, note = at - 1, f"{key} failed: {tickets.errors[key]}"
        if len(tickets.preview_errors) > failed_previews:  # a preview just failed: offer the step that fixes it
            previews.offer_fix(screen, board, tickets)
        key = history[at]
        h, w = screen.getmaxyx()
        ph, pw = max(h - 2, 5), max(min(w - 2, 100), 20)
        y0, x0 = (h - ph) // 2, (w - pw) // 2
        issue = tickets.issues.get(key)
        if issue and (rendered[0] is not issue or rendered[1] != pw - 4):
            rendered = (issue, pw - 4, detail_lines(issue, pw - 4))
        lines = rendered[2] if issue else waiting_lines(tickets, key, time.monotonic())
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
        paint.draw(screen, board, flush=False)
        win = popups.popup(h, w, ph, pw, y0, x0)
        win.box()
        position = f" {at + 1}/{len(history)}" if len(history) > 1 else ""
        busy = f" {paint.spinner(time.monotonic())}" if (key in tickets.loading or key in tickets.links_loading) and issue else ""
        paint.put(win, 0, 2, popups.frame_title(f"{key}{position}{busy}", pw), curses.A_BOLD)
        selected = links[focus] if focus is not None else None
        hits = []
        for n, index in enumerate(rows):
            line = lines[index]
            if top and index == pin - 1:  # the blank line under the pinned title becomes a rule while the rest is scrolled
                paint.put(win, 1 + n, 2, "─" * (pw - 4), curses.A_DIM)
            x = 2
            for text, style in line:
                focused = selected is not None and selected[0] == index and selected[1] == x - 2
                paint.put(win, 1 + n, x, text, paint.style_attr(style) | (curses.A_REVERSE if focused else 0))
                if adf.link_of(style):
                    hits.append((y0 + 1 + n, x0 + x, x0 + x + measure.text_width(text), adf.link_of(style)))
                x += measure.text_width(text)
            span = selection_span(lines, selection, index)
            if span:
                text = adf.plain(line)
                paint.put(win, 1 + n, 2 + measure.text_width(text[: span[0]]), text[span[0] : span[1]], curses.A_REVERSE)
        more = f" {pin + top + 1 if top else 1}-{rows[-1] + 1} of {len(lines)} " if len(lines) > page else ""
        nav = ("[ back" if at else "", "] forward" if at < len(history) - 1 else "", "tab links", "? keys", "q close")
        hint = note or tickets.status(key) or "click a link to open it, drag to copy text"
        paint.put(win, ph - 1, 2, f" {hint} · {' · '.join(x for x in nav if x)} {more}"[: pw - 4], curses.A_DIM)
        windows = [win]
        resting = hover is not None and time.monotonic() - hover[3] >= conf.HOVER_DELAY
        if hover is not None and resting:
            windows.append(details_tip(board, tickets, hover, h, w))
        paint.show(*windows)
        if hover is not None and not resting:  # wake up when the preview is due
            screen.timeout(max(1, min(conf.POLL_MS, int((conf.HOVER_DELAY - (time.monotonic() - hover[3])) * 1000) + 1)))
        else:
            loading = tickets.loading or tickets.links_loading or tickets.preview_loading
            screen.timeout(conf.POLL_MS if loading or board.busy else popups.IDLE_MS)
        keypress = screen.getch()
        if keypress == -1:
            popups.idle_work(board)  # the board goes on refreshing and reporting to Rex behind the details view
            continue
        note, target = "", None
        if keypress != 27:
            anchor, selection, hover = None, None, None
        if keypress in (ord("q"), ord("v")) or (keypress == ord(" ") and top + page >= len(lines)):
            break
        if keypress in (ord(" "), curses.KEY_NPAGE):
            tops[key], focus = top + page - pin, None
        elif keypress == curses.KEY_PPAGE:
            tops[key], focus = top - page + pin, None
        elif keypress in (ord("j"), curses.KEY_DOWN):
            tops[key], focus = top + 1, None
        elif keypress in (ord("k"), curses.KEY_UP):
            tops[key], focus = top - 1, None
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
            actions.open_url(board, f"{jira.site()}/browse/{key}")
        elif keypress == ord("?"):
            popups.show_help(screen, DETAIL_KEYS)
        elif keypress == ord("U"):
            actions.undo(screen, board)
            note = board.msg
            waiting |= set(board.busy)
        elif keypress in mainloop.TICKET_KEYS and not issue:
            note = f"{key} is still loading"
        elif keypress in mainloop.TICKET_KEYS:
            before = board.msg
            mainloop.ticket_action(screen, board, card_for(board, key, issue), [card_for(board, key, issue)], keypress)
            note = board.msg if board.msg != before else ""  # a cancelled action says nothing, not the board's old message
            if keypress in mainloop.CHANGING_KEYS:
                if key in board.busy:
                    waiting.add(key)
                else:
                    tickets.reload(key)
        elif keypress == ord("N"):
            actions.create_ticket(screen, board, parent=key)
            note = board.msg
            tickets.reload(key)
        elif keypress == 27:
            event = popups.read_mouse(screen)
            if event is None:
                break
            kind, mx, my = event
            # The text point under the mouse. A drag past the top or bottom edge scrolls.
            point = (rows[max(0, min(my - y0 - 1, len(rows) - 1))] if rows else 0, max(mx - x0 - 2, 0))
            if kind == "move":
                over = ticket_at(hits, mx, my)
                if over and (over.startswith("file:") or (over.startswith("url:") and not previews.preview_kind(over[4:]))):
                    over = None  # an attachment, or a web link with no kind of preview
                over = over if over != key else None
                if not over:
                    hover = None
                elif not hover or hover[0] != over:
                    hover = (over, mx, my, time.monotonic())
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
            found = attachments.find(issue or {}, target[5:])
            if found:
                attachments.show_attachment(screen, board, found)
                note = board.msg
        elif target and target.startswith("url:"):
            actions.open_url(board, target[4:])
            note = board.msg if board.msg.startswith("Not opened") else note
        elif target and target != key:
            tickets.open(target)
            del history[at + 1 :]
            history.append(target)
            at, focus = at + 1, None
    screen.timeout(-1)
    first = ticket_key
    if first in tickets.errors and first not in tickets.issues:
        board.msg = f"Loading {first} failed: {tickets.errors[first]}"
