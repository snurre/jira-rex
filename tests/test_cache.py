"""The files in the cache folder: saving, pruning and clearing."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

from support import BOARDS, ME, board, card, isolated, jb, run


def test_cache_round_trip_and_bad_files():
    with isolated():
        b = board([card("A-1", "In Dev", ME)])
        b.fetched = 123.0
        b.save_cache()
        fresh = jb.Board()
        assert fresh.load_cache()
        assert (fresh.cards, fresh.me, fresh.fetched) == (b.cards, "me@example.com", 123.0)
        assert fresh.layout == [["Backlog", ["Backlog", "Triage"]], ["In Dev", ["In Dev"]]]
        Path(jb.cache_path()).write_text("not json")
        assert not jb.Board().load_cache()
        Path(jb.cache_path()).write_text('{"v": 0}')
        assert not jb.Board().load_cache()


def test_the_cache_is_per_query():
    with isolated():
        first = jb.cache_path()
        jb.use_project({"PROJECT": "XYZ"})
        assert jb.cache_path() != first


def test_the_board_cache_round_trips_and_ignores_bad_files():
    with isolated():
        assert jb.read_boards_cache() == {}
        jb.write_boards_cache({"boards": BOARDS, "fetched": 5.0})
        assert jb.read_boards_cache() == {"boards": BOARDS, "fetched": 5.0, "v": jb.CACHE_VERSION}
        Path(jb.cache_dir(), "boards.json").write_text("not json")
        assert jb.read_boards_cache() == {}
        Path(jb.cache_dir(), "boards.json").write_text('{"v": 0, "boards": []}')
        assert jb.read_boards_cache() == {}


def test_clear_cache_removes_only_the_boards_own_files():
    with isolated(), tempfile.TemporaryDirectory() as other:
        base = Path(os.environ["XDG_CACHE_HOME"])
        (base / "uv").mkdir()
        (base / "uv" / "keep.txt").write_text("not ours")
        (base / "jira-rex" / "avatars").mkdir(parents=True)
        for name in ("a.json", "boards.json", "last-project", "avatars/1.png"):
            (base / "jira-rex" / name).write_text("x")
        marker = jb.clear_marker()
        assert jb.clear_cache() == 4
        assert [p.name for p in (base / "jira-rex").iterdir()] == ["cleared"]
        assert (base / "uv" / "keep.txt").read_text() == "not ours"
        assert jb.clear_marker() != marker
        marker = jb.clear_marker()
        assert jb.clear_cache() == 0
        assert jb.clear_marker() != marker
        elsewhere = Path(other, "something-else")
        elsewhere.mkdir()
        (elsewhere / "file").write_text("x")
        real = jb.cache_dir
        jb.cache_dir = lambda: str(elsewhere)
        try:
            assert jb.clear_cache() == 0 and (elsewhere / "file").exists()
        finally:
            jb.cache_dir = real


def test_the_clear_cache_command_reports_what_it_removed():
    with tempfile.TemporaryDirectory() as base:
        Path(base, "jira-rex").mkdir()
        Path(base, "jira-rex", "a.json").write_text("x")
        script = Path(__file__).resolve().parent.parent / "jira_rex" / "__main__.py"
        env = {**os.environ, "XDG_CACHE_HOME": base}
        run = lambda: subprocess.run([sys.executable, str(script), "clear-cache"], env=env, capture_output=True, text=True)  # noqa: E731
        assert run().stdout.strip() == "Cleared 1 saved file"
        assert run().stdout.strip() == "Nothing was saved"


def test_the_backlog_of_a_board_has_its_own_cache_and_ignores_the_board_columns():
    with isolated():
        jb.use_project({"PROJECT": "ABC", "JQL": "project = ABC", "BOARD": "9"})
        try:
            main, backlog = jb.Board(), jb.Board(backlog=True)
            assert backlog.backlog_id == "9" and backlog.board_id == "" and main.board_id == "9"
            assert backlog.cache_file != main.cache_file
            jb.use_project({"PROJECT": "ABC", "JQL": "project = ABC", "BOARD": "9", "BACKLOG_JQL": "labels = later"})
            assert jb.Board(backlog=True).backlog_id == ""
        finally:
            jb.use_project({})


def test_downloaded_attachments_are_pruned_like_the_rest_of_the_cache():
    with isolated():
        folder = os.path.join(jb.cache_dir(), "attachments")
        os.makedirs(folder, exist_ok=True)
        now = 2_000_000_000.0
        for n in range(4):
            path = os.path.join(folder, f"{n}.bin")
            open(path, "w").write("x")
            os.utime(path, (now - n * 86400, now - n * 86400))
        old = os.path.join(folder, "99.png")
        open(old, "w").write("x")
        os.utime(old, (now - 40 * 86400, now - 40 * 86400))
        jb.prune_cache(now, attachments=3)
        assert sorted(os.listdir(folder)) == ["0.bin", "1.bin", "2.bin"]


def test_a_bigger_file_stays_in_the_cache_for_fewer_days():
    assert [jb.lifetime_days(size) for size in (0, 999_999, 1_000_000, 9_999_999, 10_000_000)] == [30, 30, 7, 7, 1]
    assert jb.lifetime_days(5_000_000, days=3) == 3  # never longer than the limit given
    with isolated():
        folder = os.path.join(jb.cache_dir(), "attachments")
        os.makedirs(folder, exist_ok=True)
        now = 2_000_000_000.0
        for name, size, age in (("1.bin", 10, 20), ("2.bin", 2_000_000, 20), ("3.bin", 2_000_000, 5), ("4.bin", 11_000_000, 2)):
            path = os.path.join(folder, name)
            with open(path, "wb") as f:
                f.write(b"x" * size)
            os.utime(path, (now - age * 86400, now - age * 86400))
        jb.prune_cache(now)
        assert sorted(os.listdir(folder)) == ["1.bin", "3.bin"]  # 20 days is old for 2 MB, 2 days for 11 MB


def test_the_cache_drops_its_oldest_files_while_it_holds_more_than_the_size_limit():
    with isolated():
        folder = os.path.join(jb.cache_dir(), "attachments")
        os.makedirs(folder, exist_ok=True)
        now = 2_000_000_000.0
        for n in range(4):
            path = os.path.join(folder, f"{n}.bin")
            with open(path, "wb") as f:
                f.write(b"x" * 100)
            os.utime(path, (now - (4 - n) * 3600, now - (4 - n) * 3600))
        assert jb.prune_cache(now, max_bytes=250) == 2
        assert sorted(os.listdir(folder)) == ["2.bin", "3.bin"]


def test_the_cache_prunes_once_a_day_even_when_the_board_restarts():
    with isolated():
        now = 2_000_000_000.0
        folder = os.path.join(jb.cache_dir(), "tickets")
        os.makedirs(folder, exist_ok=True)
        old = os.path.join(folder, "AB-1.json")
        open(old, "w").write("{}")
        os.utime(old, (now - 40 * 86400, now - 40 * 86400))
        assert jb.prune_daily(now) == 1 and not os.path.exists(old)
        open(old, "w").write("{}")
        os.utime(old, (now - 40 * 86400, now - 40 * 86400))
        assert jb.prune_daily(now + 3600) == 0 and os.path.exists(old)  # pruned an hour ago
        assert jb.prune_daily(now + 86400 + 1) == 1 and not os.path.exists(old)


def test_every_folder_the_board_makes_in_the_cache_is_private():
    with isolated():
        if os.path.isdir(jb.cache_dir()):
            jb.shutil.rmtree(jb.cache_dir())
        jb.write_ticket("AB-1", {"key": "AB-1"})  # the first write makes the cache folder and tickets/
        for folder in (jb.cache_dir(), os.path.join(jb.cache_dir(), "tickets")):
            assert os.stat(folder).st_mode & 0o777 == 0o700, folder


def test_the_cache_is_private_and_avatars_download_only_over_https():
    with isolated(), mock.patch.object(jb, "_lock", []), mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("REX_BLOCK", None)
        os.makedirs(jb.cache_dir(), mode=0o755, exist_ok=True)
        jb.take_board_lock()
        assert os.stat(jb.cache_dir()).st_mode & 0o777 == 0o700
        jb._lock.pop().close()
    ran = []
    with isolated(), mock.patch.object(jb.subprocess, "run", lambda cmd, **k: ran.append(cmd) or subprocess.CompletedProcess(cmd, 1)):
        jb.fetch_avatar({"accountId": "a1", "avatarUrls": {"48x48": "https://avatar.example/a.png"}})
    assert ran[0][-2:] == ["--", "https://avatar.example/a.png"] and "=https" in ran[0]


def test_old_cache_files_are_removed_and_only_inside_the_cache():
    with isolated():
        base = jb.cache_dir()
        for folder in ("tickets", "avatars"):
            os.makedirs(os.path.join(base, folder), exist_ok=True)
        now = 2_000_000_000.0

        def make(path, age_days):
            open(path, "w").write("{}")
            os.utime(path, (now - age_days * 86400, now - age_days * 86400))

        make(os.path.join(base, "tickets", "AB-1.json"), 40)  # old
        for n in range(2, 6):
            make(os.path.join(base, "tickets", f"AB-{n}.json"), n)  # recent; AB-5 is the oldest of them
        make(os.path.join(base, "avatars", "0123456789abcdef.png"), 40)
        make(os.path.join(base, "0123456789ab.json"), 40)  # an old board cache file
        make(os.path.join(base, "views.json"), 40)  # not a board cache file: kept
        make(os.path.join(base, "tickets", "notes.txt"), 40)  # not a ticket file: kept
        assert jb.prune_cache(now, days=30, tickets=3) == 4
        left = sorted(os.listdir(os.path.join(base, "tickets")))
        assert left == ["AB-2.json", "AB-3.json", "AB-4.json", "notes.txt"] and os.path.exists(os.path.join(base, "views.json"))


def test_web_previews_are_pruned_like_the_rest_of_the_cache():
    with isolated():
        jb.write_preview("https://a.example/1", {})
        folder = os.path.dirname(jb.preview_file("x"))
        now = 2_000_000_000.0
        for n in range(4):
            path = jb.preview_file(f"https://a.example/{n + 10}")
            open(path, "w").write("{}")
            os.utime(path, (now - n * 86400, now - n * 86400))
        old = os.path.join(folder, f"{0:016x}.json")
        open(old, "w").write("{}")
        os.utime(old, (now - 40 * 86400, now - 40 * 86400))
        os.utime(jb.preview_file("https://a.example/1"), (now - 50 * 86400, now - 50 * 86400))
        jb.prune_cache(now, previews=3)
        assert len(os.listdir(folder)) == 3 and not os.path.exists(old)


def test_the_cache_keeps_a_limited_number_of_avatars_and_removes_old_temporary_files():
    with isolated():
        base = jb.cache_dir()
        os.makedirs(os.path.join(base, "avatars"), exist_ok=True)
        now = 2_000_000_000.0

        def make(path, age_days):
            open(path, "w").write("x")
            os.utime(path, (now - age_days * 86400, now - age_days * 86400))

        for n in range(4):
            make(os.path.join(base, "avatars", f"{n:016x}.png"), n)  # 3 is the oldest
        make(os.path.join(base, "views.json.tmp"), 2)  # a write that a crash cut short
        make(os.path.join(base, "avatars", "0000000000000009.png.bmp"), 2)
        make(os.path.join(base, "boards.json.tmp"), 0)  # a write in progress
        assert jb.prune_cache(now, avatars=3) == 3
        assert sorted(os.listdir(os.path.join(base, "avatars"))) == [f"{n:016x}.png" for n in range(3)]
        assert os.listdir(base).count("boards.json.tmp") == 1 and "views.json.tmp" not in os.listdir(base)


def test_two_threads_never_share_the_temporary_file_of_a_write_and_prune_removes_a_left_over_one():
    names = []
    others = threading.Thread(target=lambda: names.append(jb.temp_path("/x/AB-1.json")))
    others.start()
    others.join()
    mine = jb.temp_path("/x/AB-1.json")
    assert names[0] != mine and mine != jb.temp_path("/x/AB-2.json")
    assert mine.startswith("/x/AB-1.json.") and mine.endswith(".tmp")
    with isolated():
        folder = os.path.join(jb.cache_dir(), "tickets")
        jb.write_ticket("AB-1", {"key": "AB-1"})
        now = time.time() + 5 * 86400
        old, recent = (jb.temp_path(os.path.join(folder, name)) for name in ("AB-1.json", "AB-2.json"))
        for left_over, age_days in ((old, 3), (recent, 0)):
            open(left_over, "w").write("x")
            os.utime(left_over, (now - age_days * 86400, now - age_days * 86400))
        jb.prune_cache(now, tickets=100)
        assert sorted(os.listdir(folder)) == sorted(["AB-1.json", os.path.basename(recent)])


def test_views_and_board_settings_of_old_boards_leave_their_files():
    with isolated():
        base = jb.cache_dir()
        os.makedirs(base, exist_ok=True)
        open(os.path.join(base, "views.json"), "w").write(json.dumps({"0123456789ab.json": {"ci": 1}, "gone00000000.json": {"ci": 2}}))
        open(os.path.join(base, "0123456789ab.json"), "w").write("{}")
        b = board([card("A-1", "In Dev")])
        jb.save_view(b)
        assert set(jb.read_views()) == {"0123456789ab.json", os.path.basename(b.cache_file)}  # the board file of "gone" is gone
        jb.write_boards_cache({"settings": {"1": {"fetched": 0, "settings": {}}, "2": {"fetched": time.time(), "settings": {}}}})
        with mock.patch.object(jb, "board_settings", lambda email, board_id, done_days="": {"NAME": "new"}):
            jb.cached_board_settings("me@example.com", 3)
        assert set(jb.read_boards_cache()["settings"]) == {"2", "3"}


if __name__ == "__main__":
    run(globals())
