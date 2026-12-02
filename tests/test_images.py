"""Images in the terminal: the kitty protocol and round avatars."""

import contextlib
import importlib
import os
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path
from unittest import mock

from support import isolated, jb, run


@contextlib.contextmanager
def terminal_output():
    """Collects what the board writes to the terminal."""
    sent = []
    jb._uploaded.clear()
    with mock.patch.object(os, "write", side_effect=lambda fd, data: sent.append(data) or len(data)):
        yield sent


def bmp(width, height, pixel, bits=32, top_down=True):
    """A BMP of one colour, as sips writes it: 32 bits with colour masks and top down, or 24 bits bottom up."""
    stride = (width * bits + 31) // 32 * 4
    size = bits // 8
    row = (pixel[:size] * width).ljust(stride, b"\0")
    header = 124 if bits == 32 else 40
    offset = 14 + header
    info = struct.pack("<IiiHHIIiiII", header, width, -height if top_down else height, 1, bits, 3 if bits == 32 else 0, 0, 0, 0, 0, 0)
    if bits == 32:
        info += struct.pack("<4I", 0xFF0000, 0xFF00, 0xFF, 0xFF000000)
    info = info.ljust(header, b"\0")
    return b"BM" + struct.pack("<IHHI", offset + stride * height, 0, 0, offset) + info + row * height


def test_kitty_upload_sends_an_image_once_in_chunks():
    with tempfile.TemporaryDirectory() as directory, terminal_output() as sent:
        png = Path(directory, "a.png")
        png.write_bytes(jb.PNG_MAGIC + bytes(range(256)) * 24)
        jb.kitty_upload(str(png))
        assert len(sent) > 1
        assert sent[0].startswith(b"\x1b_Ga=t,f=100,i=") and b",m=1;" in sent[0]
        assert b",m=0;" in sent[-1] and all(b"m=1" in chunk for chunk in sent[:-1])
        sent.clear()
        jb.kitty_upload(str(png))
        assert sent == []


def test_kitty_place_moves_the_cursor_without_leaving_it_there():
    with tempfile.TemporaryDirectory() as directory, terminal_output() as sent:
        png = Path(directory, "a.png")
        png.write_bytes(jb.PNG_MAGIC + b"x")
        jb.kitty_place(str(png), 3, 5)
        text = b"".join(sent)
        assert b"\x1b7\x1b[4;6H" in text and b"a=p," in text and b"c=2,r=1,C=1" in text and text.endswith(b"\x1b8")
        sent.clear()
        jb.kitty_place(str(Path(directory, "missing.png")), 0, 0)
        assert sent == []


def test_fetch_avatar_saves_a_png_and_ignores_people_without_one():
    with isolated(), tempfile.TemporaryDirectory() as directory:
        source = Path(directory, "face.png")
        source.write_bytes(jb.PNG_MAGIC + b"data")
        person = {"accountId": "a1", "avatarUrls": {"48x48": "https://avatar.example/face.png"}}
        real_run = subprocess.run

        def run(cmd, **kwargs):  # curl downloads over https only, so the test copies the file in its place
            if cmd[0] == "curl":
                Path(cmd[cmd.index("-o") + 1]).write_bytes(source.read_bytes())
                return subprocess.CompletedProcess(cmd, 0)
            return real_run(cmd, **kwargs)

        with mock.patch.object(jb.subprocess, "run", run):
            jb.fetch_avatar(person)
        assert Path(jb.avatar_file(person)).read_bytes() == source.read_bytes()
        assert not Path(jb.avatar_file(person) + ".tmp").exists()
        nobody = {"accountId": "a2"}
        jb.fetch_avatar(nobody)
        assert not Path(jb.avatar_file(nobody)).exists()
        assert jb.avatar_file(person) != jb.avatar_file(nobody)


def test_an_image_is_scaled_to_fit_and_keeps_its_shape():
    assert jb.fit_image(800, 400, 100, 40) == (100, 25)  # wide: the width fits, cells are twice as tall as wide
    assert jb.fit_image(400, 800, 100, 40) == (40, 40)  # tall: the height fits
    system = importlib.import_module("jira_rex.system")
    with isolated(), mock.patch.object(system, "PLATFORM", "linux"):
        try:
            jb.png_file({"id": "9"}, b"\xff\xd8 a jpeg")
            raise AssertionError("without sips, only a PNG can show")
        except RuntimeError as e:
            assert "only PNG" in str(e)
    with isolated():
        assert jb.png_file({"id": "9"}, jb.PNG_MAGIC + b"data").endswith(os.path.join("attachments", "9.bin"))


def test_an_avatar_is_cut_to_a_circle_and_saved_as_a_png():
    for data in (bmp(8, 6, bytes((30, 20, 10, 255))), bmp(8, 6, bytes((30, 20, 10)), bits=24, top_down=False)):
        width, height, pixels = jb.read_bmp(data)
        assert (width, height) == (8, 6) and pixels[:4] == bytes((10, 20, 30, 255))  # BMP stores blue, green, red
    rounded = jb.round_image(16, 16, bytes((200, 100, 50, 255)) * 256)
    assert rounded[3] == 0 and rounded[(8 * 16 + 8) * 4 + 3] == 255  # a clear corner, a solid middle
    assert 0 < rounded[(8 * 16 + 0) * 4 + 3] < 255  # a soft edge
    png = jb.png_bytes(16, 16, rounded)
    assert png.startswith(jb.PNG_MAGIC) and struct.unpack(">II", png[16:24]) == (16, 16)
    length = struct.unpack(">I", png[33:37])[0]
    assert zlib.decompress(png[41 : 41 + length])[1:5] == rounded[:4]  # the first row, after its filter byte
    try:
        jb.read_bmp(b"BM" + bytes(60))
        raise AssertionError("an unknown BMP must fail")
    except ValueError:
        pass


def test_download_says_why_a_file_cannot_be_shown_and_names_its_kind():
    pdf = {"id": 1, "filename": "a.pdf", "mimeType": "application/pdf", "size": 10}
    big = {"id": 2, "filename": "a.png", "mimeType": "image/png", "size": 30_000_000}
    for attachment, reason in ((pdf, "cannot show this kind"), (big, "press o to open it")):
        try:
            jb.download("me@example.com", attachment)
            raise AssertionError("expected RuntimeError")
        except RuntimeError as e:
            assert reason in str(e)
    note = {"id": 3, "filename": "n.md", "mimeType": "text/markdown", "size": 5}
    with mock.patch.object(jb, "download_attachment", lambda email, a: b"# hi"):
        assert jb.download("me@example.com", note) == ("text", b"# hi")


def cached_avatar(account_id):
    path = jb.avatar_path(account_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Path(path).write_bytes(b"png")
    return path


def test_avatars_show_once_per_frame_and_not_under_a_covered_window():
    with isolated(KITTY=True), terminal_output() as sent:
        cached_avatar("a1")
        jb.begin_avatars()
        jb.want_avatar("a1", 3, 5)
        jb.want_avatar("nobody", 4, 5)  # not in the cache, so nothing shows
        jb.show_avatars()
        assert b"\x1b[4;6H" in b"".join(sent) and len([d for d in sent if b"a=p" in d]) == 1
        sent.clear()
        jb.begin_avatars()
        jb.want_avatar("a1", 3, 5)
        jb.show_avatars()
        assert sent == []  # the same frame again changes nothing
        jb.begin_avatars()
        jb.want_avatar("a1", 3, 5)
        jb.drop_avatars_under([(2, 7, 3, 10)])  # the avatar fills columns 5 and 6, so a window from column 7 leaves it
        jb.drop_avatars_under([(2, 6, 3, 10)])  # and one from column 6 covers it
        jb.show_avatars()
        assert [d for d in sent if b"a=p" in d] == [] and any(b"a=d" in d for d in sent)
        jb.hide_avatars()
        assert jb._placed == []


def test_a_popup_without_a_frame_of_its_own_starts_from_the_avatars_kept_for_the_screen():
    with isolated(KITTY=True), terminal_output():
        board_avatars = [("beside", 2, 0, 2, 1), ("under", 6, 12, 2, 1)]
        jb.begin_avatars()
        jb._wanted[:] = board_avatars
        jb.keep_avatars()
        jb.show_avatars()  # the frame is on the screen
        jb.under_popup((5, 10, 20, 40))
        jb._wanted.append(("own", 8, 14, 2, 1))
        jb.show_avatars()
        jb.under_popup((5, 10, 20, 40))  # the next frame of the popup forgets what the last one asked for
        assert jb._wanted == [board_avatars[0]]


def test_a_popup_after_another_keeps_the_avatars_off_the_area_that_the_first_one_left():
    with isolated(KITTY=True), terminal_output():
        board_avatars = [("above", 2, 0, 2, 1), ("first", 8, 12, 2, 1), ("second", 20, 12, 2, 1), ("beside", 8, 60, 2, 1)]
        jb.begin_avatars()
        jb._wanted[:] = board_avatars
        jb.keep_avatars()
        jb.show_avatars()
        jb.under_popup((5, 10, 10, 40))  # the first popup covers the avatar "first"
        assert [a[0] for a in jb._wanted] == ["above", "second", "beside"]
        jb.show_avatars()
        jb.under_popup((15, 10, 10, 40))  # the second one is lower: the first one's text is still on the screen
        assert [a[0] for a in jb._wanted] == ["above", "beside"]
        jb.under_popup((15, 10, 10, 40))  # a later frame of the same popup changes nothing
        assert [a[0] for a in jb._wanted] == ["above", "beside"]
        jb.begin_avatars()  # the screen draws a frame again: the old popups are gone
        jb._wanted[:] = board_avatars
        jb.keep_avatars()
        jb.show_avatars()
        jb.under_popup((15, 10, 10, 40))
        assert [a[0] for a in jb._wanted] == ["above", "first", "beside"]


def test_avatars_come_back_under_a_menu_that_closed_while_the_menus_put_the_board_back_on_every_frame():
    with isolated(KITTY=True), terminal_output():
        board_avatars = [("under_menu", 8, 12, 2, 1), ("under_submenu", 8, 60, 2, 1), ("beside", 30, 0, 2, 1)]
        jb.begin_avatars()
        jb._wanted[:] = board_avatars
        jb.keep_avatars()
        jb.show_avatars()
        jb.under_popup((5, 10, 10, 20), (5, 55, 10, 20), repaint=True)  # the menu and a submenu beside it
        assert [a[0] for a in jb._wanted] == ["beside"]
        jb.show_avatars()
        jb.under_popup((5, 10, 10, 20), repaint=True)  # the submenu closed, and the board is under its area again
        assert [a[0] for a in jb._wanted] == ["under_submenu", "beside"]
        jb.show_avatars()
        jb.under_popup((5, 10, 10, 20))  # a list that opens next still keeps the menu's area free, which shows its text
        assert [a[0] for a in jb._wanted] == ["under_submenu", "beside"]


def test_avatars_need_a_terminal_that_shows_images():
    with isolated(KITTY=False), terminal_output() as sent:
        cached_avatar("a1")
        jb.begin_avatars()
        jb.want_avatar("a1", 3, 5)
        jb.show_avatars()
        assert sent == [] and jb.avatar_indent() == 0
    with isolated(KITTY=True):
        assert jb.avatar_indent() == jb.AVATAR_INDENT


if __name__ == "__main__":
    run(globals())
