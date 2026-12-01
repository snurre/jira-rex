"""Ticket text: Atlassian Document Format to styled lines, links and ticket keys."""

import re
import time
from dataclasses import dataclass, field
from typing import Any

from . import jira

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
    "media" (`children` are "paragraph" blocks, one per line, and "picture" blocks for an image file: `spans` hold its
    caption, `attrs` its "name", "width" and "height" in pixels, and its "attachment" ID once `ticket.link_pictures` found it)."""

    kind: str
    spans: list[Span] = field(default_factory=list)
    children: list["Block"] = field(default_factory=list)
    attrs: dict[str, Any] = field(default_factory=dict)


def media_block(node: dict[str, Any]) -> Block:
    """The block of one media node: a "picture" when it names a file and says how big it is, else a "paragraph"."""
    attrs = node.get("attrs") or {}
    name, width, height = attrs.get("alt"), attrs.get("width"), attrs.get("height")
    if name and isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
        return Block("picture", adf_inline(node), attrs={"name": name, "width": width, "height": height})
    return Block("paragraph", adf_inline(node))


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
        return [Block("media", children=[media_block(child) for child in children])]
    if kind in ADF_BLOCKS:
        return [Block("group", children=parse_blocks(children))]
    return [Block("paragraph", adf_inline(node))]


def plain_lines(blocks: list[Block], gap: bool = True) -> list[str]:
    """The text of `blocks` as lines that are not wrapped, with a blank line between blocks when `gap` is set. Lists,
    quotes, code and tables keep a plain mark, such as "• " or "│ ". For editing a description as plain text."""
    lines: list[str] = []
    for block in blocks:
        part = plain_block(block)
        if part:
            lines += ([""] if lines and gap else []) + part
    return lines


def plain_block(block: Block) -> list[str]:
    """The lines of one block, not wrapped."""
    kind, children = block.kind, block.children
    if kind in ("paragraph", "heading"):
        return [line.replace("\t", "    ").strip(" ") for line in plain(block.spans).split("\n")]
    if kind == "list":
        marks = [f"{block.attrs['start'] + n}." if block.attrs["ordered"] else "•" for n in range(len(children))]
        pad = max((len(m) for m in marks), default=1) + 1
        lines = []
        for mark, item in zip(marks, children, strict=True):
            item_lines = plain_lines(item.children, gap=False) or [""]
            lines += [(mark.ljust(pad) if n == 0 else " " * pad) + line for n, line in enumerate(item_lines)]
        return lines
    if kind in ("item", "group"):
        return plain_lines(children, gap=block.attrs.get("gap", True))
    if kind == "code":
        return ["  " + line for line in plain(block.spans).split("\n")]
    if kind in ("quote", "panel"):
        mark = "│ " if kind == "quote" else "▌ "
        return [mark + line for line in plain_lines(children)]
    if kind == "rule":
        return ["─" * 20]
    if kind == "expand":
        return [f"▸ {block.attrs['title']}", *plain_lines(children)]
    if kind == "table":
        return [" │ ".join(" ".join(plain_lines(cell.children, gap=False)) for cell in row.children) for row in children]
    return [plain(child.spans) for child in children]


def attachment_span(attachment: dict[str, Any]) -> Span:
    """The span of an attachment in the details view. A click opens it in the board's viewer when it can show it, else
    in the browser; the id is kept in the style as file=ID."""
    return (attachment.get("filename", "file"), f"link file={attachment.get('id', '')}")


def file_of(style: str) -> str | None:
    """The attachment id a span links to, or None."""
    return next((name[5:] for name in style.split() if name.startswith("file=")), None)
