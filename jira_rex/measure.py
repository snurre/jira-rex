"""Text measured in screen cells, for wide characters, and short time texts."""

import unicodedata


def age(seconds: float) -> str:
    if seconds < 60:
        return f"{int(seconds)}s"
    return f"{int(seconds // 60)}m" if seconds < 3600 else f"{int(seconds // 3600)}h"


def cell_width(ch: str) -> int:
    """The screen cells that one character takes: 2 for a wide character (such as CJK or most emoji), 0 for a combining mark."""
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def text_width(text: str) -> int:
    """The screen cells that `text` takes."""
    if text.isascii():  # one cell per character, and most text is ASCII: the board measures every card on each frame
        return len(text)
    return sum(map(cell_width, text))


def clip(text: str, width: int) -> str:
    """The longest start of `text` that fits in `width` screen cells."""
    used = 0
    for i, ch in enumerate(text):
        used += cell_width(ch)
        if used > width:
            return text[:i]
    return text


def clip_end(text: str, width: int) -> str:
    """The longest end of `text` that fits in `width` screen cells, for a typed line that is longer than its box."""
    used = 0
    for i in range(len(text) - 1, -1, -1):
        used += cell_width(text[i])
        if used > width:
            return text[i + 1 :]
    return text


def fit(text: str, width: int) -> str:
    """`text` clipped to `width` screen cells and padded with spaces to fill them."""
    text = clip(text, width)
    return text + " " * max(width - text_width(text), 0)


def wrap_text(text: str, width: int) -> list[str]:
    """Wraps `text` at spaces into lines no wider than `width` screen cells. A word longer than a line is cut."""
    width = max(width, 1)
    lines, line = [], ""
    for word in text.split():
        joined = f"{line} {word}" if line else word
        if text_width(joined) <= width:
            line = joined
            continue
        if line:
            lines.append(line)
        remaining = word
        while text_width(remaining) > width:
            part = clip(remaining, width) or remaining[0]
            lines.append(part)
            remaining = remaining[len(part) :]
        line = remaining
    return [*lines, line] if line else lines


def size_text(size: float) -> str:
    """A file size such as "13 KB"."""
    for unit in ("bytes", "KB", "MB"):
        if size < 1024 or unit == "MB":
            return f"{size:.0f} {unit}" if unit == "bytes" else f"{size:.1f} {unit}".replace(".0 ", " ")
        size /= 1024
    return ""
