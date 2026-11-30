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
from typing import Any

from . import cache, system

KITTY: bool = False
KITTY_QUIET = 2
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_uploaded: set[int] = set()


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
    if KITTY:
        kitty_send(f"a=d,d=a,q={KITTY_QUIET}")


def avatar_file(person: dict[str, Any]) -> str:
    """The cache file of a person's round avatar. The name includes "round", so square avatars from before are not used."""
    name = hashlib.sha1(f"round:{person['accountId']}".encode(), usedforsecurity=False).hexdigest()[:16]
    return os.path.join(cache.cache_dir(), "avatars", name + ".png")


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
