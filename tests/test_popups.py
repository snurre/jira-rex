"""Popups, lists, the help and waiting for work."""

import curses
import os
from pathlib import Path
from unittest import mock

from support import ME, OTHER, PEOPLE, board, card, isolated, jb, keys_board, run, screen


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
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_escape", lambda s: None):
        assert jb.pick_many(screen([" ", down, " ", down, down, " ", " ", "\n"]), "Assignee", options, []) == ["me", "unassigned"]
        assert jb.pick_many(screen([down, " ", "\x1b"]), "Assignee", options, ["me"]) is None  # Esc cancels
        assert jb.pick_many(screen([" ", "\n"]), "Assignee", options, ["me", "a2"]) == ["a2"]
        # Typing searches; Space then ticks the best match, not the row that was there before.
        assert jb.pick_many(screen(["o", "t", "h", " ", "\n"]), "Assignee", options, []) == ["a2"]


class EscapeScreen:
    """Feeds read_escape the bytes that follow an ESC."""

    def __init__(self, text):
        self.keys = [ord(ch) for ch in text]

    def timeout(self, ms):
        pass

    def getch(self):
        return self.keys.pop(0) if self.keys else -1

    def get_wch(self):
        if not self.keys:
            raise curses.error("no input")
        return chr(self.keys.pop(0))


def test_edit_text_moves_by_character_and_word_and_deletes_a_character_a_word_or_a_side():
    edit = jb.edit_line
    text = "fix the login bug"
    assert edit(text, 17, "\x02") == (text, 16) and edit(text, 0, "\x02") == (text, 0)  # Ctrl-B stops at the start
    assert edit(text, 16, "\x06") == (text, 17) and edit(text, 17, "\x06") == (text, 17)
    assert edit(text, 7, "\x01") == (text, 0) and edit(text, 7, "\x05") == (text, 17)
    assert [edit(text, 17, "word_left")[1], edit(edit(text, 17, "word_left")[0], 14, "word_left")[1]] == [14, 8]
    assert edit(text, 0, "word_right")[1] == 3 and edit(text, 3, "word_right")[1] == 7
    assert edit(text, 8, "\x7f") == ("fix thelogin bug", 7) and edit(text, 0, "\x7f") == (text, 0)
    assert edit(text, 3, "\x04") == ("fixthe login bug", 3) and edit(text, 17, "\x04") == (text, 17)
    assert edit(text, 17, "\x17") == ("fix the login ", 14) and edit(text, 11, "\x17") == ("fix the in bug", 8)
    assert edit("a  ", 3, "\x17") == ("", 0)  # blanks before the word go with it
    assert edit(text, 7, "delete_word_right") == ("fix the bug", 7)
    assert edit(text, 7, "\x15") == (" login bug", 0) and edit(text, 7, "\x0b") == ("fix the", 7)
    assert edit("ab", 1, "X") == ("aXb", 2) and edit("ab", 1, "\t") is None and edit("ab", 1, "\x1b") is None


def test_view_text_keeps_the_cursor_in_view_in_a_line_that_is_too_long():
    assert jb.view_text("hello", 2, 20) == ("hello", 2, 0)
    assert jb.view_text("0123456789", 10, 5) == ("56789", 5, 5)  # the end, up to the cursor, which starts at character 5
    assert jb.view_text("0123456789", 4, 6) == ("012345", 4, 0)  # the cursor is at 4, and the rest fills the room


def test_read_escape_names_the_editing_keys_and_still_reads_mouse_reports():
    read = lambda text: jb.read_escape(EscapeScreen(text))  # noqa: E731
    assert read("") is None
    assert (
        read("b") == "word_left" and read("f") == "word_right" and read("d") == "delete_word_right" and read("\x7f") == "delete_word_left"
    )
    assert read("[1;5D") == "word_left" and read("[1;3C") == "word_right" and read("[3~") == "delete" and read("[H") == "home"
    assert read("[<0;31;6M") == ("press", 30, 5) and read("[<64;5;6M") == ("up", 4, 5)
    assert read("x") == ("other", 0, 0) and read("[99~") == ("other", 0, 0)
    leftover = EscapeScreen("[1;5Dabc")
    jb.read_escape(leftover)
    assert leftover.keys == [ord(c) for c in "abc"]  # the sequence is read to its end, so no stray characters are typed


def test_a_text_box_edits_in_the_middle_of_the_line():
    fake = mock.MagicMock()
    keys = ["h", "e", "l", "l", "o", " ", "w", "o", "r", "l", "d", "\x01", "X", "\x05", "\x17", "!", "\n"]
    with mock.patch.object(jb, "curses", fake):
        assert jb.ask(screen(keys), "Comment") == "Xhello !"
        assert jb.ask(screen(["a", "b", "c", fake.KEY_LEFT, fake.KEY_LEFT, "X", fake.KEY_DC, "\n"]), "Comment") == "aXc"
        assert jb.ask(screen(["a", " ", "b", "\x15", "c", "\n"]), "Comment") == "c"  # Ctrl-U deletes what is before the cursor
        assert jb.ask(screen(["a", "b", "c", "\x02", "\x0b", "\n"]), "Comment") == "ab"
    words = iter(["word_left", "delete_word_right", None])
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_escape", lambda s: next(words)):
        assert jb.ask(screen([*"ab cd", "\x1b", "\x1b", "\n"]), "Comment") == "ab"  # Alt-b, Alt-d, then a plain Esc cancels
        assert jb.ask(screen(["x", "\x1b"]), "Comment") is None


def test_the_other_text_boxes_edit_too_and_a_search_keeps_its_cursor():
    fake = mock.MagicMock()
    options = [("To Do", "To Do"), ("In Dev", "In Dev"), ("In Review", "In Review")]
    with mock.patch.object(jb, "curses", fake):
        assert jb.pick(screen(["x", "d", "e", "v", "\x01", fake.KEY_DC, "\n"]), "Status", options) == "In Dev"  # "xdev" -> "dev"
    entries = [{"value": "1", "name": "Alpha board"}, {"value": "2", "name": "Beta board"}]
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "KITTY", False):
        assert jb.pick_person(screen(["b", "z", "\x7f", "e", "\n"]), "Boards", entries, allow_text=False) == "2"
    b = board([card("A-1", "In Dev"), card("A-2", "In Dev")])
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_escape", lambda s: "home"):
        jb.search_board(screen(["2", "\x1b", "A", "-", "\n"]), b)
    assert b.search == "A-2"  # Home, then "A-" in front of the 2


def test_a_click_in_a_line_points_at_the_character_under_it():
    assert jb.click_cursor("hello world", 0, 0) == 0 and jb.click_cursor("hello world", 0, 5) == 5
    assert jb.click_cursor("hello world", 0, 99) == 11  # past the end: the end
    assert jb.click_cursor("0123456789", 5, 2) == 7  # the shown part starts at character 5
    assert jb.click_cursor("ab", 0, -3) == 0
    assert jb.click_cursor("日本語", 0, 3) == 1  # a wide character takes two cells


def test_a_paste_is_read_whole_and_goes_into_the_line_on_one_line():
    assert jb.read_escape(EscapeScreen("[200~one\ntwo\x1b[201~")) == "paste:one\ntwo"
    after = EscapeScreen("[200~ab\x1b[201~cd")
    assert jb.read_escape(after) == "paste:ab" and after.keys == [ord("c"), ord("d")]  # what follows the paste is not eaten
    assert jb.read_escape(EscapeScreen("[200~cut off")) == "paste:cut off"  # no end marker: it ends when the input does
    assert jb.read_escape(EscapeScreen("[200~ñ日\x1b[201~")) == "paste:ñ日"
    assert jb.edit_line("ab", 1, "paste:x\ny\r\nz\t") == ("ax y z b", 7)
    assert jb.edit_line("", 0, "paste:") == ("", 0)
    fake = mock.MagicMock()
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_escape", lambda s: "paste:line one\nline two"):
        assert jb.ask(screen(["a", "\x1b", "\n"]), "Comment") == "aline one line two"  # Enter after the paste sends it once


def test_a_text_box_shows_its_context_and_tab_edits_it():
    fake = mock.MagicMock()
    assert jb.context_lines("one two\n\nthree", 5, 10) == ["one", "two", "", "three"]  # line breaks stay, long lines wrap
    assert jb.context_lines("a\nb\nc\nd", 20, 3) == ["a", "b", "…"]
    edits = []

    def edit():
        edits.append(1)
        return "new text"

    with mock.patch.object(jb, "curses", fake):
        assert jb.ask(screen(["a", "\t", "b", "\n"]), "Notes", context="old text", edit=edit) == "ab" and edits == [1]
        assert jb.ask(screen(["\t", "\n"]), "Notes", context="old text") == ""  # without `edit`, Tab does nothing
    # Two context lines make the popup 6 high from row 17: the input is at row 21, column 19.
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_escape", lambda s: ("press", 19 + 2, 21)):
        assert jb.ask(screen(["a", "b", "c", "d", "\x1b", "X", "\n"]), "Notes", context="one\ntwo") == "abXcd"


def test_a_click_in_a_text_box_places_the_cursor():
    fake = mock.MagicMock()
    # On this 40-row, 100-column screen the popup of ask is 70 wide from column 15 and 3 high from row 18: its text is at row 19, column 19.
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_escape", lambda s: ("press", 19 + 2, 19)):
        assert jb.ask(screen(["a", "b", "c", "d", "\x1b", "X", "\n"]), "Comment") == "abXcd"
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_escape", lambda s: ("press", 19 + 2, 5)):
        assert jb.ask(screen(["a", "b", "c", "d", "\x1b", "X", "\n"]), "Comment") == "abcdX"  # a click on another row does not move it
    options = [("To Do", "To Do"), ("In Dev", "In Dev"), ("In Review", "In Review")]
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_escape", lambda s: ("press", 0, 0)):
        assert jb.pick(screen(["\x1b"]), "Status", options) is None  # a click outside still cancels
    b = board([card("A-1", "In Dev"), card("A-2", "In Dev")])
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_escape", lambda s: ("press", 1 + 2, 38)):
        assert jb.search_board(screen(["A", "-", "2", "\x1b", "X", "\n"]), b) is None  # a click in the search line stays in it
    assert b.search == "A-X2"


def test_ctrl_home_and_ctrl_end_jump_to_the_first_and_last_entry_of_a_list():
    options = [("To Do", "To Do"), ("In Dev", "In Dev"), ("Done", "Done")]
    fake = mock.MagicMock()
    names = iter(["last", "last", "first"])
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_escape", lambda s: next(names)):
        assert jb.pick(screen(["\x1b", "\n"]), "Status", options) == "Done"
        assert jb.pick(screen(["\x1b", "\x1b", "\n"]), "Status", options) == "To Do"
    entries = [{"value": "1", "name": "Alpha"}, {"value": "2", "name": "Beta"}]
    with (
        mock.patch.object(jb, "curses", fake),
        mock.patch.object(jb, "KITTY", False),
        mock.patch.object(jb, "read_escape", lambda s: "last"),
    ):
        assert jb.pick_person(screen(["\x1b", "\n"]), "Boards", entries, allow_text=False) == "2"
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_escape", lambda s: "last"):
        assert jb.pick(screen(["z", "z", "\x1b", "\n"]), "Status", options) is None  # nothing matches: nothing to jump to
    assert jb.read_escape(EscapeScreen("[1;5F")) == "last" and jb.read_escape(EscapeScreen("[1;5H")) == "first"


def test_pick_person_uses_tall_rows_only_when_an_entry_has_an_avatar_to_show():
    fake = mock.MagicMock()
    plain = [{"value": "a", "name": "Blocks: A-1 → other", "detail": "A-1 blocks it"}, {"value": "b", "name": "Relates: A-1 → other"}]
    tall = [*plain, {"value": "c", "name": "Zed", "person": {"accountId": "z"}}]
    options = []
    with (
        mock.patch.object(jb, "curses", fake),
        mock.patch.object(jb, "list_popup", lambda s, title, opts, **k: options.append((opts, k)) or "b"),
    ):
        assert jb.pick_person(screen(), "Link", plain, allow_text=False) == "b"
        assert jb.pick_person(screen(), "Label", plain, typed=("Add “{}”", "new")) == "b"
    assert options[0] == ([("Blocks: A-1 → other  A-1 blocks it", "a"), ("Relates: A-1 → other", "b")], {"typed": None, "colors": None})
    assert options[1][1] == {"typed": ("Add “{}”", "new"), "colors": None}  # the list takes what is typed, as a new label
    with (
        mock.patch.object(jb, "curses", fake),
        mock.patch.object(jb, "KITTY", False),
        mock.patch.object(jb, "read_escape", lambda s: None),
    ):
        assert jb.pick_person(screen(["\x1b"]), "Assign", tall, allow_text=False) is None  # the tall list is not the compact one
    assert len(options) == 2  # so it never reached list_popup


def test_a_list_can_offer_the_typed_text_as_its_last_row():
    options = [("Alpha", "a"), ("Beta", "b")]
    fake = mock.MagicMock()
    with mock.patch.object(jb, "curses", fake):
        assert jb.pick(screen(["z", "q", "\n"]), "Pick", options, typed=("Add “{}”", "new")) == "text:zq"  # nothing matches: the typed row
        assert jb.pick(screen(["a", fake.KEY_DOWN, fake.KEY_DOWN, "\n"]), "Pick", options, typed=("Add “{}”", "new")) == "text:a"
        assert jb.pick(screen(["z", "\n"]), "Pick", options) is None  # without it, nothing to choose
        assert jb.pick(screen(["\n"]), "Pick", options, typed=("Add “{}”", "new")) == "a"  # nothing typed: no typed row


def test_a_list_colours_its_rows():
    fake = mock.MagicMock()
    options = [("Alpha", "a"), ("Beta", "b")]
    asked = []
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "style_attr", lambda style: asked.append(style) or 0):
        assert jb.pick(screen(["\n"]), "Pick", options, colors=lambda value: f"style-{value}") == "a"
    assert {"style-a", "style-b"} <= set(asked)


def test_the_label_menu_colours_each_label_as_the_board_does():
    b = keys_board()
    b.cards[0]["labels"] = ["web"]
    seen = {}

    def pick_person(screen, title, entries, **k):
        seen.update({entry["value"]: k["colors"](entry["value"]) for entry in entries}, typed=k["colors"]("text:brand-new"))
        return

    with mock.patch.object(jb, "pick_person", pick_person):
        jb.edit_labels(None, b, [b.cards[0]])
    assert seen["-web"] == jb.label_style("web") and seen["typed"] == jb.label_style("brand-new")


def test_every_popup_puts_its_keys_on_the_bottom_row_of_the_screen_and_none_inside_itself():
    fake = mock.MagicMock()
    rows, inside = [], []

    def watched(*keys):
        s = screen(keys)
        s.addstr.side_effect = lambda y, x, text, attr=0: rows.append((y, text))
        return s

    fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: inside.append(text)
    options = [("To Do", "To Do"), ("In Dev", "In Dev")]
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_escape", lambda s: None):
        jb.ask(watched("\n"), "Comment")
        jb.pick(watched("\n"), "Status", options)
        jb.pick_person(watched("\n"), "Boards", [{"value": "1", "name": "Alpha"}], allow_text=False)
    bottom = [text.strip() for y, text in rows if y == 39]  # the last row of this 40-row screen
    assert bottom[0].startswith("type · enter sends") and bottom[1].startswith("type to search") and bottom[2].startswith("type to search")
    assert not any("enter" in text for text in inside)  # nothing of it inside the popups


def test_every_list_searches_as_you_type_and_esc_clears_the_search_first():
    options = [("To Do", "To Do"), ("In Dev", "In Dev"), ("In Review", "In Review"), ("Done", "Done")]
    assert [v for _, v in jb.search_options(options, "rev")] == ["In Review"]
    assert [v for _, v in jb.search_options(options, "")] == ["To Do", "In Dev", "In Review", "Done"]
    assert jb.search_options(options, "zzz") == []
    fake = mock.MagicMock()
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_escape", lambda s: None):
        assert jb.pick(screen(["d", "e", "v", "\n"]), "Status", options) == "In Dev"
        assert jb.pick(screen([fake.KEY_DOWN, fake.KEY_DOWN, "\n"]), "Status", options) == "In Review"
        assert jb.pick(screen(["j", "\n"]), "Status", options) is None  # j is a letter now: it searches, and nothing has a j
        assert jb.pick(screen(["z", "\n"]), "Status", options) is None  # no match: nothing to choose
        assert jb.pick(screen(["x", "\x1b", "\n"]), "Status", options) == "To Do"  # Esc cleared the search
        assert jb.pick(screen(["\x1b"]), "Status", options) is None
    # On a 40-row screen the popup of 4 options starts at row 16 and its rows at row 19, so row 20 is "In Dev".
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_escape", lambda s: ("press", 50, 20)):
        assert jb.pick(screen(["\x1b"]), "Status", options) == "In Dev"
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_escape", lambda s: ("press", 0, 0)):
        assert jb.pick(screen(["\x1b"]), "Status", options) is None  # a click outside the popup cancels


def test_help_has_two_columns_when_there_is_room():
    assert jb.help_columns(0) == [jb.KEYS]
    navigation, actions = jb.help_columns(40)
    assert navigation[0] == ("", "Move") and actions[0] == ("", "Actions")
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


def menu_row(label, hint="", value=None, children=None):
    return jb.MenuRow(label, hint, value, children)


def test_a_context_menu_opens_at_the_cell_it_is_given_and_stays_on_the_screen():
    fake = mock.MagicMock()
    rows = [menu_row("One", "o", 1), menu_row("Two", "", 2)]
    with mock.patch.object(jb, "curses", fake):
        jb.menu_popup(screen(["\n"]), "A-1", rows, (10, 5))
        jb.menu_popup(screen(["\n"]), "A-1", rows, (99, 39))
    placed = [c[0][2:] for c in fake.newwin.call_args_list]
    assert placed[0] == (5, 10) and placed[1][0] <= 40 - 4 and placed[1][1] <= 100 - 16


def test_a_context_menu_has_no_search_row_and_puts_its_hints_dim_at_the_right_edge():
    puts = []
    with (
        mock.patch.object(jb, "fitted_window", lambda *args: mock.MagicMock()),
        mock.patch.object(jb, "show", lambda *windows: None),
        mock.patch.object(jb, "put", lambda win, y, x, text, attr=0: puts.append((y, x, text, attr))),
    ):
        assert jb.menu_popup(screen(["j", "\n"]), "A-1", [menu_row("One", "o", 1), menu_row("Two", "t", 2)], (0, 0)) == 2
    assert not any(text.startswith(">") for _, _, text, _ in puts)
    hint = next(put for put in puts if put[2] == "t")
    assert (hint[0], hint[1]) == (2, 13) and hint[3] & curses.A_DIM  # the menu is 16 cells wide: the hint ends 2 cells before the edge
    label = [put for put in puts if put[2] == "Two"][-1]  # the last frame, after j moved down
    assert label[1] == 2 and label[3] & curses.A_REVERSE and not label[3] & curses.A_DIM


def test_clicks_pick_a_row_or_close_the_context_menu_and_a_right_click_asks_for_a_new_one():
    rows = [menu_row("One", "", 1), menu_row("Two", "", 2)]
    fake = mock.MagicMock()
    with mock.patch.object(jb, "curses", fake):
        for event, expected in [(("press", 3, 2), 2), (("press", 90, 30), None)]:
            with mock.patch.object(jb, "read_mouse", lambda screen, event=event: event):
                assert jb.menu_popup(screen(["\x1b"]), "A-1", rows, (0, 0)) == expected
        with mock.patch.object(jb, "read_mouse", lambda screen: ("context", 7, 8)):
            try:
                jb.menu_popup(screen(["\x1b"]), "A-1", rows, (0, 0))
            except jb.ContextClickError as click:
                assert (click.x, click.y) == (7, 8)
            else:
                raise AssertionError("no ContextClickError")


def test_a_row_with_children_opens_a_menu_beside_it_and_the_first_menu_stays_on_the_screen():
    windows = []
    root = [menu_row("Move", "", None, lambda: [menu_row("Done", "", "done")])]
    with (
        mock.patch.object(jb, "fitted_window", lambda *args: windows.append(args[2:]) or mock.MagicMock()),
        mock.patch.object(jb, "show", lambda *shown: None),
        mock.patch.object(jb, "put", lambda *args: None),
    ):
        assert jb.menu_popup(screen(["\n", "\n"]), "A-1", root, (2, 3)) == "done"
    first, second = windows[0], windows[1:]
    assert len(second) == 2 and second[0] == first  # the second frame draws the parent again, then its menu
    assert second[1][3] == first[3] + first[1] - 1  # the child starts on the right frame of the parent
    assert second[1][2] == first[2] + 0  # and on the row of the parent that opened it


def test_a_menu_beside_a_row_closes_when_the_pointer_leaves_the_menus():
    sizes, current = [], 0
    root = [menu_row("Move", "", None, lambda: [menu_row("Done", "", "done")])]
    events = iter([("move", 3, 1), ("move", 80, 30), ("press", 80, 30)])

    def shown(*windows):
        nonlocal current
        sizes.append(current)
        current = 0

    def popup(*args):
        nonlocal current
        current += 1
        return mock.MagicMock()

    with (
        mock.patch.object(jb, "fitted_window", popup),
        mock.patch.object(jb, "show", shown),
        mock.patch.object(jb, "put", lambda *args: None),
        mock.patch.object(jb, "read_mouse", lambda screen: next(events)),
    ):
        terminal = screen(["\x1b"] * 3)
        assert jb.menu_popup(terminal, "A-1", root, (0, 0)) is None
    assert sizes == [1, 2, 1]  # the menu of "Move" opens under the pointer and closes when the pointer is off the menus
    assert terminal.touchwin.call_count == 3 and terminal.noutrefresh.call_count == 3  # every frame starts from the board


def test_the_avatars_under_a_menu_and_the_menu_beside_it_both_stay_off_the_screen():
    class Window:
        def __init__(self, y, x, height, width):
            self.begin, self.size = (y, x), (height, width)

        def getbegyx(self):
            return self.begin

        def getmaxyx(self):
            return self.size

        def box(self):
            pass

    root = [menu_row("Move", "", None, lambda: [menu_row("Done", "", "done")])]
    under_root, under_child, elsewhere = ("a", 1, 2, 2, 1), ("b", 1, 20, 2, 1), ("c", 10, 2, 2, 1)
    with (
        isolated(KITTY=True),
        mock.patch.object(jb, "fitted_window", lambda h, w, height, width, y, x: Window(y, x, height, width)),
        mock.patch.object(jb, "show", lambda *shown: None),
        mock.patch.object(jb, "put", lambda *args: None),
    ):
        jb._base[:] = [under_root, under_child, elsewhere]
        jb._fresh = False
        assert jb.menu_popup(screen(["\n", "\n"]), "A-1", root, (0, 0)) == "done"
        assert jb._wanted == [elsewhere]


def test_a_menu_with_avatars_leaves_room_before_each_label_and_asks_for_them_after_the_windows_are_placed():
    asked = []
    rows = [menu_row("Me", "", 1)._replace(avatar="a1"), menu_row("Nobody", "", 2)]
    with (
        isolated(KITTY=True),
        mock.patch.object(jb, "fitted_window", lambda *args: mock.MagicMock()),
        mock.patch.object(jb, "show", lambda *shown: None),
        mock.patch.object(jb, "put", lambda win, y, x, text, attr=0: asked.append((text, x))),
        mock.patch.object(jb, "want_avatar", lambda account, row, col: asked.append((account, row, col))),
    ):
        assert jb.menu_popup(screen(["\n"]), "A-1", rows, (4, 3)) == 1
    indent = jb.AVATAR_INDENT
    assert indent > 0 and ("Me", 2 + indent) in asked and ("Nobody", 2 + indent) in asked
    assert ("a1", 4, 6) in asked  # on the first row of the menu at (4, 3), after its frame and a gap
    assert ("", 5, 6) in asked  # a row without a person asks for none


def test_a_menu_that_loads_shows_a_spinner_and_fills_in_when_its_rows_are_ready():
    asked = []

    def children():
        asked.append(1)
        return None if len(asked) < 2 else [menu_row("Done", "", "done")]

    root = [menu_row("Move", "", None, children)]
    labels = []
    with (
        mock.patch.object(jb, "fitted_window", lambda *args: mock.MagicMock()),
        mock.patch.object(jb, "show", lambda *shown: None),
        mock.patch.object(jb, "put", lambda win, y, x, text, attr=0: labels.append(text)),
    ):
        keys = ["\n", curses.error(), "\n"]  # open it, let a moment pass, choose its first row
        assert jb.menu_popup(screen(keys), "A-1", root, (0, 0)) == "done"
    assert any("Loading…" in text for text in labels)


def test_a_row_that_stays_runs_when_chosen_by_key_or_click_and_the_menu_stays_open_for_the_next_one():
    ran = []
    root = [
        jb.MenuRow("One", "", stay=lambda: ran.append("one")),
        jb.MenuRow("Two", "", stay=lambda: ran.append("two")),
        menu_row("Done", "", "done"),
    ]
    events = iter([("press", 3, 2)])  # the second row of a menu at (0, 0): its frame is row 0
    with (
        mock.patch.object(jb, "fitted_window", lambda *args: mock.MagicMock()),
        mock.patch.object(jb, "show", lambda *shown: None),
        mock.patch.object(jb, "put", lambda *args: None),
        mock.patch.object(jb, "read_mouse", lambda terminal: next(events)),
    ):
        keys = ["\n", "j", "\x1b", "j", "\n"]  # choose One, go down, click Two, go down, choose Done
        assert jb.menu_popup(screen(keys), "A-1", root, (0, 0)) == "done"
    assert ran == ["one", "two"]


def test_the_pointer_on_another_title_of_the_menu_bar_switches_menus_and_a_click_on_its_own_title_closes_the_menu():
    bar = jb.MenuBar(0, lambda terminal: None, lambda x: x // 10 if x < 30 else None, 1)
    root = [menu_row("One", "", 1)]
    for events, outcome in (
        ([("move", 12, 0), ("move", 25, 0)], jb.SwitchMenuError),  # on its own title nothing happens, on the next one it switches
        ([("press", 12, 0)], None),
    ):
        feed = iter(events)
        with (
            mock.patch.object(jb, "fitted_window", lambda *args: mock.MagicMock()),
            mock.patch.object(jb, "show", lambda *shown: None),
            mock.patch.object(jb, "put", lambda *args: None),
            mock.patch.object(jb, "read_mouse", lambda terminal, feed=feed: next(feed)),
        ):
            terminal = screen(["\x1b"] * len(events))
            if outcome:
                try:
                    jb.menu_popup(terminal, "", root, (10, 1), bar)
                except outcome as switch:
                    assert switch.index == 2
                else:
                    raise AssertionError("no switch")
            else:
                assert jb.menu_popup(terminal, "", root, (10, 1), bar) is None


def test_the_pointer_opens_the_menu_of_the_row_under_it_and_a_row_without_one_closes_it_again():
    windows = []
    root = [menu_row("One", "", 1), menu_row("Move", "", None, lambda: [menu_row("Done", "", "done")])]
    events = iter([("move", 3, 2), ("move", 3, 1), ("press", 90, 30)])
    with (
        mock.patch.object(jb, "fitted_window", lambda *args: windows.append(args[2:]) or mock.MagicMock()),
        mock.patch.object(jb, "show", lambda *shown: windows.append("frame")),
        mock.patch.object(jb, "put", lambda *args: None),
        mock.patch.object(jb, "read_mouse", lambda screen: next(events)),
    ):
        assert jb.menu_popup(screen(["\x1b", "\x1b", "\x1b"]), "A-1", root, (0, 0)) is None
    sizes, current = [], 0
    for item in windows:
        if item == "frame":
            sizes.append(current)
            current = 0
        else:
            current += 1
    assert sizes == [1, 2, 1]  # the menu of "Move" is there while the pointer is on it, and gone when it moves to "One"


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


def _help_frames(keys, presses):
    """What `show_help` draws for each frame in a 12 by 60 window, when `presses` are typed: a list of {row: (shortcut, text)}."""
    frames = []

    def new_window(*size):
        window, rows = mock.MagicMock(), {}
        window.addstr.side_effect = lambda y, x, text, attr=0: rows.setdefault(y, []).append((x, text))
        frames.append(rows)
        return window

    fake = mock.MagicMock()
    fake.newwin.side_effect = new_window
    s = screen()
    s.getmaxyx.return_value = (12, 60)  # too short for the keys, and too narrow for two columns
    s.getch.side_effect = presses
    with mock.patch.object(jb, "curses", fake):
        jb.show_help(s, keys)
    return [{y: [text for _, text in sorted(parts)] for y, parts in rows.items() if y} for rows in frames]


def test_the_help_scrolls_in_a_short_window_and_stops_at_the_last_row():
    def shows(frame, rows):
        """Whether the rows of `frame` are `rows`, with the long texts cut to the window."""
        parts = [frame[y] for y in range(1, len(rows) + 1)]
        return len(frame) == len(rows) and all(
            drawn[0] == (shortcut or text)[: len(drawn[0])] and (not shortcut or (len(drawn) == 2 and text.startswith(drawn[1])))
            for drawn, (shortcut, text) in zip(parts, rows, strict=True)
        )

    for keys in (jb.KEYS, jb.DETAIL_KEYS):
        rows = jb.help_columns(0, keys)[0]
        page = 8  # 12 rows, less 2 for the screen's edge and 2 for the frame
        assert len(rows) > page
        first, second, third, back = _help_frames(keys, [ord("j"), ord("j"), ord("k"), ord("q")])
        assert shows(first, rows[:page])
        assert shows(second, rows[1 : page + 1])  # j moves the list up by one row
        assert shows(third, rows[2 : page + 2])
        assert back == second  # k moves it back down
        frames = _help_frames(keys, [ord("j")] * (len(rows) + 5) + [ord("q")])
        assert shows(frames[-1], rows[-page:])  # the last row is the bottom one
        assert frames[-1] == frames[-2]  # more j presses do not scroll past it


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


def test_waiting_for_slow_work_goes_on_after_a_mouse_report_and_ends_when_the_work_does():
    done = []
    kept = []

    class Terminal:
        def __init__(self):
            self.scripted = [ord(ch) for ch in "\x1b[<64;5;5M"]
            self.ms = -1
            self.idle = 0

        def timeout(self, ms):
            self.ms = ms

        def getch(self):
            if self.scripted:
                return self.scripted.pop(0)
            assert self.ms > 0, "getch would block for ever"
            self.idle += 1
            if self.idle == 2:
                kept.pop()()
            return -1

    fake = Terminal()
    with mock.patch.object(jb, "background", kept.append), mock.patch.object(jb, "draw", lambda *a, **k: None):
        assert jb.wait_for(fake, board([]), "Loading…", lambda: done.append(1) or 42) == 42
    assert fake.idle == 2


if __name__ == "__main__":
    run(globals())
