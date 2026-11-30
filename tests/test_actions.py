"""The keys that change a ticket: what they ask, and how the cards change while Jira works."""

import contextlib
import json
import os
import subprocess
import threading
from unittest import mock

from support import DOC, ISSUE, ME, OTHER, PEOPLE, board, card, fake_rest, isolated, jb, keys_board, refresh_result, run, screen


def test_assignee_entries_follow_jiras_order_with_me_listed_once():
    entries = jb.assignee_entries("me@example.com", PEOPLE, {"z": 3})
    assert [e["value"] for e in entries] == ["unassigned", "default", "@me", "b", "z"]
    assert entries[2]["person"] is PEOPLE["a"] and entries[2]["email"] == "me@example.com"
    assert entries[-1]["detail"] == "3 on board" and entries[-2]["detail"] == ""
    assert [e["value"] for e in jb.assignee_entries("", PEOPLE, {})] == ["unassigned", "default", "a", "b", "z"]


def test_palette_items_carry_the_same_rows():
    items = jb.palette_items(jb.assignee_entries("me@example.com", PEOPLE, {"z": 3}))
    assert items[0] == {"id": "unassigned", "title": "Unassigned", "detail": "Remove the assignee"}
    assert items[2] == {"id": "@me", "title": "Assign to me", "subtitle": "me@example.com", "icon": "person"}
    assert items[-1] == {"id": "z", "title": "Zed", "subtitle": "zed@example.com", "detail": "3 on board", "icon": "person"}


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


def test_people_load_in_the_background_and_are_cached():
    with isolated():
        b = board([card("A-1", "In Dev")])
        b.people_pending = ("ok", [{"accountId": "a", "displayName": "Amy"}])
        assert b.poll()
        assert b.assignable == [{"accountId": "a", "displayName": "Amy"}] and b.people_worker is None
        fresh = jb.Board()
        assert fresh.load_cache() and fresh.assignable == b.assignable
        b.people_pending = ("err", "no API token")
        assert b.poll()
        assert b.people_error == "no API token" and b.assignable == fresh.assignable


def test_set_priority_asks_then_puts_the_chosen_name_and_updates_the_card():
    calls = []
    saved = (jb.rest, jb.pick, jb.draw)

    def rest(email, method, path, body=None):
        calls.append((method, path, body))
        return json.dumps([{"name": "High"}, {"name": "Medium"}, {"name": "Low"}]).encode() if method == "GET" else b""

    jb.rest, jb.draw = rest, lambda *a: None
    try:
        c = card("A-1", "To Do")
        c["priority"] = "Medium"
        b = board([c])
        jb.pick = lambda s, title, options: (calls.append(("pick", [o[0] for o in options], None)), "High")[1]
        jb.set_priority(None, b, [c])
        assert c["priority"] == "High" and b.priorities == ["High", "Medium", "Low"]
        assert calls[1] == ("pick", ["High", "Medium  (current)", "Low"], None)
        assert calls[2] == ("PUT", "/rest/api/3/issue/A-1", {"fields": {"priority": {"name": "High"}}})
        jb.pick = lambda s, title, options: "High"
        n = len(calls)
        jb.set_priority(None, b, [c])
        assert len(calls) == n
        jb.pick = lambda s, title, options: None
        jb.set_priority(None, b, [c])
        assert c["priority"] == "High" and len(calls) == n

        def failing(email, method, path, body=None):
            raise RuntimeError("HTTP 403")

        jb.rest = failing
        jb.pick = lambda s, title, options: "Low"
        jb.set_priority(None, b, [c])
        assert c["priority"] == "High" and "403" in b.msg
    finally:
        jb.rest, jb.pick, jb.draw = saved


def test_assignee_options_list_mine_unassigned_then_the_people_with_counts():
    b = board([card("A-1", "In Dev", OTHER), card("A-2", "In Dev", ME), card("A-3", "In Dev", OTHER), card("A-4", "In Dev")])
    # The user's own name is left out: "Mine" stands for them.
    assert jb.facet_options(b, "assignee") == [("Mine  (1)", "me"), ("Unassigned  (1)", "unassigned"), ("Other  (2)", "a2")]
    b.cards = b.cards[:3]
    assert jb.facet_options(b, "assignee") == [("Mine  (1)", "me"), ("Other  (2)", "a2")]  # no Unassigned without such cards
    b.me = ""
    assert ("Me  (1)", "a1") in jb.facet_options(b, "assignee")  # before the first refresh the board does not know the user


def test_outside_rex_the_assignee_picker_is_the_boards_own_list():
    def no_palette(*args, **kwargs):
        raise AssertionError("the Rex palette was asked outside Rex")

    with (
        mock.patch.object(jb, "pick_person", lambda *a, **k: "unassigned"),
        mock.patch.object(jb, "rex_pick", no_palette),
        mock.patch.object(jb, "PICKER", "auto"),
        mock.patch.object(jb, "KITTY", False),
        mock.patch.dict(os.environ, {"REX_BLOCK": ""}),
    ):
        assert jb.choose_assignee(None, board([]), "Assign") == (None, None)


def test_changes_to_marked_cards_run_side_by_side_and_name_every_failure():
    started = threading.Barrier(3, timeout=5)  # fails unless the three changes run at the same time

    def change(key):
        started.wait()
        if key != "A-2":
            raise RuntimeError("refused")

    try:
        jb.each_key(["A-1", "A-2", "A-3"], change)
    except RuntimeError as e:
        assert str(e) == "A-1: refused; A-3: refused"
    else:
        raise AssertionError("each_key did not raise")


def test_the_flag_key_flags_every_marked_card_and_unflags_when_all_are_flagged():
    calls = []
    answers = {
        ("GET", "/rest/api/3/field"): [{"id": "customfield_1", "name": "Other"}, {"id": "customfield_10024", "name": "Flagged"}],
        ("PUT", "/rest/api/3/issue/A-1"): {},
        ("PUT", "/rest/api/3/issue/A-2"): {},
    }
    one, two = card("A-1", "In Dev"), card("A-2", "In Dev")
    two["flagged"] = True
    b = board([one, two])
    b.ci = 1
    b.marked.update({"A-1", "A-2"})
    with isolated(rest=fake_rest(answers, calls)):
        jb.handle_key(None, b, {}, ord("!"))
        assert [c["flagged"] for c in (one, two)] == [True, True] and b.msg == "A-1 flagged" and not b.marked
        puts = [c for c in calls if c[0] == "PUT"]
        assert puts == [("PUT", "/rest/api/3/issue/A-1", {"fields": {"customfield_10024": [{"value": "Impediment"}]}})]
        b.marked.update({"A-1", "A-2"})
        jb.handle_key(None, b, {}, ord("!"))
        assert [c["flagged"] for c in (one, two)] == [False, False] and b.msg == "2 tickets unflagged"
        assert calls[-1] == ("PUT", "/rest/api/3/issue/A-2", {"fields": {"customfield_10024": []}})
        assert sum(c == ("GET", "/rest/api/3/field", None) for c in calls) == 1


def test_a_refused_flag_goes_back_and_a_flagged_card_shows_the_flag():
    def refuse(email, method, path, body=None):
        raise RuntimeError("HTTP 400")

    c = card("A-1", "In Dev")
    b = board([c])
    b.ci = 1
    with isolated(rest=refuse, _flag_field=["customfield_10024"]):
        jb.handle_key(None, b, {}, ord("!"))
        assert not c.get("flagged") and "HTTP 400" in b.msg
    flagged = {**c, "flagged": True}
    assert jb.card_signature(flagged) != jb.card_signature(c)
    lines = jb.detail_lines({"key": "A-1", "flagged": True, "fields": {"summary": "s"}}, 60)
    assert any("Flagged" in text for line in lines[:1] for text, _ in line)


def test_label_entries_and_editing_labels():
    cards = [
        {**card("A-1", "In Dev"), "labels": ["web"]},
        {**card("A-2", "In Dev"), "labels": ["api", "web"]},
        {**card("A-3", "In Dev"), "labels": ["api"]},
    ]
    b = board(cards)
    rows = jb.label_entries(b, [cards[0]])
    assert [r["value"] for r in rows] == ["-web", "+api"]
    calls = []
    fake_acli = lambda *args: calls.append(args) or ""  # noqa: E731
    with mock.patch.object(jb, "acli", fake_acli), mock.patch.object(jb, "draw", lambda s, b: None):
        with mock.patch.object(jb, "pick_person", lambda *a, **k: "+api"):
            jb.edit_labels(None, b, [cards[0]])
        assert calls[-1][-3:] == ("--labels", "api", "--yes") and cards[0]["labels"] == ["web", "api"]
        with mock.patch.object(jb, "pick_person", lambda *a, **k: "-web"):
            jb.edit_labels(None, b, [cards[0]])
        assert calls[-1][-3:] == ("--remove-labels", "web", "--yes") and cards[0]["labels"] == ["api"]
        with mock.patch.object(jb, "pick_person", lambda *a, **k: "text:two words"):
            jb.edit_labels(None, b, [cards[0]])
        assert "spaces" in b.msg and len(calls) == 2


def test_move_to_sprint_posts_to_the_sprint_or_the_backlog():
    calls = []
    answers = {
        ("GET", "/rest/agile/1.0/board/7/sprint"): {"values": [{"id": 11, "name": "Sprint 4", "state": "active"}]},
        ("POST", "/rest/agile/1.0/sprint/11/issue"): {},
        ("POST", "/rest/agile/1.0/backlog/issue"): {},
    }
    b = board([{**card("A-1", "To Do"), "group": "Backlog"}])
    b.cfg = {"BOARD": "7"}
    with (
        mock.patch.object(jb, "rest", fake_rest(answers, calls)),
        mock.patch.object(jb, "draw", lambda s, b: None),
        mock.patch.object(b, "start_fetch", lambda note="", keep=False: None),
    ):
        with mock.patch.object(jb, "pick", lambda s, t, options: options[0][1]):
            jb.move_to_sprint(None, b, [b.cards[0]])
        assert calls[-1] == ("POST", "/rest/agile/1.0/sprint/11/issue", {"issues": ["A-1"]}) and b.cards[0]["group"] == "Sprint 4 (active)"
        with mock.patch.object(jb, "pick", lambda s, t, options: "backlog"):
            jb.move_to_sprint(None, b, [b.cards[0]])
        assert calls[-1][1] == "/rest/agile/1.0/backlog/issue" and b.cards[0]["group"] == "Backlog"
    b.cfg = {}
    with isolated():
        os.environ.pop("JIRA_BOARD_BOARD", None)
        jb.move_to_sprint(None, b, [b.cards[0]])
    assert "board option" in b.msg


def test_toggle_watch_adds_or_removes_me():
    calls = []
    answers = {
        ("GET", "/rest/api/3/issue/A-1/watchers"): {"isWatching": False},
        ("GET", "/rest/api/3/myself"): {"accountId": "acc-1"},
        ("POST", "/rest/api/3/issue/A-1/watchers"): {},
        ("DELETE", "/rest/api/3/issue/A-1/watchers"): {},
    }
    b = board([card("A-1", "To Do")])
    with mock.patch.object(jb, "rest", fake_rest(answers, calls)), mock.patch.object(jb, "draw", lambda s, b: None):
        jb.toggle_watch(None, b, b.cards[0])
        assert calls[-1] == ("POST", "/rest/api/3/issue/A-1/watchers", "acc-1") and b.msg == "Watching A-1"
        answers[("GET", "/rest/api/3/issue/A-1/watchers")] = {"isWatching": True}
        jb.toggle_watch(None, b, b.cards[0])
        assert calls[-1][:2] == ("DELETE", "/rest/api/3/issue/A-1/watchers?accountId=acc-1") and b.msg == "Stopped watching A-1"


def test_link_ticket_checks_the_key_and_passes_the_direction():
    calls = []

    def fake_acli(*args):
        calls.append(args)
        return json.dumps({"issueLinkTypes": [{"name": "Blocks"}]}) if args[2:4] == ("link", "type") else ""

    b = board([card("A-1", "To Do")])
    assert [e["value"] for e in jb.link_entries(["Blocks"], "A-1")] == ["out|Blocks", "in|Blocks"]
    with (
        mock.patch.object(jb, "acli", fake_acli),
        mock.patch.object(jb, "_email", ["me@example.com"]),  # known, so that choosing the way to write does not ask acli
        mock.patch.object(jb, "draw", lambda s, b: None),
    ):
        with mock.patch.object(jb, "pick_person", lambda *a, **k: "in|Blocks"), mock.patch.object(jb, "ask", lambda *a, **k: " bb-2 "):
            jb.link_ticket(None, b, b.cards[0])
        assert calls[-1] == ("jira", "workitem", "link", "create", "--out", "BB-2", "--in", "A-1", "--type", "Blocks")
        with mock.patch.object(jb, "pick_person", lambda *a, **k: "out|Blocks"), mock.patch.object(jb, "ask", lambda *a, **k: "nope"):
            jb.link_ticket(None, b, b.cards[0])
        assert "not a ticket key" in b.msg and calls[-1][4] == "--out" and len(calls) == 2


def test_edit_description_asks_before_losing_formatting_and_saves_what_changed():
    assert jb.plain_adf({"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "x"}]}]})
    assert not jb.plain_adf(DOC) and jb.plain_adf(None)
    plain_doc = {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "old"}]}]}
    calls, saved = [], []

    def fake_acli(*args):
        calls.append(args)
        if "--description-file" in args:
            saved.append(open(args[args.index("--description-file") + 1]).read())
        return json.dumps({"fields": {"description": doc[0]}})

    def editor(cmd, *a, **k):
        if isinstance(cmd, list) and cmd[-1].endswith(".txt"):
            open(cmd[-1], "w").write(new_text[0])
        return subprocess.CompletedProcess(cmd, 0)

    doc, new_text = [plain_doc], ["new text\n"]
    b = board([card("A-1", "To Do")])
    patches = [
        mock.patch.object(jb, "acli", fake_acli),
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb.subprocess, "run", editor),
        mock.patch.object(jb.os, "write", lambda *a: 0),
    ]
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        jb.edit_description(screen(), b, b.cards[0])
        assert saved == ["new text\n"] and b.msg == "A-1 description updated"
        new_text[0] = "old\n"
        jb.edit_description(screen(), b, b.cards[0])
        assert b.msg == "Description unchanged" and len(saved) == 1
        doc[0] = DOC
        with mock.patch.object(jb, "pick", lambda *a: "cancel"):
            jb.edit_description(screen(), b, b.cards[0])
        assert len(saved) == 1 and calls[-1][2] == "view"


def test_marked_cards_move_together_and_undo_moves_them_back():
    calls = []
    b = keys_board()
    with mock.patch.object(jb, "acli", lambda *a: calls.append(a) or ""), mock.patch.object(jb, "draw", lambda *a, **k: None):
        jb.handle_key(None, b, {}, ord("x"))
        jb.handle_key(None, b, {}, ord("j"))
        jb.handle_key(None, b, {}, ord("x"))
        assert b.marked == {"A-1", "A-2"} and "2 marked" in b.msg
        with mock.patch.object(jb, "pick", lambda s, title, options: "Triage"):
            jb.handle_key(None, b, {}, ord("M"))
        assert [c["status"] for c in b.cards[:2]] == ["Triage", "Triage"] and b.marked == set()
        assert [a[4] for a in calls] == ["A-1", "A-2"] and "Moved 2 of 2" in b.msg
        jb.handle_key(None, b, {}, ord("U"))
        assert [c["status"] for c in b.cards[:2]] == ["In Dev", "In Dev"] and b.msg.startswith("Undone")
        assert [a[4:7] for a in calls[2:]] == [("A-1", "--status", "In Dev"), ("A-2", "--status", "In Dev")]
        jb.handle_key(None, b, {}, ord("U"))
        assert b.msg == "Nothing to undo"


def test_undo_gives_cards_back_their_assignees_and_esc_clears_marks():
    calls = []
    b = keys_board()
    with mock.patch.object(jb, "acli", lambda *a: calls.append(a) or ""), mock.patch.object(jb, "draw", lambda *a, **k: None):
        jb.handle_key(None, b, {}, ord("x"))
        with mock.patch.object(jb, "read_mouse", lambda s: None):
            jb.handle_key(None, b, {}, 27)
        assert b.marked == set() and b.msg == "Marks cleared"
        with mock.patch.object(jb, "choose_assignee", lambda *a: (None, None)):
            jb.handle_key(None, b, {}, ord("A"))
        assert b.cards[0]["assignee"] is None and "--remove-assignee" in calls[-1]
        jb.handle_key(None, b, {}, ord("U"))
        assert b.cards[0]["assignee"] == ME and calls[-1][4:7] == ("A-1", "--assignee", "a1")


def test_h_and_l_move_each_marked_card_one_status_from_its_own():
    b = board([card("A-1", "Backlog"), card("A-2", "Triage")])
    b.marked = {"A-1", "A-2"}
    b.ci = 0
    with mock.patch.object(jb, "acli", lambda *a: ""), mock.patch.object(jb, "draw", lambda *a, **k: None):
        jb.handle_key(None, b, {}, ord("L"))
    assert [c["status"] for c in b.cards] == ["Triage", "In Dev"]


def test_moves_offer_only_the_statuses_the_workflow_allows():
    first, second = card("A-1", "In Dev"), card("A-2", "Backlog")
    b = board([first, second])
    answers = {
        ("GET", "/rest/api/3/issue/A-1/transitions"): {"transitions": [{"id": "2", "to": {"name": "Backlog"}}]},
        ("GET", "/rest/api/3/issue/A-2/transitions"): {"transitions": [{"id": "5", "to": {"name": "Triage"}}]},
        ("POST", "/rest/api/3/issue/A-2/transitions"): {},
    }
    rest_calls, acli_calls, offered = [], [], []
    with (
        mock.patch.object(jb, "api_token", lambda email: "token"),
        mock.patch.object(jb, "rest", fake_rest(answers, rest_calls)),
        mock.patch.object(jb, "acli", lambda *a: acli_calls.append(a) or ""),
        mock.patch.object(jb, "pick", lambda s, title, options: offered.append(options) or options[-1][1]),
    ):
        jb.ticket_action(None, b, first, [first], ord("M"))
        assert offered == [[("Backlog", "Backlog"), ("In Dev", "In Dev")]] and not acli_calls
        jb.ticket_action(None, b, first, [first], ord("H"))
        assert first["status"] == "In Dev" and "does not allow A-1 → Triage" in b.msg and not acli_calls
        assert [path for _, path, _ in rest_calls] == ["/rest/api/3/issue/A-1/transitions"]
        jb.drop(None, b, second, 1)
        assert second["status"] == "Backlog" and b.msg == "The workflow does not allow a move to In Dev"
        jb.drop(None, b, second, 0)
    assert offered[-1] == [("Backlog", "Backlog"), ("Triage", "Triage")]
    assert second["status"] == "Triage" and not acli_calls
    assert rest_calls[-1] == ("POST", "/rest/api/3/issue/A-2/transitions", {"transition": {"id": "5"}})


def test_the_copy_menu_offers_the_key_url_branch_and_markdown_link():
    c = {**card("ABC-12", "In Dev"), "summary": "Fix the login page (v2)!"}
    assert jb.branch_name(c) == "abc-12-fix-the-login-page-v2" and jb.branch_name({**c, "summary": "!!"}) == "abc-12"
    copied, shown = [], []
    b = board([c])
    with (
        mock.patch.object(jb, "site", lambda: "https://acme"),
        mock.patch.object(jb, "copy", lambda b, text: copied.append(text)),
        mock.patch.object(jb, "pick", lambda s, title, options: shown.append(options) or options[3][1]),
    ):
        jb.copy_menu(None, b, c)
    assert [v for _, v in shown[0]][:3] == ["ABC-12", "https://acme/browse/ABC-12", "abc-12-fix-the-login-page-v2"]
    assert copied == ["[ABC-12: Fix the login page (v2)!](https://acme/browse/ABC-12)"]


def test_n_in_the_details_view_creates_a_subtask_and_reloads_the_ticket():
    views, created = [], []

    def fake_acli(*args):
        if args[2] == "view":
            views.append(args[3])
            return json.dumps(ISSUE)
        created.append(args)
        return json.dumps({"key": "A-10"})

    with isolated(PROJECT="A", _email=["me@example.com"]):
        b = board([card("A-1", "In Dev")])
        b.project_info = {"issueTypes": [{"name": "Task"}, {"name": "Sub-task", "subtask": True}]}
        s = screen()
        s.getch.side_effect = [ord("N"), ord("q")]
        with (
            mock.patch.object(jb, "curses", mock.MagicMock()),
            mock.patch.object(jb, "acli", fake_acli),
            mock.patch.object(jb, "ask", lambda *a, **k: "Write tests"),
            mock.patch.object(jb, "pick", lambda s, title, options: "create"),
            mock.patch.object(b, "start_fetch", lambda note="", keep=False: None),
        ):
            jb.show_details(s, b, b.cards[0]["key"])
    assert views == ["A-1", "A-1"]
    assert created[0][:9] == ("jira", "workitem", "create", "--project", "A", "--type", "Sub-task", "--summary", "Write tests")
    assert created[0][9:11] == ("--parent", "A-1") and b.msg == "Created A-10"


def test_new_tickets_take_every_field_from_the_menu():
    assert jb.ticket_types({"issueTypes": [{"name": "Task"}, {"name": "Sub-task", "subtask": True}]}, "Task", subtasks=True) == ["Sub-task"]
    assert jb.ticket_types({"issueTypes": [{"name": "Task"}]}, "Task", subtasks=True) == []
    calls, rests = [], []
    answers = iter(["Bug", "assignee", "priority", "labels", "description", "parent", "sprint", "status", "create"])

    def fake_pick(s, title, options):
        return {"Sprint": "11", "Status after creating": "Triage"}.get(title) or next(answers)

    def fake_ask(s, title, initial=""):
        return {
            "New Bug: summary": "Login fails",
            "Labels, separated by spaces": "web auth",
            "Description": "Steps",
            "Parent ticket key": "ab-9",
        }.get(title)

    def fake_acli(*args):
        calls.append(args)
        return json.dumps({"issueTypes": [{"name": "Task"}, {"name": "Bug"}]}) if args[1] == "project" else json.dumps({"key": "A-11"})

    answers_rest = {
        ("GET", "/rest/agile/1.0/board/7/sprint"): {"values": [{"id": 11, "name": "S4", "state": "active"}]},
        ("PUT", "/rest/api/3/issue/A-11"): {},
        ("POST", "/rest/agile/1.0/sprint/11/issue"): {},
    }
    with isolated(PROJECT="A"):
        b = board([card("A-1", "In Dev")])
        b.cfg = {"BOARD": "7"}
        b.priorities = ["High", "Low"]
        with (
            mock.patch.object(jb, "acli", fake_acli),
            mock.patch.object(jb, "rest", fake_rest(answers_rest, rests)),
            mock.patch.object(jb, "pick", fake_pick),
            mock.patch.object(jb, "ask", fake_ask),
            mock.patch.object(jb, "choose_assignee", lambda *a: ("@me", ME)),
            mock.patch.object(jb, "choose_priority", lambda *a, **k: "High"),
            mock.patch.object(jb, "draw", lambda *a, **k: None),
            mock.patch.object(b, "start_fetch", lambda note="", keep=False: None),
        ):
            jb.new_ticket(None, b)
    create = next(c for c in calls if c[2] == "create")
    assert create == (
        "jira",
        "workitem",
        "create",
        "--project",
        "A",
        "--type",
        "Bug",
        "--summary",
        "Login fails",
        "--description",
        "Steps",
        "--assignee",
        "@me",
        "--label",
        "web,auth",
        "--parent",
        "AB-9",
        "--json",
    )
    assert ("PUT", "/rest/api/3/issue/A-11", {"fields": {"priority": {"name": "High"}}}) in rests
    assert ("POST", "/rest/agile/1.0/sprint/11/issue", {"issues": ["A-11"]}) in rests
    assert calls[-1][:7] == ("jira", "workitem", "transition", "--key", "A-11", "--status", "Triage") and b.msg == "Created A-11"


def test_cancelling_the_new_ticket_menu_creates_nothing():
    calls = []
    with isolated(PROJECT="A"):
        b = board([])
        b.project_info = {"issueTypes": [{"name": "Task"}]}
        with (
            mock.patch.object(jb, "acli", lambda *a: calls.append(a) or ""),
            mock.patch.object(jb, "ask", lambda *a, **k: "x"),
            mock.patch.object(jb, "pick", lambda *a: "cancel"),
        ):
            jb.new_ticket(None, b)
    assert calls == [] and b.msg == "Ticket not created"


def test_a_moved_card_moves_at_once_and_goes_back_when_jira_refuses():
    queued = []
    b = keys_board()
    fails = {"A-2"}

    def fake_acli(*args):
        if args[4] in fails:
            raise RuntimeError("not allowed")
        return ""

    with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "acli", fake_acli):
        jb.transition(None, b, [(b.cards[0], "Triage"), (b.cards[1], "Triage")])
        assert [c["status"] for c in b.cards[:2]] == ["Triage", "Triage"] and b.busy == {"A-1": "move", "A-2": "move"}
        assert b.msg == "Moving 2 tickets…"
        jb.transition(None, b, [(b.cards[0], "Backlog")])  # busy cards are left alone until Jira answers
        assert b.cards[0]["status"] == "Triage" and len(queued) == 1
        queued.pop()()
    assert b.poll() and b.busy == {}
    assert [c["status"] for c in b.cards[:2]] == ["Triage", "In Dev"] and "A-2: not allowed" in b.msg
    assert b.undo == ("transition", [("A-1", "In Dev")])


def test_a_refresh_during_a_move_does_not_undo_it():
    queued = []
    b = keys_board()
    with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "acli", lambda *a: ""):
        jb.transition(None, b, [(b.cards[0], "Triage")])
        b.cards = [card("A-1", "In Dev", ME), card("A-2", "In Dev"), card("A-3", "Triage")]  # Jira had not moved it yet
        queued.pop()()
    b.apply_finished()
    assert b.cards[0]["status"] == "Triage" and b.msg == "A-1 → Triage"


def test_an_assigned_card_shows_a_spinner_until_jira_confirms():
    queued, drawn = [], []
    b = keys_board()
    with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "acli", lambda *a: ""):
        jb.assign(None, b, [b.cards[1]], "a2", OTHER)
        assert b.busy == {"A-2": "assign"} and b.cards[1]["assignee"] is None and b.msg == "Assigning A-2…"
        fake = mock.MagicMock()
        with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "put", lambda s, y, x, text, attr=0: drawn.append(text)):
            jb.draw_card(None, b.cards[1], 0, 0, 20, 0, busy="assign")
            jb.draw_card(None, b.cards[1], 0, 0, 20, 0, busy="move")
        assert any("assigning…" in t for t in drawn) and any(t.startswith("A-2 ") and t.strip()[-1] in jb.SPINNER for t in drawn)
        queued.pop()()
    b.apply_finished()
    assert b.cards[1]["assignee"] == OTHER and b.busy == {} and b.msg == "A-2 assigned to Other"


def test_a_refresh_does_not_undo_a_move_in_flight_or_just_confirmed():
    queued = []
    b = keys_board()
    with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "acli", lambda *a: ""):
        jb.transition(None, b, [(b.cards[0], "Triage")])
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
    jb.rank(screen(), b, two, one, True)
    assert [c["key"] for c in b.cards] == ["A-1", "A-2"] and "Press S to move A-2" in b.msg


def test_a_key_on_a_busy_card_says_so_before_it_asks_for_text():
    b = keys_board()
    c = b.current()
    b.busy[c["key"]] = "move"  # L was pressed a moment ago
    asked = []
    with mock.patch.object(jb, "ask", lambda *a, **k: asked.append(a) or "a comment"):
        assert jb.ticket_action(screen(), b, c, [c], ord("C"))
        assert jb.ticket_action(screen(), b, c, [c], ord("E"))
    assert asked == [] and b.msg == f"Jira is still working on {c['key']}. Try again in a moment."
    b.msg = ""
    jb.transition(screen(), b, [(c, "Done")])
    assert b.msg.startswith("Jira is still working")  # a second move says why nothing happened


def test_a_failed_change_keeps_its_reason_after_the_refresh_that_follows():
    b = keys_board()
    b.query = "q"
    with mock.patch.object(jb, "fetch_all", lambda *a: refresh_result(b.cards)):
        b.msg = "Rank failed: HTTP 403 You need the Schedule Issues permission"
        b.start_fetch(b.msg, keep=True)
        b.worker.join()
        b.poll()
        assert b.msg.startswith("Rank failed")  # the reason stays
        b.start_fetch()
        b.worker.join()
        b.poll()
        assert b.msg == ""  # the refresh's own "Refreshing…" goes


def test_writes_change_the_card_at_once_and_put_it_back_when_jira_refuses():
    queued, summaries = [], ["New summary", "Another summary"]
    b = keys_board()
    with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "ask", lambda *a, **k: summaries.pop(0)):
        jb.edit_summary(None, b, b.cards[0])
        assert b.cards[0]["summary"] == "New summary" and b.busy == {"A-1": "update"} and b.msg == "Editing A-1…"
        jb.edit_summary(None, b, b.cards[0])  # busy: a second change waits
        assert len(queued) == 1 and "still working" in b.msg

        def refuse(*a):
            raise RuntimeError("not allowed")

        with mock.patch.object(jb, "acli", refuse):
            queued.pop()()
    b.apply_finished()
    assert b.cards[0]["summary"] == "A-1" and b.busy == {} and b.msg == "Editing A-1 failed: not allowed" and b.overlay == {}


def test_a_confirmed_write_survives_a_refresh_that_lags_behind():
    b = keys_board()
    with mock.patch.object(jb, "ask", lambda *a, **k: "New summary"), mock.patch.object(jb, "acli", lambda *a: ""):
        jb.edit_summary(None, b, b.cards[0])
    assert b.msg == "A-1 summary updated" and "A-1" in b.overlay
    b.snapshot = json.dumps(b.cards)
    b.pending = ("ok", refresh_result([card("A-1", "In Dev", ME), card("A-2", "In Dev"), card("A-3", "Triage")]))
    b.poll()
    assert b.cards[0]["summary"] == "New summary"


def test_comment_link_watch_and_rank_do_not_block():
    queued, calls = [], []
    b = keys_board()
    with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "ask", lambda *a, **k: "Looks good"):
        jb.comment(None, b, b.cards[0])
        jb.rank(None, b, b.cards[1], b.cards[0], True)  # A-2 above A-1, at once
        assert [c["key"] for c in b.cards[:2]] == ["A-2", "A-1"] and b.busy == {"A-1": "update", "A-2": "update"}
    with (
        mock.patch.object(jb, "acli", lambda *a: calls.append(a) or ""),
        mock.patch.object(jb, "rest", lambda *a, **k: calls.append(a) or b""),
    ):
        for work in queued:
            work()
    b.apply_finished()
    assert b.busy == {} and any("comment" in c for c in calls) and any(c[1] == "PUT" for c in calls if len(c) > 1)
    answers = {("GET", "/rest/api/3/issue/A-1/watchers"): {"isWatching": True}, ("DELETE", "/rest/api/3/issue/A-1/watchers"): {}}
    b.account_id = "acc"
    with mock.patch.object(jb, "rest", fake_rest(answers)):
        jb.toggle_watch(None, b, next(c for c in b.cards if c["key"] == "A-1"))
    assert b.msg == "Stopped watching A-1"  # the work says what it did


if __name__ == "__main__":
    run(globals())
