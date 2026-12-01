"""Popups, lists, the help and waiting for work."""

import os
from pathlib import Path
from unittest import mock

from support import ME, OTHER, PEOPLE, board, card, isolated, jb, run, screen


def test_fuzzy_score_accepts_subsequences_and_prefers_tight_matches():
    assert jb.fuzzy_score("zzz", "Zed") is None
    assert jb.fuzzy_score("ZD", "Zed zed@example.com") is not None
    assert jb.fuzzy_score("bob", "Bob bob@example.com") > jb.fuzzy_score("bob", "Barbara Obi bob@example.com")
    assert jb.fuzzy_score("a", "") is None


def test_fuzzy_filter_ranks_matches_and_keeps_order_without_a_query():
    entries = jb.assignee_entries("me@example.com", PEOPLE, {})
    assert jb.fuzzy_filter(entries, "") == entries
    assert [e["value"] for e in jb.fuzzy_filter(entries, "bob")] == ["b"]
    assert [e["value"] for e in jb.fuzzy_filter(entries, "unas")] == ["unassigned"]
    assert [e["value"] for e in jb.fuzzy_filter(entries, "zed@")] == ["z"]
    assert jb.fuzzy_filter(entries, "qqq") == []


def test_pick_person_returns_none_on_enter_when_nothing_matches():
    entries = [{"value": "1", "name": "Alpha board"}]
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "KITTY", False):
        assert jb.pick_person(screen(["z", "z", "\n"]), "Boards", entries, allow_text=False) is None
        assert jb.pick_person(screen(["\n"]), "Boards", [], allow_text=False) is None


def test_choose_filter_sets_several_values_clears_and_cancels():
    b = board([{**card("A-1", "In Dev"), "labels": ["web"]}])
    picks, ticks = [], []
    with (
        mock.patch.object(jb, "pick", lambda s, title, options: picks.pop(0)),
        mock.patch.object(jb, "pick_many", lambda s, title, options, chosen, avatars=None: ticks.pop(0)),
    ):
        picks[:], ticks[:] = ["assignee"], [["me", "unassigned"]]
        jb.choose_filter(None, b)
        assert b.facets == {"assignee": ["me", "unassigned"]}
        picks[:], ticks[:] = ["assignee"], [None]  # cancelled: no change
        jb.choose_filter(None, b)
        assert b.facets == {"assignee": ["me", "unassigned"]}
        picks[:], ticks[:] = ["assignee"], [[]]  # nothing ticked: no assignee filter
        jb.choose_filter(None, b)
        assert b.facets == {}
        b.facets = {"type": ["Bug"], "assignee": ["me"]}
        picks[:] = ["clear"]
        jb.choose_filter(None, b)
        assert b.facets == {}


def test_the_assignee_filter_lists_the_account_behind_each_row():
    b = board([card("A-1", "In Dev", ME), card("A-2", "In Dev", OTHER), card("A-3", "In Dev")])
    assert jb.facet_people(b, "assignee") == {
        ME["accountId"]: ME["accountId"],
        "me": ME["accountId"],
        OTHER["accountId"]: OTHER["accountId"],
    }
    assert jb.facet_people(b, "type") == {}


def test_a_list_shows_the_avatars_of_its_people_and_keeps_the_board_avatars_around_it():
    options = [("Mine  (1)", "me"), ("Unassigned  (2)", "unassigned"), ("Other  (1)", "a2")]
    fake = mock.MagicMock()
    fake.newwin.return_value.getbegyx.return_value = (5, 10)
    fake.newwin.return_value.getmaxyx.return_value = (20, 40)
    sent = []
    with (
        isolated(KITTY=True),
        mock.patch.object(jb, "curses", fake),
        mock.patch.object(os, "write", side_effect=lambda fd, data: sent.append(data) or len(data)),
    ):
        for person in (ME, OTHER):
            path = jb.avatar_path(person["accountId"])
            os.makedirs(os.path.dirname(path), exist_ok=True)
            Path(path).write_bytes(b"png")
        jb.begin_avatars()
        jb._wanted[:] = [("beside", 2, 0, 2, 1), ("under", 6, 12, 2, 1)]  # the board's, drawn before the list opened
        jb.pick_many(screen(["\n"]), "Assignee", options, [], {"me": ME["accountId"], "a2": OTHER["accountId"]})
        assert jb._wanted == [
            ("beside", 2, 0, 2, 1),
            (jb.avatar_path(ME["accountId"]), 5 + 3, 10 + 2 + 4, 2, 1),
            (jb.avatar_path(OTHER["accountId"]), 5 + 3 + 2, 10 + 2 + 4, 2, 1),
        ]
        assert jb._placed == jb._wanted  # shown with the frame, not left for the board's next one


def test_the_assign_list_puts_a_big_avatar_before_each_person():
    entries = [{"value": ME["accountId"], "name": "Me", "person": ME}, {"value": "unassigned", "name": "Unassigned"}]
    fake = mock.MagicMock()
    fake.newwin.return_value.getbegyx.return_value = (5, 10)
    fake.newwin.return_value.getmaxyx.return_value = (20, 40)
    with isolated(KITTY=True), mock.patch.object(jb, "curses", fake), mock.patch.object(os, "write", lambda fd, data: len(data)):
        path = jb.avatar_path(ME["accountId"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Path(path).write_bytes(b"png")
        jb.begin_avatars()
        assert jb.pick_person(screen(["\n"]), "Assign", entries, allow_text=False) == ME["accountId"]
        assert jb._wanted == [(path, 5 + 3, 10 + 2, jb.AVATAR_COLS, jb.PERSON_ROWS)]


def test_the_checklist_ticks_rows_with_space_and_applies_with_enter():
    options = [("Mine  (1)", "me"), ("Unassigned  (2)", "unassigned"), ("Other  (1)", "a2")]
    fake = mock.MagicMock()
    down = fake.KEY_DOWN
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_mouse", lambda s: None):
        assert jb.pick_many(screen([" ", down, " ", down, down, " ", " ", "\n"]), "Assignee", options, []) == ["me", "unassigned"]
        assert jb.pick_many(screen([down, " ", "\x1b"]), "Assignee", options, ["me"]) is None  # Esc cancels
        assert jb.pick_many(screen([" ", "\n"]), "Assignee", options, ["me", "a2"]) == ["a2"]
        # Typing searches; Space then ticks the best match, not the row that was there before.
        assert jb.pick_many(screen(["o", "t", "h", " ", "\n"]), "Assignee", options, []) == ["a2"]


def test_every_list_searches_as_you_type_and_esc_clears_the_search_first():
    options = [("To Do", "To Do"), ("In Dev", "In Dev"), ("In Review", "In Review"), ("Done", "Done")]
    assert [v for _, v in jb.search_options(options, "rev")] == ["In Review"]
    assert [v for _, v in jb.search_options(options, "")] == ["To Do", "In Dev", "In Review", "Done"]
    assert jb.search_options(options, "zzz") == []
    fake = mock.MagicMock()
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_mouse", lambda s: None):
        assert jb.pick(screen(["d", "e", "v", "\n"]), "Status", options) == "In Dev"
        assert jb.pick(screen([fake.KEY_DOWN, fake.KEY_DOWN, "\n"]), "Status", options) == "In Review"
        assert jb.pick(screen(["j", "\n"]), "Status", options) is None  # j is a letter now: it searches, and nothing has a j
        assert jb.pick(screen(["z", "\n"]), "Status", options) is None  # no match: nothing to choose
        assert jb.pick(screen(["x", "\x1b", "\n"]), "Status", options) == "To Do"  # Esc cleared the search
        assert jb.pick(screen(["\x1b"]), "Status", options) is None
    # On a 40-row screen the popup of 4 options starts at row 15 and its rows at row 18, so row 19 is "In Dev".
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_mouse", lambda s: ("press", 50, 19)):
        assert jb.pick(screen(["\x1b"]), "Status", options) == "In Dev"
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_mouse", lambda s: ("press", 0, 0)):
        assert jb.pick(screen(["\x1b"]), "Status", options) is None  # a click outside the popup cancels


def test_help_has_two_columns_when_there_is_room():
    assert jb.help_columns(0) == [jb.KEYS]
    navigation, actions = jb.help_columns(40)
    assert navigation[0] == ("", "Navigation") and actions[0] == ("", "Actions")
    keys = [k for k, _ in jb.KEYS if k]
    assert len(keys) == len(set(keys))


def test_show_puts_every_window_on_screen_in_one_synchronized_update():
    calls = []
    fake = mock.MagicMock()
    fake.doupdate.side_effect = lambda: calls.append("doupdate")
    first, second = mock.MagicMock(), mock.MagicMock()
    first.noutrefresh.side_effect = lambda: calls.append("first")
    second.noutrefresh.side_effect = lambda: calls.append("second")
    with (
        mock.patch.object(jb, "curses", fake),
        mock.patch.object(jb, "SYNC", True),
        mock.patch.object(jb.os, "write", lambda fd, data: calls.append(data)),
    ):
        jb.show(first, second)
    assert calls == ["first", "second", jb.SYNC_ON, "doupdate", jb.SYNC_OFF]


def test_a_list_popup_keeps_its_size_while_you_type():
    fake = mock.MagicMock()
    options = [(name, name) for name in ("Highest", "High", "Medium", "Low", "Lowest")]
    with mock.patch.object(jb, "curses", fake):
        assert jb.list_popup(screen(["p", "s", "\n"]), "ABC-1 priority", options) is None
    assert len({c[0][:2] for c in fake.newwin.call_args_list}) == 1  # one size before and after "ps", which matches nothing


def test_a_long_title_stays_inside_the_frame_of_a_popup():
    assert jb.frame_title("Boards", 40) == " Boards "
    long = "Welcome. The board needs a tool that is not installed yet · saved 2m ago"
    assert jb.text_width(jb.frame_title(long, 40)) <= 40 - 4 and jb.frame_title(long, 40).endswith("… ")
    drawn = []
    s = screen(["\n"])
    s.getmaxyx.return_value = (40, 50)
    fake = mock.MagicMock()
    fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: drawn.append((y, x, text))
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "KITTY", False):
        jb.pick_person(s, long, [{"value": "1", "name": "Alpha"}], allow_text=False)
    width = fake.newwin.call_args[0][1]
    assert all(x + jb.text_width(text) <= width - 2 for y, x, text in drawn if y == 0)  # the title ends inside the frame


def test_the_bottom_line_cuts_the_key_help_after_a_whole_entry_and_keeps_the_age_apart():
    line = jb.help_line(80, "updated 1s ago ")
    assert len(line) == 79 and line.endswith("  updated 1s ago ") and " … " in line
    keys = line.split("  updated")[0].rstrip()
    assert jb.key_help().startswith(keys[:-2]) and keys[:-2].endswith(("details", "search", "filter", "lanes", "backlog", "agent"))
    assert jb.help_line(500) == jb.key_help().ljust(499)  # it fits: all of it


def test_a_popup_in_a_tiny_pane_is_cut_to_fit_and_never_starts_off_the_screen():
    fake = mock.MagicMock()
    with mock.patch.object(jb, "curses", fake):
        jb.popup(4, 10, 38, 98, -1, -44)  # the details view on a 4 by 10 pane
        jb.popup(3, 40, 5, 30, -1, 5)  # a text input on a 3-row pane
    assert [c[0] for c in fake.newwin.call_args_list] == [(4, 10, 0, 0), (3, 30, 0, 5)]


def test_typed_text_and_titles_are_cut_in_screen_cells():
    assert jb.clip_end("> 日本語のテキスト", 6) == "テキスト"[-3:] and jb.text_width(jb.clip_end("abc日本", 3)) <= 3
    b = board([card("A-1", "In Dev")])
    with mock.patch.object(jb, "curses", mock.MagicMock()):
        label, _ = jb.column_title(b, "進行中のタスク", ["In Dev"], b.cards, 12, "")
    assert jb.text_width(label) == 12  # a wide title fills its column exactly


def test_the_person_popup_fits_a_short_pane():
    s = screen(["z", "\n"])
    s.getmaxyx.return_value = (6, 40)
    fake = mock.MagicMock()
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "KITTY", False):
        assert jb.pick_person(s, "Assign", [{"value": "1", "name": "Alpha"}], allow_text=False) is None
    assert fake.newwin.call_args[0][0] <= 4


def test_wait_for_draws_the_board_without_the_spinner_when_the_work_ends():
    b = board([])
    kept, frames = [], []
    fake = mock.MagicMock()
    fake.getch.side_effect = lambda: kept.pop()() or -1
    with mock.patch.object(jb, "background", kept.append), mock.patch.object(jb, "draw", lambda s, board: frames.append(board.msg)):
        assert jb.wait_for(fake, b, "Loading transitions…", lambda: 42) == 42
    assert "Loading transitions…" in frames[0] and frames[-1] == ""


def test_the_help_scrolls_in_a_short_window_without_failing():
    fake = mock.MagicMock()
    s = screen()
    s.getmaxyx.return_value = (12, 60)  # too short for the keys, and too narrow for two columns
    s.getch.side_effect = [ord("j"), ord("j"), ord("k"), ord("q")]
    with mock.patch.object(jb, "curses", fake):
        jb.show_help(s)
        s.getch.side_effect = [ord("j"), ord("q")]
        jb.show_help(s, jb.DETAIL_KEYS)


def test_the_help_stays_open_when_the_mouse_moves_and_closes_on_a_click_or_esc():
    events = [("move", 5, 5), ("drag", 6, 6), ("press", 7, 7)]
    s = screen()
    s.getmaxyx.return_value = (12, 60)
    s.getch.side_effect = [27, 27, 27]
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "read_mouse", lambda scr: events.pop(0)):
        jb.show_help(s)
    assert not events
    s.getch.side_effect = [27]
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "read_mouse", lambda scr: None):
        jb.show_help(s)


def test_a_popup_lets_the_board_go_on_with_its_idle_work_while_it_waits_for_a_key():
    s = screen()
    s.get_wch.side_effect = [jb.CURSES_ERROR("no input"), jb.CURSES_ERROR("no input"), "a"]
    worked = []
    b = board([])
    with isolated(LIVE_BOARD=[b]), mock.patch.object(jb, "idle_work", worked.append):
        assert jb.read_key(s) == "a"
    assert worked == [b, b]  # once for each wait without a key


def test_waiting_for_slow_work_shows_a_spinner_and_esc_stops_waiting():
    s = screen()
    s.getch.side_effect = [-1, 27]
    b = board([])
    with (
        mock.patch.object(jb, "background", lambda work: None),  # the work never finishes
        mock.patch.object(jb, "draw", lambda *a, **k: None),
        mock.patch.object(jb, "read_mouse", lambda screen: None),
    ):
        try:
            jb.wait_for(s, b, "Loading sprints…", list)
            raise AssertionError("Esc must stop the wait")
        except RuntimeError as e:
            assert str(e) == "cancelled" and b.msg.endswith("Loading sprints…")
    assert jb.wait_for(s, b, "Loading…", lambda: 42) == 42  # work that ends at once needs no screen


if __name__ == "__main__":
    run(globals())
