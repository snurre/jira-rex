"""A ticket description as Markdown, for editing. Nodes that Markdown cannot show become markers (`<!-- adf:N -->`) that
stand for the original ADF node. Core module: no screen and no Rex."""

import json
import re
import string
from copy import deepcopy
from difflib import SequenceMatcher
from typing import Any

# The marks that have a Markdown form, outermost first, so that the same marks always give the same text.
MARK_ORDER = ("link", "strong", "em", "strike", "code")
MARK_DELIMITERS = {"strong": "**", "em": "*", "strike": "~~"}
ESCAPED = set("\\*_[]<>`~|")
AUTOLINK = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:[^\s<>]*")
LINE_START = re.compile(r"^(?:([#+-])|(\d+)([.)])(?=\s|$))")
BLOCKS_IN_ITEMS = {"paragraph", "bulletList", "orderedList", "codeBlock"}
LISTS = {"bulletList", "orderedList"}
HELD_BY_ITEMS = BLOCKS_IN_ITEMS | {"mediaSingle"}
CELLS = {"tableHeader", "tableCell"}
BLOCK_NAMES = {"heading": "a heading", "rule": "a rule", "table": "a table", "blockquote": "a quote"}
# The attributes of each node type that the Markdown of the node holds. `localId` is not in the lists: it never changes what
# the node says, and an unchanged block keeps it because the original block is reused.
CARRIED_ATTRIBUTES = {
    "heading": {"level"},
    "orderedList": {"order"},
    "codeBlock": {"language"},
    "inlineCard": {"url"},
}
# The attributes that Jira treats as their default when they are missing. An attribute with exactly this value is lost
# without a change, so it does not make a node unsupported. Any other value does.
DEFAULT_ATTRIBUTES: dict[str, dict[str, object]] = {
    "table": {"layout": "default", "isNumberColumnEnabled": False},
    "tableHeader": {"colspan": 1, "rowspan": 1},
    "tableCell": {"colspan": 1, "rowspan": 1},
    "codeBlock": {"wrap": False},
    "hardBreak": {"text": "\n"},
}
PUNCTUATION = frozenset(string.punctuation)
INLINE_NODES = {"text", "hardBreak", "inlineCard", "mention", "emoji", "status", "date", "mediaInline", "inlineExtension"}
MARKER = re.compile(r"<!-- adf:(\d+) -->")
AUTOLINK_TEXT = re.compile(r"<([A-Za-z][A-Za-z0-9+.-]*:[^\s<>]*)>")
FENCE = re.compile(r"(`{3,})([^`]*)")
HEADING = re.compile(r"(#{1,6})(?:[ \t]+(.*))?")
RULE = re.compile(r"([-*_])(?: *\1){2,}")
LIST_ITEM = re.compile(r"([-+*]|\d{1,9}[.)])( +|$)")
TABLE_DELIMITER = re.compile(r"\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?")
MAX_NESTING = 40


def to_markdown(doc: dict[str, Any] | None) -> tuple[str, list[dict[str, Any]]]:
    """The Markdown of an ADF description and the original nodes that its markers stand for, in marker order. Marker
    `<!-- adf:N -->` stands for `originals[N]`. A missing description gives empty text."""
    originals: list[dict[str, Any]] = []
    if not isinstance(doc, dict):
        return "", originals
    nodes = doc.get("content") or []
    merging = _merging_lists(nodes)
    blocks = [_checked_text(node, originals, position in merging) for position, node in enumerate(nodes)]
    return "\n\n".join(block for block in blocks if block), originals


def _checked_text(node: dict[str, Any], originals: list[dict[str, Any]], forced: bool = False) -> str:
    """The Markdown of one top-level node, or a marker for the node when its Markdown does not read back as the same Markdown,
    or when `forced`. Then opening the editor cannot change what the block says."""
    if forced or not _round_trips(node):
        return _marker(node, originals)
    return _block_text(node, originals)


def _merging_lists(nodes: list[dict[str, Any]]) -> set[int]:
    """The positions of the top-level lists that come right after a list of the same kind, with only empty paragraphs between
    them. Markdown has no empty paragraph there, and two such lists written apart would read back as one list, so each of
    these lists is shown as a marker."""
    merging: set[int] = set()
    previous = ""
    for position, node in enumerate(nodes):
        if not _block_text(node, []):
            continue
        kind = node.get("type", "")
        shown_as_list = kind in LISTS and _supported(node) and _round_trips(node)
        if shown_as_list and kind == previous:
            merging.add(position)
            previous = ""
        else:
            previous = kind if shown_as_list else ""
    return merging


def _round_trips(node: dict[str, Any]) -> bool:
    """Whether the Markdown of a top-level node reads back as exactly one node with the same Markdown."""
    scratch: list[dict[str, Any]] = []
    text = _block_text(node, scratch)
    if not text:
        return True
    try:
        parsed = _parse(text, scratch)
    except ValueError:
        return False
    return len(parsed) == 1 and _key(parsed[0]) == text


def _key(node: dict[str, Any]) -> str:
    """The Markdown of one top-level node, with its markers numbered from 0."""
    return _block_text(node, [])


def _alignment_key(node: dict[str, Any], forced: bool) -> tuple[str, str]:
    """What identifies a top-level node when the edited blocks are matched with the original ones: its Markdown as the editor
    shows it, and the original nodes that the markers in that Markdown stand for. The markers are numbered from 0 in each
    node, so the Markdown alone could not tell one panel from another."""
    standing_for: list[dict[str, Any]] = []
    text = _checked_text(node, standing_for, forced)
    return text, json.dumps(standing_for, sort_keys=True)


def _block_text(node: dict[str, Any], originals: list[dict[str, Any]]) -> str:
    """The Markdown of one top-level node. A node that Markdown cannot show is a marker, and each marker adds its original
    node to `originals`. A paragraph with no content is empty text: it adds no block."""
    if node.get("type") == "paragraph" and not node.get("content"):
        return ""
    if not _supported(node):
        return _marker(node, originals)
    return _render(node, originals)


def _integer(value: object, default: int) -> int:
    """A whole number from an attribute that Jira may leave out or fill with something else."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return default


def _text_of(node: dict[str, Any]) -> str:
    """The text of a text node, which is empty when the node has none."""
    value = node.get("text")
    return value if isinstance(value, str) else ""


def _marker(node: dict[str, Any], originals: list[dict[str, Any]]) -> str:
    """The marker for an original node, which is added to `originals`."""
    originals.append(node)
    return f"<!-- adf:{len(originals) - 1} -->"


def _bare(node: dict[str, Any]) -> bool:
    """Whether a node has no mark and no attribute that its Markdown form cannot hold, apart from attributes that have their
    default value, so that writing it as Markdown and reading it back loses nothing."""
    if node.get("marks"):
        return False
    attrs = node.get("attrs")
    if not isinstance(attrs, dict):
        return True
    kind = node.get("type", "")
    defaults = DEFAULT_ATTRIBUTES.get(kind, {})
    for name, value in attrs.items():
        if name in CARRIED_ATTRIBUTES.get(kind, set()) or name == "localId":
            continue
        if name not in defaults or value != defaults[name] or type(value) is not type(defaults[name]):
            return False
    return True


def _supported(node: dict[str, Any]) -> bool:
    """Whether a top-level node has a Markdown form, with every node and mark inside it."""
    kind = node.get("type")
    children = node.get("content") or []
    if not _bare(node):
        return False
    if kind == "paragraph":
        return bool(children) and _inline_supported(children)
    if kind == "heading":
        return bool(children) and _inline_supported(children) and all(child.get("type") != "hardBreak" for child in children)
    if kind in LISTS:
        return bool(children) and all(_item_supported(child) for child in children)
    if kind == "codeBlock":
        return all(child.get("type") == "text" and not child.get("marks") for child in children)
    if kind == "blockquote":
        return bool(children) and _inside_supported(children)
    if kind == "rule":
        return True
    if kind == "table":
        return _table_supported(children)
    return False


def _inline_supported(children: list[dict[str, Any]]) -> bool:
    """Whether every text run of a line of inline nodes has only marks with a Markdown form. Any other inline node is a marker."""
    for child in children:
        if child.get("type") == "text":
            for mark in child.get("marks") or []:
                if mark.get("type") not in MARK_ORDER or (mark["type"] == "link" and not _link_supported(mark)):
                    return False
        elif child.get("type") == "hardBreak" and not _bare(child):
            return False
    return True


def _link_supported(mark: dict[str, Any]) -> bool:
    """Whether a link mark has an address and nothing else that Markdown would lose, such as a title."""
    attrs = mark.get("attrs") or {}
    return isinstance(attrs.get("href"), str) and set(attrs) == {"href"}


def _inside_supported(children: list[dict[str, Any]]) -> bool:
    """Whether every block inside a list item or a quote has a Markdown form."""
    return all(child.get("type") in BLOCKS_IN_ITEMS and _supported(child) for child in children)


def _item_supported(item: dict[str, Any]) -> bool:
    """Whether a list item holds only blocks with a Markdown form, or is empty: one paragraph with no content, which is a bare
    list marker."""
    if item.get("type") != "listItem" or not item.get("content") or not _bare(item):
        return False
    only = item["content"]
    if len(only) == 1 and only[0].get("type") == "paragraph" and not only[0].get("content"):
        return _bare(only[0])
    return _inside_supported(only)


def _table_supported(rows: list[dict[str, Any]]) -> bool:
    """Whether a table fits a pipe table: the first row holds only header cells, the other rows only body cells, every row has
    the same number of cells, and each cell is one paragraph of inline text with no hard break and no span."""
    if not rows or any(row.get("type") != "tableRow" or not row.get("content") or not _bare(row) for row in rows):
        return False
    if len({len(row["content"]) for row in rows}) != 1:
        return False
    for number, row in enumerate(rows):
        if any(cell.get("type") != ("tableHeader" if number == 0 else "tableCell") for cell in row["content"]):
            return False
    return all(_cell_supported(cell) for row in rows for cell in row["content"])


def _cell_supported(cell: dict[str, Any]) -> bool:
    """Whether a table cell is one paragraph of inline text with no hard break and no span."""
    if cell.get("type") not in CELLS or not _bare(cell):
        return False
    paragraphs = cell.get("content") or []
    if len(paragraphs) != 1 or paragraphs[0].get("type") != "paragraph" or not _bare(paragraphs[0]):
        return False
    inline = paragraphs[0].get("content") or []
    return _inline_supported(inline) and all(child.get("type") != "hardBreak" for child in inline)


def _render(node: dict[str, Any], originals: list[dict[str, Any]]) -> str:
    """The Markdown of a node that `_supported` accepted."""
    kind = node["type"]
    children = node.get("content") or []
    if kind == "paragraph":
        return _inline(children, originals, line_starts=True)
    if kind == "heading":
        level = min(max(_integer((node.get("attrs") or {}).get("level"), 1), 1), 6)
        return "#" * level + " " + _inline(children, originals, line_starts=False)
    if kind in LISTS:
        return _list(node, originals)
    if kind == "codeBlock":
        return _code_block(node)
    if kind == "blockquote":
        body = _blocks(children, originals)
        return "\n".join(f"> {line}" if line else ">" for line in body.split("\n"))
    if kind == "rule":
        return "---"
    return _table(children, originals)


def _blocks(children: list[dict[str, Any]], originals: list[dict[str, Any]]) -> str:
    """The blocks inside a list item or a quote. A list follows the paragraph before it on the next line, other blocks
    after a blank line."""
    text = ""
    for child in children:
        rendered = _render(child, originals)
        if text:
            text += ("\n" if child["type"] in LISTS else "\n\n") + rendered
        else:
            text = rendered
    return text


def _list(node: dict[str, Any], originals: list[dict[str, Any]]) -> str:
    """A bullet or ordered list. A line after the first of an item is indented by the width of the item's marker."""
    number = _integer((node.get("attrs") or {}).get("order"), 1) if node["type"] == "orderedList" else 0
    lines: list[str] = []
    for offset, item in enumerate(node["content"]):
        marker = f"{number + offset}. " if node["type"] == "orderedList" else "- "
        body = _blocks(item["content"], originals).split("\n")
        indent = " " * len(marker)
        lines.append((marker + body[0]).rstrip())
        lines.extend(indent + line if line else "" for line in body[1:])
    return "\n".join(lines)


def _code_block(node: dict[str, Any]) -> str:
    """A fenced code block, with a fence longer than any run of backticks in the code."""
    code = "".join(_text_of(child) for child in node.get("content") or [])
    longest = max((len(run) for run in re.findall(r"`+", code)), default=0)
    fence = "`" * max(3, longest + 1)
    language = (node.get("attrs") or {}).get("language") or ""
    return f"{fence}{language}\n{code}\n{fence}" if code else f"{fence}{language}\n{fence}"


def _table(rows: list[dict[str, Any]], originals: list[dict[str, Any]]) -> str:
    """A pipe table with a separator row after the first row."""
    lines = []
    for number, row in enumerate(rows):
        cells = [_inline(cell["content"][0].get("content") or [], originals, line_starts=False) for cell in row["content"]]
        lines.append("| " + " | ".join(cells) + " |")
        if number == 0:
            lines.append("| " + " | ".join("---" for _ in cells) + " |")
    return "\n".join(lines)


def _inline(children: list[dict[str, Any]], originals: list[dict[str, Any]], line_starts: bool) -> str:
    """A line of inline nodes. With `line_starts`, text at the start of a line that Markdown would read as a heading, a
    list or a quote is escaped."""
    parts = []
    for child in children:
        kind = child.get("type")
        if kind == "text":
            parts.append(_text_run(child))
        elif kind == "hardBreak":
            parts.append("\\\n")
        elif kind == "inlineCard" and _bare(child) and _autolink((child.get("attrs") or {}).get("url")):
            parts.append(f"<{child['attrs']['url']}>")
        else:
            parts.append(_marker(child, originals))
    text = "".join(parts).lstrip(" \t").rstrip(" ")
    if not line_starts:
        return text
    return "\n".join(LINE_START.sub(_escape_line_start, line) for line in text.split("\n"))


def _autolink(url: object) -> bool:
    """Whether a URL can be written as `<url>`."""
    return isinstance(url, str) and AUTOLINK.fullmatch(url) is not None


def _escape_line_start(match: re.Match[str]) -> str:
    """The text that starts a line, with the character that Markdown would read as a block escaped."""
    if match.group(1):
        return "\\" + match.group(1)
    return match.group(2) + "\\" + match.group(3)


def _escape(value: str) -> str:
    """Text with a backslash before each character that Markdown reads as formatting."""
    return "".join("\\" + char if char in ESCAPED else char for char in value)


def _text_run(node: dict[str, Any]) -> str:
    """A text node with its marks."""
    names = {mark["type"] for mark in node.get("marks") or []}
    value = _text_of(node)
    result = _code_span(value) if "code" in names else _escape(value)
    for name in reversed(MARK_ORDER):
        if name not in names or name == "code":
            continue
        if name == "link":
            href = next(mark["attrs"]["href"] for mark in node["marks"] if mark["type"] == "link")
            result = f"[{result}]({_destination(href)})"
        else:
            result = _delimited(result, MARK_DELIMITERS[name])
    return result


def _delimited(text: str, delimiter: str) -> str:
    """Text between delimiters, with the spaces at its ends outside them, because Markdown does not read `** x**` as bold."""
    inner = text.strip(" ")
    if not inner:
        return text
    start = text[: len(text) - len(text.lstrip(" "))]
    end = text[len(text.rstrip(" ")) :]
    return f"{start}{delimiter}{inner}{delimiter}{end}"


def _code_span(value: str) -> str:
    """Inline code with a fence longer than any run of backticks in it."""
    longest = max((len(run) for run in re.findall(r"`+", value)), default=0)
    fence = "`" * (longest + 1)
    pad = value.startswith("`") or value.endswith("`") or (value.startswith(" ") and value.endswith(" ") and value.strip() != "")
    return f"{fence} {value} {fence}" if pad else f"{fence}{value}{fence}"


def _destination(href: str) -> str:
    """The address of a link as Markdown writes it: in angle brackets when it holds a space or a parenthesis."""
    if re.search(r"[\s()<>]", href):
        return "<" + href.replace("\\", "\\\\").replace("<", "\\<").replace(">", "\\>") + ">"
    return href


def from_markdown(text: str, originals: list[dict[str, Any]], original_doc: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The ADF description for edited Markdown. A marker gives back a copy of its original node. With `original_doc`, a top-level
    block whose Markdown equals that of an original block is a copy of the original block, so what Markdown cannot hold in it
    (ids, mark order) stays. Empty paragraphs of the original have no Markdown: they stay when nothing changed and go when
    anything did. None for blank text. Raises ValueError for a marker that has no original."""
    nodes = _parse(text, originals)
    if not nodes:
        return None
    if not isinstance(original_doc, dict):
        return {"type": "doc", "version": 1, "content": nodes}
    original_nodes = original_doc.get("content") or []
    merging = _merging_lists(original_nodes)
    keyed = [(node, _alignment_key(node, position in merging)) for position, node in enumerate(original_nodes)]
    visible = [node for node, key in keyed if key[0]]
    original_keys = [key for _, key in keyed if key[0]]
    merging = _merging_lists(nodes)
    new_keys = [_alignment_key(node, position in merging) for position, node in enumerate(nodes)]
    if original_keys == new_keys:
        return deepcopy(original_doc)
    content: list[dict[str, Any]] = []
    for tag, start, end, new_start, new_end in SequenceMatcher(None, original_keys, new_keys, autojunk=False).get_opcodes():
        content.extend(deepcopy(visible[start:end]) if tag == "equal" else nodes[new_start:new_end])
    return {"type": "doc", "version": 1, "content": content}


def _parse(text: str, originals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The top-level ADF nodes of Markdown, with each marker replaced by a copy of its original node."""
    lines = _expand_tabs(text.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
    return _read_blocks(lines, originals, 0)


def _expand_tabs(lines: list[str]) -> list[str]:
    """The lines with each tab in the indentation as spaces up to the next multiple of four, so that a tab indents a list item
    like four spaces. Code keeps its tabs. A fence that is itself indented sits under a list item, so the lines of that fence get
    the indentation of the fence as spaces, and the rest of each line stays as it is."""
    result: list[str] = []
    fence = 0
    fence_indent = 0
    for line in lines:
        core = line.lstrip(" \t")
        prefix = line[: len(line) - len(core)]
        if fence:
            closing = core.rstrip()
            if closing and set(closing) == {"`"} and len(closing) >= fence:
                fence = 0
            result.append(_indent_as_spaces(prefix, fence_indent) + core if fence_indent else line)
            continue
        if opening := FENCE.fullmatch(core.rstrip()):
            fence = len(opening.group(1))
            fence_indent = len(prefix.expandtabs(4))
        result.append(prefix.expandtabs(4) + core)
    return result


def _indent_as_spaces(prefix: str, columns: int) -> str:
    """The whitespace at the start of a line with the first `columns` columns as spaces, where a tab goes to the next multiple of
    four. The rest of the whitespace stays as it is. A tab that crosses the column becomes spaces up to the column, then stays."""
    spaces = ""
    column = 0
    for position, char in enumerate(prefix):
        if column >= columns:
            return spaces + prefix[position:]
        width = 1 if char == " " else 4 - column % 4
        if column + width > columns:
            return spaces + " " * (columns - column) + prefix[position:]
        spaces += " " * width
        column += width
    return spaces


def _original(originals: list[dict[str, Any]], number: int) -> dict[str, Any]:
    """A copy of the original node of a marker."""
    if number >= len(originals):
        raise ValueError(f"marker {number} has no original")
    return deepcopy(originals[number])


def _read_blocks(lines: list[str], originals: list[dict[str, Any]], depth: int) -> list[dict[str, Any]]:
    """The block nodes of lines of Markdown. Blank lines make no node. Inside more than `MAX_NESTING` quotes, items and links
    the lines are one paragraph of text, so that a deeply nested text is kept."""
    if depth >= MAX_NESTING:
        content = _InlineReader("\n".join(line.strip(" ") for line in lines if line.strip()), originals, depth).read()
        return [{"type": "paragraph", "content": content}] if content else []
    nodes: list[dict[str, Any]] = []
    index = 0
    while index < len(lines):
        if not lines[index].strip():
            index += 1
            continue
        node, index = _read_block(lines, index, originals, depth)
        if node is not None:
            nodes.append(node)
    return nodes


def _indent(line: str) -> int:
    """The number of spaces before the text of a line."""
    return len(line) - len(line.lstrip(" "))


def _read_block(lines: list[str], index: int, originals: list[dict[str, Any]], depth: int) -> tuple[dict[str, Any] | None, int]:
    """The block that starts at `lines[index]` and the index of the line after it. A line with four spaces or more is text."""
    line = lines[index].rstrip()
    head = line.strip(" ")
    if _indent(line) < 4:
        marker = MARKER.fullmatch(head)
        if marker and (original := _original(originals, int(marker.group(1))))["type"] not in INLINE_NODES:
            if depth > 0 and original["type"] not in HELD_BY_ITEMS:
                raise ValueError(f"marker {marker.group(1)} cannot be inside a list or a quote")
            return original, index + 1
        if fence := FENCE.fullmatch(head):
            return _read_code(lines, index, fence, _indent(line))
        if heading := HEADING.fullmatch(head):
            return _read_heading(heading, originals, depth), index + 1
        if RULE.fullmatch(head):
            return {"type": "rule"}, index + 1
        if head.startswith(">"):
            return _read_quote(lines, index, originals, depth)
        if LIST_ITEM.match(head):
            return _read_list(lines, index, originals, depth)
        if "|" in head and index + 1 < len(lines) and _is_delimiter(lines[index + 1]):
            return _read_table(lines, index, originals, depth)
    return _read_paragraph(lines, index, originals, depth)


def _check_held(blocks: list[dict[str, Any]]) -> None:
    """Raises ValueError for a block that a list item or a quote cannot hold in ADF, so that Jira is not sent a description that
    it refuses."""
    for block in blocks:
        if block["type"] not in HELD_BY_ITEMS:
            raise ValueError(f"{BLOCK_NAMES.get(block['type'], 'a ' + block['type'])} cannot be inside a list or a quote")


def _read_heading(heading: re.Match[str], originals: list[dict[str, Any]], depth: int) -> dict[str, Any]:
    """A heading node."""
    node: dict[str, Any] = {"type": "heading", "attrs": {"level": len(heading.group(1))}}
    if content := _InlineReader(heading.group(2) or "", originals, depth).read():
        node["content"] = content
    return node


def _read_code(lines: list[str], index: int, fence: re.Match[str], indent: int) -> tuple[dict[str, Any], int]:
    """A fenced code block. Without a closing fence it runs to the end of the lines."""
    code: list[str] = []
    index += 1
    while index < len(lines):
        closing = lines[index].strip()
        if closing and set(closing) == {"`"} and len(closing) >= len(fence.group(1)):
            index += 1
            break
        code.append(lines[index][min(indent, _indent(lines[index])) :])
        index += 1
    node: dict[str, Any] = {"type": "codeBlock"}
    if language := fence.group(2).strip():
        node["attrs"] = {"language": language}
    if code:
        node["content"] = [{"type": "text", "text": "\n".join(code)}]
    return node, index


def _read_quote(lines: list[str], index: int, originals: list[dict[str, Any]], depth: int) -> tuple[dict[str, Any] | None, int]:
    """A block quote of the lines that start with `>`."""
    inner: list[str] = []
    while index < len(lines) and lines[index].lstrip(" ").startswith(">"):
        content = lines[index].lstrip(" ")[1:]
        inner.append(content.removeprefix(" "))
        index += 1
    blocks = _read_blocks(inner, originals, depth + 1)
    _check_held(blocks)
    return ({"type": "blockquote", "content": blocks} if blocks else None), index


def _read_list(lines: list[str], index: int, originals: list[dict[str, Any]], depth: int) -> tuple[dict[str, Any], int]:
    """A bullet or ordered list: the items of the same kind that follow each other, with blank lines allowed between them."""
    items: list[dict[str, Any]] = []
    first = ""
    while True:
        item, marker, index = _read_item(lines, index, originals, depth)
        first = first or marker
        ordered = first[0].isdigit()
        items.append(item)
        following = index
        while following < len(lines) and not lines[following].strip():
            following += 1
        match = LIST_ITEM.match(lines[following].strip(" ")) if following < len(lines) and _indent(lines[following]) < 4 else None
        if match is None or match.group(1)[0].isdigit() != ordered or RULE.fullmatch(lines[following].strip(" ")):
            break
        index = following
    if ordered:
        return {"type": "orderedList", "attrs": {"order": int(first[:-1])}, "content": items}, index
    return {"type": "bulletList", "content": items}, index


def _read_item(lines: list[str], index: int, originals: list[dict[str, Any]], depth: int) -> tuple[dict[str, Any], str, int]:
    """A list item, its marker and the index of the line after it. The item is the line with the marker and the lines after it
    that are indented under the marker. The line at `index` starts with a list marker."""
    line = lines[index].rstrip()
    match = LIST_ITEM.match(line.lstrip(" "))
    if match is None:
        raise ValueError(f"line {index} is not a list item")
    spaces = len(match.group(2))
    rest = line.lstrip(" ")[match.end() :]
    width = _indent(line) + len(match.group(1)) + (spaces if 0 < spaces < 5 else 1)
    if spaces >= 5:
        rest = " " * (spaces - 1) + rest
    body = [rest]
    index += 1
    while index < len(lines):
        if lines[index].strip():
            if _indent(lines[index]) < width:
                break
            body.append(lines[index][width:])
            index += 1
            continue
        following = index
        while following < len(lines) and not lines[following].strip():
            following += 1
        if following >= len(lines) or _indent(lines[following]) < width:
            break
        blank_lines = lines[index:following]
        body.extend(blank[width:] if blank.startswith(" " * width) else "" for blank in blank_lines)
        index = following
    blocks = _read_blocks(body, originals, depth + 1)
    _check_held(blocks)
    return {"type": "listItem", "content": blocks or [{"type": "paragraph"}]}, match.group(1), index


def _interrupts_paragraph(line: str, depth: int) -> bool:
    """Whether a line of text starts another block, so that a paragraph before it ends without a blank line. At the top level,
    a numbered list that starts after text must start at 1, so that a line such as `2019.` stays text. Inside an item or a
    quote any list marker counts, so that an empty nested item reads back."""
    head = line.strip(" ")
    if _indent(line) >= 4:
        return False
    item = LIST_ITEM.match(head)
    starts_list = item is not None and (depth > 0 or item.group(1)[0] in "-+*" or item.group(1)[:-1] == "1")
    return bool(FENCE.fullmatch(head) or HEADING.fullmatch(head) or RULE.fullmatch(head) or head.startswith(">") or starts_list)


def _read_paragraph(lines: list[str], index: int, originals: list[dict[str, Any]], depth: int) -> tuple[dict[str, Any] | None, int]:
    """A paragraph of the lines up to a blank line or the start of another block."""
    text = [lines[index].strip(" ")]
    index += 1
    while index < len(lines) and lines[index].strip() and not _interrupts_paragraph(lines[index], depth):
        text.append(lines[index].strip(" "))
        index += 1
    content = _InlineReader("\n".join(text), originals, depth).read()
    return ({"type": "paragraph", "content": content} if content else None), index


def _is_delimiter(line: str) -> bool:
    """Whether a line is the separator row of a pipe table."""
    head = line.strip(" ")
    return "|" in head and TABLE_DELIMITER.fullmatch(head) is not None


def _split_row(line: str) -> list[str]:
    """The cells of a row of a pipe table. A pipe after a backslash is part of its cell, and the pipes at the ends of the row
    do not make empty cells."""
    head = line.strip(" ").removeprefix("|")
    cells = [""]
    position = 0
    while position < len(head):
        if head[position] == "\\" and position + 1 < len(head):
            cells[-1] += head[position : position + 2]
            position += 2
            continue
        if head[position] == "|":
            cells.append("")
        else:
            cells[-1] += head[position]
        position += 1
    if len(cells) > 1 and not cells[-1].strip(" "):
        cells.pop()
    return [cell.strip(" ").replace("\\|", "|") for cell in cells]


def _read_table(lines: list[str], index: int, originals: list[dict[str, Any]], depth: int) -> tuple[dict[str, Any] | None, int]:
    """A pipe table. The first row is the header row, and every row has as many cells as the header."""
    header = _split_row(lines[index])
    rows = [header]
    index += 2
    while index < len(lines) and lines[index].strip() and "|" in lines[index]:
        cells = _split_row(lines[index])
        rows.append((cells + [""] * len(header))[: len(header)])
        index += 1
    table_rows = []
    for number, cells in enumerate(rows):
        kind = "tableHeader" if number == 0 else "tableCell"
        nodes = []
        for cell in cells:
            paragraph: dict[str, Any] = {"type": "paragraph"}
            if content := _InlineReader(cell, originals, depth).read():
                paragraph["content"] = content
            nodes.append({"type": kind, "attrs": {}, "content": [paragraph]})
        table_rows.append({"type": "tableRow", "content": nodes})
    return {"type": "table", "content": table_rows}, index


def _text_node(value: str, marks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """A text node, with marks when there are any."""
    node: dict[str, Any] = {"type": "text", "text": value}
    if marks:
        node["marks"] = marks
    return node


def _marked(nodes: list[dict[str, Any]], mark: dict[str, Any]) -> list[dict[str, Any]]:
    """The nodes with a mark added to each text node. Other inline nodes cannot have marks and stay as they are."""
    return [{**node, "marks": [mark, *node.get("marks", [])]} if node["type"] == "text" else node for node in nodes]


def _merged(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The nodes with the marks of each text node in `MARK_ORDER`, and with each run of text nodes that have the same marks as
    one node."""
    merged: list[dict[str, Any]] = []
    for node in nodes:
        if node["type"] != "text":
            merged.append(node)
            continue
        if not node["text"]:
            continue
        marks = sorted(
            {mark["type"]: mark for mark in reversed(node.get("marks", []))}.values(), key=lambda mark: MARK_ORDER.index(mark["type"])
        )
        if merged and merged[-1]["type"] == "text" and merged[-1].get("marks", []) == marks:
            merged[-1] = _text_node(merged[-1]["text"] + node["text"], marks)
        else:
            merged.append(_text_node(node["text"], marks))
    return merged


class _InlineReader:
    """Reads the inline Markdown of one run of text into ADF inline nodes. An opening `*`, `**` or `~~` that has no closing
    delimiter is plain text. The result of reading from a position to a closing delimiter is kept, so that opening
    delimiters that never close do not make the reading slow. `base` is how deep the text is nested in quotes, items and links:
    past `MAX_NESTING` with the nesting of the delimiters, an opening delimiter or bracket is plain text."""

    def __init__(self, text: str, originals: list[dict[str, Any]], base: int) -> None:
        self.text = text
        self.originals = originals
        self.base = base
        self.known: dict[tuple[int, str | None], tuple[list[dict[str, Any]], int] | None] = {}

    def read(self) -> list[dict[str, Any]]:
        """The inline nodes of the text."""
        result = self._until(0, None, 0)
        return _merged(result[0] if result else [])

    def _until(self, start: int, closer: str | None, depth: int) -> tuple[list[dict[str, Any]], int] | None:
        """The nodes from `start` up to the closing delimiter and the position after it. None when the text ends first."""
        key = (start, closer)
        if key not in self.known:
            self.known[key] = self._scan(start, closer, depth)
        return self.known[key]

    def _scan(self, start: int, closer: str | None, depth: int) -> tuple[list[dict[str, Any]], int] | None:
        """Reads from `start` as `_until` says."""
        text = self.text
        nodes: list[dict[str, Any]] = []
        plain: list[str] = []
        position = start

        def flush() -> None:
            if plain:
                nodes.append(_text_node("".join(plain)))
                plain.clear()

        def add(node: dict[str, Any]) -> None:
            flush()
            nodes.append(node)

        while position < len(text):
            char = text[position]
            following = text[position + 1] if position + 1 < len(text) else ""
            if closer and position > start and text.startswith(closer, position) and not text[position - 1].isspace():
                flush()
                return nodes, position + len(closer)
            if char == "\\" and following == "\n":
                add({"type": "hardBreak"})
                position += 2
            elif char == "\\" and following in PUNCTUATION:
                plain.append(following)
                position += 2
            elif char == "`":
                span = self._code_span(position)
                if span:
                    add(_text_node(span[0], [{"type": "code"}]))
                    position = span[1]
                else:
                    end = position
                    while end < len(text) and text[end] == "`":
                        end += 1
                    plain.append(text[position:end])
                    position = end
            elif char == "<" and (marker := MARKER.match(text, position)):
                number = int(marker.group(1))
                original = _original(self.originals, number)
                if original["type"] not in INLINE_NODES:
                    raise ValueError(f"marker {number} is a block and cannot be inside text")
                add(original)
                position = marker.end()
            elif char == "<" and (autolink := AUTOLINK_TEXT.match(text, position)):
                add({"type": "inlineCard", "attrs": {"url": autolink.group(1)}})
                position = autolink.end()
            elif char == "[" and (link := self._link(position, depth)):
                for node in link[0]:
                    add(node)
                position = link[1]
            elif char in "*~" and (emphasis := self._emphasis(position, depth)):
                for node in emphasis[0]:
                    add(node)
                position = emphasis[1]
            else:
                plain.append(char)
                position += 1
        if closer:
            return None
        flush()
        return nodes, position

    def _emphasis(self, position: int, depth: int) -> tuple[list[dict[str, Any]], int] | None:
        """The nodes of `**x**`, `*x*` or `~~x~~` that starts at `position`, and the position after it."""
        text = self.text
        run = 1
        while position + run < len(text) and text[position + run] == text[position]:
            run += 1
        if text[position] == "*":
            delimiters = [("**", "strong"), ("*", "em")] if run >= 2 else [("*", "em")]
        else:
            delimiters = [("~~", "strike")] if run >= 2 else []
        for delimiter, name in delimiters:
            after = position + len(delimiter)
            if self.base + depth >= MAX_NESTING or after >= len(text) or text[after].isspace():
                continue
            inner = self._until(after, delimiter, depth + 1)
            if inner is not None:
                return _marked(inner[0], {"type": name}), inner[1]
        return None

    def _code_span(self, start: int) -> tuple[str, int] | None:
        """The text of a code span that starts at `start` and the position after it. A closing run of backticks must be as long
        as the opening one."""
        text = self.text
        opening = start
        while opening < len(text) and text[opening] == "`":
            opening += 1
        length = opening - start
        position = opening
        while position < len(text):
            if text[position] != "`":
                position += 1
                continue
            end = position
            while end < len(text) and text[end] == "`":
                end += 1
            if end - position == length:
                value = text[opening:position]
                if len(value) >= 2 and value[0] == value[-1] == " " and value.strip(" "):
                    value = value[1:-1]
                return value, end
            position = end
        return None

    def _link(self, start: int, depth: int) -> tuple[list[dict[str, Any]], int] | None:
        """The nodes of the link `[text](address)` that starts at `start`, and the position after it."""
        text = self.text
        close = self._closing_bracket(start)
        if close is None or close + 1 >= len(text) or text[close + 1] != "(":
            return None
        target = self._address(close + 1)
        if target is None or self.base + depth >= MAX_NESTING:
            return None
        label = _InlineReader(text[start + 1 : close], self.originals, self.base + depth + 1).read()
        return _marked(label, {"type": "link", "attrs": {"href": target[0]}}), target[1]

    def _closing_bracket(self, start: int) -> int | None:
        """The position of the `]` that closes the `[` at `start`. Brackets in escapes and code spans do not count."""
        text = self.text
        level = 0
        position = start
        while position < len(text):
            char = text[position]
            if char == "\\":
                position += 2
                continue
            if char == "`":
                span = self._code_span(position)
                if span:
                    position = span[1]
                    continue
                while position < len(text) and text[position] == "`":
                    position += 1
                continue
            level += (char == "[") - (char == "]")
            if level == 0:
                return position
            position += 1
        return None

    def _address(self, start: int) -> tuple[str, int] | None:
        """The address of a link whose `(` is at `start`, and the position after its `)`. The address is in angle brackets or
        has balanced parentheses and no spaces."""
        text = self.text
        position = start + 1
        while position < len(text) and text[position] == " ":
            position += 1
        chars: list[str] = []
        if position < len(text) and text[position] == "<":
            position += 1
            while position < len(text) and text[position] != ">":
                if text[position] in "<\n":
                    return None
                if text[position] == "\\" and position + 1 < len(text) and text[position + 1] in PUNCTUATION:
                    position += 1
                chars.append(text[position])
                position += 1
            if position >= len(text):
                return None
            position += 1
        else:
            level = 0
            while position < len(text) and not text[position].isspace():
                char = text[position]
                if char == "\\" and position + 1 < len(text) and text[position + 1] in PUNCTUATION:
                    position += 1
                    char = text[position]
                elif char == "(":
                    level += 1
                elif char == ")":
                    if level == 0:
                        break
                    level -= 1
                chars.append(char)
                position += 1
        while position < len(text) and text[position] == " ":
            position += 1
        if position < len(text) and text[position] == ")":
            return "".join(chars), position + 1
        return None
