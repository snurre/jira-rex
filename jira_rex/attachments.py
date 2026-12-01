"""Viewing a ticket's attachments in the board: images (kitty graphics protocol) and Markdown or text, as styled lines."""

import curses
import os
import re
import struct
import subprocess
from typing import TYPE_CHECKING, Any

from . import actions, adf, cache, images, jira, markdown, measure, paint, popups, system, term, textlayout, ticketfiles

if TYPE_CHECKING:
    from . import workboard


def png_file(attachment: dict[str, Any], data: bytes) -> str:
    """A PNG file of an image attachment, for the terminal: the image itself when it is a PNG, else converted with sips
    (macOS). Raises RuntimeError when it cannot be shown."""
    if data.startswith(images.PNG_MAGIC):
        return cache.attachment_file(attachment, ".bin")
    path = cache.attachment_file(attachment, ".png")
    if not os.path.exists(path):
        if not system.is_mac():
            raise RuntimeError("only PNG images show here; press o to open it in the browser")
        converted = subprocess.run(
            ["sips", "-s", "format", "png", cache.attachment_file(attachment, ".bin"), "--out", path], capture_output=True, check=False
        )
        if converted.returncode or not os.path.exists(path):
            raise RuntimeError("this image could not be converted; press o to open it in the browser")
    return path


def png_size(path: str) -> tuple[int, int]:
    """The (width, height) in pixels of a PNG file."""
    with open(path, "rb") as f:
        head = f.read(24)
    return struct.unpack(">II", head[16:24])


def fit_image(width: int, height: int, cols: int, rows: int) -> tuple[int, int]:
    """The (columns, rows) of screen cells that show a `width` by `height` image as large as fits in `cols` by `rows`,
    keeping its shape. A cell is about twice as tall as it is wide."""
    if not width or not height:
        return max(cols, 1), max(rows, 1)
    fit_rows = round(cols * height / width / 2)
    if fit_rows <= rows:
        return max(cols, 1), max(fit_rows, 1)
    return max(round(rows * 2 * width / height), 1), max(rows, 1)


def markdown_lines(text: str, width: int) -> list["adf.Line"]:
    """Markdown (or plain text) as styled lines for the viewer: headings, lists, quotes, rules, code blocks, and the
    inline styles of inline_spans. Lines of one paragraph join, as Markdown does."""
    lines, paragraph, code = [], [], None

    def flush() -> None:
        if paragraph:
            lines.extend(textlayout.wrap_spans(markdown.inline_spans(" ".join(paragraph)), width))
            paragraph.clear()

    for raw in text.replace("\r", "").replace("\t", "    ").split("\n"):
        fence = re.match(r"\s*(```|~~~)", raw)
        if code is not None:
            if fence and raw.strip().startswith(code):
                code = None
            else:
                lines.extend([("  ", ""), (chunk, "code")] for chunk in measure.wrap_text(raw, max(width - 2, 1)) or [""])
            continue
        if fence:
            flush()
            code = fence.group(1)
            continue
        heading = re.match(r"(#{1,6})\s+(.*?)\s*#*\s*$", raw)
        item = re.match(r"(\s*)([-*+]|\d+[.)])\s+(.*)", raw)
        quote = re.match(r"\s*>\s?(.*)", raw)
        if not raw.strip():
            flush()
            if lines and lines[-1]:
                lines.append([])
        elif re.fullmatch(r"\s*([-*_])(\s*\1){2,}\s*", raw):
            flush()
            lines.append([("─" * width, "dim")])
        elif heading:
            flush()
            if lines and lines[-1]:
                lines.append([])
            lines.extend(textlayout.wrap_spans(markdown.inline_spans(heading.group(2), "heading"), width))
        elif item:
            flush()
            indent, mark = len(item.group(1)) // 2 * 2, "•" if item.group(2) in "-*+" else item.group(2)
            first = [(" " * indent + mark + " ", "dim")]
            lines.extend(
                textlayout.wrap_spans(
                    markdown.inline_spans(item.group(3)), width, first=first, rest=[(" " * measure.text_width(first[0][0]), "")]
                )
            )
        elif quote:
            flush()
            lines.extend(textlayout.wrap_spans(markdown.inline_spans(quote.group(1)), width, first=[("│ ", "dim")], rest=[("│ ", "dim")]))
        else:
            paragraph.append(raw.strip())
    flush()
    while lines and not lines[-1]:
        lines.pop()
    return lines or [[("This file is empty.", "dim")]]


def load(email: str, attachment_record: dict[str, Any]) -> tuple[str, str]:
    """What the viewer shows for an attachment: ("image", PNG path) or ("text", the text). Raises RuntimeError."""
    kind, data = ticketfiles.download(email, attachment_record)
    if kind == "image":
        return "image", png_file(attachment_record, data)
    return "text", data.decode("utf-8", errors="replace")


def show_attachment(screen: curses.window, board: "workboard.Board", attachment: dict[str, Any]) -> None:
    """Shows an attachment in a popup: an image scaled to fit, or Markdown and text as styled lines that scroll. `o`
    opens it in the browser instead, and q, v or Esc closes the popup. A file the board cannot show opens in the
    browser at once."""
    if not ticketfiles.kind_of(attachment):
        actions.open_url(board, ticketfiles.content_url(attachment))
        return
    name = attachment.get("filename", "file")
    try:
        kind, content = actions.wait_for(screen, board, f"Loading {name}…", lambda: load(board.me or jira.my_email(), attachment))
    except RuntimeError as e:
        board.msg = f"{name}: {e}"
        return
    board.msg = ""
    if kind == "image" and not images.KITTY:
        board.msg = f"{name}: this terminal cannot show images; press o in the details to open it in the browser"
        return
    top = 0
    try:
        while True:
            h, w = screen.getmaxyx()
            ph, pw = max(h - 2, 5), max(min(w - 2, 120), 20)
            y0, x0 = (h - ph) // 2, (w - pw) // 2
            if images.KITTY:
                images.kitty_clear()
            paint.draw(screen, board, flush=False)
            win = popups.popup(h, w, ph, pw, y0, x0)
            win.erase()
            win.box()
            term.put(win, 0, 2, popups.frame_title(name, pw), curses.A_BOLD)
            page = ph - 2
            if kind == "text":
                lines = markdown_lines(content, pw - 4)
                top = max(0, min(top, len(lines) - page))
                for n, line in enumerate(lines[top : top + page]):
                    x = 2
                    for text, style in line:
                        term.put(win, 1 + n, x, text, term.style_attr(style))
                        x += measure.text_width(text)
                more = f" {top + 1}-{min(top + page, len(lines))} of {len(lines)} " if len(lines) > page else ""
            else:
                lines, more = [], ""
            hint = f" o open in the browser · q close {more}"
            term.put(win, ph - 1, 2, measure.clip(hint, pw - 4), curses.A_DIM)
            term.show(win)
            if kind == "image":
                cols, rows = fit_image(*png_size(content), pw - 4, ph - 2)
                images.kitty_place(content, y0 + 1 + (ph - 2 - rows) // 2, x0 + 2 + (pw - 4 - cols) // 2, (cols, rows))
            keypress = popups.read_key(screen, wide=False)
            if keypress == 27:
                event = popups.read_mouse(screen)
                if event is None:  # a plain Esc
                    return
                top += {"up": -3, "down": 3}.get(event[0], 0)
            elif keypress in (ord("q"), ord("v")):
                return
            elif keypress == ord("o"):
                actions.open_url(board, ticketfiles.content_url(attachment))
            elif keypress in (ord("j"), curses.KEY_DOWN):
                top += 1
            elif keypress in (ord("k"), curses.KEY_UP):
                top -= 1
            elif keypress in (ord(" "), curses.KEY_NPAGE):
                top += page
            elif keypress == curses.KEY_PPAGE:
                top -= page
    finally:
        if images.KITTY:
            images.kitty_clear()
