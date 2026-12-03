"""The main loop: mouse reports, keys, idle work and crashes."""

import curses
import json
import os
import sys
import time
from unittest import mock

from support import agent, board, isolated, jb, keys_board, run, screen

from jira_rex import keymap


class Screen:
    """Feeds read_mouse the bytes that follow an ESC."""

    def __init__(self, text):
        self.keys = [ord(ch) for ch in text]

    def timeout(self, ms):
        pass

    def getch(self):
        return self.keys.pop(0) if self.keys else -1


def test_read_mouse_parses_sgr_reports():
    assert jb.read_mouse(Screen("[<0;31;6M")) == ("press", 30, 5)
    assert jb.read_mouse(Screen("[<0;5;6m")) == ("release", 4, 5)
    assert jb.read_mouse(Screen("[<64;5;6M")) == ("up", 4, 5)
    assert jb.read_mouse(Screen("[<65;5;6M")) == ("down", 4, 5)
    assert jb.read_mouse(Screen("[<32;7;6M")) == ("drag", 6, 5)
    assert jb.read_mouse(Screen("[<35;7;6M")) == ("move", 6, 5)
    assert jb.read_mouse(Screen("[<2;5;6M")) == ("context", 4, 5)
    assert jb.read_mouse(Screen("")) is None


def test_read_mouse_tells_a_plain_esc_from_other_input():
    assert jb.read_mouse(Screen("[<1;5;6M")) == ("other", 4, 5)
    assert jb.read_mouse(Screen("x")) == ("other", 0, 0)
    assert jb.read_mouse(Screen("[<12")) == ("other", 0, 0)
    assert jb.read_mouse(Screen("[<a;b;cM")) == ("other", 0, 0)


def test_read_mouse_parses_horizontal_wheel_reports():
    assert jb.read_mouse(Screen("[<66;5;6M")) == ("left", 4, 5)
    assert jb.read_mouse(Screen("[<67;5;6M")) == ("right", 4, 5)


def test_handle_key_moves_the_selection_and_quits():
    b = keys_board()
    assert jb.handle_key(None, b, {}, ord("j")) is b and b.current()["key"] == "A-2"
    jb.handle_key(None, b, {}, ord("h"))
    assert b.ci == 0 and b.current()["key"] == "A-3"
    assert jb.handle_key(None, b, {}, ord("q")) is None  # without Rex there is no window to hide
    assert jb.handle_key(None, b, {}, ord("Q")) is None
    empty = board([], layout=None)
    assert jb.handle_key(None, empty, {}, ord("j")) is empty and jb.handle_key(None, empty, {}, ord("q")) is None
    assert jb.handle_key(None, empty, {}, ord("Q")) is None


def test_the_search_is_forgotten_when_the_board_ends_or_the_user_leaves_it_but_not_when_it_only_hides():
    b = keys_board()
    b.row = {1: 1}
    b.search = "A-2"
    assert [c["key"] for c in b.columns()[b.ci].cards] == ["A-2"] and b.current()["key"] == "A-2"
    with mock.patch.object(jb, "rex", lambda *a: ""), mock.patch.dict(os.environ, {"REX_BLOCK": "board-block"}):
        assert jb.handle_key(None, b, {}, ord("q")) is b and b.search == "A-2"  # hiding keeps it
        assert jb.handle_key(None, b, {}, ord("Q")) is None
    assert b.search == "" and b.current()["key"] == "A-2"  # the selected card stays selected in the full list
    b.search = "A-2"
    with mock.patch.dict(os.environ, {"REX_BLOCK": ""}):
        assert jb.handle_key(None, b, {}, ord("q")) is None and b.search == ""  # without Rex, q ends the board
    for key in ("o", "i", "v", "c"):
        b.search = "A-2"
        with (
            mock.patch.object(jb, "open_url"),
            mock.patch.object(jb, "ticket_url", lambda key: "https://x/" + key),
            mock.patch.object(jb, "start_agent"),
            mock.patch.object(jb, "open_in_pane"),
            mock.patch.object(jb, "try_wait_for", lambda *a: []),
        ):
            jb.handle_key(None, b, {}, ord(key))
        assert b.search == "" and b.current()["key"] == "A-2", key
    b.search = "A"
    with mock.patch.object(jb, "copy"), mock.patch.object(jb, "ticket_url", lambda key: "https://x/" + key):
        jb.handle_key(None, b, {}, ord("u"))
    assert b.search == "A"  # a key that stays on the board keeps it


def test_home_and_end_select_the_first_and_the_last_card_of_the_column():
    b = keys_board()
    assert jb.handle_key(None, b, {}, curses.KEY_END) is b and b.current()["key"] == "A-2"
    assert jb.handle_key(None, b, {}, curses.KEY_HOME) is b and b.current()["key"] == "A-1"
    assert jb.handle_key(None, b, {}, curses.KEY_HOME) is b and b.current()["key"] == "A-1"
    empty = board([], layout=None)
    assert jb.handle_key(None, empty, {}, curses.KEY_END) is empty  # an empty board has nothing to select


def test_in_rex_q_and_esc_hide_the_window_and_only_big_q_quits():
    calls = []

    def fake_rex(*args):
        calls.append(args)
        return ""

    b = keys_board()
    with mock.patch.object(jb, "rex", fake_rex), mock.patch.dict(os.environ, {"REX_BLOCK": "board-block"}):
        assert jb.handle_key(None, b, {}, ord("q")) is b and calls == [("do", "jira_hide")]  # it hides, and the board keeps running
        assert jb.handle_key(None, b, {}, ord("Q")) is None and len(calls) == 1  # Q ends the board without asking Rex
        calls.clear()
        with mock.patch.object(jb, "read_mouse", lambda screen: None):
            b.marked, b.search = {"A-1"}, "x"
            assert jb.handle_key(None, b, {}, 27) is b and not b.marked and b.search == "x" and calls == []  # the marks first
            assert jb.handle_key(None, b, {}, 27) is b and b.search == "" and calls == []  # then the search
            assert jb.handle_key(None, b, {}, 27) is b and calls == [("do", "jira_hide")]  # then the window
            empty = board([], layout=None)
            calls.clear()
            assert jb.handle_key(None, empty, {}, 27) is empty and calls == [("do", "jira_hide")]  # also with no columns


def test_without_rex_esc_keeps_the_board_open_and_a_failed_hide_says_why():
    b = keys_board()
    with mock.patch.object(jb, "read_mouse", lambda screen: None):
        assert jb.handle_key(None, b, {}, 27) is b  # nothing to hide, and Esc never ends the board
    with (
        mock.patch.object(jb, "rex", mock.Mock(side_effect=RuntimeError("no action jira_hide"))),
        mock.patch.dict(os.environ, {"REX_BLOCK": "board-block"}),
    ):
        assert jb.handle_key(None, b, {}, ord("q")) is b and "Could not hide the board: no action jira_hide" in b.msg


def inspected(focused):
    """What `rex session inspect` says about a window with the board and a shell, when `focused` has focus."""
    window = {"focused_block_id": focused, "layers": [{"blocks": [{"block_id": "shell-block"}]}, {"blocks": [{"block_id": "board-block"}]}]}
    return json.dumps({"windows": [{"focused_block_id": "elsewhere", "layers": [{"blocks": [{"block_id": "other"}]}]}, window]})


def test_v_hides_the_board_and_splits_a_pane_to_the_right_of_the_block_that_was_active_before():
    calls = []

    def fake_rex(*args):
        calls.append(args)
        return inspected("shell-block") if args[0] == "session" else ""

    b = keys_board()
    env = {"REX_BLOCK": "board-block", "JIRA_BOARD_REPO": "/work", "HOME": "/home/me"}
    with (
        mock.patch.object(jb, "rex", fake_rex),
        mock.patch.object(jb, "show_details", lambda *a: calls.append(("details",))),
        mock.patch.dict(os.environ, env),
    ):
        jb.handle_key(None, b, {}, ord("v"))
    assert [c[0] for c in calls] == ["do", "session", "split"] and calls[0] == ("do", "jira_hide")
    split = calls[2]
    assert split[:5] == ("split", "-b", "shell-block", "--focus=false", "--") and split[5] == "env" and "JIRA_BOARD_REPO=/work" in split
    assert not any(arg.startswith("HOME=") for arg in split)
    assert split[-2:] == ("view", "A-1") and split[-3].endswith("jira_rex")


def test_the_pane_waits_until_the_board_has_hidden_and_gives_up_when_it_never_does():
    answers = [inspected("board-block"), inspected("board-block"), inspected("shell-block")]
    with mock.patch.object(jb, "rex", lambda *args: answers.pop(0)), mock.patch.object(jb.time, "sleep", lambda seconds: None):
        assert jb.block_beside_board("board-block") == "shell-block" and answers == []
    with mock.patch.object(jb, "rex", lambda *args: inspected("board-block")), mock.patch.object(jb.time, "sleep", lambda seconds: None):
        try:
            jb.block_beside_board("board-block")
        except RuntimeError as e:
            assert "no block" in str(e)


def test_v_says_it_needs_rex_and_shows_the_board_again_when_the_pane_cannot_start():
    b = keys_board()
    jb.handle_key(None, b, {}, ord("v"))
    assert b.msg == "Showing a ticket in a pane needs Rex"
    calls = []

    def fake_rex(*args):
        calls.append(args)
        if args[0] == "split":
            raise RuntimeError("no block")
        return inspected("shell-block") if args[0] == "session" else ""

    with mock.patch.object(jb, "rex", fake_rex), mock.patch.dict(os.environ, {"REX_BLOCK": "board-block"}):
        jb.handle_key(None, b, {}, ord("v"))
    assert [c[:2] for c in calls] == [("do", "jira_hide"), ("session", "inspect"), ("split", "-b"), ("do", "jira_open")]
    assert "no block" in b.msg


def test_view_mode_shows_one_ticket_without_the_board_lock_and_refuses_a_bad_key():
    shown, ended = [], []
    with isolated(), mock.patch.object(sys, "argv", ["jira-rex", "view", "AB-1"]):
        with (
            mock.patch.object(jb.curses, "wrapper", lambda func, *args: shown.append((func.__name__, args))),
            mock.patch.object(jb, "take_board_lock", side_effect=AssertionError("view takes no lock")),
            mock.patch.object(jb, "kitty_supported", lambda: True),
            mock.patch.object(jb.os, "write", lambda *a: 0),
            mock.patch.object(jb, "hard_exit", lambda status: ended.append(status)),
        ):
            jb.main()
        assert shown == [("run_details", ("AB-1",))] and not jb.KITTY and ended == [0]  # no avatars in the pane
        with mock.patch.object(sys, "argv", ["jira-rex", "view", "../x"]):
            try:
                jb.main()
            except SystemExit as e:
                assert e.code == 1


def test_closing_the_board_does_not_wait_for_a_call_to_jira_that_is_still_running():
    ended = []
    with (
        isolated(),
        mock.patch.object(sys, "argv", ["jira-rex"]),
        mock.patch.object(jb, "hard_exit", lambda status: ended.append(status)),
        mock.patch.object(jb, "take_board_lock", lambda *a: (True, "")),
        mock.patch.object(jb, "kitty_supported", lambda: False),
        mock.patch.object(jb, "report_status", lambda *a: None),
        mock.patch.object(jb.os, "write", lambda *a: 0),
    ):
        with mock.patch.object(jb.curses, "wrapper", lambda func, *args: None):
            jb.main()
        with mock.patch.object(jb.curses, "wrapper", side_effect=RuntimeError("boom")), mock.patch("builtins.input", lambda *a: ""):
            jb.main()
        with mock.patch.object(jb.curses, "wrapper", side_effect=KeyboardInterrupt):
            jb.main()
    assert ended == [0, 3, 130]  # every way out ends the process at once, with its own status


def test_the_process_exits_at_once_even_while_a_pool_thread_still_waits_for_the_network():
    import subprocess
    import textwrap

    code = textwrap.dedent(
        """
        import concurrent.futures, sys, time
        sys.path.insert(0, ".")
        from jira_rex import mainloop

        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        pool.submit(time.sleep, 30)  # a slow call to Jira
        time.sleep(0.2)
        mainloop.hard_exit(0)
        """
    )
    started = time.monotonic()
    done = subprocess.run(
        [sys.executable, "-I", "-c", code], cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))), check=False, timeout=20
    )
    assert done.returncode == 0 and time.monotonic() - started < 10


def test_the_bottom_line_names_the_key_that_hides_in_rex_and_the_one_that_quits():
    with mock.patch.dict(os.environ, {"REX_BLOCK": "board-block"}):
        assert jb.key_help().endswith("N new · q hide · Q quit")
    assert jb.key_help().endswith("N new · q quit")


def test_g_opens_the_ticket_named_by_the_key_even_on_an_empty_board():
    opened = []
    with isolated(PROJECT="AB"):
        b = board([])
        for answer, expected in [("ab-12", ["AB-12"]), ("7", ["AB-7"]), ("nonsense", []), (None, [])]:
            opened.clear()
            b.msg = ""
            with (
                mock.patch.object(jb, "ask", lambda *a, answer=answer, **k: answer),
                mock.patch.object(jb, "show_details", lambda s, board, key: opened.append(key)),
            ):
                assert jb.handle_key(screen(), b, {}, ord("g")) is b
            assert opened == expected
        assert b.msg == "" and jb.handle_key(screen(), b, {}, ord("e")) is b


def test_a_crash_is_written_to_a_log_that_stays_small():
    with isolated():
        for _ in range(3):
            try:
                raise ValueError("x" * 30_000)
            except ValueError:
                path = jb.crash_log()
        text = open(path).read()
        assert "ValueError" in text and len(text) < 60_000


def test_an_idle_board_redraws_once_a_second_and_at_once_after_a_change():
    b = keys_board()
    assert not jb.should_draw(False, b, 10.5, 10.0) and jb.should_draw(False, b, 11.0, 10.0)
    assert jb.should_draw(True, b, 10.1, 10.0)
    b.busy = {"A-1": "move"}  # a spinner turns
    assert jb.should_draw(False, b, 10.1, 10.0)
    b.busy, b.agents = {}, {"A-2": agent("working")}
    assert jb.should_draw(False, b, 10.1, 10.0)  # an agent's spinner turns
    b.agents = {"A-2": agent("idle")}
    assert not jb.should_draw(False, b, 10.1, 10.0) and jb.should_draw(False, b, 11.0, 10.0)


def test_every_command_has_keys_and_no_key_runs_two_commands():
    names = [command.name for command in jb.COMMANDS]
    assert len(names) == len(set(names)) and set(jb.BINDINGS) == set(names)
    keys = [code for codes, _ in jb.BINDINGS.values() for code in codes]
    assert len(keys) == len(set(keys))


def test_every_ticket_command_has_a_handler_and_every_command_with_help_a_key_label():
    ticket = {command.name for command in jb.COMMANDS if command.ticket}
    assert set(jb.TICKET_HANDLERS) == ticket
    assert all(jb.BINDINGS[command.name][1] for command in jb.COMMANDS if command.help)
    assert jb.CHANGING_KEYS <= jb.TICKET_KEYS and jb.MANY_KEYS <= jb.CHANGING_KEYS


def test_the_help_lists_the_actions_of_the_commands_and_the_details_view_leaves_out_ranking():
    board_rows, details_rows = dict(jb.action_rows(False)), dict(jb.action_rows(True))
    assert board_rows["J K  S-↓ ↑"] == "move down / up in the column (or drag)" and "J K  S-↓ ↑" not in details_rows
    assert details_rows["N"] == "new subtask" and board_rows["N"] == "new ticket, with its fields"
    assert details_rows["H L  S-← →"] == "move to the previous / next status"


def test_the_commands_of_a_group_sit_together_in_the_menu_and_the_help():
    shown = [command for command in jb.COMMANDS if command.menu or command.help]
    assert all(command.group for command in shown)
    groups = [command.group for command in shown]
    assert [g for n, g in enumerate(groups) if n == 0 or g != groups[n - 1]] == list(dict.fromkeys(groups))  # no group comes back
    menu_groups = [jb.BY_NAME[name].group for _, _, name in keymap.menu_rows()]
    assert menu_groups == [command.group for command in jb.COMMANDS if command.menu]
    assert menu_groups == sorted(menu_groups, key=list(dict.fromkeys(menu_groups)).index)
    headings = [text for key, text in jb.action_rows(False) if not key]
    assert headings == ["Status and place", "People and state", "Content", "Links", "New and undo"]
    assert next(text for key, text in jb.action_rows(True) if not key) == "Status and place"


def test_a_group_heading_with_no_rows_left_is_dropped_from_the_help():
    rows = [("", "Actions"), ("", "Content"), ("C", "comment"), ("", "Links"), ("X", "link"), ("Z", "unlink")]
    assert jb.without(rows, frozenset({"link", "unlink"})) == rows[:3]
    assert jb.without(rows, frozenset({"comment"})) == [rows[0], *rows[3:]]
    assert jb.without(rows, frozenset({"comment", "link", "unlink"})) == rows[:1]


def test_z_hides_and_shows_the_unassigned_line_and_the_palette_asks_for_the_same():
    b = keys_board()
    with mock.patch.object(jb, "curses", mock.MagicMock()):
        assert jb.handle_key(screen(), b, {}, ord("z")) is b and jb.HIDE_UNASSIGNED and b.msg == '"unassigned" hidden'
        assert jb.handle_key(screen(), b, {}, ord("z")) is b and not jb.HIDE_UNASSIGNED and b.msg == '"unassigned" shown'
        assert jb.apply_request(b, {"toggle_unassigned": True}, 100.0) == ("", False) and jb.HIDE_UNASSIGNED
    assert jb.BINDINGS["toggle_unassigned"][0] == (ord("z"),)


def test_a_hidden_window_draws_only_after_a_change():
    b = keys_board()
    b.busy = {"A-1": "move"}
    jb.HIDDEN = True
    assert not jb.should_draw(False, b, 20.0, 10.0) and jb.should_draw(True, b, 10.1, 10.0)


def test_a_mouse_move_does_not_save_the_cards():
    b = keys_board()
    saved = []
    s = screen()
    with (
        mock.patch.object(jb, "read_mouse", lambda screen: ("move", 0, 0)),
        mock.patch.object(b, "save_cache", lambda: saved.append(1)),
    ):
        b.saved = ""
        b.view.moved = True
        jb.handle_key(s, b, {}, 27)
        assert saved == []
        b.view.moved = False
        jb.handle_key(s, b, {}, ord("j"))
        assert saved == [1]


def finished_change(key):
    return ("change", [key], {}, {}, None, "Saved", "Saving", "never")


def quit_screen(on_call=None, key=-1):
    """A screen whose getch calls `on_call(number)` first, so a test can finish a write while the board waits."""
    fake = mock.MagicMock()
    calls = []

    def getch():
        calls.append(len(calls))
        if on_call:
            on_call(len(calls))
        return key

    fake.getch.side_effect = getch
    fake.calls = calls
    return fake


def waiting_patches():
    return (
        mock.patch.object(jb, "draw", lambda *a, **k: None),
        mock.patch.object(jb, "read_mouse", lambda screen: None),
    )


def test_quitting_waits_for_the_writes_that_jira_still_works_on_and_then_quits():
    b = keys_board()
    b.busy = {"A-1": "update"}
    fake = quit_screen(lambda n: b.finished.append(finished_change("A-1")) if n == 3 else None)
    draw, mouse = waiting_patches()
    with draw, mouse:
        assert jb.handle_key(fake, b, {}, ord("Q")) is None
    assert len(fake.calls) == 3 and not b.busy


def test_the_wait_before_quitting_says_what_it_waits_for():
    b = keys_board()
    b.busy = {"A-1": "update", "A-2": "move"}
    seen = []
    fake = quit_screen(lambda n: b.busy.clear() if n == 2 else None)
    with (
        mock.patch.object(jb, "draw", lambda screen, board: seen.append(board.msg)),
        mock.patch.object(jb, "read_mouse", lambda screen: None),
    ):
        assert jb.handle_key(fake, b, {}, ord("Q")) is None
    assert "Waiting for Jira to finish: A-1, A-2" in seen[0]


def test_esc_during_the_wait_before_quitting_quits_at_once():
    b = keys_board()
    b.busy = {"A-1": "update"}
    fake = quit_screen(key=27)
    draw, mouse = waiting_patches()
    with draw, mouse:
        assert jb.handle_key(fake, b, {}, ord("Q")) is None
    assert len(fake.calls) == 1 and b.busy == {"A-1": "update"}


def test_quitting_with_nothing_busy_does_not_wait_or_touch_the_screen():
    b = keys_board()
    fake = quit_screen()
    assert jb.handle_key(fake, b, {}, ord("Q")) is None and not fake.calls and not fake.method_calls


def test_the_wait_before_quitting_ends_after_the_cap_when_jira_never_answers():
    b = keys_board()
    b.busy = {"A-1": "update"}
    fake = quit_screen()
    draw, mouse = waiting_patches()
    with draw, mouse, mock.patch.object(jb, "QUIT_WAIT_SECONDS", 0.05):
        assert jb.handle_key(fake, b, {}, ord("Q")) is None
    assert b.busy and fake.calls


def test_quitting_waits_for_the_writes_of_a_board_that_is_not_on_show():
    on_show, other = keys_board(), keys_board()
    other.busy = {"B-1": "move"}
    fake = quit_screen(lambda n: other.finished.append(finished_change("B-1")) if n == 2 else None)
    draw, mouse = waiting_patches()
    with draw, mouse:
        assert jb.handle_key(fake, on_show, {0: other, 1: on_show}, ord("Q")) is None
    assert not other.busy and len(fake.calls) == 2


def test_q_without_rex_waits_but_in_rex_it_only_hides():
    b = keys_board()
    b.busy = {"A-1": "update"}
    draw, mouse = waiting_patches()
    fake = quit_screen(lambda n: b.finished.append(finished_change("A-1")) if n == 2 else None)
    with draw, mouse, mock.patch.dict(os.environ, {"REX_BLOCK": ""}):
        assert jb.handle_key(fake, b, {}, ord("q")) is None
    assert not b.busy and len(fake.calls) == 2
    b.busy = {"A-1": "update"}
    fake = quit_screen()
    with mock.patch.object(jb, "rex", lambda *a: ""), mock.patch.dict(os.environ, {"REX_BLOCK": "board-block"}):
        assert jb.handle_key(fake, b, {}, ord("q")) is b
    assert not fake.calls and b.busy


def test_u_o_and_y_say_why_when_the_site_cannot_be_found_and_do_not_stop_the_board():
    def unauthorized(*args, **kwargs):
        raise RuntimeError("unauthorized: use acli jira auth login")

    for key in ("u", "o", "y"):
        b = keys_board()
        with (
            isolated(),
            mock.patch.object(jb, "acli", unauthorized),
            mock.patch.object(jb, "stored_login", dict),
            mock.patch.dict(os.environ, {"JIRA_BOARD_SITE": "", "JIRA_BOARD_AUTH": ""}),
            mock.patch.object(jb, "open_url"),
            mock.patch.object(jb, "copy"),
            mock.patch.object(jb, "pick", lambda *a, **k: None),
        ):
            jb.reset_login()
            assert jb.handle_key(screen(), b, {}, ord(key)) is b, key
        assert "unauthorized" in b.msg, (key, b.msg)


def test_u_and_o_use_the_site_that_the_cache_remembers_while_acli_is_logged_out():
    def unauthorized(*args, **kwargs):
        raise RuntimeError("unauthorized")

    b = keys_board()
    opened, copied = [], []
    with (
        isolated(_site=[], SITE_FALLBACK=lambda: "https://cached.atlassian.net"),
        mock.patch.object(jb, "acli", unauthorized),
        mock.patch.object(jb, "stored_login", dict),
        mock.patch.dict(os.environ, {"JIRA_BOARD_SITE": ""}),
        mock.patch.object(jb, "open_url", lambda board, url: opened.append(url)),
        mock.patch.object(jb, "copy", lambda board, text: copied.append(text)),
    ):
        jb.handle_key(screen(), b, {}, ord("o"))
        jb.handle_key(screen(), b, {}, ord("u"))
    assert opened == copied == [f"https://cached.atlassian.net/browse/{b.current()['key']}"]


class EscapeScreen:
    """A screen that answers like a terminal: it hands out the scripted bytes of a mouse report after an ESC, returns -1 when its
    timeout is positive and nothing is left, and fails the test when getch would block for ever (timeout -1, nothing left)."""

    def __init__(self, scripted, on_idle=None):
        self.scripted = [ord(ch) for ch in scripted]
        self.on_idle = on_idle
        self.ms = -1
        self.idle_calls = 0

    def timeout(self, ms):
        self.ms = ms

    def getmaxyx(self):
        return (40, 100)

    def getch(self):
        if self.scripted:
            return self.scripted.pop(0)
        assert self.ms > 0, "getch would block for ever: the wait did not set its timeout again after the mouse report"
        self.idle_calls += 1
        if self.on_idle:
            self.on_idle(self.idle_calls)
        return -1


MOUSE_REPORT = "\x1b[<64;5;5M"


def test_a_mouse_report_during_the_wait_before_quitting_does_not_stop_the_spinner_or_the_cap():
    b = keys_board()
    b.busy = {"A-1": "update"}
    fake = EscapeScreen(MOUSE_REPORT)
    with mock.patch.object(jb, "draw", lambda *a, **k: None), mock.patch.object(jb, "QUIT_WAIT_SECONDS", 0.05):
        assert jb.handle_key(fake, b, {}, ord("Q")) is None
    assert b.busy and fake.idle_calls and fake.ms == -1  # the cap ended the wait, and the screen blocks for keys again


def test_a_mouse_report_during_the_wait_before_quitting_does_not_hide_a_write_that_finishes():
    b = keys_board()
    b.busy = {"A-1": "update"}
    fake = EscapeScreen(MOUSE_REPORT, lambda n: b.finished.append(finished_change("A-1")) if n == 2 else None)
    with mock.patch.object(jb, "draw", lambda *a, **k: None):
        assert jb.handle_key(fake, b, {}, ord("Q")) is None
    assert not b.busy and fake.idle_calls == 2


if __name__ == "__main__":
    run(globals())
