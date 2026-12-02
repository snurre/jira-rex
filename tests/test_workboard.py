"""The board's state: columns, filters, search, polling, the backlog and swimlanes."""

import json
import os
import threading
import time
from unittest import mock

from support import ISSUE, ME, OTHER, agent, board, card, isolated, jb, refresh_result, run, screen


def test_parse_columns():
    assert jb.parse_columns("Backlog:Backlog,Triage|To Do|In Dev") == [
        ("Backlog", ["Backlog", "Triage"]),
        ("To Do", ["To Do"]),
        ("In Dev", ["In Dev"]),
    ]
    assert jb.parse_columns("") == []


def test_columns_group_statuses_hide_done_and_append_unknown():
    b = board([card("A-1", "Triage"), card("A-2", "In Dev"), card("A-3", "Done"), card("A-4", "Review")])
    assert [(title, len(items)) for title, _, items in b.columns()] == [("Backlog", 1), ("In Dev", 1), ("Review", 1)]
    assert b.order() == ["Backlog", "Triage", "In Dev", "Done"]


def test_an_empty_board_has_no_columns_and_no_current_card():
    b = board([], layout=None)
    assert b.columns() == []
    assert b.current() is None


def test_cards_keep_rank_order_within_a_column():
    b = board([card("A-2", "Triage"), card("A-1", "Backlog"), card("A-3", "Triage")])
    assert [c["key"] for c in b.columns()[0][2]] == ["A-2", "A-1", "A-3"]


def test_filters():
    b = board([card("A-1", "In Dev", ME), card("A-2", "In Dev", OTHER), card("A-3", "In Dev")])
    keys = lambda: [c["key"] for c in b.columns()[1][2]]  # noqa: E731
    b.facets = {"assignee": ["me"]}
    assert keys() == ["A-1"] and b.who() == "Mine"
    b.facets = {"assignee": ["unassigned"]}
    assert keys() == ["A-3"]
    b.facets = {"assignee": ["a2"]}
    assert keys() == ["A-2"] and b.who() == "Other"
    b.facets = {"assignee": ["me", "unassigned"]}  # several people: the cards of any of them
    assert keys() == ["A-1", "A-3"] and b.who() == "Mine + Unassigned"
    b.facets = {}
    assert keys() == ["A-1", "A-2", "A-3"] and b.who() == "Everyone"


def test_derived_columns_put_to_do_before_in_progress():
    cards = [card("A-1", "Review"), card("A-2", "To Do", category="new"), card("A-3", "In Dev")]
    assert [title for title, _ in jb.derived_columns(cards)] == ["To Do", "In Dev", "Review"]


def test_jql_defaults_and_rank_order():
    os.environ.pop("JIRA_BOARD_JQL", None)
    jb.use_project({})
    assert jb.jql() == ""
    jb.use_project({"PROJECT": "ABC"})
    assert jb.jql() == "project = ABC AND statusCategory != Done ORDER BY Rank ASC"
    os.environ["JIRA_BOARD_JQL"] = "project = X ORDER BY created"
    assert jb.jql() == "project = X ORDER BY created"
    os.environ["JIRA_BOARD_JQL"] = "project = X"
    assert jb.jql() == "project = X ORDER BY Rank ASC"
    del os.environ["JIRA_BOARD_JQL"]


def test_poll_applies_a_refresh_and_keeps_the_selected_card():
    with isolated():
        b = board([card("A-1", "In Dev"), card("A-2", "In Dev")])
        b.ci, b.row[1] = 1, 1
        assert b.current()["key"] == "A-2"
        b.snapshot = json.dumps(b.cards)
        b.pending = ("ok", refresh_result([card("A-2", "In Dev"), card("A-1", "In Dev"), card("A-3", "To Do", category="new")]))
        assert b.poll()
        assert b.current()["key"] == "A-2"
        assert [title for title, _ in b.layout] == ["To Do", "In Dev"]
        assert b.fetched > 0 and b.worker is None


def test_poll_discards_a_refresh_that_a_local_change_made_stale():
    done = threading.Event()
    with isolated(fetch_all=lambda *args: done.set() or refresh_result([])):
        b = board([card("A-1", "In Dev")])
        b.snapshot = "[]"
        b.pending = ("ok", refresh_result([card("A-9", "In Dev")]))
        assert b.poll()
        assert [c["key"] for c in b.cards] == ["A-1"]
        assert b.worker is None and b.refresh_due  # the refresh that follows is scheduled, not started at once
        b.refresh_due = time.time() - 1
        assert b.poll()
        assert done.wait(5)  # the refresh that the stale one asked for runs


def test_changes_in_a_row_cause_one_refresh_after_the_last_of_them():
    fetched, done = [], threading.Event()

    def fetch(*args):
        fetched.append(args)
        done.set()
        return refresh_result([])

    with isolated(fetch_all=fetch):
        b = board([card("A-1", "In Dev")])
        now = time.time()
        for _ in range(3):  # three writes confirmed in quick succession
            b.refresh_soon(None, keep=True)
        assert b.refresh_due >= now + jb.REFRESH_DEBOUNCE - 0.1
        assert not b.poll() and b.worker is None and fetched == []  # not yet
        b.refresh_due = time.time() - 1
        b.poll()
        assert done.wait(5) and b.refresh_due == 0  # one refresh starts
        b.poll()  # its result lands
        assert len(fetched) == 1 and b.worker is None  # and nothing is left waiting


def test_a_refresh_asked_for_while_one_runs_waits_for_it_to_end():
    started, release, fetched = threading.Event(), threading.Event(), []

    def slow_fetch(*args):
        fetched.append(args)
        started.set()
        release.wait(5)
        return refresh_result([])

    with isolated(fetch_all=slow_fetch):
        b = board([card("A-1", "In Dev")])
        b.start_fetch()
        started.wait(5)
        first = b.worker
        b.refresh_soon(None, keep=True)
        b.refresh_due = time.time() - 1
        b.poll()
        assert b.worker is first and len(fetched) == 1 and b.refresh_due  # no second refresh beside the running one
        release.set()
        first.join()
        b.poll()  # the result of the first lands
        assert b.worker is None and b.refresh_due  # the request still waits: that result may not hold the change
        b.poll()  # the waiting refresh starts, and with this fake it ends before poll() returns
        assert len(fetched) == 2 and b.refresh_due == 0


def test_a_refresh_that_starts_answers_the_waiting_request_and_r_is_not_delayed():
    done = threading.Event()
    with isolated(fetch_all=lambda *args: done.set() or refresh_result([])):
        b = board([card("A-1", "In Dev")])
        b.refresh_soon()
        b.start_fetch()  # the key r
        assert b.refresh_due == 0
        assert done.wait(5)


def test_a_write_that_finished_schedules_a_refresh_with_the_message_it_has_then():
    done = threading.Event()
    with isolated(fetch_all=lambda *args: done.set() or refresh_result([])):
        b = board([card("A-1", "In Dev")])
        b.finished.append(("change", ["A-1"], {}, {}, "", "Labelled A-1", "Labelling A-1", "always"))
        b.apply_finished()
        assert b.worker is None and b.refresh_due and b.msg == "Labelled A-1"
        b.msg = "Labelled A-1, then A-2"
        b.refresh_due = time.time() - 1
        b.poll()
        assert done.wait(5) and b.msg == "Labelled A-1, then A-2" and b.fetch_note is None  # kept: the refresh does not erase it
        b.poll()


def test_poll_reports_a_failed_refresh_and_keeps_the_cards():
    with isolated():
        b = board([card("A-1", "In Dev")])
        b.pending = ("err", "boom")
        assert b.poll()
        assert "boom" in b.msg and len(b.cards) == 1


def test_jql_can_include_recently_finished_issues():
    os.environ.pop("JIRA_BOARD_JQL", None)
    jb.use_project({"PROJECT": "ABC", "DONE_DAYS": "7"})
    try:
        assert jb.jql() == "project = ABC AND (statusCategory != Done OR resolved >= -7d) ORDER BY Rank ASC"
        os.environ["JIRA_BOARD_JQL"] = "project = X"
        assert jb.jql() == "project = X ORDER BY Rank ASC"
    finally:
        jb.use_project({})
        os.environ.pop("JIRA_BOARD_JQL", None)


def test_a_done_column_shows_finished_cards_and_the_status_list_has_no_duplicates():
    layout = [("In Dev", ["In Dev"]), ("Done", ["Done"])]
    b = board([card("A-1", "In Dev"), card("A-2", "Done", category="done")], layout)
    assert [(title, len(items)) for title, _, items in b.columns()] == [("In Dev", 1), ("Done", 1)]
    assert b.order() == ["In Dev", "Done"]


def test_backlog_query_is_what_the_board_query_leaves_out():
    with isolated():
        jb.use_project({"PROJECT": "ABC", "JQL": "project = ABC AND status != Backlog ORDER BY Rank ASC"})
        try:
            assert (
                jb.backlog_jql()
                == "project = ABC AND statusCategory != Done AND NOT (project = ABC AND status != Backlog) ORDER BY Rank ASC"
            )
            jb.use_project({"PROJECT": "ABC", "BACKLOG_JQL": "project = ABC AND labels = later"})
            assert jb.backlog_jql() == "project = ABC AND labels = later ORDER BY Rank ASC"
            jb.use_project({})
            assert jb.backlog_jql() == ""
        finally:
            jb.use_project({})


def test_the_backlog_is_one_column_in_the_order_of_its_board():
    with isolated():
        main = board([card("A-1", "In Dev")])
        backlog = jb.Board("me@example.com", None, backlog=True)
        backlog.sibling = main
        assert backlog.columns() == [] and backlog.name.endswith("backlog")
        backlog.cards = [card("A-2", "Triage"), card("A-3", "Backlog"), card("A-4", "Mystery")]
        cols = backlog.columns()
        assert len(cols) == 1 and cols[0][0] == "Backlog"
        assert [c["key"] for c in cols[0][2]] == ["A-2", "A-3", "A-4"]
        assert cols[0][1] == ["Backlog", "Triage", "Mystery"]
        assert backlog.order()[:3] == ["Backlog", "Triage", "In Dev"]
        assert backlog.cache_file != main.cache_file


def test_search_needs_every_word_and_ignores_case():
    b = board([card("A-1", "In Dev", ME), {**card("A-2", "In Dev"), "summary": "Fix the login page"}])
    shown = lambda: [c["key"] for c in b.columns()[1][2]]  # noqa: E731
    b.search = "LOGIN fix"
    assert shown() == ["A-2"]
    b.search = "a-1"
    assert shown() == ["A-1"]
    b.search = "me"  # the assignee's name
    assert shown() == ["A-1"]
    b.search = "login missing"
    assert shown() == []


def test_search_board_keeps_the_search_on_enter_and_restores_it_on_esc():
    b = board([card("A-1", "In Dev")])
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "read_escape", lambda s: None):
        jb.search_board(screen(["l", "o", "x", "\x7f", "\n"]), b)
        assert b.search == "lo" and b.msg == ""
        jb.search_board(screen(["z", "\x1b"]), b)
        assert b.search == "lo"


def test_a_click_while_searching_keeps_the_search_and_is_handed_back_but_a_move_is_not():
    b = board([card("A-1", "In Dev")])
    events = [("move", 3, 4), ("press", 5, 6)]
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "read_escape", lambda s: events.pop(0)):
        assert jb.search_board(screen(["l", "\x1b", "o", "\x1b"]), b) == ("press", 5, 6)
    assert b.search == "lo" and b.msg == "" and not events


def test_clicking_a_ticket_while_searching_selects_it_without_clearing_the_search():
    b = board([card("A-1", "In Dev"), card("A-2", "In Dev")])
    clicked = []
    with (
        mock.patch.object(jb, "search_board", lambda s, board: clicked.append(1) or ("press", 7, 8)),
        mock.patch.object(jb, "mouse", lambda s, board, kind, x, y: clicked.append((kind, x, y))),
    ):
        jb.handle_key(screen(), b, {}, ord("/"))
    assert clicked == [1, ("press", 7, 8)]


def test_facet_filters_combine_with_each_other_and_the_assignee_filter():
    cards = [
        {**card("A-1", "In Dev", ME), "type": "Bug", "labels": ["web"], "parent": {"key": "E-1", "summary": "Login"}},
        {**card("A-2", "In Dev"), "labels": ["web", "api"]},
        {**card("A-3", "In Dev"), "priority": "High"},
    ]
    b = board(cards)
    shown = lambda: [c["key"] for c in b.columns()[1][2]]  # noqa: E731
    b.facets = {"label": ["web"]}
    assert shown() == ["A-1", "A-2"]
    b.facets["type"] = ["Bug"]
    assert shown() == ["A-1"]
    b.facets = {"epic": [jb.NONE]}
    assert shown() == ["A-2", "A-3"]
    b.facets = {"label": ["web"], "assignee": ["unassigned"]}
    assert shown() == ["A-2"]
    b.facets = {}
    assert jb.facet_options(b, "label") == [("web  (2)", "web"), ("api  (1)", "api"), ("no label  (1)", jb.NONE)]
    assert jb.facet_options(b, "epic")[0] == ("E-1  Login  (1)", "E-1")
    assert [kind for _, kind in jb.filter_menu(b)] == ["assignee", "type", "priority", "label", "epic"]
    b.facets = {"epic": ["E-1"], "label": ["web", "api"]}
    menu = jb.filter_menu(b)
    assert ("Epic: E-1  Login", "epic") in menu and ("Label: web, api", "label") in menu and menu[-1] == ("Clear all filters", "clear")
    b.facets = {"label": ["web", "api"]}  # several labels: cards with any of them
    assert shown() == ["A-1", "A-2"]


def test_swimlanes_group_cards_by_epic_or_assignee_in_every_column():
    cards = [
        {**card("A-1", "In Dev", OTHER), "parent": {"key": "E-2", "summary": "Two"}},
        {**card("A-2", "In Dev")},
        {**card("A-3", "In Dev", ME), "parent": {"key": "E-1", "summary": "One"}},
        {**card("A-4", "Triage", ME), "parent": {"key": "E-2", "summary": "Two"}},
    ]
    b = board(cards)
    b.lanes = "epic"
    assert b.lane_order() == ["E-2  Two", "E-1  One", "No epic"]
    assert [c["key"] for c in b.columns()[1][2]] == ["A-1", "A-3", "A-2"]
    b.lanes = "assignee"
    assert b.lane_order() == ["Me", "Other", "Unassigned"]
    assert [c["key"] for c in b.columns()[1][2]] == ["A-3", "A-1", "A-2"]
    layout = jb.lane_layout(b, b.columns(), 0, 2, 20)
    assert [(lane, top) for lane, top, _, _ in layout] == [("Me", 0), ("Other", 5), ("Unassigned", 10)]
    assert [k for k, _, _ in layout[0][3][1]] == [0] and [c["key"] for _, c, _ in layout[0][3][0]] == ["A-4"]


def test_a_failed_first_load_marks_the_board_but_a_failed_refresh_with_cards_does_not():
    b = board([])
    b.pending = ("err", "boom")
    b.poll()
    assert b.failed
    b = board([card("A-1", "In Dev")])
    b.pending = ("err", "boom")
    b.poll()
    assert not b.failed and "boom" in b.msg


def test_refresh_runs_by_itself_after_the_interval_and_not_while_one_runs():
    b = board([])
    b.query, b.fetched, b.tried = "q", 100.0, 100.0
    with mock.patch.object(jb, "REFRESH", 120):
        assert not jb.due_for_refresh(b, 200.0) and jb.due_for_refresh(b, 220.0)
        b.tried = 210.0
        assert not jb.due_for_refresh(b, 220.0)
        b.worker = object()
        assert not jb.due_for_refresh(b, 400.0)
    with mock.patch.object(jb, "REFRESH", 0):
        b.worker = None
        assert not jb.due_for_refresh(b, 400.0)
    assert jb.parse_refresh("30") == 30 and jb.parse_refresh("") == 1800 and jb.parse_refresh("0") == 0  # 30 minutes by default


def test_a_board_that_is_shown_again_refreshes_when_its_data_is_more_than_five_minutes_old():
    started = []
    b = board([])
    b.query, b.fetched, b.tried = "q", 1000.0, 1000.0
    with mock.patch.object(jb, "REFRESH", 1800), mock.patch.object(b, "start_fetch", lambda note="", keep=False: started.append(keep)):
        with mock.patch.object(jb.time, "time", lambda: 1000.0 + 299):
            jb.handle_request(None, b, {}, {"shown": True})
            assert started == []  # still fresh
        with mock.patch.object(jb.time, "time", lambda: 1000.0 + 301):
            jb.handle_request(None, b, {}, {"select": "A-1"})
            assert started == []  # a request that is not "shown" does not refresh
            jb.handle_request(None, b, {}, {"shown": True})
            assert started == [True]  # old: refreshes, and keeps the message that is on the status line
            b.worker = object()
            jb.handle_request(None, b, {}, {"shown": True})
            assert started == [True]  # one is running already
            b.worker, b.tried = None, 1000.0 + 300
            jb.handle_request(None, b, {}, {"shown": True})
            assert started == [True]  # a try just now counts, so a failing refresh is not hammered
        with mock.patch.object(jb, "REFRESH", 0), mock.patch.object(jb.time, "time", lambda: 1000.0 + 4000):
            b.tried = 1000.0
            jb.handle_request(None, b, {}, {"shown": True})
            assert started == [True]  # refresh 0 turns every automatic refresh off


def test_a_refresh_marks_new_and_changed_cards_until_they_are_selected():
    before = [card("A-1", "In Dev"), card("A-2", "In Dev")]
    after = [card("A-1", "In Dev"), {**card("A-2", "In Dev"), "summary": "renamed"}, card("A-3", "In Dev")]
    assert jb.changed_keys(before, after) == {"A-2", "A-3"}
    with isolated():
        b = board(before)
        b.fetched = 1.0
        b.snapshot = json.dumps(b.cards)
        b.pending = ("ok", refresh_result(after))
        b.poll()
        assert b.changed == {"A-2", "A-3"}
        b.ci, b.row[0] = 0, 1  # the refresh left one column, from the statuses found
        jb.handle_key(None, b, {}, ord("j"))
        assert b.changed == {"A-2"}  # A-3 is now selected
        first = board([])
        first.pending = ("ok", refresh_result(after))
        first.snapshot = json.dumps(first.cards)
        first.poll()
        assert first.changed == set()  # the first load marks nothing


def test_a_failed_refresh_keeps_the_saved_copy_and_says_why():
    with isolated():
        jb.write_ticket("AB-1", ISSUE)
        tickets = jb.Tickets("me@example.com")
        tickets.open("AB-1")  # the test module's acli fails
        assert tickets.apply() == ["AB-1"] and tickets.issues["AB-1"] == ISSUE
        assert tickets.problem("AB-1").startswith("refresh failed") and tickets.refreshing("AB-1") == ""


def test_a_refresh_that_ended_behind_a_popup_is_not_reported_as_working():
    b = board([])
    b.worker = mock.MagicMock()
    b.worker.is_alive.return_value = False
    assert jb.board_status(b)[0] == "idle"
    b.worker.is_alive.return_value = True
    assert jb.board_status(b)[0] == "working"


def test_set_facet_replaces_a_filter_and_an_empty_list_removes_it():
    b = board([card("A-1", "To Do")])
    jb.set_facet(b, "type", ["Bug"])
    assert b.facets == {"type": ["Bug"]} and ("Clear all filters", "clear") in jb.filter_menu(b)
    jb.set_facet(b, "type", [])
    assert b.facets == {} and ("Clear all filters", "clear") not in jb.filter_menu(b)


def test_copy_choices_list_the_key_url_branch_and_markdown_link():
    c = {**card("ABC-12", "To Do"), "summary": "Fix the login"}
    with mock.patch.object(jb, "site", lambda: "https://acme.atlassian.net"):
        choices = dict(jb.copy_choices(c))
    assert choices["Key"] == "ABC-12" and choices["URL"] == "https://acme.atlassian.net/browse/ABC-12"
    assert choices["Branch name"] == "abc-12-fix-the-login"
    assert choices["Markdown link"] == "[ABC-12: Fix the login](https://acme.atlassian.net/browse/ABC-12)"


def test_notify_sets_the_status_line_and_tells_a_frontend_that_listens():
    b, heard = board([]), []
    b.notify("quiet")
    assert b.msg == "quiet"
    b.on_notify = heard.append
    b.notify("Moved A-1")
    b.notify("")  # clearing the line is not news
    assert b.msg == "" and heard == ["Moved A-1"]


def test_tick_applies_a_landed_refresh_but_leaves_it_alone_behind_a_popup():
    b = board([card("A-1", "To Do")])
    b.snapshot = json.dumps(b.cards)
    b.pending = ("ok", refresh_result([card("A-1", "To Do"), card("A-2", "To Do")]))
    assert not b.tick(100.0, popup_open=True) and len(b.cards) == 1 and b.pending is not None
    assert b.tick(100.0) and len(b.cards) == 2 and b.pending is None


def test_tick_starts_the_refresh_that_is_due_and_adopts_the_agent_states():
    b = board([card("A-1", "To Do")])
    b.query, b.fetched, b.agents_pending = "q", 100.0, {"A-1": agent("working")}
    started = []
    with (
        mock.patch.object(jb, "REFRESH", 60),
        mock.patch.object(b, "start_fetch", lambda *a, **k: started.append(a)),
    ):
        b.tick(150.0, popup_open=True)
        assert started == [] and b.agents == {"A-1": agent("working")}
        b.tick(161.0, popup_open=True)
    assert len(started) == 1


def test_tick_runs_the_hooks_of_the_frontend_and_the_core_knows_nothing_of_rex():
    b, heard = board([]), []
    with mock.patch.object(jb, "TICK_HOOKS", [lambda board, now: heard.append((board, now))]):
        b.tick(42.0)
    assert heard == [(b, 42.0)]
    b.tick(43.0)  # no hook: nothing else happens


def test_a_hidden_board_does_no_timed_refresh_until_it_is_shown_or_gets_a_key():
    started = []
    b = board([])
    b.query, b.fetched, b.tried = "q", 1000.0, 1000.0
    with mock.patch.object(jb, "REFRESH", 120), mock.patch.object(b, "start_fetch", lambda note="", keep=False: started.append(keep)):
        jb.handle_request(None, b, {}, {"hidden": True})
        assert jb.HIDDEN and not jb.due_for_refresh(b, 5000.0)
        with mock.patch.object(jb.time, "time", lambda: 5000.0):
            jb.handle_request(None, b, {}, {"shown": True})
        assert not jb.HIDDEN and started == [True]  # shown with old data: refreshes at once
        jb.HIDDEN = True
        s = screen()
        s.get_wch.side_effect = ["x"]
        jb.read_key(s)
        assert not jb.HIDDEN  # a key comes only from a window on show


if __name__ == "__main__":
    run(globals())
