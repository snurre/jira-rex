"""Ticket text: Atlassian Document Format to styled lines, links and ticket keys."""

import re
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import jira, measure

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


@dataclass
class Block:
    """A block of ticket text, before it is wrapped to a width: what a frontend lays out its own way.

    `kind` is "paragraph" or "heading" (`spans`; a heading has `attrs["level"]`), "code" (`spans` hold the source),
    "list" (`children` are "item" blocks; `attrs` has "ordered" and "start"), "item" and "group" (`children`; a "group" with
    `attrs["gap"]` False is a list item's content), "quote", "panel" (`attrs["panel_type"]`), "rule", "expand"
    (`attrs["title"]`), "table" (`children` are "row" blocks of "cell" blocks; a header cell has `attrs["header"]`) and
    "media" (`children` are "paragraph" blocks, one per line)."""

    kind: str
    spans: list[Span] = field(default_factory=list)
    children: list["Block"] = field(default_factory=list)
    attrs: dict[str, Any] = field(default_factory=dict)


def parse_blocks(children: list[dict[str, Any]]) -> list[Block]:
    """The blocks of several ADF nodes, in order."""
    return [block for child in children for block in parse(child)]


def parse(node: dict[str, Any] | str | None) -> list[Block]:
    """The blocks of an Atlassian Document Format node, the format of descriptions and comments, or of a plain string. The
    text is not wrapped: each block holds (text, style) spans, and the blocks nest as the document does. A node with no
    content gives no block."""
    if not node:
        return []
    if isinstance(node, str):
        return [Block("paragraph", linked_spans(node))]
    kind, attrs, children = node.get("type"), node.get("attrs") or {}, node.get("content") or []
    if kind == "paragraph":
        return [Block("paragraph", adf_inline(node))] if children else []
    if kind == "heading":
        return [Block("heading", adf_inline(node, "heading"), attrs={"level": attrs.get("level", 1)})]
    if kind in ("bulletList", "orderedList"):
        items = [
            Block("item", children=parse_blocks(child.get("content") or []) if child.get("type") == "listItem" else parse(child))
            for child in children
        ]
        return [Block("list", children=items, attrs={"ordered": kind == "orderedList", "start": attrs.get("order", 1)})]
    if kind == "listItem":
        return [Block("group", children=parse_blocks(children), attrs={"gap": False})]
    if kind == "codeBlock":
        return [Block("code", adf_inline(node))]
    if kind == "blockquote":
        return [Block("quote", children=parse_blocks(children))]
    if kind == "panel":
        return [Block("panel", children=parse_blocks(children), attrs={"panel_type": attrs.get("panelType")})]
    if kind == "rule":
        return [Block("rule")]
    if kind in ("expand", "nestedExpand"):
        return [Block("expand", children=parse_blocks(children), attrs={"title": attrs.get("title") or "Details"})]
    if kind == "table":
        rows = [
            Block(
                "row",
                children=[
                    Block("cell", children=parse_blocks(cell.get("content") or []), attrs={"header": cell.get("type") == "tableHeader"})
                    for cell in row.get("content") or []
                ],
            )
            for row in children
        ]
        return [Block("table", children=rows)]
    if kind in ("mediaSingle", "mediaGroup"):
        return [Block("media", children=[Block("paragraph", adf_inline(child)) for child in children])]
    if kind in ADF_BLOCKS:
        return [Block("group", children=parse_blocks(children))]
    return [Block("paragraph", adf_inline(node))]


def layout(blocks: list[Block], width: int, gap: bool = True) -> list[Line]:
    """The lines of `blocks` wrapped to `width`, with a blank line between them when `gap` is set. Lists, quotes, panels,
    code and tables keep their look."""
    lines: list[Line] = []
    for block in blocks:
        part = layout_block(block, width)
        if part:
            lines += ([[]] if lines and gap else []) + part
    return lines


def layout_block(block: Block, width: int) -> list[Line]:
    """The lines of one block wrapped to `width`."""
    kind, children = block.kind, block.children
    if kind in ("paragraph", "heading"):
        return wrap_spans(block.spans, width)
    if kind == "list":
        start = block.attrs["start"]
        marks = [f"{start + n}." if block.attrs["ordered"] else "•" for n in range(len(children))]
        pad = max((len(m) for m in marks), default=1) + 1
        lines: list[Line] = []
        for mark, item in zip(marks, children, strict=True):
            lines += prefixed(layout(item.children, width - pad, gap=False) or [[]], [(mark.ljust(pad), "cyan")], [(" " * pad, "")])
        return lines
    if kind in ("item", "group"):
        return layout(children, width, gap=block.attrs.get("gap", True))
    if kind == "code":
        source, room = plain(block.spans), max(width - 2, 1)
        chunks = [part[i : i + room] for part in source.split("\n") for i in range(0, max(len(part), 1), room)]
        return [[("  ", ""), *linked_spans(chunk, "code")] for chunk in chunks]
    if kind == "quote":
        return prefixed(layout(children, width - 2), [("│ ", "dim")], [("│ ", "dim")])
    if kind == "panel":
        bar = ("▌ ", PANEL_COLORS.get(block.attrs["panel_type"], "blue"))
        return prefixed(layout(children, width - 2), [bar], [bar])
    if kind == "rule":
        return [[("─" * width, "dim")]]
    if kind == "expand":
        return [[("▸ ", "dim"), (block.attrs["title"], "bold")], *layout(children, width)]
    if kind == "table":
        return layout_table(children, width)
    return [child.spans for child in children]


def adf_lines(node: dict[str, Any] | str | None, width: int) -> list[Line]:
    """The lines of an Atlassian Document Format node, the format of descriptions and comments, wrapped to `width`.

    Each line is a list of (text, style) spans. Marks, mentions, links, status lozenges, lists, quotes, panels, code and
    tables keep their look. A plain string is wrapped as it is.
    """
    return layout(parse(node), width)


def cell_spans(cell: Block) -> list[Span]:
    """The content of a table cell as one line of spans, with its links, and each run of spaces or lines as one space."""
    spans = []
    for line in layout(cell.children, 10**6):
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


def layout_table(rows: list[Block], width: int) -> list[Line]:
    """An ADF table as lines: cells in columns, a bold header row with a rule below it. Cells that do not fit are cut.
    Links in cells stay links."""
    table = [[(cell_spans(cell), cell.attrs["header"]) for cell in row.children] for row in rows]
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
