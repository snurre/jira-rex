"""Projects, boards, saved filters and views: what the board shows."""

import json
import os
from unittest import mock

from support import BOARDS, LAYOUT, ME, board, card, isolated, jb, keys_board, refresh_result, run


def test_a_board_keeps_the_settings_it_was_made_with_when_another_project_is_shown():
    calls = []
    with isolated(fetch_all=lambda *args: calls.append(args) or refresh_result([])):
        try:
            jb.use_project({"PROJECT": "WEB", "COLUMNS": "To Do|Done"})
            first = jb.Board(columns=jb.parse_columns(jb.env("COLUMNS")))
            jb.use_project({"PROJECT": "SAL", "BOARD": "104"})
            second = jb.Board()
            assert first.cache_file != second.cache_file
            assert (first.project, first.own_columns, first.board_id) == ("WEB", True, "")
            assert (second.project, second.own_columns, second.board_id) == ("SAL", False, "104")
            first.start_fetch()
            first.worker.join()
            assert calls == [("", "project = WEB AND statusCategory != Done ORDER BY Rank ASC", True, "", "")]
        finally:
            jb.use_project({})


def test_last_project_restores_a_board_added_with_B():
    with isolated(
        fetch_all=lambda *args: refresh_result([]),
        load_assignable=lambda *args: [],
        PROJECTS=[{"PROJECT": "WEB"}, {"NAME": "Sales", "PROJECT": "SAL"}],
    ):
        try:
            boards = {}
            jb.PROJECTS.append({"NAME": "Apps", "PROJECT": "APPS", "BOARD": "9"})
            jb.show_project(boards, 2)
            for board in boards.values():
                board.worker.join()
            jb.PROJECTS[:] = [{"PROJECT": "WEB"}, {"NAME": "Sales", "PROJECT": "SAL"}]
            assert jb.last_project() == 2
            assert jb.PROJECTS[2]["NAME"] == "Apps" and len(jb.PROJECTS) == 3
            assert jb.last_project() == 2 and len(jb.PROJECTS) == 3
        finally:
            jb.use_project({})


def test_show_project_makes_each_board_once_and_remembers_the_last_one():
    with isolated(
        fetch_all=lambda *args: refresh_result([]),
        load_assignable=lambda *args: [],
        PROJECTS=[{"PROJECT": "WEB"}, {"NAME": "Sales", "PROJECT": "SAL"}],
    ):
        try:
            boards = {}
            first = jb.show_project(boards, 0)
            assert jb.CURRENT == 0 and first.project == "WEB" and jb.ACTIVE["PROJECT"] == "WEB" and jb.last_project() == 0
            second = jb.show_project(boards, 1)
            assert (
                jb.CURRENT == 1
                and second.project == "SAL"
                and jb.ACTIVE["PROJECT"] == "SAL"
                and second is not first
                and jb.last_project() == 1
            )
            assert jb.show_project(boards, 0) is first and jb.ACTIVE["PROJECT"] == "WEB"
            assert jb.project_tabs() == "WEB  ▸ "
            jb.show_project(boards, 1)
            assert jb.project_tabs() == "Sales  ▸ "
            for board in boards.values():
                board.worker.join()
        finally:
            jb.use_project({})
            jb.CURRENT = 0


def test_board_entries_are_sorted_by_location_and_mark_the_open_ones():
    entries = jb.board_entries(BOARDS, {"104"})
    assert [e["value"] for e in entries] == ["101", "102", "103", "104"]
    assert entries[0] == {"value": "101", "name": "API Kanban", "email": "Backend (API)", "detail": "kanban · id 101"}
    assert entries[-1]["detail"] == "scrum · id 104  ✓ open"


def test_refreshing_the_board_list_keeps_the_saved_settings():
    with isolated(load_boards=lambda: BOARDS[:2]):
        jb.write_boards_cache({"boards": [], "fetched": 1.0, "settings": {"104": {"fetched": 2.0, "settings": {"NAME": "SAL board"}}}})
        assert jb.refresh_boards() == BOARDS[:2]
        saved = jb.read_boards_cache()
        assert saved["boards"] == BOARDS[:2] and saved["fetched"] > 1.0
        assert saved["settings"]["104"]["settings"] == {"NAME": "SAL board"}


def test_board_settings_are_fetched_once_a_day():
    calls = []
    with isolated(
        board_settings=lambda email, board_id, done_days="": calls.append(board_id) or {"NAME": f"board {board_id}", "BOARD": str(board_id)}
    ):
        assert jb.cached_board_settings("me@example.com", 104) == {"NAME": "board 104", "BOARD": "104"}
        assert jb.cached_board_settings("me@example.com", 104) == {"NAME": "board 104", "BOARD": "104"}
        assert calls == [104]
        data = jb.read_boards_cache()
        data["settings"]["104"]["fetched"] -= jb.SETTINGS_TTL + 1
        jb.write_boards_cache(data)
        jb.cached_board_settings("me@example.com", 104)
        jb.cached_board_settings("me@example.com", 101)
        assert calls == [104, 104, 101]


def test_the_board_list_is_refreshed_in_the_background_only_when_old():
    calls = []
    with isolated(load_boards=lambda: calls.append("listed") or BOARDS):
        thread = jb.start_board_list()
        thread.join()
        assert calls == ["listed"] and jb.read_boards_cache()["boards"] == BOARDS
        assert jb.start_board_list() is None
        data = jb.read_boards_cache()
        data["fetched"] -= jb.BOARDS_TTL + 1
        jb.write_boards_cache(data)
        jb.start_board_list().join()
        assert calls == ["listed", "listed"]


def test_forget_drops_added_boards_and_every_projects_state():
    configured = [{"PROJECT": "WEB"}, {"NAME": "Sales", "PROJECT": "SAL"}]
    projects = [*configured, {"NAME": "API Kanban", "BOARD": "101", "JQL": "filter = 203"}]
    with isolated(fetch_all=lambda *args: refresh_result([]), load_assignable=lambda *args: [], PROJECTS=projects):
        try:
            boards = {}
            old = [jb.show_project(boards, 0), jb.show_project(boards, 1), jb.show_project(boards, 2)]
            old[2].assignable = [{"accountId": "a", "displayName": "Amy"}]
            assert jb.CURRENT == 2 and len(jb.PROJECTS) == 3
            fresh = jb.forget(boards, configured)
            assert configured == jb.PROJECTS and jb.CURRENT == 0 and jb.ACTIVE["PROJECT"] == "WEB"
            assert list(boards) == [0] and boards[0] is fresh and all(fresh is not board for board in old)
            assert fresh.assignable is None and fresh.cards == []
            jb.show_project(boards, 1)
            assert jb.forget(boards, configured) is boards[1] and list(boards) == [1] and jb.CURRENT == 1
            for board in boards.values():
                board.worker.join()
        finally:
            jb.use_project({})
            jb.CURRENT = 0


def test_g_boards_are_kept_apart_from_the_project_boards():
    with isolated(
        fetch_all=lambda *args: refresh_result([]),
        load_assignable=lambda *args: [],
        PROJECTS=[{"PROJECT": "WEB", "JQL": "project = WEB"}],
    ):
        try:
            boards = {}
            main = jb.show_project(boards, 0)
            backlog = jb.show_project(boards, 0, backlog=True)
            assert backlog is not main and backlog.flat and backlog.sibling is main
            assert jb.show_project(boards, 0, backlog=True) is backlog and jb.show_project(boards, 0) is main
            assert jb.project_tabs(True) == "WEB backlog  ▸ " and jb.project_tabs() == ""
            for board in boards.values():
                board.worker.join()
        finally:
            jb.use_project({})


def test_views_saved_with_one_value_per_filter_still_open():
    assert jb.facets_from({"filt": "me", "facets": {"type": "Bug", "label": ["web"], "nope": "x"}}) == {
        "type": ["Bug"],
        "label": ["web"],
        "assignee": ["me"],
    }
    assert jb.facets_from({"filt": "all", "facets": {}}) == {} and jb.facets_from({}) == {}


def test_the_board_asks_for_a_board_when_no_project_is_set_or_on_the_first_start():
    with isolated():
        os.environ.pop("JIRA_BOARD_PROJECT", None)
        os.environ.pop("JIRA_BOARD_JQL", None)
        assert jb.start_menu_title(False, {}) == "No project is set. Choose a board"
        assert jb.start_menu_title(True, {"PROJECT": "ABC"}).startswith("Welcome")
        assert jb.start_menu_title(False, {"PROJECT": "ABC"}) is None
        jb.use_project({})
        b = jb.Board()
        b.start_fetch()
        assert b.worker is None and "No project is set" in b.msg


def test_board_list_rows_and_settings_without_a_token():
    with isolated(PROJECTS=[{"PROJECT": "WEB"}, {"NAME": "Ops", "BOARD": "9", "JQL": "x"}, {}], CURRENT=0):
        os.environ.pop("JIRA_BOARD_PROJECT", None)
        os.environ.pop("JIRA_BOARD_JQL", None)
        assert jb.project_entries() == [{"value": "project:0", "name": "WEB", "email": "Your settings", "detail": "✓ open"}]
    assert jb.listed_settings({"name": "Web board", "location": "Web (WEB)"}) == {"NAME": "Web board", "PROJECT": "WEB"}
    assert jb.listed_settings({"name": "Mine", "location": "Jane Doe"}) is None


def test_browse_boards_offers_a_login_when_acli_is_logged_out_and_lists_again_after_it():
    picks, logins = [], []

    def fake_pick(s, title, entries, **kwargs):
        picks.append([e["value"] for e in entries])
        return "login:acli" if len(picks) == 1 else None

    def logged_out():
        raise RuntimeError("✗ Error: unauthorized: use 'acli jira auth login' to authenticate")

    with isolated(PROJECTS=[{"PROJECT": "ABC"}], CURRENT=0):
        b = board([])
        listings = [logged_out, lambda: [{"id": 7, "name": "Seven", "type": "kanban", "location": "Abc (ABC)"}]]
        with (
            mock.patch.object(jb, "refresh_boards", lambda: listings.pop(0)()),
            mock.patch.object(jb, "pick_person", fake_pick),
            mock.patch.object(jb, "draw", lambda *a, **k: None),
            mock.patch.object(jb, "run_login", lambda s, kind: logins.append(kind) or True),
            mock.patch.object(b, "start_fetch", lambda note="", keep=False: logins.append("refresh")),
        ):
            assert jb.browse_boards(None, b, {}) is b
    assert picks[0][0] == "login:acli" and logins == ["acli", "refresh"]
    assert picks[1][-2:] == ["7", "login:token"]  # with no API token, storing one is offered last, as it is optional


def test_a_board_chosen_without_a_token_opens_as_its_project_and_comes_back_next_time():
    listed = [{"id": 7, "name": "Seven", "type": "kanban", "location": "Abc (ABC)"}]

    def no_token(email, board, done_days=""):
        raise RuntimeError("no API token")

    with isolated(PROJECTS=[{"PROJECT": "WEB"}], CURRENT=0, fetch_all=lambda *a: refresh_result([]), load_assignable=lambda *a: []):
        jb.write_boards_cache({"boards": listed, "fetched": jb.time.time()})
        boards = {}
        b = jb.show_project(boards, 0)
        with (
            mock.patch.object(jb, "pick_person", lambda *a, **k: "7"),
            mock.patch.object(jb, "cached_board_settings", no_token),
            mock.patch.object(jb, "start_board_list", lambda: None),
        ):
            shown = jb.browse_boards(None, b, boards)
        assert jb.PROJECTS[-1] == {"NAME": "Seven", "PROJECT": "ABC", "ADDED": "1"} and shown.project == "ABC"
        assert "without the API token" in shown.msg
        jb.PROJECTS[:] = [{"PROJECT": "WEB"}]
        assert jb.last_project() == 1 and jb.PROJECTS[1]["NAME"] == "Seven"


def test_my_work_views_and_saved_filters_open_as_projects():
    fake_filters = {
        "--my": {"values": [{"id": "5", "name": "Mine", "jql": "assignee = me"}, {"id": "6", "name": "No query", "jql": ""}]},
        "--favourite": {"values": [{"id": "5", "name": "Mine", "jql": "assignee = me"}]},
    }
    with mock.patch.object(jb, "acli", lambda *a: json.dumps(fake_filters[a[3]])):
        filters = jb.load_filters()
    assert filters == [{"id": "5", "name": "Mine", "jql": "assignee = me"}]
    rows = jb.view_entries(filters)
    assert [r["value"] for r in rows] == ["view:0", "view:1", "view:2", "filter:5"]
    assert jb.view_settings("view:0", filters)["JQL"].startswith("assignee = currentUser()")
    assert jb.view_settings("filter:5", filters) == {"NAME": "Mine", "JQL": "assignee = me", "ADDED": "1"}
    assert jb.view_settings("filter:9", filters) is None and jb.view_settings("7", filters) is None
    with isolated(PROJECTS=[{"PROJECT": "ABC"}], CURRENT=0, fetch_all=lambda *a: refresh_result([]), load_assignable=lambda *a: []):
        jb.write_boards_cache({"boards": [], "filters": filters, "fetched": jb.time.time()})
        boards = {}
        b = jb.show_project(boards, 0)
        with mock.patch.object(jb, "pick_person", lambda *a, **k: "view:1"), mock.patch.object(jb, "start_board_list", lambda: None):
            shown = jb.browse_boards(None, b, boards)
            again = jb.browse_boards(None, shown, boards)
        assert shown.name == "Watching" and again is shown and len(jb.PROJECTS) == 2


def test_the_board_opens_again_with_the_view_it_had():
    cards = [card("A-1", "In Dev"), card("A-2", "In Dev", ME), card("A-3", "Triage")]
    with isolated(PROJECTS=[{"PROJECT": "ABC"}], CURRENT=0, fetch_all=lambda *a: refresh_result(cards), load_assignable=lambda *a: []):
        b = jb.show_project({}, 0)
        b.cards = cards
        b.layout = LAYOUT
        b.save_cache()
        b.select("A-2")
        b.facets, b.search, b.lanes = {"type": ["Task"], "assignee": ["a1", "unassigned"]}, "a", "epic"
        jb.save_view(b)
        writes = os.path.getmtime(os.path.join(jb.cache_dir(), "views.json"))
        jb.save_view(b)  # unchanged: nothing is written
        assert os.path.getmtime(os.path.join(jb.cache_dir(), "views.json")) == writes
        again = jb.show_project({}, 0)  # a new process: no boards in memory
        assert again is not b and again.current()["key"] == "A-2"
        assert (again.facets, again.search, again.lanes) == ({"type": ["Task"], "assignee": ["a1", "unassigned"]}, "a", "epic")


def test_a_saved_card_that_the_cache_lacks_is_selected_after_the_first_refresh():
    with isolated(PROJECTS=[{"PROJECT": "ABC"}], CURRENT=0, fetch_all=lambda *a: refresh_result([]), load_assignable=lambda *a: []):
        b = board([])
        b.apply_view({"key": "A-3", "filt": "all"})
        assert b.wanted == "A-3"
        b.snapshot = json.dumps(b.cards)
        b.pending = ("ok", refresh_result([card("A-1", "In Dev"), card("A-3", "In Dev")]))
        b.poll()
        assert b.current()["key"] == "A-3" and b.wanted == ""
        b.apply_view("not a view")  # a broken views.json changes nothing
        assert b.current()["key"] == "A-3"


def test_the_backlog_opens_again_when_it_was_on_show():
    with isolated(PROJECTS=[{"PROJECT": "ABC"}], CURRENT=0, fetch_all=lambda *a: refresh_result([]), load_assignable=lambda *a: []):
        assert jb.last_backlog() is False
        jb.show_project({}, 0, backlog=True)
        assert jb.last_backlog() is True
        jb.show_project({}, 0)
        assert jb.last_backlog() is False


def test_p_opens_the_project_list():
    b = keys_board()
    with mock.patch.object(jb, "browse_boards", lambda s, b, boards: "the list"):
        assert jb.handle_key(None, b, {}, ord("p")) == "the list"


def test_a_view_without_a_project_has_no_backlog():
    with isolated(
        PROJECTS=[{"NAME": "Watching", "JQL": "watcher = currentUser()", "ADDED": "1"}], CURRENT=0, fetch_all=lambda *a: refresh_result([])
    ):
        os.environ.pop("JIRA_BOARD_BACKLOG_JQL", None)
        b = jb.show_project({}, 0)
        assert jb.handle_key(None, b, {}, ord("b")) is b and "no backlog" in b.msg


def test_a_board_saved_in_the_cache_brings_back_only_what_says_which_board_it_is():
    with isolated(PROJECTS=[{"PROJECT": "ABC"}]):
        os.makedirs(jb.cache_dir(), exist_ok=True)
        saved = {"name": "Seven", "settings": {"NAME": "Seven", "BOARD": "7", "PROJECT": "SEV", "AGENT": "evil --yolo {prompt}"}}
        with open(os.path.join(jb.cache_dir(), "last-project"), "w") as f:
            json.dump(saved, f)
        assert jb.last_project() == 1 and jb.PROJECTS[1] == {"NAME": "Seven", "BOARD": "7", "PROJECT": "SEV"}


def test_has_query_looks_at_the_settings_given_and_leaves_the_project_on_show_alone():
    with isolated():
        jb.use_project({"PROJECT": "KEEP"})
        os.environ.pop("JIRA_BOARD_PROJECT", None)
        os.environ.pop("JIRA_BOARD_JQL", None)
        assert jb.has_query({"PROJECT": "OTHER"}) and jb.has_query({"JQL": "assignee = currentUser()"}) and not jb.has_query({})
        assert jb.ACTIVE["PROJECT"] == "KEEP"


def test_open_choice_opens_what_needs_no_loading_and_leaves_a_new_board_to_the_caller():
    settings = [{"PROJECT": "WEB"}, {"NAME": "API", "BOARD": "101", "PROJECT": "API"}]
    with isolated(fetch_all=lambda *args: refresh_result([]), load_assignable=lambda *args: [], PROJECTS=settings):
        try:
            boards = {}
            assert jb.open_choice(boards, "project:0", []).name == "WEB" and jb.CURRENT == 0
            assert jb.open_choice(boards, "101", []).name == "API" and jb.CURRENT == 1  # a board the settings name
            view = jb.open_choice(boards, "view:0", [])
            assert view.name == "Assigned to me" and len(jb.PROJECTS) == 3
            assert jb.open_choice(boards, "view:0", []) is view and len(jb.PROJECTS) == 3  # the same view is not added twice
            assert jb.open_choice(boards, "999", []) is None and jb.open_choice(boards, "filter:7", []) is None
            for board in boards.values():
                board.worker.join()
        finally:
            jb.use_project({})
            jb.CURRENT = 0


def test_a_board_that_did_not_load_falls_back_to_the_project_in_its_location():
    listed = [{"id": 5, "name": "Web board", "location": "Web (WEB)"}, {"id": 6, "name": "Loose", "location": ""}]
    settings, hint = jb.settings_without_token(listed, "5", RuntimeError("no token"))
    assert settings == {"NAME": "Web board", "PROJECT": "WEB"} and "without the API token (no token)" in hint and "WEB" in hint
    assert jb.settings_without_token(listed, "6", RuntimeError("no token")) is None


def test_add_board_adds_a_project_for_this_session_and_says_why():
    with isolated(fetch_all=lambda *args: refresh_result([]), load_assignable=lambda *args: [], PROJECTS=[{"PROJECT": "WEB"}]):
        try:
            boards = {}
            shown = jb.add_board(boards, {"NAME": "Ops", "PROJECT": "OPS"}, "a hint")
            assert jb.PROJECTS[-1] == {"NAME": "Ops", "PROJECT": "OPS", "ADDED": "1"} and jb.CURRENT == 1
            assert shown.msg == "Ops: a hint" and boards[1] is shown
            shown.worker.join()
        finally:
            jb.use_project({})
            jb.CURRENT = 0


def test_a_new_board_gets_the_avatar_fetcher_of_the_frontend():
    with isolated(fetch_all=lambda *args: refresh_result([]), load_assignable=lambda *args: [], PROJECTS=[{"PROJECT": "WEB"}]):
        try:
            boards = {}
            with mock.patch.object(jb, "AVATAR_FETCHER", print):
                assert jb.show_project(boards, 0).fetch_avatar is print
            assert jb.show_project(boards, 0, backlog=True).fetch_avatar is None
            for board in boards.values():
                board.worker.join()
        finally:
            jb.use_project({})
            jb.CURRENT = 0


if __name__ == "__main__":
    run(globals())
