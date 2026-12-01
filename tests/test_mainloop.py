"""The main loop: mouse reports, keys, idle work and crashes."""

import os
from unittest import mock

from support import agent, board, isolated, jb, keys_board, run, screen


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
    assert jb.read_mouse(Screen("")) is None


def test_read_mouse_tells_a_plain_esc_from_other_input():
    assert jb.read_mouse(Screen("[<2;5;6M")) == ("other", 4, 5)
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


if __name__ == "__main__":
    run(globals())
