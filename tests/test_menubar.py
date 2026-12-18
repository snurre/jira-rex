"""The menu bar: its menus, the keys on their rows, and what a click on a title does."""

import curses
import os
from unittest import mock

from support import jb, keys_board, run, screen


def menu_rows(b, index, token=True):
    """The rows of menu `index` as {label: row}, in Rex, with or without an API token."""
    with mock.patch.object(jb, "has_token", lambda email: token), mock.patch.dict(os.environ, {"REX_BLOCK": "block"}):
        return {row.label: row for row in jb.rows_of(b, index)}


def index_of(title):
    return [name for name, _ in jb.menus()].index(title)


def test_every_command_with_a_help_text_or_a_menu_row_or_acting_on_a_ticket_is_in_a_menu():
    with mock.patch.dict(os.environ, {"REX_BLOCK": "block"}):
        in_menus = {entry.command for _, entries in jb.menus() for entry in entries}
    left_out = [c.name for c in jb.COMMANDS if (c.help or c.menu or c.ticket) and c.name not in in_menus]
    assert left_out == []
    assert {"refresh", "search", "filter", "lanes", "backlog", "projects", "go_to_ticket", "help", "quit", "hide"} <= in_menus


def test_a_row_shows_the_key_of_its_command_at_the_right():
    b = keys_board()
    rows = menu_rows(b, index_of("Edit"))
    assert rows["Comment…"].hint == "C" and rows["Undo"].hint == "U"
    assert menu_rows(b, index_of("Ticket"))["Open details"].hint == "Space Enter"
    assert (
        menu_rows(b, index_of("Board"))["Next project"].hint == "Tab"
        and menu_rows(b, index_of("Board"))["Previous project"].hint == "S-Tab"
    )
    move = menu_rows(b, index_of("Move"))
    assert [move[label].hint for label in ("Move to the previous status", "Move to the next status")] == ["H", "L"]
    assert [move[label].value for label in ("Move up in the column", "Move down in the column")] == [ord("K"), ord("J")]


def test_a_row_runs_the_first_key_of_its_command():
    rows = menu_rows(keys_board(), index_of("Board"))
    assert rows["Refresh"].value == ord("r") and rows["Hide the board"].value == ord("q") and rows["Quit the board"].value == ord("Q")


def test_without_rex_one_row_quits():
    b = keys_board()
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("REX_BLOCK", None)
        labels = [row.label for row in jb.rows_of(b, index_of("Board"))]
    assert "Quit" in labels and "Hide the board" not in labels and "Quit the board" not in labels


def test_a_command_that_cannot_run_is_a_row_that_cannot_be_chosen():
    b = keys_board()
    assert menu_rows(b, index_of("Edit"), token=False)["Flag / remove the flag"].value is None
    assert menu_rows(b, index_of("Edit"), token=True)["Flag / remove the flag"].value == ord("!")
    b.cards = []
    empty = menu_rows(b, index_of("Ticket"))
    assert empty["Open details"].value is None and empty["Open details"].hint == "Space Enter"
    assert menu_rows(b, index_of("Board"))["Refresh"].value == ord("r")


def test_the_bar_is_drawn_on_the_top_row_and_keeps_where_each_title_is():
    b = keys_board()
    drawn = []
    with mock.patch.object(jb, "put", lambda win, y, x, text, attr=0: drawn.append((y, x, text, attr))):
        jb.draw_bar(screen(), b, 1)
    titles = [item for item in drawn if item[2].strip() in {name for name, _ in jb.menus()}]
    assert {y for y, *_ in titles} == {0} and len(b.view.bar) == len(jb.menus())
    assert [item[3] for item in titles] == [curses.A_REVERSE if n == 1 else curses.A_NORMAL for n in range(len(titles))]
    first, second = b.view.bar[0], b.view.bar[1]
    assert jb.title_at(b, first[0]) == 0 and jb.title_at(b, first[1] - 1) == 0 and jb.title_at(b, second[0]) == 1
    assert jb.title_at(b, first[1]) is None and jb.title_at(b, 99) is None


def test_a_narrow_screen_draws_only_the_titles_that_fit():
    b = keys_board()
    narrow = screen()
    narrow.getmaxyx.return_value = (40, 20)
    with mock.patch.object(jb, "put", lambda *args: None):
        jb.draw_bar(narrow, b)
    assert 0 < len(b.view.bar) < len(jb.menus()) and all(x1 < 20 for _, x1 in b.view.bar)


def test_a_menu_opens_under_its_title_and_the_pointer_on_another_title_opens_that_menu():
    b = keys_board()
    with mock.patch.object(jb, "put", lambda *args: None):
        jb.draw_bar(screen(), b)
    asked = []

    def menu(terminal, title, rows, at, bar):
        asked.append((at, bar.current, [row.label for row in rows][:1]))
        if len(asked) == 1:
            raise jb.SwitchMenuError(2)
        return ord("r")

    with mock.patch.object(jb, "menu_popup", menu):
        assert jb.open_bar_menu(None, b, 0) == ord("r")
    assert [(at, current) for at, current, _ in asked] == [((b.view.bar[0][0], 1), 0), ((b.view.bar[2][0], 1), 2)]


def test_a_click_on_a_title_runs_the_command_that_is_chosen_from_its_menu():
    b = keys_board()
    with mock.patch.object(jb, "put", lambda *args: None):
        jb.draw_bar(screen(), b)
    refreshed = []
    x = b.view.bar[0][0]
    with (
        mock.patch.object(jb, "read_mouse", lambda terminal: ("press", x, 0)),
        mock.patch.object(jb, "open_bar_menu", lambda terminal, board, index, nested: ord("r") if index == 0 else None),
        mock.patch.object(b, "start_fetch", lambda: refreshed.append(1)),
    ):
        assert jb.handle_key(screen(), b, {}, 27) is b
    assert refreshed == [1]


def test_a_click_on_a_title_whose_menu_closes_without_a_choice_does_nothing_and_a_click_elsewhere_is_a_board_click():
    b = keys_board()
    with mock.patch.object(jb, "put", lambda *args: None):
        jb.draw_bar(screen(), b)
    clicks = []
    x = b.view.bar[0][0]
    with (
        mock.patch.object(jb, "open_bar_menu", lambda terminal, board, index, nested: None),
        mock.patch.object(jb, "mouse", lambda terminal, board, kind, mx, my: clicks.append((kind, mx, my))),
    ):
        with mock.patch.object(jb, "read_mouse", lambda terminal: ("press", x, 0)):
            jb.handle_key(screen(), b, {}, 27)
        assert clicks == []
        with mock.patch.object(jb, "read_mouse", lambda terminal: ("press", 90, 0)):  # the bar row, past the last title
            jb.handle_key(screen(), b, {}, 27)
        with mock.patch.object(jb, "read_mouse", lambda terminal: ("press", x, 3)):
            jb.handle_key(screen(), b, {}, 27)
    assert clicks == [("press", 90, 0), ("press", x, 3)]


def test_the_commands_with_choices_open_the_menus_of_the_right_click_menu_and_keep_their_key():
    b = keys_board()
    b.settings = jb.ProjectSettings({"BOARD": "7"})
    card = b.cards[1]
    b.ci, b.row = 1, {1: 1}
    with mock.patch.object(jb, "has_token", lambda email: True), mock.patch.dict(os.environ, {"REX_BLOCK": "block"}):
        nested = lambda names: jb.nested_menus(None, b, b.current(), names)  # noqa: E731
        rows = {row.label: row for name, _ in jb.menus() for row in jb.rows_of(b, [n for n, _ in jb.menus()].index(name), nested)}
    opening = {label for label, row in rows.items() if row.children}
    assert opening == {
        "Filter…",
        "Swimlanes",
        "Copy…",
        "Move to a status…",
        "Move to a sprint…",
        "Assign…",
        "Set the priority…",
        "Add or remove a label…",
    }
    assert rows["Assign…"].hint == "A" and rows["Assign…"].value == ord("A") and card["key"] == "A-2"
    assert jb.row_mark(rows["Assign…"]) == "A ▸" and jb.row_mark(rows["Comment…"]) == "C"


def test_a_menu_only_asks_for_the_menus_beside_its_own_commands():
    b = keys_board()
    asked = []
    with mock.patch.object(jb, "has_token", lambda email: True):
        jb.rows_of(b, [n for n, _ in jb.menus()].index("View"), lambda names: asked.append(names) or {})
    assert asked == [{entry.command for entry in dict(jb.menus())["View"]}]


def test_a_row_chosen_in_a_menu_beside_a_command_runs_its_action_and_not_a_key():
    b = keys_board()
    with mock.patch.object(jb, "put", lambda *args: None):
        jb.draw_bar(screen(), b)
    ran = []
    with (
        mock.patch.object(jb, "read_mouse", lambda terminal: ("press", b.view.bar[3][0], 0)),
        mock.patch.object(jb, "open_bar_menu", lambda terminal, board, index, nested: lambda: ran.append("sprint")),
        mock.patch.object(jb, "ticket_action", lambda *args: ran.append("key")),
    ):
        assert jb.handle_key(screen(), b, {}, 27) is b
    assert ran == ["sprint"]


def test_the_header_and_the_columns_start_under_the_bar():
    b = keys_board()
    rows = {}
    with (
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "put", lambda win, y, x, text, attr=0: rows.setdefault(y, text)),
    ):
        jb.draw(screen(), b, flush=False)
    assert rows[0].strip() == jb.menus()[0][0] and rows[1].strip() and min(y0 for _, _, y0, *_ in b.view.hits) >= 3


if __name__ == "__main__":
    run(globals())
