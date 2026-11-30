"""Ticket text: Atlassian Document Format to styled lines, links and ticket keys."""

import json
import os
import re
import time
from collections.abc import Iterable, Sequence
from typing import Any

from . import cache, jira, measure

Span = tuple[str, str]  # text and style
Line = list[Span]


def plain_adf(node: dict[str, Any] | None) -> bool:
    """Whether an ADF description is only paragraphs of unformatted text, so editing it as plain text loses nothing."""
    if not isinstance(node, dict):
        return True
    if node.get("type") not in ("doc", "paragraph", "text", "hardBreak") or node.get("marks"):
        return False
    return all(plain_adf(c) for c in node.get("content") or [])


MARK_STYLES = {"strong": "bold", "em": "italic", "code": "code", "underline": "underline", "strike": "dim", "link": "link"}
ADF_BLOCKS = {"doc", "panel", "expand", "nestedExpand", "layoutSection", "layoutColumn", "tableCell", "tableHeader", "blockquote"}


def wrap_spans(spans: Iterable[Span], width: int, first: Sequence[Span] = (), rest: Sequence[Span] = ()) -> list[Line]:
    """Wraps (text, style) spans into lines no wider than `width`, keeping each span's style. Each line is a list of spans.

    The first line starts with the `first` spans, the lines after it with `rest`. Spaces break lines, a "\\n" starts a new
    line, and a word longer than a line is cut.
    """
    lines: list[list[tuple[str, str]]] = []
    line: list[tuple[str, str]] = list(first)
    used, start = sum(measure.text_width(t) for t, _ in first), len(first)
    blank, gap, word = True, None, 0  # `word` counts the spans of the word at the end of the line, which spans can glue onto

    def new_line() -> tuple[list[tuple[str, str]], int]:
        lines.append(line)
        return list(rest), sum(measure.text_width(t) for t, _ in rest)

    for text, style in spans:
        for part in re.split(r"(\n)", text):
            if part == "\n":
                line, used = new_line()
                start, blank, gap, word = len(line), True, None, 0
                continue
            for token in re.findall(r"[ \t]+|[^ \t]+", part):
                if token[0] in " \t":
                    gap = None if blank else (token.replace("\t", "    "), style)
                    continue
                if not blank and used + measure.text_width(token) + measure.text_width(gap[0] if gap else "") > width:
                    # Text glued to the word before it, such as "(" and then code, moves to the next line with that word.
                    carry = line[len(line) - word :] if gap is None and len(line) - word > start else []
                    del line[len(line) - len(carry) :]
                    while line[start:] and line[-1][0].isspace():
                        line.pop()
                    line, used = new_line()
                    start = len(line)
                    line += carry
                    used += sum(measure.text_width(t) for t, _ in carry)
                    blank, gap, word = not carry, None, len(carry)
                if gap:
                    line.append(gap)
                    used += measure.text_width(gap[0])
                    word = 0
                gap = None
                remaining = token
                while blank and measure.text_width(remaining) > max(width - used, 1):
                    piece = measure.clip(remaining, max(width - used, 1)) or remaining[0]
                    line.append((piece, style))
                    line, used = new_line()
                    start, word = len(line), 0
                    remaining = remaining[len(piece) :]
                line.append((remaining, style))
                used += measure.text_width(remaining)
                blank, word = False, word + 1
    lines.append(line)
    return lines


KEY_PATTERN = r"[A-Z][A-Z0-9_]+-\d+"  # a Jira ticket key, such as ABC-123
TICKET_KEY = re.compile(rf"\b{KEY_PATTERN}\b")


def ticket_span(key: str, style: str = "") -> Span:
    """A span of a ticket key that the details view opens when you click it. The key is kept in the style as ticket=KEY."""
    return (key, " ".join(filter(None, [style, "link", f"ticket={key}"])))


def ticket_of(style: str) -> str | None:
    """The ticket key a span links to, or None."""
    return next((name[7:] for name in style.split() if name.startswith("ticket=")), None)


BROWSE_URL = re.compile(rf"https://([^/?#]+)/browse/({KEY_PATTERN})/?(?:[?#].*)?")


def browse_key(url: str) -> str | None:
    """The ticket key of a link to a ticket on the Jira site, such as https://acme.atlassian.net/browse/ABC-1, or None.
    Before the site is known, any atlassian.net site counts."""
    match = BROWSE_URL.fullmatch(url)
    return match.group(2) if match and jira.on_site(match.group(1)) else None


def url_span(text: str, url: str, style: str = "") -> Span:
    """A span that opens `url` in the browser when you click it in the details view. The URL is kept as url=URL. A link
    to a ticket on the Jira site is a ticket span instead, so it opens in the details view and has a preview."""
    key = browse_key(url)
    if key:
        return (text, " ".join(filter(None, [style, "link", f"ticket={key}"])))
    return (text, " ".join(filter(None, [style, "link", f"url={url}"])))


def link_of(style: str) -> str | None:
    """Where a span links to: a ticket key, "url:<address>" for a web link, "file:<id>" for an attachment, or None."""
    url = next((name[4:] for name in style.split() if name.startswith("url=")), None)
    attachment = next((name[5:] for name in style.split() if name.startswith("file=")), None)
    return f"url:{url}" if url else f"file:{attachment}" if attachment else ticket_of(style)


PR_COLORS = {"OPEN": "blue", "MERGED": "green", "DECLINED": "red", "DRAFT": ""}
LOZENGE_COLORS = {"neutral": "", "purple": "magenta", "blue": "blue", "red": "red", "yellow": "yellow", "green": "green"}
PANEL_COLORS = {"info": "blue", "note": "magenta", "success": "green", "tip": "green", "warning": "yellow", "error": "red"}
NBSP = "\xa0"  # a space that does not break a line, so a lozenge stays in one piece


def lozenge(text: str, color: str = "") -> Span:
    """A span that draws `text` in capitals on a coloured background, like Jira's status lozenges."""
    return (NBSP + text.upper().replace(" ", NBSP) + NBSP, f"lozenge {color}".strip())


LINKABLE = re.compile(r"https?://[^\s<>\"'\[\]]+|" + TICKET_KEY.pattern)
PROJECT_KEYS: frozenset[str] = frozenset()  # every Jira project you can see; empty until load_project_keys() knows them
PROJECTS_TTL = 86400  # seconds the saved project list counts as fresh


def load_project_keys(now: float | None = None) -> None:
    """Sets PROJECT_KEYS from projects.json in the cache and, when that is a day old or missing, from `acli jira project
    list`. Runs in the background. PROJECT_KEYS is a lookup that only ever gets a new frozenset, so drawing can read it
    at any time."""
    global PROJECT_KEYS
    path = os.path.join(cache.cache_dir(), "projects.json")
    now = time.time() if now is None else now
    try:
        with open(path) as f:
            saved = json.load(f)
        PROJECT_KEYS = frozenset(saved["keys"])
        if now - saved["fetched"] < PROJECTS_TTL:
            return
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        data = json.loads(jira.acli("jira", "project", "list", "--paginate", "--json"))
    except (RuntimeError, ValueError):
        return
    keys = sorted({p["key"] for p in data if isinstance(p, dict) and isinstance(p.get("key"), str)} if isinstance(data, list) else set())
    if not keys:
        return
    PROJECT_KEYS = frozenset(keys)
    try:
        cache.private_dir(os.path.dirname(path))
        with open(path + ".tmp", "w") as f:
            json.dump({"keys": keys, "fetched": now}, f)
        os.replace(path + ".tmp", path)
    except OSError:
        pass


def linked_spans(text: str, style: str = "") -> list[Span]:
    """`text` as spans of `style`, with every ticket key and web address in it as a link. A ticket key links only when
    its project is one of PROJECT_KEYS, so text such as UTF-8 stays text; before the projects are known, every key links.
    A web address loses trailing punctuation such as "." or ")", which usually ends the sentence around it."""
    spans, at = [], 0
    for match in LINKABLE.finditer(text):
        found = match.group()
        if found.startswith("http"):
            found = found.rstrip(".,;:!?)")
        elif PROJECT_KEYS and found.rsplit("-", 1)[0] not in PROJECT_KEYS:
            continue
        spans += [(text[at : match.start()], style)] if match.start() > at else []
        spans.append(url_span(found, found, style) if found.startswith("http") else ticket_span(found, style))
        at = match.start() + len(found)
    return spans + ([(text[at:], style)] if at < len(text) or not spans else [])


def adf_inline(node: dict[str, Any] | str, style: str = "") -> list[Span]:
    """The inline content of an Atlassian Document Format node as (text, style) spans. A hard break is a "\\n" span.
    Ticket keys and links to tickets become spans that the details view can open."""
    if isinstance(node, str):
        return linked_spans(node, style)
    kind, attrs = node.get("type"), node.get("attrs") or {}
    if kind == "text":
        marks = [MARK_STYLES[m.get("type")] for m in node.get("marks") or [] if m.get("type") in MARK_STYLES]
        href = next(((m.get("attrs") or {}).get("href") for m in node.get("marks") or [] if m.get("type") == "link"), None)
        styled = " ".join(filter(None, [style, *(m for m in marks if m != "link")]))
        return [url_span(node.get("text", ""), href, styled)] if href else linked_spans(node.get("text", ""), styled)
    if kind == "hardBreak":
        return [("\n", "")]
    if kind == "mention":
        return [(attrs.get("text") or "@someone", "mention")]
    if kind == "emoji":
        return [(attrs.get("text") or attrs.get("shortName", ""), style)]
    if kind == "status":
        return [lozenge(attrs.get("text", ""), LOZENGE_COLORS.get(attrs.get("color"), ""))]
    if kind in ("inlineCard", "blockCard", "embedCard"):
        url = attrs.get("url", "")
        browse = re.search(r"/browse/([A-Z][A-Z0-9_]+-\d+)", url)
        return [ticket_span(browse.group(1)) if browse else url_span(url, url)]
    if kind == "date":
        return [(time.strftime("%Y-%m-%d", time.gmtime(int(attrs.get("timestamp", 0)) / 1000)), "bold")]
    if kind == "media":
        return [(f"[{attrs.get('alt') or 'attachment'}]", "dim")]
    return [span for child in node.get("content") or [] for span in adf_inline(child, style)]


def prefixed(lines: list[Line], first: Sequence[Span], rest: Sequence[Span]) -> list[Line]:
    """`lines` with the `first` spans before the first line and the `rest` spans before every other line."""
    return [[*(first if n == 0 else rest), *line] for n, line in enumerate(lines)]


def plain(line: Line) -> str:
    """The text of a line of spans."""
    return "".join(text for text, _ in line)


def adf_blocks(children: list[dict[str, Any]], width: int, gap: bool = True) -> list[Line]:
    """The lines of several ADF blocks, with a blank line between them when `gap` is set."""
    lines = []
    for child in children:
        block = adf_lines(child, width)
        if block:
            lines += ([[]] if lines and gap else []) + block
    return lines


def adf_lines(node: dict[str, Any] | str | None, width: int) -> list[Line]:
    """The lines of an Atlassian Document Format node, the format of descriptions and comments, wrapped to `width`.

    Each line is a list of (text, style) spans. Marks, mentions, links, status lozenges, lists, quotes, panels, code and
    tables keep their look. A plain string is wrapped as it is.
    """
    if not node:
        return []
    if isinstance(node, str):
        return wrap_spans(linked_spans(node), width)
    kind, attrs, children = node.get("type"), node.get("attrs") or {}, node.get("content") or []
    if kind == "paragraph":
        return wrap_spans(adf_inline(node), width) if children else []
    if kind == "heading":
        return wrap_spans(adf_inline(node, "heading"), width)
    if kind in ("bulletList", "orderedList"):
        start = attrs.get("order", 1)
        marks = [f"{start + n}." if kind == "orderedList" else "•" for n in range(len(children))]
        pad = max((len(m) for m in marks), default=1) + 1
        lines = []
        for mark, child in zip(marks, children, strict=True):
            lines += prefixed(adf_lines(child, width - pad) or [[]], [(mark.ljust(pad), "cyan")], [(" " * pad, "")])
        return lines
    if kind == "listItem":
        return adf_blocks(children, width, gap=False)
    if kind == "codeBlock":
        source, room = plain(adf_inline(node)), max(width - 2, 1)
        chunks = [part[i : i + room] for part in source.split("\n") for i in range(0, max(len(part), 1), room)]
        return [[("  ", ""), *linked_spans(chunk, "code")] for chunk in chunks]
    if kind == "blockquote":
        return prefixed(adf_blocks(children, width - 2), [("│ ", "dim")], [("│ ", "dim")])
    if kind == "panel":
        bar = ("▌ ", PANEL_COLORS.get(attrs.get("panelType"), "blue"))
        return prefixed(adf_blocks(children, width - 2), [bar], [bar])
    if kind == "rule":
        return [[("─" * width, "dim")]]
    if kind in ("expand", "nestedExpand"):
        return [[("▸ ", "dim"), (attrs.get("title") or "Details", "bold")], *adf_blocks(children, width)]
    if kind == "table":
        return adf_table(children, width)
    if kind in ("mediaSingle", "mediaGroup"):
        return [adf_inline(child) for child in children]
    if kind in ADF_BLOCKS:
        return adf_blocks(children, width)
    return wrap_spans(adf_inline(node), width)


def cell_spans(cell: dict[str, Any]) -> list[Span]:
    """The content of a table cell as one line of spans, with its links, and each run of spaces or lines as one space."""
    spans = []
    for line in adf_lines(cell, 10**6):
        if spans and line:
            spans.append((" ", ""))
        spans += [(re.sub(r"\s+", " ", text), style) for text, style in line if text]
    if spans:
        spans[0] = (spans[0][0].lstrip(), spans[0][1])
        spans[-1] = (spans[-1][0].rstrip(), spans[-1][1])
    return [span for span in spans if span[0]]


def fit_spans(spans: list[Span], size: int) -> list[Span]:
    """Spans cut to `size` screen cells and padded with spaces to fill them."""
    out, used = [], 0
    for text, style in spans:
        shown = measure.clip(text, size - used)
        if shown:
            out.append((shown, style))
            used += measure.text_width(shown)
    return out + ([(" " * (size - used), "")] if used < size else [])


def adf_table(rows: list[dict[str, Any]], width: int) -> list[Line]:
    """An ADF table as lines: cells in columns, a bold header row with a rule below it. Cells that do not fit are cut.
    Links in cells stay links."""
    table = [[(cell_spans(cell), cell.get("type") == "tableHeader") for cell in row.get("content") or []] for row in rows]
    columns = max((len(row) for row in table), default=0)
    if not columns:
        return []
    widths = [max((measure.text_width(plain(row[i][0])) for row in table if i < len(row)), default=0) for i in range(columns)]
    room = width - 3 * (columns - 1)
    while sum(widths) > room and max(widths) > 4:
        widths[widths.index(max(widths))] -= 1
    lines: list[Line] = []
    for n, row in enumerate(table):
        line: Line = []
        for i, size in enumerate(widths):
            spans, header = row[i] if i < len(row) else ([], False)
            spans = [(text, f"bold {style}".strip()) for text, style in spans] if header else spans
            line += ([(" │ ", "dim")] if i else []) + fit_spans(spans, size)
        lines.append(line)
        if n == 0 and any(header for _, header in row):
            lines.append([("─┼─".join("─" * size for size in widths), "dim")])
    return lines
