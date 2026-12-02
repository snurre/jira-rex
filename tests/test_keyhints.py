"""The bottom row of keys: the innermost view or popup decides what it shows."""

from unittest import mock

from support import board, jb, keys_board, run, screen

from jira_rex import keyhints


def test_the_row_shows_the_innermost_mode_and_goes_back_to_the_one_under_it_when_that_closes():
    keyhints.set_base(lambda width: " the board")
    assert keyhints.row(80) == " the board"
    keyhints.push(keyhints.fixed(" a view"))
    keyhints.push(keyhints.fixed(" a popup over it"))
    assert keyhints.row(80) == " a popup over it"
    keyhints.pop()
    assert keyhints.row(80) == " a view"
    keyhints.pop()
    keyhints.pop()  # nothing to close is not an error
    assert keyhints.row(80) == " the board"


def test_a_hint_reads_the_state_when_the_row_is_drawn_and_a_long_one_is_cut_after_a_whole_entry():
    state = ["one"]
    keyhints.push(lambda width: f" {state[0]} · two · three · four")
    try:
        assert keyhints.row(80) == " one · two · three · four"
        state[0] = "uno"
        assert keyhints.row(80) == " uno · two · three · four"
        assert keyhints.row(18) == " uno · two …" and len(keyhints.row(18)) <= 17
    finally:
        keyhints.pop()


def test_the_row_is_written_on_the_last_line_of_the_screen():
    s = screen()
    written = []
    s.addstr.side_effect = lambda y, x, text, attr=0: written.append((y, x, text.rstrip()))
    keyhints.set_base(lambda width: " the board")
    keyhints.paint(s)
    assert written == [(39, 0, "the board".rjust(10))] and s.noutrefresh.called


def test_popups_open_a_mode_and_close_it_when_they_return():
    fake = mock.MagicMock()
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_escape", lambda s: None):
        seen = []
        keyhints.set_base(lambda width: " the board")
        jb.pick(screen(["\n"]), "Pick", [("a", "a")])
        jb.ask(screen(["\n"]), "Ask")
        jb.pick_person(screen(["\n"]), "Who", [{"value": "1", "name": "A"}], allow_text=False)
        seen.append(keyhints.row(80))
    assert seen == [" the board"]  # every popup closed its mode


def test_the_board_sets_its_own_keys_as_the_base_of_the_row():
    b = keys_board()
    s = screen()
    with mock.patch.object(jb, "curses", mock.MagicMock()):
        jb.draw(s, b)
    assert keyhints.row(100).startswith(" ? keys · H ")
    with mock.patch.object(jb, "curses", mock.MagicMock()):
        jb.draw(s, board([], layout=None))
    assert keyhints.row(100).startswith(" ? keys · r refresh")


def test_a_popup_shows_its_keys_while_it_waits_for_a_key_and_the_details_row_follows_its_state():
    fake = mock.MagicMock()
    shown = []

    def read_key(screen, wide=True, redraw=False):
        shown.append(keyhints.row(100))
        return "\n"

    keyhints.set_base(lambda width: " the board")
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_key", read_key):
        jb.pick(screen(), "Pick", [("a", "a")])
        jb.ask(screen(), "Ask")
    assert shown[0].startswith(" type to search") and shown[1].startswith(" type · enter sends") and keyhints.row(100) == " the board"
    plain = jb.details_row(None, True, "", 0, 0, "", 0, 0)
    assert plain == " tab links · / find · ? keys · q close"
    found = jb.details_row((4, 0, 5, "A-9"), True, "bug", 0, 2, "", 1, 3)
    assert found.startswith(" enter open ticket · tab next · /bug 1/2 · n next") and found.endswith("q close · [ back · ] forward")
    assert jb.details_row(None, False, "", 0, 0, "Copied", 0, 0).startswith(" Copied · / find")  # a message comes first


if __name__ == "__main__":
    run(globals())
