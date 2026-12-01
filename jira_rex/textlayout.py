"""Text wrapped to a width: spans, the blocks of ticket text and tables, as lines of (text, style) spans. The width is
that of the screen a frontend draws on, so this belongs to the frontend, not to the ticket text."""

import re
from collections.abc import Iterable, Sequence
from typing import Any

from . import adf, images, measure
from .adf import Line, Span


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


def prefixed(lines: list[Line], first: Sequence[Span], rest: Sequence[Span]) -> list[Line]:
    """`lines` with the `first` spans before the first line and the `rest` spans before every other line."""
    return [[*(first if n == 0 else rest), *line] for n, line in enumerate(lines)]


def layout(blocks: list[adf.Block], width: int, gap: bool = True) -> list[Line]:
    """The lines of `blocks` wrapped to `width`, with a blank line between them when `gap` is set. Lists, quotes, panels,
    code and tables keep their look."""
    lines: list[Line] = []
    for block in blocks:
        part = layout_block(block, width)
        if part:
            lines += ([[]] if lines and gap else []) + part
    return lines


PICTURE_ROWS = 16  # the most lines that a picture takes
PICTURE_PIXELS = 8  # the width of a cell, so that a small image is not blown up


def layout_picture(picture: adf.Block, width: int) -> list[Line]:
    """The lines of a picture: lines that the view puts the image over, the first holding its caption for as long as the
    image does not show. Only the caption when the picture has no attachment or the terminal cannot show images."""
    ident = picture.attrs.get("attachment")
    if not (ident and images.KITTY):
        return [picture.spans]
    cols, rows = images.fit_image(
        picture.attrs["width"], picture.attrs["height"], min(width, max(picture.attrs["width"] // PICTURE_PIXELS, 1)), PICTURE_ROWS
    )
    return images.picture_lines(ident, measure.clip(adf.plain(picture.spans), width), cols, rows)


def layout_block(block: adf.Block, width: int) -> list[Line]:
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
        source, room = adf.plain(block.spans), max(width - 2, 1)
        chunks = [part[i : i + room] for part in source.split("\n") for i in range(0, max(len(part), 1), room)]
        return [[("  ", ""), *adf.linked_spans(chunk, "code")] for chunk in chunks]
    if kind == "quote":
        return prefixed(layout(children, width - 2), [("│ ", "dim")], [("│ ", "dim")])
    if kind == "panel":
        bar = ("▌ ", adf.PANEL_COLORS.get(block.attrs["panel_type"], "blue"))
        return prefixed(layout(children, width - 2), [bar], [bar])
    if kind == "rule":
        return [[("─" * width, "dim")]]
    if kind == "expand":
        return [[("▸ ", "dim"), (block.attrs["title"], "bold")], *layout(children, width)]
    if kind == "table":
        return layout_table(children, width)
    return [line for child in children for line in (layout_picture(child, width) if child.kind == "picture" else [child.spans])]


def adf_lines(node: dict[str, Any] | str | None, width: int) -> list[Line]:
    """The lines of an Atlassian Document Format node, the format of descriptions and comments, wrapped to `width`.

    Each line is a list of (text, style) spans. Marks, mentions, links, status lozenges, lists, quotes, panels, code and
    tables keep their look. A plain string is wrapped as it is.
    """
    return layout(adf.parse(node), width)


def cell_spans(cell: adf.Block) -> list[Span]:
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


def layout_table(rows: list[adf.Block], width: int) -> list[Line]:
    """An ADF table as lines: cells in columns, a bold header row with a rule below it. Cells that do not fit are cut.
    Links in cells stay links."""
    table = [[(cell_spans(cell), cell.attrs["header"]) for cell in row.children] for row in rows]
    columns = max((len(row) for row in table), default=0)
    if not columns:
        return []
    widths = [max((measure.text_width(adf.plain(row[i][0])) for row in table if i < len(row)), default=0) for i in range(columns)]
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
