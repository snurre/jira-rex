"""The keys that change a ticket: what they ask, and how the cards change while Jira works."""

import contextlib
import json
import os
import subprocess
import threading
from unittest import mock

from support import ISSUE, ME, OTHER, PEOPLE, board, card, fake_rest, isolated, jb, keys_board, refresh_result, run, screen


def test_palette_items_carry_the_same_rows():
    items = jb.palette_items(jb.assignee_entries("me@example.com", PEOPLE, {"z": 3}))
    assert items[0] == {"id": "unassigned", "title": "Unassigned", "detail": "Remove the assignee"}
    assert items[2] == {"id": "@me", "title": "Assign to me", "subtitle": "me@example.com", "icon": "person"}
    assert items[-1] == {"id": "z", "title": "Zed", "subtitle": "zed@example.com", "detail": "3 on board", "icon": "person"}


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
    with isolated(rest=refuse, FLAG_FIELD_ID=["customfield_10024"]):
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
    b.settings = jb.ProjectSettings({"PROJECT": "A", "BOARD": "7"})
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
    b.settings = jb.ProjectSettings({})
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
        jb.toggle_watch(b, b.cards[0])
        assert calls[-1] == ("POST", "/rest/api/3/issue/A-1/watchers", "acc-1") and b.msg == "Watching A-1"
        answers[("GET", "/rest/api/3/issue/A-1/watchers")] = {"isWatching": True}
        jb.toggle_watch(b, b.cards[0])
        assert calls[-1][:2] == ("DELETE", "/rest/api/3/issue/A-1/watchers?accountId=acc-1") and b.msg == "Stopped watching A-1"


def test_link_ticket_asks_for_the_ticket_and_then_for_the_link_type():
    calls = []

    def fake_acli(*args):
        calls.append(args)
        return json.dumps({"issueLinkTypes": [{"name": "Blocks"}, {"name": "Relates"}]}) if args[2:4] == ("link", "type") else ""

    said = [
        {"name": "Blocks", "inward": "is blocked by", "outward": "blocks"},
        {"name": "Relates", "inward": "relates to", "outward": "relates to"},
        {"name": "Cloners", "inward": "is cloned by", "outward": "clones"},
    ]

    b = board([card("A-1", "To Do")])
    b.cards.append(card("AB-2", "To Do"))
    named = jb.link_entries([{"name": "Blocks"}], "A-1", "AB-2")  # acli knows no phrases: the type name and arrows
    assert [e["name"] for e in named] == ["Blocks: A-1 → AB-2", "Blocks: AB-2 → A-1"]
    assert [(e["value"], e["name"]) for e in jb.link_entries(said, "A-1", "AB-2")] == [
        ("out|Blocks", "A-1 blocks AB-2"),
        ("in|Blocks", "A-1 is blocked by AB-2"),
        ("out|Relates", "A-1 relates to AB-2"),  # the same phrase both ways: one row
        ("out|Cloners", "A-1 clones AB-2"),
        ("in|Cloners", "A-1 is cloned by AB-2"),
    ]
    assert [e["value"] for e in jb.link_entries([{"name": "Blocks"}], "A-1")] == ["out|Blocks", "in|Blocks"]
    asked = []

    def answer(*replies):
        replies = iter(replies)

        def pick(screen, title, options, **k):
            asked.append((title, options, k.get("typed")))
            return next(replies)

        return pick

    with (
        mock.patch.object(jb, "acli", fake_acli),
        mock.patch.object(jb, "_email", ["me@example.com"]),  # known, so that choosing the way to write does not ask acli
        mock.patch.object(jb, "draw", lambda s, b: None),
    ):
        with mock.patch.object(jb, "pick", answer("text: bb-2 ", "in|Blocks")):
            jb.link_ticket(None, b, b.cards[0])
        (first, others, typed), (second, kinds, _) = asked
        assert first == "A-1: link to" and typed[1] == "A ticket key" and [value for _, value in others] == ["AB-2"]
        assert second == "A-1 and BB-2: link type"
        assert [label for label, _ in kinds] == [
            "Blocks: A-1 → BB-2",
            "Blocks: BB-2 → A-1",
            "Relates: A-1 → BB-2",
            "Relates: BB-2 → A-1",
        ]  # no phrases
        assert calls[-1] == ("jira", "workitem", "link", "create", "--out", "A-1", "--in", "BB-2", "--type", "Blocks")
        b.apply_finished()
        with mock.patch.object(jb, "pick", answer("AB-2", "out|Relates")):
            jb.link_ticket(None, b, b.cards[0])
        assert calls[-1] == ("jira", "workitem", "link", "create", "--out", "AB-2", "--in", "A-1", "--type", "Relates")
        b.apply_finished()
        count = len(calls)
        with mock.patch.object(jb, "pick", answer("text:nope")):
            jb.link_ticket(None, b, b.cards[0])
        assert "not a ticket key" in b.msg and len(asked) == 5  # a bad key is refused before the link type is asked
        with mock.patch.object(jb, "pick", answer(None)):
            jb.link_ticket(None, b, b.cards[0])  # cancelled at the first step
        with mock.patch.object(jb, "pick", answer("AB-2", None)):
            jb.link_ticket(None, b, b.cards[0])  # cancelled at the second
        assert len(calls) == count


def test_unlink_lists_the_links_in_jiras_words_and_removes_the_one_chosen():
    b = keys_board()
    links = [
        {"id": "10", "verb": "blocks", "key": "AB-2", "summary": "Two", "status": None},
        {"id": "11", "verb": "is cloned by", "key": "AB-3", "summary": "", "status": None},
    ]
    removed, asked = [], []

    def pick(screen, title, options, **k):
        asked.append((title, options))
        return "11"

    with (
        mock.patch.object(jb, "load_issue_links", lambda key: links),
        mock.patch.object(jb, "delete_link", lambda link_id: removed.append(link_id)),
        mock.patch.object(jb, "pick", pick),
        mock.patch.object(jb, "draw", lambda *a, **k: None),
    ):
        jb.unlink_ticket(None, b, b.cards[0])
        assert asked == [("A-1: remove a link", [("blocks AB-2  Two", "10"), ("is cloned by AB-3", "11")])] and removed == ["11"]
        assert "Removed the link: A-1 is cloned by AB-3" in b.msg
        b.apply_finished()
    with mock.patch.object(jb, "load_issue_links", lambda key: []), mock.patch.object(jb, "pick", pick):
        jb.unlink_ticket(None, b, b.cards[0])
        assert b.msg == "A-1 has no links" and len(asked) == 1
    with mock.patch.object(jb, "load_issue_links", lambda key: links), mock.patch.object(jb, "pick", lambda *a, **k: None):
        jb.unlink_ticket(None, b, b.cards[0])
        assert removed == ["11"]  # cancelled: nothing is removed


def test_edit_text_runs_the_editor_option_before_visual_and_editor_and_splits_its_arguments():
    started = []

    def editor(cmd, *a, **k):
        started.append(cmd[:-1])
        return subprocess.CompletedProcess(cmd, 0)

    b = board([card("A-1", "To Do")])
    environment = {"VISUAL": "visual-editor", "EDITOR": "plain-editor"}
    with (
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb.subprocess, "run", editor),
        mock.patch.object(jb.os, "write", lambda *a: 0),
        mock.patch.dict(os.environ, environment),
    ):
        jb.edit_text(screen(), b, "A-1", "text")
        assert started[-1] == ["visual-editor"]
        with mock.patch.dict(os.environ, {"JIRA_BOARD_EDITOR": "zed --wait"}):
            jb.edit_text(screen(), b, "A-1", "text")
        assert started[-1] == ["zed", "--wait"]


def test_edit_description_saves_what_changed_and_keeps_the_formatting():
    def paragraph(*runs):
        return {"type": "paragraph", "content": [{"type": "text", **run} for run in runs]}

    heading = {"type": "heading", "attrs": {"level": 2, "localId": "h-1"}, "content": [{"type": "text", "text": "Goal"}]}
    panel = {"type": "panel", "attrs": {"panelType": "info"}, "content": [paragraph({"text": "Careful"})]}
    original = {
        "type": "doc",
        "version": 1,
        "content": [heading, paragraph({"text": "bold", "marks": [{"type": "strong"}]}, {"text": " and old"}), panel],
    }
    calls, saved, seen, asked, edits = [], [], [], [], []
    descriptions = [original]
    answers = []

    def fake_acli(*args):
        calls.append(args)
        if "--description-file" in args:
            saved.append(json.loads(open(args[args.index("--description-file") + 1]).read()))
        return json.dumps({"fields": {"description": descriptions[0]}})

    def editor(cmd, *a, **k):
        if isinstance(cmd, list) and cmd[-1].endswith(".md"):
            seen.append(open(cmd[-1]).read())
            open(cmd[-1], "w").write(edits.pop(0)(seen[-1]) if edits else seen[-1])
        return subprocess.CompletedProcess(cmd, 0)

    def pick(screen_, title, options, *a, **k):
        asked.append((title, options))
        return answers.pop(0)

    b = board([card("A-1", "To Do")])
    patches = [
        mock.patch.object(jb, "acli", fake_acli),
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb.subprocess, "run", editor),
        mock.patch.object(jb.os, "write", lambda *a: 0),
        mock.patch.object(jb, "pick", pick),
    ]
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        edits.append(lambda text: text.replace("and old", "and new"))
        jb.edit_description(screen(), b, b.cards[0])
        assert seen[0] == "## Goal\n\n**bold** and old\n\n<!-- adf:0 -->\n" and b.msg == "A-1 description updated"
        assert len(saved) == 1 and saved[0]["content"][0] == heading and saved[0]["content"][2] == panel
        assert saved[0]["content"][1] == paragraph({"text": "bold", "marks": [{"type": "strong"}]}, {"text": " and new"})
        jb.edit_description(screen(), b, b.cards[0])
        assert b.msg == "Description unchanged" and len(saved) == 1 and asked == []

        edits.append(lambda text: "<!-- adf:9 -->")
        answers.append("cancel")
        jb.edit_description(screen(), b, b.cards[0])
        assert len(saved) == 1 and "marker 9" in asked[0][0] and b.msg == "Description not saved"
        assert [value for _, value in asked[0][1]] == ["again", "cancel"]

        edits.extend([lambda text: "<!-- adf:9 -->\n\nkept", lambda text: text.replace("<!-- adf:9 -->", "fixed")])
        answers.append("again")
        jb.edit_description(screen(), b, b.cards[0])
        assert seen[-1] == "<!-- adf:9 -->\n\nkept\n" and len(asked) == 2 and len(saved) == 2
        assert saved[1]["content"] == [paragraph({"text": "fixed"}), paragraph({"text": "kept"})]

        edits.append(lambda text: "")
        jb.edit_description(screen(), b, b.cards[0])
        assert saved[2] == {"type": "doc", "version": 1, "content": []}

        descriptions[0] = None
        edits.append(lambda text: "typed")
        jb.edit_description(screen(), b, b.cards[0])
        assert seen[-1].strip() == "" and saved[3]["content"] == [paragraph({"text": "typed"})]

        descriptions[0] = {"type": "doc", "version": 1, "content": [{"type": "paragraph"}]}
        count = len(saved)
        jb.edit_description(screen(), b, b.cards[0])
        assert b.msg == "Description unchanged" and len(saved) == count and calls[-1][2] == "view"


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
    assert views.count("A-1") == 2 and set(views) == {"A-1", "A-2", "A-3", "A-9"}  # the linked tickets load ahead, once each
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
        b.settings = jb.ProjectSettings({"PROJECT": "A", "BOARD": "7"})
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


def create_with_esc(acli, menu=("create",)):
    """Runs `N` for a Task, answers the menu with `menu`, and presses Esc while the create call runs. Returns the board and the
    create call, which has not run yet."""
    queued = []
    waiting = mock.MagicMock()
    waiting.getch.side_effect = [27]
    answers = iter(menu)
    with isolated(PROJECT="A"):
        b = board([])
        b.project_info = {"issueTypes": [{"name": "Task"}]}
        b.priorities = ["High"]
        with (
            mock.patch.object(jb, "background", queued.append),
            mock.patch.object(jb, "acli", acli),
            mock.patch.object(jb, "ask", lambda *a, **k: "Fix it"),
            mock.patch.object(jb, "pick", lambda *a: next(answers)),
            mock.patch.object(jb, "choose_priority", lambda *a, **k: "High"),
            mock.patch.object(jb, "draw", lambda *a, **k: None),
            mock.patch.object(jb, "read_mouse", lambda screen: None),
        ):
            jb.new_ticket(waiting, b)
        return b, queued


def test_esc_while_a_ticket_is_created_does_not_say_it_failed_and_a_late_key_refreshes():
    b, queued = create_with_esc(None)
    assert b.msg == "Still creating the ticket; it appears after the refresh" and b.refresh_due
    b.refresh_due = 0
    with mock.patch.object(jb, "acli", lambda *a: json.dumps({"key": "A-11"})):
        queued.pop()()  # Jira creates the ticket after the wait ended
    assert b.apply_finished()
    assert b.msg == "Created A-11" and b.refresh_due  # the ticket is not lost, and the board refreshes again


def test_a_ticket_that_finishes_after_esc_says_which_fields_were_not_set():
    b, queued = create_with_esc(None, menu=("priority", "create"))
    with mock.patch.object(jb, "acli", lambda *a: json.dumps({"key": "A-11"})):
        queued.pop()()
    b.apply_finished()
    assert b.msg == "Created A-11 · not set: priority"


def test_a_creation_that_fails_after_esc_is_reported_when_it_ends():
    def refuse(*args):
        raise RuntimeError("no permission")

    b, queued = create_with_esc(refuse)
    b.refresh_due = 0
    with mock.patch.object(jb, "acli", refuse):
        queued.pop()()
    assert b.apply_finished()
    assert b.msg == "Creating ticket failed: no permission" and b.refresh_due == 0


def test_jira_refusing_the_new_ticket_shows_the_failure_and_asks_for_no_refresh():
    def refuse(*args):
        raise RuntimeError("no permission")

    with isolated(PROJECT="A"):
        b = board([])
        b.project_info = {"issueTypes": [{"name": "Task"}]}
        with (
            mock.patch.object(jb, "acli", refuse),
            mock.patch.object(jb, "ask", lambda *a, **k: "Fix it"),
            mock.patch.object(jb, "pick", lambda *a: "create"),
            mock.patch.object(jb, "draw", lambda *a, **k: None),
        ):
            jb.new_ticket(mock.MagicMock(), b)
    assert b.msg == "Creating ticket failed: no permission" and b.refresh_due == 0


def test_an_assigned_card_shows_a_spinner_until_jira_confirms():
    queued, drawn = [], []
    b = keys_board()
    with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "acli", lambda *a: ""):
        jb.assign(b, [b.cards[1]], "a2", OTHER)
        assert b.busy == {"A-2": "assign"} and b.cards[1]["assignee"] is None and b.msg == "Assigning A-2…"
        fake = mock.MagicMock()
        with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "put", lambda s, y, x, text, attr=0: drawn.append(text)):
            jb.draw_card(None, b.cards[1], 0, 0, 20, 0, busy="assign")
            jb.draw_card(None, b.cards[1], 0, 0, 20, 0, busy="move")
        assert any("assigning…" in t for t in drawn) and any(t.startswith("A-2 ") and t.strip()[-1] in jb.SPINNER for t in drawn)
        queued.pop()()
    b.apply_finished()
    assert b.cards[1]["assignee"] == OTHER and b.busy == {} and b.msg == "A-2 assigned to Other"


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
    jb.transition(b, [(c, "Done")])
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
        jb.rank(b, b.cards[1], b.cards[0], True)  # A-2 above A-1, at once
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
        jb.toggle_watch(b, next(c for c in b.cards if c["key"] == "A-1"))
    assert b.msg == "Stopped watching A-1"  # the work says what it did


if __name__ == "__main__":
    run(globals())
