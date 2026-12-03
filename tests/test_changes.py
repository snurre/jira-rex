"""The changes to tickets that need no screen: assignee rows, moves and ranks, and how the cards change while Jira works."""

import http.client
import json
import time
from unittest import mock

from support import ME, OTHER, PEOPLE, board, card, isolated, jb, keys_board, refresh_result, run


def test_assignee_entries_follow_jiras_order_with_me_listed_once():
    entries = jb.assignee_entries("me@example.com", PEOPLE, {"z": 3})
    assert [e["value"] for e in entries] == ["unassigned", "default", "@me", "b", "z"]
    assert entries[2]["person"] is PEOPLE["a"] and entries[2]["email"] == "me@example.com"
    assert entries[-1]["detail"] == "3 on board" and entries[-2]["detail"] == ""
    assert [e["value"] for e in jb.assignee_entries("", PEOPLE, {})] == ["unassigned", "default", "a", "b", "z"]


def test_resolve_assignee_maps_every_kind_of_answer():
    b = board([card("A-1", "In Dev", PEOPLE["a"])])
    b.me = "me@example.com"
    assert jb.resolve_assignee(b, None, PEOPLE) is None
    assert jb.resolve_assignee(b, "unassigned", PEOPLE) == (None, None)
    assert jb.resolve_assignee(b, "default", PEOPLE) == ("default", None)
    assert jb.resolve_assignee(b, "@me", PEOPLE) == ("@me", PEOPLE["a"])
    assert jb.resolve_assignee(b, "b", PEOPLE) == ("b", PEOPLE["b"])
    assert jb.resolve_assignee(b, "text: new@example.com ", PEOPLE) == ("new@example.com", None)
    assert jb.resolve_assignee(b, "text:  ", PEOPLE) is None


def test_a_moved_card_moves_at_once_and_goes_back_when_jira_refuses():
    queued = []
    b = keys_board()
    fails = {"A-2"}

    def fake_acli(*args):
        if args[4] in fails:
            raise RuntimeError("not allowed")
        return ""

    with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "acli", fake_acli):
        jb.transition(b, [(b.cards[0], "Triage"), (b.cards[1], "Triage")])
        assert [c["status"] for c in b.cards[:2]] == ["Triage", "Triage"] and b.busy == {"A-1": "move", "A-2": "move"}
        assert b.msg == "Moving 2 tickets…"
        jb.transition(b, [(b.cards[0], "Backlog")])  # busy cards are left alone until Jira answers
        assert b.cards[0]["status"] == "Triage" and len(queued) == 1
        queued.pop()()
    assert b.poll() and b.busy == {}
    assert [c["status"] for c in b.cards[:2]] == ["Triage", "In Dev"] and "A-2: not allowed" in b.msg
    assert b.undo == ("transition", [("A-1", "In Dev")])


def assign_with_failures(failing):
    """Assigns three cards to Other while Jira refuses the keys in `failing`; returns the board after the answer landed."""
    queued = []
    b = keys_board()
    b.query = "project = A"

    def fake_acli(*args):
        if args[4] in failing:
            raise RuntimeError("not allowed")
        return ""

    with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "acli", fake_acli):
        jb.assign(b, b.cards, "a2", OTHER)
        for work in queued:
            work()
    b.apply_finished()
    return b


def test_when_one_of_several_assignments_fails_the_board_asks_for_a_refresh_and_records_no_undo():
    b = assign_with_failures({"A-2"})
    assert "A-2: not allowed" in b.msg and b.busy == {} and b.undo is None
    assert b.refresh_due  # the board shows what Jira really holds
    assert b.refresh_asked == (None, True)


def test_when_the_only_assignment_fails_the_card_goes_back_without_a_refresh():
    queued = []
    b = keys_board()
    with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "acli", mock.Mock(side_effect=RuntimeError("no"))):
        jb.assign(b, [b.cards[1]], "a2", OTHER)
        queued.pop()()
    b.apply_finished()
    assert "failed: no" in b.msg and b.cards[1]["assignee"] is None and b.undo is None and b.refresh_due == 0


def test_when_one_of_several_label_changes_fails_the_board_asks_for_a_refresh():
    queued = []
    b = keys_board()
    b.query = "project = A"

    def fake_acli(*args):
        if "A-2" in args:
            raise RuntimeError("not allowed")
        return ""

    with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "acli", fake_acli):
        jb.change_labels(b, b.cards, "text:web")
        queued.pop()()
    b.apply_finished()
    assert "failed: A-2: not allowed" in b.msg and b.busy == {}
    assert all(not c.get("labels") for c in b.cards)  # the cards show the old labels until the refresh lands
    assert b.refresh_due and b.refresh_asked == (None, True)


def test_when_the_only_label_change_fails_there_is_no_refresh():
    queued = []
    b = keys_board()
    b.query = "project = A"
    with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "acli", mock.Mock(side_effect=RuntimeError("no"))):
        jb.change_labels(b, [b.cards[0]], "text:web")
        queued.pop()()
    b.apply_finished()
    assert "failed: no" in b.msg and b.refresh_due == 0


def failing_change(error):
    """Runs a one-card change whose work raises `error`; returns the board after the answer landed."""
    queued = []
    b = keys_board()

    def work():
        raise error

    with mock.patch.object(jb, "background", queued.append):
        jb.change_in_background(b, [b.cards[0]], {"A-1": {"labels": ["x"]}}, work, "done", "Labelling A-1")
        queued.pop()()
    b.apply_finished()
    return b


def test_an_error_that_is_not_a_runtime_error_still_clears_the_busy_card():
    for error in (TimeoutError("timed out"), http.client.IncompleteRead(b""), ValueError("bad answer")):
        b = failing_change(error)
        assert b.busy == {} and b.msg.startswith("Labelling A-1 failed: "), type(error)
        assert not b.cards[0].get("labels")  # the change went back


def test_a_move_or_assignment_that_dies_of_another_error_still_clears_the_busy_card():
    queued = []
    b = keys_board()
    with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "acli", mock.Mock(side_effect=TimeoutError("slow"))):
        jb.transition(b, [(b.cards[0], "Triage")])
        queued.pop()()
    b.apply_finished()
    assert b.busy == {} and b.cards[0]["status"] == "In Dev" and "slow" in b.msg
    with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "acli", mock.Mock(side_effect=TimeoutError("slow"))):
        jb.assign(b, [b.cards[1]], "a2", OTHER)
        queued.pop()()
    b.apply_finished()
    assert b.busy == {} and "Assigning A-2 failed" in b.msg


def test_a_refresh_during_a_move_does_not_undo_it():
    queued = []
    b = keys_board()
    with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "acli", lambda *a: ""):
        jb.transition(b, [(b.cards[0], "Triage")])
        b.cards = [card("A-1", "In Dev", ME), card("A-2", "In Dev"), card("A-3", "Triage")]  # Jira had not moved it yet
        queued.pop()()
    b.apply_finished()
    assert b.cards[0]["status"] == "Triage" and b.msg == "A-1 → Triage"


def test_a_refresh_does_not_undo_a_move_in_flight_or_just_confirmed():
    queued = []
    b = keys_board()
    with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "acli", lambda *a: ""):
        jb.transition(b, [(b.cards[0], "Triage")])
    stale = [card("A-1", "In Dev", ME), card("A-2", "In Dev"), card("A-3", "Triage")]  # Jira had not moved it yet
    b.snapshot = json.dumps(b.cards)
    b.pending = ("ok", refresh_result(stale))
    b.poll()
    assert b.cards[0]["status"] == "Triage" and b.busy == {"A-1": "move"}  # still where it is going, with its spinner
    with mock.patch.object(jb, "acli", lambda *a: ""):
        queued.pop()()  # Jira confirms the move
    b.apply_finished()
    b.snapshot = json.dumps(b.cards)
    b.pending = ("ok", refresh_result([card("A-1", "In Dev", ME), card("A-2", "In Dev"), card("A-3", "Triage")]))
    b.poll()
    assert b.cards[0]["status"] == "Triage"  # Jira's search still lags: the confirmed move wins for a while
    assert jb.with_overlay([card("A-1", "In Dev")], b.overlay, {}, jb.time.time() + jb.OVERLAY_SECONDS + 1)[0]["status"] == "In Dev"
    assert b.overlay == {}  # expired entries are gone


def test_a_rank_in_the_sprint_backlog_stays_inside_its_sprint():
    one, two = {**card("A-1", "To Do"), "group": "Sprint 1 (active)"}, {**card("A-2", "To Do"), "group": "Backlog"}
    b = board([one, two])
    jb.rank(b, two, one, True)
    assert [c["key"] for c in b.cards] == ["A-1", "A-2"] and "Press S to move A-2" in b.msg


def test_change_labels_refuses_an_empty_label_or_one_with_spaces_and_changes_nothing():
    b = keys_board()
    for chosen in ("+", "text:two words", "text:   "):
        jb.change_labels(b, [b.cards[0]], chosen)
        assert b.msg == "A label cannot be empty or contain spaces" and b.busy == {}
        b.msg = ""


def test_permitted_moves_allow_every_status_until_the_workflow_is_loaded():
    b = keys_board()
    a1, a3 = b.cards[0], b.cards[2]
    with mock.patch.object(jb, "has_token", lambda email: True):
        assert jb.transitions_to_load(b, [a1, a3]) == [(("A", a1["type"], "In Dev"), "A-1"), (("A", a3["type"], "Triage"), "A-3")]
        b.transitions[("A", a1["type"], "In Dev")] = {"Triage"}
        allowed = jb.permitted_moves(b, [a1, a3])
    assert allowed["A-1"] == {"Triage", "In Dev"} and allowed["A-3"] == set(b.order())
    with mock.patch.object(jb, "has_token", lambda email: False):
        assert jb.transitions_to_load(b, [a1]) == [] and jb.permitted_moves(b, [a1])["A-1"] == set(b.order())


def test_one_workflow_answer_serves_every_ticket_of_its_project_type_and_status_and_is_kept_in_the_cache():
    b = keys_board()
    first = b.cards[0]
    twin = {**first, "key": "A-9"}
    other_type = {**first, "key": "A-8", "type": "Epic"}
    other_status = {**first, "key": "A-7", "status": "Triage"}
    asked = []
    with mock.patch.object(jb, "has_token", lambda email: True), isolated():
        missing = jb.transitions_to_load(b, [first, twin, other_type, other_status])
        assert [key for _, key in missing] == ["A-9", "A-8", "A-7"] and len({group for group, _ in missing}) == 3  # the twin shares a group
        with mock.patch.object(jb, "allowed_statuses", lambda email, key: asked.append(key) or {"Triage", key}):
            loaded = jb.load_transitions(b, missing)
        jb.remember_transitions(b, loaded)
        assert jb.transitions_to_load(b, [first, twin, other_type, other_status]) == []
        assert jb.permitted_moves(b, [first])["A-1"] == {"Triage", "A-9", "In Dev"}  # the answer for A-9 serves A-1
        assert jb.permitted_moves(b, [other_type])["A-8"] == {"Triage", "A-8", "In Dev"}
        assert jb.read_transitions() == b.transitions  # a board that starts later holds them at once
        assert jb.read_transitions(now=time.time() + 25 * 3600) == {}  # a day on, Jira is asked again
        jb.write_transitions({("A", "Task", "Done"): {"Backlog"}}, now=time.time() + 25 * 3600)
        assert list(jb.read_transitions()) == [("A", "Task", "Done")]  # the stale ones went when the file was written
    assert asked == ["A-9", "A-8", "A-7"]


def test_neighbour_steps_and_move_by_step_move_only_what_the_workflow_allows():
    b = keys_board()
    both = jb.neighbour_steps(b, [b.cards[0], b.cards[2]], -1)
    assert [(c["key"], status) for c, status in both] == [("A-1", "Triage"), ("A-3", "Backlog")]
    assert jb.neighbour_steps(b, [{**b.cards[2], "status": "Backlog"}], -1) == []  # nothing before the first status
    steps = both[:1]
    with mock.patch.object(jb, "background", lambda work: None):
        assert not jb.move_by_step(b, steps, {"A-1": {"In Dev"}})
        assert b.msg.startswith("The workflow does not allow A-1 → Triage") and b.cards[0]["status"] == "In Dev"
        assert jb.move_by_step(b, steps, {"A-1": {"Triage"}}) and b.cards[0]["status"] == "Triage"


def test_common_statuses_keep_the_order_of_the_candidates():
    allowed = {"A-1": {"Done", "Triage"}, "A-2": {"Triage", "In Dev", "Done"}}
    cards = [card("A-1", "In Dev"), card("A-2", "In Dev")]
    assert jb.common_statuses(cards, allowed, ["In Dev", "Triage", "Done"]) == ["Triage", "Done"]


def test_a_new_ticket_says_what_it_made_and_which_fields_were_not_set():
    b = keys_board()
    with mock.patch.object(jb, "background", lambda work: None):
        jb.note_created(b, "A-9", [])
        assert b.msg == "Created A-9" and b.refresh_due
        jb.note_created(b, "A-9", ["sprint: HTTP 400"])
        assert b.msg == "Created A-9 · not set: sprint: HTTP 400"
        jb.note_created(b, None, [])
        assert b.msg == "Created a ticket, but Jira did not say its key"
    assert jb.new_draft("A-1")["parent"] == "A-1" and jb.finish_created(b, "A-9", jb.new_draft()) == []


def test_the_draft_of_a_new_ticket_takes_each_field_from_the_answers():
    draft = jb.new_draft()
    jb.set_draft_assignee(draft, ("acc1", {"displayName": "Amy"}))
    assert draft["assignee"] == ("acc1", "Amy")
    jb.set_draft_assignee(draft, ("default", None))
    assert draft["assignee"] == ("default", "default")
    jb.set_draft_assignee(draft, (None, None))  # unassigned, or cancelled: nothing changes
    jb.set_draft_assignee(draft, None)
    assert draft["assignee"] == ("default", "default")
    jb.set_draft_labels(draft, "web  auth")
    jb.set_draft_labels(draft, None)
    assert draft["labels"] == ["web", "auth"]
    jb.set_draft_parent(draft, " ab-9 ")
    assert draft["parent"] == "AB-9"
    jb.set_draft_parent(draft, "nonsense")
    assert draft["parent"] is None
    sprints = [{"id": 11, "name": "S4", "state": "active"}]
    assert jb.sprint_rows(sprints) == [("Backlog (no sprint)", ""), ("S4 (active)", "11")]
    jb.set_draft_sprint(draft, sprints, "11")
    assert draft["sprint"] == ("11", "S4")
    jb.set_draft_sprint(draft, sprints, None)
    assert draft["sprint"] == ("11", "S4")
    jb.set_draft_sprint(draft, sprints, "")
    assert draft["sprint"] is None


def test_a_new_ticket_needs_a_project_and_a_type_and_is_made_in_the_boards_project():
    b = board([])
    b.settings = jb.ProjectSettings({})
    assert jb.new_ticket_problem(b) == "Set the project option to create tickets"
    b.settings = jb.ProjectSettings({"PROJECT": "WEB", "DEFAULT_TYPE": "Bug"})
    b.project_info = {"issueTypes": [{"name": "Task"}, {"name": "Bug"}, {"name": "Sub-task", "subtask": True}]}
    assert jb.new_ticket_problem(b) == "" and jb.ticket_kinds(b)[0] == "Bug" and jb.ticket_kinds(b, "WEB-1") == ["Sub-task"]
    made, said = [], []
    with (
        mock.patch.object(jb, "create_ticket", lambda project, kind, summary, draft: made.append((project, kind, summary)) or "WEB-9"),
        mock.patch.object(jb, "finish_new_ticket", lambda email, key, draft: ["sprint: HTTP 400"]),
    ):
        draft = {**jb.new_draft(), "priority": "High"}
        assert jb.submit_draft(b, "Bug", "Fix it", draft, said.append) == ("WEB-9", ["sprint: HTTP 400"])
    assert made == [("WEB", "Bug", "Fix it")] and said == ["Creating ticket…", "Setting the fields of WEB-9…"]


def test_the_loaders_use_what_the_board_holds_and_say_why_they_cannot_load():
    b = board([])
    b.settings = jb.ProjectSettings({})
    try:
        jb.load_sprints(b)
        raise AssertionError("expected LookupError")
    except LookupError as e:
        assert str(e) == "Set the board option to move tickets between sprints"
    b.settings = jb.ProjectSettings({"BOARD": "7", "PROJECT": "WEB"})

    def refuse(email, board_id):
        raise KeyError("values")

    with mock.patch.object(jb, "board_sprints", refuse):
        try:
            jb.load_sprints(b)
            raise AssertionError("expected RuntimeError")
        except RuntimeError as e:
            assert "values" in str(e)
    b.priorities, b.link_types, b.project_info = ["High"], [{"name": "Blocks"}], {"issueTypes": []}
    asked = []
    with (
        mock.patch.object(jb, "load_priorities", lambda email: asked.append("p")),
        mock.patch.object(jb, "load_project", lambda key: asked.append("j")),
    ):
        assert (
            jb.load_priority_names(b) == ["High"]
            and jb.load_link_kinds(b) == [{"name": "Blocks"}]
            and jb.load_project_info(b) == {"issueTypes": []}
        )
    assert asked == []  # nothing is loaded twice


if __name__ == "__main__":
    run(globals())
