"""The context menu of a card: its rows, the menus beside them, and what the rows do."""

import os
from unittest import mock

from support import ME, OTHER, jb, keys_board, run


def rows_of(b, c):
    """The rows of the menu of `c` in a state where every command can run: in Rex, with an API token."""
    with mock.patch.object(jb, "has_token", lambda email: True), mock.patch.dict(os.environ, {"REX_BLOCK": "block"}):
        return {row.label: row for row in jb.card_rows(None, b, c)}


def test_the_commands_with_choices_open_a_menu_and_the_others_show_their_key():
    b = keys_board()
    b.settings = jb.ProjectSettings({"BOARD": "7"})
    rows = rows_of(b, b.cards[1])
    opening = {"Copy…", "Move to a status", "Assign", "Set the priority", "Add or remove a label", "Move to a sprint"}
    assert {label for label, row in rows.items() if row.children} == opening
    assert rows["Comment"].hint == "C" and rows["Open in the browser"].hint == "o" and rows["Open details"].hint == ""


def test_the_copy_menu_lists_what_each_choice_copies_and_a_row_copies_it():
    b = keys_board()
    copied = []
    with mock.patch.object(jb, "site", lambda: "https://acme.atlassian.net"), mock.patch.object(jb, "copy_text", copied.append):
        children = rows_of(b, b.cards[1])["Copy…"].children()
        assert [row.label for row in children][:2] == ["Key", "URL"] and children[0].hint == "A-2"
        children[0].value()
    assert copied == ["A-2"] and b.msg == "Copied A-2"


def test_the_priority_menu_uses_the_priorities_the_board_holds_and_a_row_sets_it():
    b = keys_board()
    b.priorities = ["High", "Low"]
    b.cards[1]["priority"] = "Low"
    b.marked = {"A-2"}
    set_to = []
    with mock.patch.object(jb, "change_priority", lambda board, cards, name: set_to.append((cards[0]["key"], name))):
        high, low = rows_of(b, b.cards[1])["Set the priority"].children()
        assert low.hint == "current" and low.value is None
        high.value()
    assert set_to == [("A-2", "High")] and not b.marked


def test_the_priorities_the_board_does_not_hold_load_when_the_menu_is_built_and_are_kept():
    b = keys_board()
    loads = []
    with mock.patch.object(jb, "load_priority_names", lambda board: loads.append(1) or ["High", "Low"]):
        rows = rows_of(b, b.cards[1])
        assert loads == [1]  # started before the menu is on the screen
        assert [row.label for row in rows["Set the priority"].children()] == ["High", "Low"]
    assert b.priorities == ["High", "Low"]


def test_a_menu_that_cannot_load_says_why_in_one_row():
    b = keys_board()
    b.settings = jb.ProjectSettings({"BOARD": "7"})
    with (
        mock.patch.object(jb, "load_sprints", mock.Mock(side_effect=RuntimeError("HTTP 500"))),
        mock.patch.object(jb, "load_priority_names", mock.Mock(side_effect=RuntimeError("Jira said no"))),
    ):
        rows = rows_of(b, b.cards[1])
        sprints, priorities = rows["Move to a sprint"].children(), rows["Set the priority"].children()
    assert [row.label for row in sprints] == ["Could not load sprints: HTTP 500"]
    assert [row.label for row in priorities] == ["Could not load priorities: Jira said no"]


def test_the_sprint_row_is_disabled_on_a_board_that_has_no_sprints_and_loads_nothing():
    b = keys_board()
    loads = []
    with mock.patch.object(jb, "load_sprints", lambda board: loads.append(1) or []):
        for settings, kind, hint in [
            ({}, "", "no board set"),
            ({"BOARD": "7"}, "simple", "no sprints"),
            ({"BOARD": "7"}, "kanban", "no sprints"),
        ]:
            b.settings, b.kind = jb.ProjectSettings(settings), kind
            row = rows_of(b, b.cards[1])["Move to a sprint"]
            assert (row.hint, row.value, row.children) == (hint, None, None)
        assert loads == []
        for kind in ("scrum", ""):  # a scrum board, and one whose kind is not known yet
            b.settings, b.kind = jb.ProjectSettings({"BOARD": "7"}), kind
            assert rows_of(b, b.cards[1])["Move to a sprint"].children is not None
        assert loads == [1, 1]


def test_the_sprint_menu_lists_the_sprints_and_the_backlog():
    b = keys_board()
    sent = []
    b.settings = jb.ProjectSettings({"BOARD": "7"})
    sprints = [{"id": 7, "name": "Sprint 7", "state": "active"}]
    with (
        mock.patch.object(jb, "load_sprints", lambda board: sprints),
        mock.patch.object(jb, "send_to_sprint", lambda board, cards, groups, chosen: sent.append((cards[0]["key"], chosen))),
    ):
        seven, backlog = rows_of(b, b.cards[1])["Move to a sprint"].children()
        seven.value()
        backlog.value()
    assert seven.label == "Sprint 7 (active)" and sent == [("A-2", "7"), ("A-2", "backlog")]


def test_the_status_menu_loads_the_moves_the_board_does_not_hold_and_offers_what_the_workflow_allows():
    b = keys_board()
    moved = []
    with (
        mock.patch.object(jb, "has_token", lambda email: True),
        mock.patch.object(jb, "load_transitions", lambda board, missing: {group: {"Triage"} for group, _ in missing}),
        mock.patch.object(jb, "transition", lambda board, moves: moved.append([(c["key"], status) for c, status in moves])),
    ):
        children = rows_of(b, b.cards[1])["Move to a status"].children()
        assert [row.label for row in children] == ["Triage", "In Dev"] and children[1].hint == "current"
        children[0].value()
    assert b.transitions == {("A", "Task", "In Dev"): {"Triage"}} and moved == [[("A-2", "Triage")]]


def test_a_change_waits_while_jira_still_works_on_the_ticket():
    b = keys_board()
    b.priorities = ["High"]
    b.busy["A-2"] = "move"
    set_to = []
    with mock.patch.object(jb, "change_priority", lambda board, cards, name: set_to.append(name)):
        rows_of(b, b.cards[1])["Set the priority"].children()[0].value()
    assert set_to == [] and "still working" in b.msg


def test_the_assignee_and_label_menus_list_the_likely_choices_and_end_with_the_full_list():
    b = keys_board()
    b.me = "me@example.com"
    b.cards[0]["labels"], b.cards[2]["labels"] = ["web"], ["api"]
    rows = rows_of(b, b.cards[0])
    assert [row.label for row in rows["Assign"].children()][-1] == "Someone else…"
    labels = [row.label for row in rows["Add or remove a label"].children()]
    assert labels == ["✓ web", "api", "Other label…"]


def test_the_assignee_menu_shows_the_avatar_of_each_person():
    b = keys_board()
    b.me, b.account_id = ME["emailAddress"], ME["accountId"]
    b.cards[0]["assignee"], b.cards[2]["assignee"] = ME, OTHER
    rows = {row.label: row for row in rows_of(b, b.cards[1])["Assign"].children()}
    assert rows["Unassigned"].avatar == "" and rows["Someone else…"].avatar == ""
    assert rows["Assign to me"].avatar == "a1" and rows["Other"].avatar == "a2"


def test_a_right_click_selects_the_card_and_runs_the_row_that_is_chosen():
    b = keys_board()
    b.view.hits = [(0, 40, 0, 5, 1, 1)]
    asked, ran = [], []

    def menu(screen, title, rows, at):
        asked.append((title, at, [row.label for row in rows]))
        return lambda: ran.append(title)

    with (
        mock.patch.object(jb, "menu_popup", menu),
        mock.patch.object(jb, "draw", lambda screen, board: None),
    ):
        b.view.hover = ("A-1", 0, 0, 0.0)
        jb.open_menu(None, b, 3, 2)
        assert b.view.hover is None  # the card preview goes while the menu is open
        assert b.current()["key"] == "A-2" and ran == ["A-2"] and asked[0][:2] == ("A-2", (3, 2))
        assert "Copy…" in asked[0][2] and "Open details" in asked[0][2]
        jb.open_menu(None, b, 90, 20)  # no card under the click
        assert len(asked) == 1


def test_the_swimlanes_menu_marks_the_lanes_on_show_and_a_row_shows_the_others():
    b = keys_board()
    b.view.lane_top = 5
    rows = jb.lanes_children(b)()
    assert [(row.label, row.hint) for row in rows] == [("No swimlanes", "current"), ("By epic", ""), ("By assignee", "")]
    assert rows[0].value is None
    rows[2].value()
    assert b.lanes == "assignee" and b.view.lane_top == 0 and b.msg == "Swimlanes by assignee"
    jb.lanes_children(b)()[0].value()
    assert b.lanes == "" and b.msg == "No swimlanes"


def test_the_backlog_has_no_swimlanes_to_choose():
    b = keys_board()
    assert "lanes" not in jb.unavailable(b)
    b.flat = True
    assert jb.unavailable(b)["lanes"] == "the backlog has no swimlanes"


def test_the_filter_menu_lists_the_filters_with_their_values_beside_them_and_a_row_adds_or_removes_a_value():
    b = keys_board()
    rows = jb.filter_children(b)()
    assert [row.label for row in rows][:2] == ["Assignee: Everyone", "Type: any"] and all(row.children for row in rows)
    assert "Clear all filters" not in [row.label for row in rows]
    values = {row.label.split("  ")[0]: row for row in rows[0].children()}
    assert {"Mine", "Unassigned"} <= set(values)
    values["Unassigned"].stay()
    assert b.facets == {"assignee": ["unassigned"]}
    again = {row.label.split("  ")[0]: row for row in jb.filter_children(b)()[0].children()}
    assert again["Unassigned"].hint == "✓" and again["Mine"].hint == ""
    again["Mine"].stay()
    assert b.facets == {"assignee": ["unassigned", "me"]}
    jb.filter_children(b)()[0].children()[1].stay()  # Unassigned again takes it out
    assert b.facets == {"assignee": ["me"]}


def test_the_filter_menu_clears_every_filter_and_says_when_a_filter_has_no_values():
    b = keys_board()
    b.facets = {"assignee": ["me"]}
    rows = jb.filter_children(b)()
    assert rows[-1].label == "Clear all filters" and rows[-1].children is None
    rows[-1].value()
    assert b.facets == {}
    b.cards = []
    empty = {row.label.split(":")[0]: row for row in jb.filter_children(b)()}
    assert [row.label for row in empty["Label"].children()] == ["No values on this board"]


def test_a_right_click_while_the_menu_is_open_opens_it_again_where_the_click_was():
    b = keys_board()
    b.view.hits = [(0, 40, 0, 2, 1, 0), (0, 40, 2, 4, 1, 1)]
    asked = []

    def menu(screen, title, rows, at):
        asked.append((title, at))
        if asked.count("draw") == 1:
            raise jb.ContextClickError(3, 3)

    with mock.patch.object(jb, "menu_popup", menu), mock.patch.object(jb, "draw", lambda screen, board: asked.append("draw")):
        jb.open_menu(None, b, 3, 0)
    assert asked == ["draw", ("A-1", (3, 0)), "draw", ("A-2", (3, 3))] and b.current()["key"] == "A-2"


if __name__ == "__main__":
    run(globals())
