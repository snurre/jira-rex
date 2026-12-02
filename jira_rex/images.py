"""Images in the terminal (kitty graphics protocol) and round avatars."""

import base64
import hashlib
import os
import select
import shutil
import struct
import subprocess
import sys
import time
import zlib
from collections.abc import Iterable
from typing import Any

from . import cache, system

KITTY: bool = False
KITTY_QUIET = 2
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_uploaded: set[int] = set()
AVATAR_WIDTH = 2  # cells wide, one cell high, which is square on most terminals
AVATAR_INDENT = AVATAR_WIDTH + 1  # cells before a name that has an avatar: the avatar and a space
Placement = tuple[str, int, int, int, int]  # (PNG file, screen row, screen column, columns, rows)
_wanted: list[Placement] = []
_placed: list[Placement] = []
_base: list[Placement] = []
_fresh = False  # whether a frame began after the last time avatars were shown
_covered: list[tuple[int, int, int, int]] = []  # the areas of the popups drawn since that frame, which still show their text


def kitty_supported() -> bool:
    """Asks the terminal whether it speaks the kitty graphics protocol. Runs on a terminal, before curses starts."""
    if sys.platform == "win32" or not (os.isatty(0) and os.isatty(1)):
        return False
    import termios  # not on Windows
    import tty

    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    reply = b""
    try:
        tty.setraw(fd)
        os.write(1, b"\x1b_Gi=31,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\\x1b[c")
        end = time.monotonic() + 1.0
        while time.monotonic() < end and not reply.endswith(b"c"):
            if select.select([fd], [], [], 0.1)[0]:
                reply += os.read(fd, 4096)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
    return b"_Gi=31;OK" in reply


def kitty_send(control: str, payload: bytes = b"") -> None:
    os.write(1, b"\x1b_G" + control.encode() + b";" + payload + b"\x1b\\")


def image_id(path: str) -> int:
    return int(hashlib.sha1(path.encode(), usedforsecurity=False).hexdigest()[:6], 16) + 1


def kitty_upload(path: str) -> int:
    """Sends a PNG to the terminal once and returns its image id."""
    ident = image_id(path)
    if ident not in _uploaded:
        with open(path, "rb") as f:
            data = base64.b64encode(f.read())
        chunks = [data[i : i + 4096] for i in range(0, len(data), 4096)] or [b""]
        for n, chunk in enumerate(chunks):
            more = 1 if n < len(chunks) - 1 else 0
            control = f"a=t,f=100,i={ident},q={KITTY_QUIET},m={more}" if n == 0 else f"q={KITTY_QUIET},m={more}"
            kitty_send(control, chunk)
        _uploaded.add(ident)
    return ident


def kitty_place(path: str, row: int, col: int, cells: tuple[int, int] = (2, 1)) -> None:
    """Shows the PNG over `cells` (columns, rows) at a screen cell, without moving the cursor."""
    try:
        ident = kitty_upload(path)
    except OSError:
        return
    os.write(1, f"\x1b7\x1b[{row + 1};{col + 1}H".encode())
    kitty_send(f"a=p,i={ident},c={cells[0]},r={cells[1]},C=1,q={KITTY_QUIET}")
    os.write(1, b"\x1b8")


def kitty_clear() -> None:
    """Removes every image from the screen. The uploaded data stays, so showing one again is cheap."""
    _placed.clear()
    if KITTY:
        kitty_send(f"a=d,d=a,q={KITTY_QUIET}")


def avatar_path(account_id: str) -> str:
    """The cache file of a person's round avatar. The name includes "round", so square avatars from before are not used."""
    name = hashlib.sha1(f"round:{account_id}".encode(), usedforsecurity=False).hexdigest()[:16]
    return os.path.join(cache.cache_dir(), "avatars", name + ".png")


def avatar_file(person: dict[str, Any]) -> str:
    """The cache file of a Jira user's round avatar."""
    return avatar_path(person["accountId"])


def avatar_indent() -> int:
    """The cells to leave before a name for its avatar. None when the terminal cannot show images."""
    return AVATAR_INDENT if KITTY else 0


def begin_avatars() -> None:
    """Forgets the avatars that the last frame asked for. A frame that owns the screen, such as the board or the details
    view, calls it before it draws the names that have avatars."""
    global _fresh
    _wanted.clear()
    _covered.clear()
    _fresh = True


def want_avatar(account_id: str, row: int, col: int, cells: tuple[int, int] = (AVATAR_WIDTH, 1)) -> None:
    """Asks for a person's avatar over `cells` (columns, rows) at a screen cell, to appear when `show_avatars` runs. Does
    nothing while the avatar is not in the cache, or when the terminal cannot show images."""
    if not (KITTY and account_id):
        return
    path = avatar_path(account_id)
    if os.path.exists(path):
        _wanted.append((path, row, col, *cells))


def want_picture(path: str | None, row: int, col: int, cells: tuple[int, int]) -> bool:
    """Asks for the PNG file `path` over `cells` (columns, rows) at a screen cell, to appear when `show_avatars` runs. Returns
    False, and asks for nothing, without a file or when the terminal cannot show images."""
    if not (KITTY and path and os.path.exists(path)):
        return False
    _wanted.append((path, row, col, *cells))
    return True


def fit_image(width: int, height: int, cols: int, rows: int) -> tuple[int, int]:
    """The (columns, rows) of screen cells that show a `width` by `height` image as large as fits in `cols` by `rows`,
    keeping its shape. A cell is about twice as tall as it is wide."""
    if not width or not height:
        return max(cols, 1), max(rows, 1)
    fit_rows = round(cols * height / width / 2)
    if fit_rows <= rows:
        return max(cols, 1), max(fit_rows, 1)
    return max(round(rows * 2 * width / height), 1), max(rows, 1)


def picture_lines(attachment_id: str, caption: str, cols: int, rows: int) -> list[list[tuple[str, str]]]:
    """The `rows` lines where a picture goes: its `caption` on the first, which shows until the image covers it. The first is
    styled "picture:<attachment ID>:<rows>:<columns>" and the others "picture:", so that no line of it counts as blank."""
    return [[(caption, f"dim picture:{attachment_id}:{rows}:{cols}")] if n == 0 else [("", "picture:")] for n in range(rows)]


def picture_of(style: str) -> tuple[str, int, int] | None:
    """The (attachment ID, rows, columns) in the style of the first line of a picture, or None when the style has none."""
    for name in style.split():
        if name.startswith("picture:") and name != "picture:":
            ident, rows, cols = name[8:].split(":")
            return ident, int(rows), int(cols)
    return None


def in_picture(line: list[tuple[str, str]]) -> bool:
    """Whether a details line is one of the lines of a picture."""
    return any(name.startswith("picture:") for _, style in line for name in style.split())


def covers(areas: Iterable[tuple[int, int, int, int]], placement: Placement) -> bool:
    """Whether a window in one of the `areas`, given as (row, column, height, width), is over any cell of `placement`."""
    _, row, col, cols, rows = placement
    return any(top < row + rows and row < top + height and left < col + cols and col < left + width for top, left, height, width in areas)


def drop_avatars_under(areas: Iterable[tuple[int, int, int, int]]) -> None:
    """Forgets the avatars wanted so far that a window in `areas` would cover. Call it when a window opens over names that are
    drawn already, before the window asks for its own avatars."""
    areas = list(areas)
    _wanted[:] = [placement for placement in _wanted if not covers(areas, placement)]


def under_popup(*areas: tuple[int, int, int, int], repaint: bool = False) -> None:
    """Leaves the avatars of the screen that the popups in `areas` do not cover. Popups that show together, such as a menu and the
    menus beside it, give all their areas in one call. A popup that draws no frame of the screen under it starts from the
    avatars that the last frame of that screen kept (`keep_avatars`), so what an earlier frame of the popup asked for goes.

    A popup that closed leaves its text on the screen until the screen draws a frame again, so the areas of the popups so far
    stay free of avatars too. Else a second popup, such as the link type list after the ticket list, would bring back the
    avatars where the first one was. A popup that puts the screen under it back on every frame, as the menus do, says so with
    `repaint`: the area of a menu that closed holds the board again, so only the areas of this frame are kept free."""
    if repaint:
        _covered.clear()
    _covered.extend(area for area in areas if area not in _covered)
    if _fresh:
        drop_avatars_under(_covered)
    else:
        _wanted[:] = [placement for placement in _base if not covers(_covered, placement)]


def keep_avatars() -> None:
    """Remembers the avatars that the frame on the screen shows, for the popups that open over it. Called by the frames that
    own the screen, after they put it on the screen."""
    _base[:] = _wanted


def show_avatars() -> None:
    """Shows the avatars that the frame asked for, once its text is on the screen. Does nothing when the screen has these
    avatars already."""
    global _fresh
    _fresh = False
    if not KITTY or _wanted == _placed:
        return
    kitty_clear()
    for path, row, col, cols, rows in _wanted:
        kitty_place(path, row, col, (cols, rows))
    _placed[:] = _wanted


def avatar_gap(account_id: str) -> list[tuple[str, str]]:
    """The blank span before a name where its avatar goes, styled "avatar:<account ID>", for text that a frontend lays out
    in (text, style) spans. None when the terminal cannot show images, or there is no account ID."""
    return [(" " * AVATAR_INDENT, f"avatar:{account_id}")] if KITTY and account_id else []


def avatar_of(style: str) -> str:
    """The account ID in an "avatar:<account ID>" style, or "" when the style has none."""
    return next((name[7:] for name in style.split() if name.startswith("avatar:")), "")


def hide_avatars() -> None:
    """Takes the avatars off the screen. The next `show_avatars` puts them back."""
    if _placed:
        kitty_clear()


def read_bmp(data: bytes) -> tuple[int, int, bytes]:
    """The (width, height, RGBA bytes) of a 24- or 32-bit BMP, as `sips -s format bmp` writes it."""
    (offset,) = struct.unpack_from("<I", data, 10)
    header, width, height, _, bits, compression = struct.unpack_from("<IiiHHI", data, 14)
    if bits not in (24, 32) or compression not in (0, 3) or width <= 0 or not height:
        raise ValueError("not a BMP that the board can read")
    masks = (0xFF0000, 0xFF00, 0xFF, 0xFF000000 if bits == 32 else 0)
    if compression == 3:
        masks = struct.unpack_from("<4I", data, 54) if header >= 56 else (*struct.unpack_from("<3I", data, 54), 0)
    shifts = [(mask & -mask).bit_length() - 1 if mask else 0 for mask in masks]
    stride, size = (width * bits + 31) // 32 * 4, bits // 8
    pixels = bytearray()
    for y in range(abs(height)):
        row = offset + (y if height < 0 else abs(height) - 1 - y) * stride  # a positive height stores the rows bottom up
        for x in range(width):
            value = int.from_bytes(data[row + x * size : row + x * size + size], "little")
            red, green, blue, alpha = ((value & mask) >> shift for mask, shift in zip(masks, shifts, strict=True))
            pixels += bytes((red, green, blue, alpha if masks[3] else 255))
    return width, abs(height), bytes(pixels)


def round_image(width: int, height: int, pixels: bytes) -> bytes:
    """RGBA `pixels` with the corners cut away to a circle, with a soft edge one pixel wide."""
    radius, out = min(width, height) / 2, bytearray(pixels)
    for y in range(height):
        for x in range(width):
            distance = ((x + 0.5 - width / 2) ** 2 + (y + 0.5 - height / 2) ** 2) ** 0.5
            cover = min(max(radius - distance + 0.5, 0.0), 1.0)
            out[(y * width + x) * 4 + 3] = round(out[(y * width + x) * 4 + 3] * cover)
    return bytes(out)


def png_bytes(width: int, height: int, pixels: bytes) -> bytes:
    """A PNG file of RGBA `pixels`."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    rows = b"".join(b"\0" + pixels[y * width * 4 : (y + 1) * width * 4] for y in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)  # 8 bits, RGBA
    return PNG_MAGIC + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def fetch_avatar(person: dict[str, Any]) -> None:
    """Saves a person's avatar in the cache as a round PNG, 64 pixels wide. Does nothing when it is there already or
    cannot be fetched. If it cannot be made round, a square PNG is saved."""
    path = avatar_file(person)
    url = (person.get("avatarUrls") or {}).get("48x48")
    if os.path.exists(path) or not url:
        return
    raw = path + ".tmp"
    try:
        cache.private_dir(os.path.dirname(path))
        # curl, not urllib: Gravatar sends urllib through a proxy that answers 404.
        cmd = ["curl", "-sSL", "--fail", "--max-time", "10", "--proto", "=https", "--proto-redir", "=https", "-o", raw, "--", url]
        if subprocess.run(cmd, capture_output=True, check=False).returncode:
            return
        # sips turns any avatar (Gravatar serves JPEG) into a BMP, which the standard library can read to cut the circle.
        bmp = path + ".bmp"
        sips = ["sips", "-s", "format", "bmp", "-Z", "64", raw, "--out", bmp]  # macOS; elsewhere an avatar stays square
        if system.is_mac() and shutil.which("sips") and not subprocess.run(sips, capture_output=True, check=False).returncode:
            try:
                with open(bmp, "rb") as f:
                    width, height, pixels = read_bmp(f.read())
                with open(path + ".part", "wb") as f:
                    f.write(png_bytes(width, height, round_image(width, height, pixels)))
                os.replace(path + ".part", path)
                return
            except (ValueError, struct.error):
                pass
        with open(raw, "rb") as f:
            head = f.read(len(PNG_MAGIC))
        if head == PNG_MAGIC:
            os.replace(raw, path)
    except OSError:
        pass
    finally:
        for leftover in (raw, path + ".bmp", path + ".part"):
            if os.path.exists(leftover):
                os.remove(leftover)
