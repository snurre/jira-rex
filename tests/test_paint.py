"""Drawing the board: cards, columns, scrolling and labels."""

import json
import os
from pathlib import Path
from unittest import mock

from support import ME, agent, board, card, isolated, jb, keys_board, run, screen


class Waiting:
    """Stands in for a running fetch thread."""


def labels(rows):
    return [key for key, _ in rows if key]


def test_the_key_list_of_the_board_follows_what_is_active():
    plain = jb.board_help(True, 0, False, False, False)
    assert plain == jb.KEYS and jb.help_columns(1, plain)[0][0] == ("", "Navigation")
    marked = jb.board_help(True, 3, False, False, False)
    assert marked[0] == ("", "3 marked") and ("Esc", "clear the marks") in marked and marked[4:] == jb.KEYS
    searching = jb.board_help(True, 0, True, False, False)
    assert searching[:3] == [("", "Search"), ("/", "edit the search"), ("Esc", "clear the search")]
    backlog = jb.board_help(True, 0, False, True, False)
    assert "s" not in labels(backlog) and ("b", "switch back to the board") in backlog  # the backlog has no swimlanes
    assert ("i", "go to the coding agent session of the ticket") in jb.board_help(True, 0, False, False, True)
    nothing = jb.board_help(False, 0, False, False, False)
    assert not {"enter space", "x", "y", "o", "v", "i", "c"} & set(labels(nothing)) and ("", "none: no ticket is selected") in nothing
    for rows in (plain, marked, searching, backlog, nothing):
        assert rows.count(("", "")) == 1  # one blank row between the columns


def test_the_key_list_of_the_details_follows_the_link_and_the_search():
    base = jb.detail_help("", True, False)
    assert ("enter", "open this ticket in the browser") in base and "Tab / S-Tab" in labels(base) and "/  n b" in labels(base)
    assert ("enter", "open the ticket") in jb.detail_help("ticket", True, False)
    assert ("enter", "open the link in the browser") in jb.detail_help("url", True, False)
    assert ("enter", "view the file here") in jb.detail_help("file", True, False)
    assert "Tab / S-Tab" not in labels(jb.detail_help("", False, False))  # no links to move between
    finding = jb.detail_help("", True, True)
    assert "/  n b" not in labels(finding) and ("n b", "next / previous match") in finding
    assert all(rows.count(("", "")) == 1 for rows in (base, finding, jb.detail_help("file", False, True)))


def everything_available(b):
    """Puts `b` in a state where every command can run: in Rex, with an API token, on a project with a scrum board."""
    b.settings = jb.ProjectSettings({"PROJECT": "A", "BOARD": "7"})
    b.kind = "scrum"
    b.me = "me@example.com"
    return mock.patch.object(jb, "has_token", lambda email: True)


def test_the_board_opens_the_key_list_for_what_is_active():
    b = keys_board()
    shown = []
    with (
        everything_available(b),
        mock.patch.dict(os.environ, {"REX_BLOCK": "block"}),
        mock.patch.object(jb, "show_help", lambda screen, keys=None: shown.append(keys)),
    ):
        jb.handle_key(None, b, {}, ord("?"))
        b.marked = {"A-1"}
        jb.handle_key(None, b, {}, ord("?"))
    assert shown[0] == jb.KEYS and shown[1][0] == ("", "1 marked")


def test_the_bottom_line_of_the_board_lists_the_keys_of_what_is_active():
    b = keys_board()
    with everything_available(b), mock.patch.dict(os.environ, {"REX_BLOCK": "block"}):
        assert jb.key_help().endswith("N new · q hide · Q quit")  # no board: the general keys
        selected = b.current()  # A-1, In Dev, held by someone
        line = jb.key_help(b)
        assert line.startswith(" ? keys · H L move · A reassign · ! flag · i agent · enter details")
        assert "In Dev" not in line and "Triage" not in line  # the column shows the status
        assert "s lanes · b backlog" in line and line.endswith("N new · q hide · Q quit")
        b.row = {1: 1}  # A-2 has nobody
        assert " A assign · " in jb.key_help(b)
        b.row = {1: 0}
        selected["flagged"] = True
        assert "! unflag" in jb.key_help(b)
        b.search = "A"
        assert jb.key_help(b).startswith(" ? keys · Esc clear search · H L move")
        b.search = ""
        b.agents = {"A-1": {"app": "claude", "state": "idle"}}
        assert "i go to agent" in jb.key_help(b) and "i go to agent" not in jb.key_help(keys_board())
        b.agents = {"A-1": {"app": "claude", "state": "waiting"}}
        assert "i answer the agent" in jb.key_help(b)
        b.marked = {"A-1", "A-2"}
        assert jb.key_help(b).startswith(" 2 marked · M move · A assign") and "Esc unmark" in jb.key_help(b)
        b.marked = set()
        b.flat = True
        assert "S sprint · b board" in jb.key_help(b) and "s lanes" not in jb.key_help(b)  # the backlog has no lanes
        assert jb.key_help(board([], layout=None)).startswith(" ? keys · r refresh")  # nothing to select
    assert "…" in jb.help_line(30, board=b) and len(jb.help_line(30, board=b)) <= 29  # it still cuts to the width


def test_a_key_of_a_command_that_cannot_run_is_left_out_of_the_row_and_the_lists():
    b = keys_board()
    with mock.patch.dict(os.environ, {"REX_BLOCK": "block"}), everything_available(b):
        everything = jb.key_help(b)
        assert all(part in everything for part in ("! flag", "v pane", "b backlog", "N new"))
    with mock.patch.dict(os.environ, {"REX_BLOCK": ""}), everything_available(b), mock.patch.object(jb, "has_token", lambda email: False):
        line = jb.key_help(b)
        assert "! flag" not in line and "v pane" not in line  # no token, and not in Rex
        assert "enter details" in line and "A reassign" in line and "b backlog" in line  # the rest stays
        off = frozenset(jb.unavailable(b))
        assert {"flag", "open_in_pane", "priority", "watch", "sprint"} <= off
        keys = jb.board_help(True, 0, False, False, False, off)
        assert not {"!", "P", "W", "S", "v"} & {key for key, _ in keys}
        assert {"A", "C", "b"} <= {key for key, _ in keys} and keys.count(("", "")) == 1
        assert "P" not in {key for key, _ in jb.detail_help("", True, False, off)}
    with mock.patch.dict(os.environ, {"REX_BLOCK": "block"}), everything_available(b):
        b.settings = jb.ProjectSettings({})  # no project
        line = jb.key_help(b)
        assert "b backlog" not in line and "N new" not in line and "S sprint" not in jb.key_help(b)
        b.settings = jb.ProjectSettings({"PROJECT": "A"})  # a project, but no board for sprints
        assert jb.unavailable(b)["sprint"] == "no board set"
        b.busy = {"A-1": "In Dev"}
        assert jb.unavailable(b, b.current())["assign"] == "Jira is working on it" and "assign" not in jb.unavailable(b)


def test_the_bottom_line_of_the_details_follows_the_link_and_the_search():
    link = (4, 0, 5, "A-9")
    assert jb.detail_keys(None, True, "", 0, 0) == ["tab links", "/ find"]
    assert jb.detail_keys(None, False, "", 0, 0) == ["/ find"]
    assert jb.detail_keys(link, True, "", 0, 0) == ["enter open ticket", "tab next", "/ find"]
    assert jb.detail_keys((4, 0, 5, "url:https://x.io"), True, "", 0, 0)[0] == "enter open link"
    assert jb.detail_keys((4, 0, 5, "file:7"), True, "", 0, 0)[0] == "enter view file"
    assert jb.detail_keys(None, True, "bug", 1, 3) == ["tab links", "/bug 2/3", "n next", "b prev", "Esc ends find"]
    assert jb.detail_keys(None, False, "zzz", 0, 0) == ["/zzz no match", "Esc ends find"]


def test_card_height_follows_the_whole_title():
    long_title = card("A-1", "In Dev")
    long_title["summary"] = "word " * 20
    lines = jb.summary_lines(long_title, 20)
    assert len(lines) > 3 and all(len(line) <= 20 for line in lines)
    assert " ".join(lines) == long_title["summary"].strip()
    assert jb.card_height(long_title, 20) == len(lines) + 3
    empty = card("A-2", "In Dev")
    empty["summary"] = ""
    assert jb.summary_lines(empty, 20) == [""] and jb.card_height(empty, 20) == 4


def test_scroll_offset_keeps_the_selected_card_fully_visible():
    heights = [4, 6, 4, 5]
    assert jb.scroll_offset(heights, 3, 0, 12) == 2
    assert jb.scroll_offset(heights, 1, 0, 12) == 0
    assert jb.scroll_offset(heights, 0, 2, 12) == 0
    assert jb.scroll_offset(heights, 2, 1, 12) == 1
    assert jb.scroll_offset([30], 0, 0, 12) == 0


def test_visible_defaults_to_five_and_zero_means_as_many_as_fit():
    assert jb.parse_visible("") == 5
    assert jb.parse_visible("abc") == 5
    assert jb.parse_visible("3") == 3
    assert jb.parse_visible("0") == 0
    assert jb.visible_columns(9, 200, jb.parse_visible("")) == 5
    assert jb.visible_columns(9, 200, jb.parse_visible("0")) == 8
    assert jb.visible_columns(3, 200, jb.parse_visible("")) == 3


def test_visible_columns_honours_the_setting_within_what_fits():
    assert jb.visible_columns(9, 200, 0) == 8
    assert jb.visible_columns(9, 200, 4) == 4
    assert jb.visible_columns(9, 200, 30) == 9
    assert jb.visible_columns(40, 200, 30) == 16
    assert jb.visible_columns(3, 200, 5) == 3
    assert jb.visible_columns(9, 10, 4) == 1


def test_scroll_marks_count_the_cards_out_of_view():
    assert jb.scroll_marks(0, 5, 5) == ""
    assert jb.scroll_marks(0, 3, 10) == "▼7"
    assert jb.scroll_marks(4, 10, 10) == "▲4"
    assert jb.scroll_marks(2, 6, 10) == "▲2 ▼4"
    assert jb.scroll_marks(0, 0, 0) == ""


def test_the_spinner_shows_only_while_a_first_load_runs_and_turns_with_time():
    b = board([])
    assert jb.loading_text(b, 0) == ""
    b.worker = Waiting()
    assert jb.loading_text(b, 0) == "⠋"  # the throbber alone, no text
    assert jb.loading_text(b, 0.1) == "⠙"
    assert jb.loading_text(b, 1.0) == "⠋"
    b.fetched = 123.0
    assert jb.loading_text(b, 0) == ""
    b.fetched, b.worker = 0.0, None
    assert jb.loading_text(b, 0) == ""


def test_a_single_project_shows_no_tabs():
    with isolated(PROJECTS=[{}]):
        assert jb.project_tabs() == ""


def test_hit_testing_prefers_the_card_over_its_column():
    b = board([])
    b.view.hits = [(0, 20, 2, 30, 0, None), (0, 20, 4, 9, 0, 0)]
    assert b.view.at(5, 5) == (0, 0)
    assert b.view.at(5, 20) == (0, None)
    assert b.view.at(25, 5) is None


def test_draw_list_leaves_the_cards_unchanged():
    jb.ICONS = "nerd"
    items = [card("A-1", "Triage"), {**card("A-2", "Triage"), "group": "Sprint 1 (active)"}]
    before = json.dumps(items)
    b = board(items, layout=None)
    with mock.patch.object(jb, "curses", mock.MagicMock()):
        jb.draw_list(screen(), b, ["Backlog", ["Triage"], items], 40, 120)
    assert json.dumps(items) == before


def test_the_backlog_shows_the_avatar_of_the_assignee_before_the_name():
    drawn = []
    items = [{**card("A-1", "Triage", ME), "group": ""}]
    b = board(items, layout=None)
    b.fetched = 1.0
    with isolated(KITTY=True):
        path = jb.avatar_path(ME["accountId"])
        os.makedirs(os.path.dirname(path))
        Path(path).write_bytes(b"png")
        jb.begin_avatars()
        with (
            mock.patch.object(jb, "curses", mock.MagicMock()),
            mock.patch.object(jb, "put", lambda s, y, x, text, attr=0: drawn.append(text)),
        ):
            jb.draw_list(screen(), b, ["Backlog", ["Triage"], items], 40, 120)
        assert jb._wanted == [(path, 3, 120 - 36 + 16, 2, 1)]
        assert any(text.endswith("   Me") for text in drawn)  # the name starts after the room for the avatar


def test_drawing_with_lanes_limits_and_a_sprint_does_not_fail():
    b = board([{**card("A-1", "In Dev"), "parent": {"key": "E-1", "summary": "One"}}, card("A-2", "Triage")])
    b.limits = {"columns": {"In Dev": [None, 0]}, "subtasks": True}
    b.sprints = [{"name": "Sprint 4", "goal": "", "end": "2026-12-03"}]
    with mock.patch.object(jb, "curses", mock.MagicMock()):
        for lanes in jb.LANES:
            b.lanes = lanes
            jb.draw(screen(), b)
    assert any(row is not None for *_, row in b.view.hits)


def test_the_backlog_shows_long_keys_whole():
    drawn = []
    b = board([{**card("PLATFORM-1234", "Triage"), "group": ""}], layout=None)
    b.flat, b.fetched = True, 1.0
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "put", lambda s, y, x, text, attr=0: drawn.append(text)):
        jb.draw_list(screen(), b, ["Backlog", ["Triage"], b.cards], 40, 120)
    assert "PLATFORM-1234" in drawn


def test_a_label_has_one_colour_from_its_name_and_long_label_lists_end_in_a_count():
    assert jb.label_style("backend") == jb.label_style("backend") and jb.label_style("backend").startswith("label")
    assert len({jb.label_style(name) for name in ("web", "auth", "backend", "billing", "data", "ui")}) > 1
    spans = jb.label_spans(["web", "auth", "backend", "billing"], 16)
    assert jb.plain(spans) == "web auth +2" and spans[0] == ("web", jb.label_style("web"))
    assert jb.text_width(jb.plain(jb.label_spans(["a-very-long-label"], 5))) <= 5


def test_the_labels_option_adds_a_label_row_to_cards():
    c = {**card("A-1", "In Dev"), "labels": ["web"]}
    with isolated(SHOW_LABELS=False):
        plain_height = jb.card_height(c, 20)
    with isolated(SHOW_LABELS=True):
        assert jb.card_height(c, 20) == plain_height + 1
        assert jb.card_height({**c, "labels": []}, 20) == plain_height  # no labels, no row
        drawn = []
        screen = mock.MagicMock()
        screen.addstr.side_effect = lambda y, x, text, attr=0: drawn.append((y, text))
        with mock.patch.object(jb, "curses", mock.MagicMock()):
            jb.draw_card(screen, c, 0, 5, 20, 0)
        assert (5 + plain_height - 2, "web") in drawn  # under the summary, above the assignee


def test_a_card_leaves_room_for_the_avatar_of_its_assignee():
    c = card("A-1", "In Dev", ME)
    for shown, indent in ((True, "   "), (False, "")):
        with isolated(KITTY=shown):
            path = jb.avatar_path(ME["accountId"])
            os.makedirs(os.path.dirname(path))
            Path(path).write_bytes(b"png")
            drawn = []
            fake = mock.MagicMock()
            fake.addstr.side_effect = lambda y, x, text, attr=0, into=drawn: into.append((y, x, text))
            jb.begin_avatars()
            with mock.patch.object(jb, "curses", mock.MagicMock()):
                jb.draw_card(fake, c, 0, 5, 20, 0)
            row = 5 + jb.card_height(c, 20) - 2
            assert any(y == row and text.startswith(indent + "Me") for y, _, text in drawn)
            assert jb._wanted == ([(path, row, 1, 2, 1)] if shown else [])


def test_hiding_unassigned_leaves_out_the_row_of_a_card_without_an_assignee():
    nobody, mine = card("A-1", "In Dev"), card("A-2", "In Dev", ME)
    for hidden in (False, True):
        with isolated(HIDE_UNASSIGNED=hidden):
            drawn = []
            fake = mock.MagicMock()
            fake.addstr.side_effect = lambda y, x, text, attr=0, into=drawn: into.append(text.strip())
            with mock.patch.object(jb, "curses", mock.MagicMock()):
                jb.draw_card(fake, nobody, 0, 5, 20, 0)
            assert ("unassigned" in drawn) != hidden
            assert jb.card_height(nobody, 20) == jb.card_height(mine, 20) - hidden  # the card is a row shorter, a person's is not


def test_a_saved_first_column_past_the_last_page_is_moved_back():
    layout = [(name, [name]) for name in "ABCDEF"]
    b = board([card(f"X-{n}", name) for n, name in enumerate("ABCDEF")], layout)
    b.ci, b.h0 = 4, 4  # a view saved when fewer columns fit
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "VISIBLE", 3):
        jb.draw(screen(), b)
    assert b.h0 == 3 and b.ci == 4  # the last three columns show, and the selected one is among them


def test_drawing_marked_and_changed_cards_does_not_fail():
    b = keys_board()
    b.marked, b.changed, b.agents = {"A-1"}, {"A-2"}, {"A-2": agent("working"), "A-3": agent("blocked")}
    drawn = []
    with mock.patch.object(jb, "curses", mock.MagicMock()):
        jb.draw(screen(), b)
        b.flat = True
        jb.draw(screen(), b)
        with mock.patch.object(jb, "put", lambda s, y, x, text, attr=0: drawn.append(text)):
            jb.draw_card(None, b.cards[2], 0, 0, 20, 0, agent="blocked")
    assert "?" in drawn  # the agent of A-3 waits for the user


if __name__ == "__main__":
    run(globals())
