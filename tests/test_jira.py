"""Reading from and writing to Jira, through acli or the REST API."""

import email.message
import http.client
import json
import os
import re
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from unittest import mock

from support import ISSUE, OTHER, REAL_REST, board, card, fake_connections, fake_rest, isolated, jb, no_jira, run


def http_error(code, retry_after=None):
    headers = email.message.Message()
    if retry_after:
        headers["Retry-After"] = retry_after
    return jb.urllib.error.HTTPError("https://x", code, "busy", headers, None)


def test_ticket_types_put_the_default_first_and_drop_subtasks():
    project = {
        "issueTypes": [
            {"name": "Story", "subtask": False},
            {"name": "Task", "subtask": False},
            {"name": "Bug", "subtask": False},
            {"name": "Subtask", "subtask": True},
        ]
    }
    assert jb.ticket_types(project, "Task") == ["Task", "Story", "Bug"]
    assert jb.ticket_types(project, "Bug") == ["Bug", "Story", "Task"]
    assert jb.ticket_types(project, "Missing") == ["Story", "Task", "Bug"]
    assert jb.ticket_types({}, "Task") == ["Task"]


def test_board_jql_limits_scrum_boards_to_the_open_sprint():
    assert jb.board_jql("scrum", 201) == "filter = 201 AND (sprint in openSprints() OR (statusCategory = Done AND resolved >= -7d))"
    assert jb.board_jql("kanban", 203) == "filter = 203 AND (statusCategory != Done OR (statusCategory = Done AND resolved >= -7d))"


def test_board_jql_adds_the_sub_query_of_a_kanban_board():
    query = "fixVersion in unreleasedVersions() OR fixVersion is EMPTY"
    assert jb.board_jql("kanban", 77, query) == (
        f"filter = 77 AND ({query}) AND (statusCategory != Done OR (statusCategory = Done AND resolved >= -7d))"
    )


def test_board_settings_apply_the_sub_query_of_the_board_configuration():
    answers = {
        "/rest/agile/1.0/board/77": {"type": "kanban", "name": "Platform"},
        "/rest/agile/1.0/board/77/configuration": {"filter": {"id": "10"}, "subQuery": {"query": "fixVersion is EMPTY"}},
    }
    with mock.patch.object(jb, "rest", lambda email, method, path, body=None: json.dumps(answers[path])):
        assert jb.board_settings("me@example.com", 77)["JQL"] == jb.board_jql("kanban", "10", "fixVersion is EMPTY")


def test_board_settings_name_the_project_when_the_board_has_one():
    answers = {
        "/rest/agile/1.0/board/104": {"type": "scrum", "name": "SAL board", "location": {"projectKey": "SAL"}},
        "/rest/agile/1.0/board/104/configuration": {"filter": {"id": "201"}},
        "/rest/agile/1.0/board/103": {"type": "kanban", "name": "Team Kanban"},
        "/rest/agile/1.0/board/103/configuration": {"filter": {"id": "202"}},
    }
    real = jb.rest
    jb.rest = lambda email, method, path, body=None: json.dumps(answers[path])
    try:
        assert jb.board_settings("me@example.com", 104) == {
            "NAME": "SAL board",
            "BOARD": "104",
            "JQL": jb.board_jql("scrum", "201"),
            "PROJECT": "SAL",
        }
        assert "PROJECT" not in jb.board_settings("me@example.com", 103)
    finally:
        jb.rest = real


def test_fetch_backlog_lists_sprints_then_the_backlog_and_falls_back_without_sprints():
    issue = lambda key: {"key": key, "fields": {"summary": key, "status": {"name": "To Do"}, "issuetype": {"name": "Task"}}}  # noqa: E731
    paths = []

    def rest(email, method, path, body=None):
        paths.append(path)
        if "/sprint?" in path:
            return json.dumps({"values": [{"id": 5, "name": "Sprint 5", "state": "active"}]}).encode()
        issues = [issue("S-1")] if "/sprint/5/" in path else [issue("B-1"), issue("B-2")]
        return json.dumps({"issues": issues, "total": len(issues)}).encode()

    saved = jb.rest
    jb.rest = rest
    try:
        cards = jb.fetch_backlog("me@example.com", "9")
        assert [(c["key"], c["group"]) for c in cards] == [("S-1", "Sprint 5 (active)"), ("B-1", "Backlog"), ("B-2", "Backlog")]
        assert all("statusCategory" in p for p in paths if "/issue" in p or "/backlog" in p)

        def kanban(email, method, path, body=None):
            if "/sprint?" in path:
                raise RuntimeError("HTTP 400")
            return rest(email, method, path, body)

        jb.rest = kanban
        assert [c["key"] for c in jb.fetch_backlog("me@example.com", "9")] == ["B-1", "B-2"]
    finally:
        jb.rest = saved


def test_fetch_all_uses_jiras_backlog_when_asked_and_the_query_when_it_fails():
    saved = (jb.fetch_backlog, jb.fetch)
    jb.fetch = lambda query: [card("Q-1", "Backlog")]
    try:
        jb.fetch_backlog = lambda email, board: [card("J-1", "Backlog")]
        assert [c["key"] for c in jb.fetch_all("me@example.com", "q", True, "", "9")["cards"]] == ["J-1"]

        def broken(email, board):
            raise RuntimeError("no token")

        jb.fetch_backlog = broken
        result = jb.fetch_all("me@example.com", "q", True, "", "9")
        assert [c["key"] for c in result["cards"]] == ["Q-1"] and "no token" in result["note"]
        assert [c["key"] for c in jb.fetch_all("me@example.com", "q", True, "")["cards"]] == ["Q-1"]
    finally:
        jb.fetch_backlog, jb.fetch = saved


def test_cards_carry_labels_the_epic_and_the_subtask_flag():
    issue = {
        "key": "A-1",
        "fields": {
            "summary": "s",
            "status": {"name": "To Do", "statusCategory": {"key": "new"}},
            "issuetype": {"name": "Sub-task", "subtask": True},
            "labels": ["web"],
            "parent": {"key": "A-9", "fields": {"summary": "Epic"}},
        },
    }
    c = jb.to_card(issue)
    assert c["labels"] == ["web"] and c["parent"] == {"key": "A-9", "summary": "Epic"} and c["subtask"] is True
    plain_card = jb.to_card({"key": "A-2", "fields": {"summary": "s", "status": {"name": "To Do"}, "issuetype": {"name": "Task"}}})
    assert plain_card["labels"] == [] and plain_card["parent"] is None and plain_card["subtask"] is False


def test_board_columns_read_wip_limits_only_when_the_board_enforces_them():
    config = {
        "columnConfig": {
            "constraintType": "issueCountExclSubs",
            "columns": [{"name": "To Do", "statuses": [{"id": "1"}]}, {"name": "In Dev", "statuses": [{"id": "2"}], "max": 3, "min": 1}],
        }
    }
    answers = {
        ("GET", "/rest/agile/1.0/board/7/configuration"): config,
        ("GET", "/rest/api/3/status"): [{"id": "1", "name": "To Do"}, {"id": "2", "name": "In Dev"}],
    }
    with mock.patch.object(jb, "rest", fake_rest(answers)):
        layout, limits = jb.board_columns("me@example.com", 7)
        assert layout == [("To Do", ["To Do"]), ("In Dev", ["In Dev"])]
        assert limits == {"columns": {"In Dev": [1, 3]}, "subtasks": False}
        config["columnConfig"]["constraintType"] = "none"
        assert jb.board_columns("me@example.com", 7)[1] == {}
        config["type"] = "simple"  # a team-managed board always says "none", so its numbers count
        assert jb.board_columns("me@example.com", 7)[1] == {"columns": {"In Dev": [1, 3]}, "subtasks": False}


def test_wip_counts_every_card_in_the_column_and_skips_subtasks_when_the_board_does():
    cards = [card("A-1", "In Dev"), card("A-2", "In Dev"), {**card("A-3", "In Dev"), "subtask": True}]
    b = board(cards)
    b.limits = {"columns": {"In Dev": [None, 2]}, "subtasks": False}
    assert b.wip("In Dev", ["In Dev"]) == ("max 2", "")
    b.limits["subtasks"] = True
    assert b.wip("In Dev", ["In Dev"]) == ("max 2", "over")
    b.limits = {"columns": {"In Dev": [4, None]}, "subtasks": True}
    assert b.wip("In Dev", ["In Dev"]) == ("min 4", "under")
    b.facets = {"assignee": ["me"]}  # a filter hides cards, but the limit still counts them all
    assert b.wip("In Dev", ["In Dev"])[1] == "under" and b.wip("Review", ["Review"]) == ("", "")
    assert jb.wip_state(3, [None, 3]) == "" and jb.wip_state(0, None) == ""


def test_active_sprints_and_the_sprint_line():
    import datetime

    answers = {
        ("GET", "/rest/agile/1.0/board/7/sprint"): {"values": [{"name": "Sprint 4", "goal": "Ship it", "endDate": "2026-12-03T10:00:00Z"}]}
    }
    with mock.patch.object(jb, "rest", fake_rest(answers)):
        sprints = jb.active_sprints("me@example.com", 7)
    assert sprints == [{"name": "Sprint 4", "goal": "Ship it", "end": "2026-12-03"}]
    with mock.patch.object(jb, "rest", fake_rest({("GET", "/rest/agile/1.0/board/7/sprint"): RuntimeError("HTTP 400 kanban")})):
        assert jb.active_sprints("me@example.com", 7) == []
    today = datetime.date(2026, 11, 28)
    assert jb.sprint_text(sprints, today) == "Sprint 4 · 5 days left · Ship it"
    assert jb.sprint_text([{"name": "S", "end": "2026-11-29"}], today) == "S · last day"
    assert jb.sprint_text([{"name": "S", "end": "2026-11-25"}], today) == "S · ended 3 days ago"
    assert jb.sprint_text([{"name": "S", "end": ""}], today) == "S" and jb.sprint_text([]) == ""


def test_fetch_parents_pages_through_the_search_and_fills_the_cards():
    pages = [
        {
            "issues": [{"key": "A-1", "fields": {"parent": {"key": "E-1", "fields": {"summary": "One"}}}}, {"key": "A-2"}],
            "nextPageToken": "t2",
            "isLast": False,
        },
        {"issues": [{"key": "A-3", "fields": {"parent": {"key": "E-2", "fields": {"summary": "Two"}}}}], "isLast": True},
    ]
    paths = []
    fake = lambda email, method, path, body=None: paths.append(path) or json.dumps(pages[len(paths) - 1])  # noqa: E731
    with mock.patch.object(jb, "rest", fake):
        assert jb.fetch_parents("me@example.com", "project = A") == {
            "A-1": {"key": "E-1", "summary": "One"},
            "A-3": {"key": "E-2", "summary": "Two"},
        }
    assert "nextPageToken=t2" in paths[1] and "jql=project%20%3D%20A" in paths[0]
    cards = [
        jb.to_card({"key": k, "fields": {"summary": "s", "status": {"name": "To Do"}, "issuetype": {"name": "Task"}}})
        for k in ("A-1", "A-2")
    ]
    with (
        mock.patch.object(jb, "fetch", lambda q: cards),
        mock.patch.object(jb, "fetch_parents", lambda e, q: {"A-1": {"key": "E-1", "summary": "One"}}),
    ):
        result = jb.fetch_all("me@example.com", "q", True, "")
    assert [c["parent"] for c in result["cards"]] == [{"key": "E-1", "summary": "One"}, None]

    def no_token(email, query):
        raise RuntimeError("no API token")

    with mock.patch.object(jb, "fetch", lambda q: cards), mock.patch.object(jb, "fetch_parents", no_token):
        assert len(jb.fetch_all("me@example.com", "q", True, "")["cards"]) == 2


def test_fetch_all_marks_the_flagged_cards_and_survives_a_missing_token():
    cards = [
        jb.to_card({"key": k, "fields": {"summary": "s", "status": {"name": "To Do"}, "issuetype": {"name": "Task"}}})
        for k in ("A-1", "A-2")
    ]
    paths = []

    def rest(email, method, path, body=None):
        paths.append(path)
        return json.dumps({"issues": [{"key": "A-2"}]})

    with (
        mock.patch.object(jb, "fetch_rest", mock.Mock(side_effect=RuntimeError("no API token"))),
        mock.patch.object(jb, "fetch", lambda q: cards),
        mock.patch.object(jb, "fetch_parents", lambda e, q: {}),
        mock.patch.object(jb, "FLAG_FIELD_ID", ["customfield_9"]),  # known, so the first call is the search for the flags
        mock.patch.object(jb, "_account", ["a1"]),
    ):
        with mock.patch.object(jb, "rest", rest):
            assert [c["flagged"] for c in jb.fetch_all("me@example.com", "q", True, "")["cards"]] == [False, True]
        assert "key%20in%20%28A-1%2CA-2%29%20AND%20Flagged%20is%20not%20EMPTY" in paths[0]
        with mock.patch.object(jb, "fetch_flagged", mock.Mock(side_effect=RuntimeError("no API token"))):
            assert len(jb.fetch_all("me@example.com", "q", True, "")["cards"]) == 2


def test_the_cards_come_through_rest_with_their_epics_and_flags_and_acli_is_the_fallback():
    def issue(key, parent=None, flag=None):
        fields = {"summary": "s", "status": {"name": "To Do"}, "issuetype": {"name": "Task"}, "customfield_9": flag}
        return {"key": key, "fields": {**fields, "parent": parent} if parent else fields}

    pages = [
        {
            "issues": [issue("A-1", {"key": "E-1", "fields": {"summary": "One"}}, [{"value": "Impediment"}])],
            "nextPageToken": "t2",
            "isLast": False,
        },
        {"issues": [issue("A-2")], "isLast": True},
    ]
    paths = []

    def rest(email, method, path, body=None):
        if path == "/rest/api/3/field":
            return json.dumps([{"id": "summary", "name": "Summary"}, {"id": "customfield_9", "name": "Flagged"}])
        paths.append(path)
        return json.dumps(pages[len(paths) - 1])

    with (
        isolated(FLAG_FIELD_ID=[]),
        mock.patch.object(jb, "rest", rest),
        mock.patch.object(jb, "fetch", mock.Mock(side_effect=AssertionError("acli is not needed"))),
    ):
        cards = jb.load_cards("me@example.com", "project = A")
    assert [(c["key"], c["parent"], c["flagged"]) for c in cards] == [("A-1", {"key": "E-1", "summary": "One"}, True), ("A-2", None, False)]
    assert len(paths) == 2, "the flags come with the cards, without a search of their own"
    assert "nextPageToken=t2" in paths[1] and "parent" in paths[0] and "customfield_9" in paths[0]
    acli_card = jb.to_card(issue("B-1"))
    with (
        mock.patch.object(jb, "fetch", lambda q: [acli_card]),
        mock.patch.object(jb, "fetch_parents", lambda e, q: {"B-1": {"key": "E-2"}}),
    ):
        assert [(c["key"], c["parent"]) for c in jb.load_cards("me@example.com", "q")] == [("B-1", {"key": "E-2"})]


def test_agile_pages_after_the_first_load_side_by_side_in_order():
    started = threading.Barrier(2, timeout=5)  # the second and third pages
    issue = lambda key: {"key": key, "fields": {"summary": key, "status": {"name": "To Do"}, "issuetype": {"name": "Task"}}}  # noqa: E731

    def rest(email, method, path, body=None):
        start = int(re.search(r"startAt=(\d+)", path).group(1))
        if start:
            started.wait()
        return json.dumps({"issues": [issue(f"A-{start + n}") for n in range(min(2, 5 - start))], "total": 5})

    with isolated(rest=rest, FLAG_FIELD_ID=["customfield_9"]):
        assert [c["key"] for c in jb.agile_issues("me@example.com", "/rest/agile/1.0/board/9/backlog", "Backlog")] == [
            f"A-{n}" for n in range(5)
        ]


def test_the_backlog_loads_while_the_sprints_do():
    started = threading.Barrier(2, timeout=5)  # the sprint list and the backlog
    issue = lambda key: {"key": key, "fields": {"summary": key, "status": {"name": "To Do"}, "issuetype": {"name": "Task"}}}  # noqa: E731

    def rest(email, method, path, body=None):
        if "/sprint?" in path or "/backlog" in path:
            started.wait()
        if "/sprint?" in path:
            return json.dumps({"values": [{"id": 5, "name": "S5", "state": "active"}]})
        return json.dumps({"issues": [issue("S-1" if "/sprint/5/" in path else "B-1")], "total": 1})

    with isolated(rest=rest, FLAG_FIELD_ID=["customfield_9"]):
        assert [c["key"] for c in jb.fetch_backlog("me@example.com", "9")] == ["S-1", "B-1"]


def test_a_ticket_with_a_known_id_loads_its_development_and_links_while_it_loads():
    started = threading.Barrier(3, timeout=5)  # the ticket, its development panel and its web links
    issue = {**ISSUE, "key": "AB-1", "id": "101"}
    answers = {
        "/rest/api/3/issue/AB-1": issue,
        "/rest/dev-status/latest/issue/summary": {"summary": {}},
        "/rest/api/3/issue/AB-1/remotelink": [{"object": {"url": "https://example.com", "title": "Spec"}}],
    }

    def rest(email, method, path, body=None):
        if "/search/jql" in path:
            return json.dumps({"issues": []})
        started.wait()
        return json.dumps(answers[path.split("?")[0]])

    with isolated(rest=rest):
        jb.write_ticket("AB-1", issue)
        tickets = jb.Tickets("me@example.com")
        tickets.open("AB-1")
        tickets.apply()
    assert tickets.issues["AB-1"]["development"] == {"pulls": [], "branches": []}
    assert tickets.issues["AB-1"]["remotelinks"] == [{"title": "Spec", "url": "https://example.com"}]


def test_fetch_all_reads_the_account_and_the_board_side_by_side_with_the_cards():
    started = threading.Barrier(3, timeout=5)  # fails unless the account, the board and the cards run at the same time

    def meet(value):
        def call(*args):
            started.wait()
            return value

        return call

    with (
        mock.patch.object(jb, "my_account", meet("acc-1")),
        mock.patch.object(jb, "board_extras", meet({"limits": {"x": 1}, "sprints": [{"name": "S"}]})),
        mock.patch.object(jb, "load_cards", meet([card("A-1", "To Do")])),
    ):
        result = jb.fetch_all("me@example.com", "q", True, "7")
    assert result["account"] == "acc-1" and result["limits"] == {"x": 1} and result["sprints"] == [{"name": "S"}]
    assert [c["key"] for c in result["cards"]] == ["A-1"]


def test_a_ticket_loads_through_rest_with_its_flag_and_development_and_acli_is_the_fallback():
    paths = []

    def rest(email, method, path, body=None):
        paths.append(path)
        if path.startswith("/rest/api/3/issue/A-1?"):
            return json.dumps({"id": "7", "key": "A-1", "fields": {"summary": "s"}})
        if "search/jql" in path:
            return json.dumps({"issues": [{"key": "A-1"}]})
        if "dev-status" in path:
            return json.dumps({"summary": {}})
        raise AssertionError(path)

    def no_acli(*args):
        raise AssertionError("acli is not needed")

    with mock.patch.object(jb, "rest", rest), mock.patch.object(jb, "acli", no_acli):
        issue = jb.load_issue("A-1", "me@example.com")
    assert issue["fields"]["summary"] == "s" and issue["flagged"] is True and issue["development"] == {"pulls": [], "branches": []}
    assert any(p.startswith("/rest/api/3/issue/A-1?fields=") for p in paths)

    viewed = []
    acli_issue = {"id": "7", "key": "A-1", "fields": {"summary": "from acli"}}
    with mock.patch.object(jb, "acli", lambda *args: viewed.append(args) or json.dumps(acli_issue)):
        issue = jb.load_issue("A-1", "me@example.com")
    assert viewed[0][:4] == ("jira", "workitem", "view", "A-1") and issue["fields"]["summary"] == "from acli" and "flagged" not in issue


def test_fetch_all_brings_the_limits_and_sprints_of_a_board():
    with (
        mock.patch.object(jb, "fetch", lambda q: []),
        mock.patch.object(jb, "fetch_parents", lambda e, q: {}),
        mock.patch.object(jb, "board_columns", lambda e, b: ([("To Do", ["To Do"])], {"columns": {}})),
        mock.patch.object(jb, "active_sprints", lambda e, b: [{"name": "S"}]),
    ):
        result = jb.fetch_all("me@example.com", "q", True, "7")
        assert result["layout"] is None and result["limits"] == {"columns": {}} and result["sprints"] == [{"name": "S"}]
        assert jb.fetch_all("me@example.com", "q", False, "7")["layout"] == [("To Do", ["To Do"])]


def test_the_kind_of_a_board_is_asked_once_and_a_refresh_brings_it_along():
    calls = []
    answers = {("GET", "/rest/agile/1.0/board/67"): {"type": "simple"}}
    with mock.patch.object(jb, "rest", fake_rest(answers, calls)):
        assert jb.recent_board_kind("me@example.com", "67") == "simple" and jb.recent_board_kind("me@example.com", "67") == "simple"
    assert len(calls) == 1
    jb.forget_board_columns()  # a login to another site
    with mock.patch.object(jb, "rest", fake_rest({("GET", "/rest/agile/1.0/board/67"): RuntimeError("HTTP 500")})):
        assert jb.recent_board_kind("me@example.com", "67") == ""  # not known: the next refresh asks again
    with (
        mock.patch.object(jb, "rest", fake_rest(answers)),
        mock.patch.object(jb, "board_columns", lambda e, b: ([("To Do", ["To Do"])], {})),
        mock.patch.object(jb, "active_sprints", lambda e, b: []),
    ):
        assert jb.board_extras("me@example.com", "67", True)["kind"] == "simple"


def test_rest_tries_again_when_jira_is_busy():
    assert jb.retry_wait(http_error(429), 0) == 1 and jb.retry_wait(http_error(503), 2) == 4
    assert jb.retry_wait(http_error(429, "3"), 0) == 3.0 and jb.retry_wait(http_error(429, "60"), 0) is None
    assert jb.retry_wait(http_error(404), 0) is None and jb.retry_wait(http_error(429), jb.RETRIES) is None
    calls, waits = [], []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"{}"

    def urlopen(req, timeout):
        calls.append(req.full_url)
        if len(calls) < 3:
            raise http_error(429)
        return Response()

    with (
        mock.patch.object(jb, "rest", REAL_REST),
        mock.patch.object(jb, "api_token", lambda email: "t"),
        mock.patch.object(jb, "site", lambda: "https://acme"),
        mock.patch.object(jb, "send_http", lambda req, timeout: urlopen(req, timeout).read()),
        mock.patch.object(jb.time, "sleep", waits.append),
    ):
        assert jb.rest("me@example.com", "GET", "/x") == b"{}"
    assert len(calls) == 3 and waits == [1, 2]


def _rest_after_errors(method, codes):
    """The calls that `rest()` sends for `method` when the answers are the HTTP errors in `codes`, then success."""
    calls = []

    def send(req, timeout):
        calls.append(req.get_method())
        if len(calls) <= len(codes):
            raise http_error(codes[len(calls) - 1])
        return b"{}"

    with (
        mock.patch.object(jb, "rest", REAL_REST),
        mock.patch.object(jb, "api_token", lambda email: "t"),
        mock.patch.object(jb, "site", lambda: "https://acme"),
        mock.patch.object(jb, "send_http", send),
        mock.patch.object(jb.time, "sleep", lambda seconds: None),
    ):
        try:
            jb.rest("me@example.com", method, "/x", {"a": 1} if method != "GET" else None)
        except RuntimeError:
            return calls, True
    return calls, False


def test_a_write_is_not_sent_again_after_a_503_but_after_a_429():
    assert jb.retry_wait(http_error(503), 0, "POST") is None and jb.retry_wait(http_error(429), 0, "POST") == 1
    assert jb.retry_wait(http_error(503), 0, "GET") == 1 and jb.retry_wait(http_error(503), 0, "HEAD") == 1
    assert _rest_after_errors("POST", [503]) == (["POST"], True)
    assert _rest_after_errors("POST", [429]) == (["POST", "POST"], False)
    assert _rest_after_errors("PUT", [503]) == (["PUT"], True)
    assert _rest_after_errors("GET", [503]) == (["GET", "GET"], False)


def test_writes_go_through_rest_with_a_token_and_through_acli_without_one():
    rest_calls, acli_calls = [], []
    answers = {
        ("GET", "/rest/api/3/issue/A-1/transitions"): {"transitions": [{"id": "5", "to": {"name": "Triage"}}]},
        ("POST", "/rest/api/3/issue/A-1/transitions"): {},
        ("PUT", "/rest/api/3/issue/A-1/assignee"): {},
        ("PUT", "/rest/api/3/issue/A-1"): {},
        ("POST", "/rest/api/3/issue/A-1/comment"): {},
        ("GET", "/rest/api/3/myself"): {"accountId": "me-1"},
    }
    acli = lambda *a: acli_calls.append(a) or ""  # noqa: E731
    me = "me@example.com"
    with (
        mock.patch.object(jb, "api_token", lambda email: "token"),
        mock.patch.object(jb, "rest", fake_rest(answers, rest_calls)),
        mock.patch.object(jb, "acli", acli),
        mock.patch.object(jb, "_account", []),
    ):
        jb.transition_ticket(me, "A-1", "triage")
        for who in (None, "@me", "default", "acc-7"):
            jb.assign_ticket(me, "A-1", who)
        jb.edit_ticket(me, "A-1", {"fields": {"summary": "New"}}, "--summary", "New")
        jb.edit_ticket(me, "A-1", {"update": {"labels": [{"add": "x"}]}}, "--labels", "x")
        jb.comment_ticket(me, "A-1", "Hello\nthere")
        try:
            jb.transition_ticket(me, "A-1", "Done")
            raise AssertionError("a status the workflow does not offer must fail")
        except RuntimeError as e:
            assert "does not allow A-1 → Done" in str(e)
        assert not acli_calls
    bodies = [body for method, path, body in rest_calls if method in ("POST", "PUT")]
    assert bodies == [
        {"transition": {"id": "5"}},
        {"accountId": None},
        {"accountId": "me-1"},
        {"accountId": "-1"},
        {"accountId": "acc-7"},
        {"fields": {"summary": "New"}},
        {"update": {"labels": [{"add": "x"}]}},
        {"body": {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Hello\nthere"}]}]}},
    ]
    with mock.patch.object(jb, "rest", no_jira), mock.patch.object(jb, "acli", acli):
        jb.transition_ticket(me, "A-1", "Triage")
        jb.assign_ticket(me, "A-1", None)
        jb.assign_ticket(me, "A-1", "@me")
        jb.edit_ticket(me, "A-1", {"fields": {}}, "--summary", "New")
        jb.comment_ticket(me, "A-1", "Hello")
    assert [call[2:] for call in acli_calls] == [
        ("transition", "--key", "A-1", "--status", "Triage", "--yes"),
        ("assign", "--key", "A-1", "--remove-assignee", "--yes"),
        ("assign", "--key", "A-1", "--assignee", "@me", "--yes"),
        ("edit", "--key", "A-1", "--summary", "New", "--yes"),
        ("comment", "create", "--key", "A-1", "--body", "Hello"),
    ]
    acli_calls.clear()
    with (
        mock.patch.object(jb, "api_token", lambda email: "token"),
        mock.patch.object(jb, "rest", fake_rest(answers)),
        mock.patch.object(jb, "acli", acli),
    ):
        jb.assign_ticket(me, "A-1", "someone@example.com")  # REST takes an account ID, so an email goes to acli
    assert acli_calls[0][2:] == ("assign", "--key", "A-1", "--assignee", "someone@example.com", "--yes")


def test_a_missing_tool_is_an_error_message_not_a_crash():
    try:
        jb.run_tool("/no/such/tool-here", "x")
        raise AssertionError("no error")
    except RuntimeError as e:
        assert "cannot run tool-here" in str(e) and "installed" in str(e)
    with tempfile.TemporaryDirectory() as d:
        tool = os.path.join(d, "rex")
        open(tool, "w").write("#!/bin/sh\n")
        os.chmod(tool, 0o755)
        with mock.patch.dict(os.environ, {"REX_BIN_DIR": d}), mock.patch.object(jb.shutil, "which", lambda name: None):
            assert jb.rex_binary() == tool
        with mock.patch.dict(os.environ, {"REX_BIN_DIR": ""}), mock.patch.object(jb.shutil, "which", lambda name: None):
            assert jb.rex_binary() == "rex"


def test_mine_matches_the_account_id_when_jira_hides_the_email():
    hidden = {"accountId": "a1", "displayName": "Me"}  # no emailAddress
    b = board([card("A-1", "In Dev", hidden), card("A-2", "In Dev", OTHER)])
    b.facets = {"assignee": ["me"]}
    assert [c["key"] for c in b.columns()[1][2]] == []  # the email alone cannot find the user
    b.account_id = "a1"
    assert [c["key"] for c in b.columns()[1][2]] == ["A-1"] and b.identity() == {"a1", "me@example.com"}
    entries = jb.assignee_entries("me@example.com", {"a1": hidden, "a2": OTHER}, {}, "a1")
    assert entries[2]["value"] == "@me" and entries[2]["person"] is hidden and [e["value"] for e in entries[3:]] == ["a2"]


def test_the_account_id_comes_from_the_api_or_else_from_an_own_ticket():
    with (
        mock.patch.object(jb, "_account", []),
        mock.patch.object(jb, "rest", fake_rest({("GET", "/rest/api/3/myself"): {"accountId": "a9"}})),
    ):
        assert jb.my_account("me@example.com") == "a9" and jb.my_account("x") == "a9"  # found once
    issues = [{"key": "A-1", "fields": {"assignee": {"accountId": "a7"}}}]
    with mock.patch.object(jb, "_account", []), mock.patch.object(jb, "acli", lambda *a: json.dumps(issues)):
        assert jb.my_account("me@example.com") == "a7"
    with mock.patch.object(jb, "_account", []):
        assert jb.my_account("me@example.com") == ""  # neither works: no ID, and nothing fails


def test_a_tool_that_hangs_or_asks_a_question_fails_instead_of_blocking():
    seen = {}

    def hangs(cmd, **kwargs):
        seen.update(kwargs)
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    with mock.patch.object(jb.subprocess, "run", hangs):
        try:
            jb.run_tool("acli", "jira", "workitem", "search")
            raise AssertionError("a hung tool must fail")
        except RuntimeError as e:
            assert "did not answer" in str(e)
    assert seen["stdin"] is subprocess.DEVNULL and seen["timeout"] == jb.TOOL_TIMEOUT


def test_the_board_list_the_filters_and_my_tickets_come_from_rest_without_acli():
    boards = {
        "values": [{"id": 7, "name": "Seven", "type": "kanban", "location": {"displayName": "Abc (ABC)", "projectKey": "ABC"}}],
        "isLast": False,
    }
    more = {"values": [{"id": 8, "name": "Eight", "type": "scrum"}], "isLast": True}  # a board without a project has no location
    pages = iter([boards, more])
    calls = []

    def rest(email, method, path, body=None):
        calls.append(path)
        if path.startswith("/rest/agile/1.0/board"):
            return json.dumps(next(pages))
        if path == "/rest/api/3/filter/my":
            return json.dumps([{"id": "5", "name": "Mine", "jql": "assignee = me"}, {"id": "6", "name": "No query"}])
        if path == "/rest/api/3/filter/favourite":
            return json.dumps([{"id": "5", "name": "Mine", "jql": "assignee = me"}])
        return json.dumps({"issues": [{"key": "AB-1", "fields": {"summary": "Fix it", "status": {"name": "In Dev"}}}]})

    with isolated(_email=["me@example.com"], rest=rest), mock.patch.dict(os.environ, {"JIRA_BOARD_AUTH": "token"}):
        assert jb.load_boards() == [
            {"id": 7, "name": "Seven", "type": "kanban", "location": "Abc (ABC)"},  # the text that acli gives
            {"id": 8, "name": "Eight", "type": "scrum", "location": ""},
        ]
        assert "startAt=0" in calls[0] and "startAt=1" in calls[1]
        assert jb.load_filters() == [{"id": "5", "name": "Mine", "jql": "assignee = me"}]
        assert jb.my_tickets() == [{"key": "AB-1", "summary": "Fix it", "status": "In Dev"}]
        assert "assignee%20%3D%20currentUser" in calls[-1]


def test_link_types_descriptions_projects_and_the_project_list_come_from_rest_without_acli():
    doc = {"type": "doc", "version": 1, "content": []}
    answers = {
        ("GET", "/rest/api/3/issueLinkType"): {
            "issueLinkTypes": [{"name": "Blocks", "inward": "is blocked by", "outward": "blocks"}, {"name": "Relates"}]
        },
        ("GET", "/rest/api/3/issue/AB-1"): {"fields": {"description": doc}},
        ("GET", "/rest/api/3/issue/AB-2"): {"fields": {"description": None}},
        ("GET", "/rest/api/3/project/AB"): {"key": "AB", "issueTypes": [{"name": "Task"}, {"name": "Sub-task", "subtask": True}]},
        ("GET", "/rest/api/3/project/search"): {"values": [{"key": "AB"}, {"key": "OPS"}], "isLast": True},
    }
    calls = []
    with (
        isolated(_email=["me@example.com"], rest=fake_rest(answers, calls), PROJECT_KEYS=frozenset()),
        mock.patch.dict(os.environ, {"JIRA_BOARD_AUTH": "token"}),
    ):
        assert jb.load_link_types() == [
            {"name": "Blocks", "inward": "is blocked by", "outward": "blocks"},
            {"name": "Relates", "inward": "", "outward": ""},
        ]
        assert jb.load_description("AB-1") == doc and jb.load_description("AB-2") is None
        assert jb.ticket_types(jb.load_project("AB"), "Task") == ["Task"]
        assert jb.ticket_types(jb.load_project("AB"), "Task", subtasks=True) == ["Sub-task"]
        jb.load_project_keys(now=1000.0)
        assert {"AB", "OPS"} == jb.PROJECT_KEYS
        assert ("GET", "/rest/api/3/issue/AB-1?fields=description", None) in calls


def test_a_link_and_a_description_are_written_through_rest_without_acli_and_through_acli_with_it():
    calls, ran = [], []
    answers = {("POST", "/rest/api/3/issueLink"): {}, ("PUT", "/rest/api/3/issue/AB-1"): {}}
    text = "First line\nsecond line\n\nNext paragraph"
    with isolated(_email=["me@example.com"], rest=fake_rest(answers, calls)):
        with mock.patch.dict(os.environ, {"JIRA_BOARD_AUTH": "token"}):
            jb.link_tickets("AB-1", "AB-2", "Blocks")
            jb.save_description("AB-1", jb.text_doc(text))
            jb.save_description("AB-1", None)
        assert calls[0] == (
            "POST",
            "/rest/api/3/issueLink",
            {"type": {"name": "Blocks"}, "outwardIssue": {"key": "AB-1"}, "inwardIssue": {"key": "AB-2"}},
        )
        assert calls[1][2] == {"fields": {"description": jb.text_doc(text)}} and calls[2][2] == {"fields": {"description": None}}
        written = []

        def fake_acli(*args: str) -> str:
            ran.append(args)
            if "--description-file" in args:
                with open(args[args.index("--description-file") + 1]) as f:
                    written.append(json.load(f))
            return ""

        with mock.patch.object(jb, "acli", fake_acli):
            jb.link_tickets("AB-1", "AB-2", "Blocks")
            jb.save_description("AB-1", jb.text_doc(text))
            jb.save_description("AB-1", None)
        assert ran[0][:3] == ("jira", "workitem", "link") and ran[1][:3] == ("jira", "workitem", "edit") and len(calls) == 3
        assert written == [jb.text_doc(text), {"type": "doc", "version": 1, "content": []}]


def test_the_links_of_a_ticket_read_as_jira_words_them_and_a_link_is_removed_through_rest_or_acli():
    links = [
        {
            "id": "10",
            "type": {"inward": "is blocked by", "outward": "blocks"},
            "inwardIssue": {"key": "AB-2", "fields": {"summary": "Two"}},
        },
        {
            "id": "11",
            "type": {"inward": "is cloned by", "outward": "clones"},
            "outwardIssue": {"key": "AB-3", "fields": {"summary": "Three"}},
        },
    ]
    rows = jb.link_rows(links)
    assert [(r["id"], r["verb"], r["key"], r["summary"]) for r in rows] == [
        ("10", "is blocked by", "AB-2", "Two"),
        ("11", "clones", "AB-3", "Three"),
    ]
    assert jb.link_rows([]) == []
    calls, ran = [], []
    answers = {("GET", "/rest/api/3/issue/AB-1"): {"fields": {"issuelinks": links}}, ("DELETE", "/rest/api/3/issueLink/10"): {}}
    with (
        isolated(_email=["me@example.com"], rest=fake_rest(answers, calls), has_token=lambda email: True),
        mock.patch.dict(os.environ, {"JIRA_BOARD_AUTH": "token"}),
    ):
        assert [r["id"] for r in jb.load_issue_links("AB-1")] == ["10", "11"]
        jb.delete_link("10")
        assert calls[-1] == ("DELETE", "/rest/api/3/issueLink/10", None)
    listed = {"issueLinks": [{"id": "60531", "outwardIssueKey": "AB-9", "typeName": "Blocks"}]}
    with isolated(_email=["me@example.com"], has_token=lambda email: False, acli=lambda *a: ran.append(a) or json.dumps(listed)):
        assert jb.load_issue_links("AB-1") == [{"id": "60531", "verb": "Blocks", "key": "AB-9", "summary": "", "status": None}]
        jb.delete_link("60531")
    assert ran[-1] == ("jira", "workitem", "link", "delete", "--id", "60531", "--yes")


def test_a_description_written_as_a_document_reads_back_as_the_same_text():
    text = "First line\nsecond line\n\nMiddle\n\nLast"
    doc = jb.text_doc(text)
    assert [c["type"] for c in doc["content"]] == ["paragraph"] * 3
    assert "\n".join(jb.plain(line) for line in jb.adf_lines(doc, 10**6)) == text
    assert jb.text_doc("") is None and jb.text_doc("\n\n  \n") is None


def test_a_ticket_is_created_through_rest_without_acli_and_through_acli_with_it():
    draft = {
        "description": "Why",
        "assignee": ("a2", "Other"),
        "priority": None,
        "labels": ["x", "y"],
        "parent": "AB-1",
        "sprint": None,
        "status": None,
    }
    calls, ran = [], []
    answers = {("POST", "/rest/api/3/issue"): {"id": "10", "key": "AB-9"}, ("GET", "/rest/api/3/myself"): {"accountId": "a1"}}
    with isolated(_email=["me@example.com"], _account=[], rest=fake_rest(answers, calls)):
        with mock.patch.dict(os.environ, {"JIRA_BOARD_AUTH": "token"}):
            assert jb.create_ticket("AB", "Task", "Fix it", draft) == "AB-9"
            fields = calls[0][2]["fields"]
            assert fields == {
                "project": {"key": "AB"},
                "issuetype": {"name": "Task"},
                "summary": "Fix it",
                "description": jb.text_doc("Why"),
                "assignee": {"accountId": "a2"},
                "labels": ["x", "y"],
                "parent": {"key": "AB-1"},
            }
            mine = {**draft, "assignee": ("@me", "Me"), "description": "", "labels": [], "parent": None}
            jb.create_ticket("AB", "Task", "Mine", mine)
            assert calls[-1][2]["fields"]["assignee"] == {"accountId": "a1"}
            auto = {**mine, "assignee": ("default", "Automatic")}
            jb.create_ticket("AB", "Task", "Auto", auto)
            assert "assignee" not in calls[-1][2]["fields"]
            before = len(calls)
            try:
                jb.create_ticket("AB", "Task", "Mail", {**mine, "assignee": ("other@example.com", "other@example.com")})
                raise AssertionError("an email address needs acli")
            except RuntimeError as e:
                assert "choose the person from the list" in str(e) and len(calls) == before  # nothing was created
        with mock.patch.object(jb, "acli", lambda *a: ran.append(a) or json.dumps({"key": "AB-10"})):
            assert jb.create_ticket("AB", "Task", "Fix it", draft) == "AB-10" and ran[0][:3] == ("jira", "workitem", "create")


def test_a_write_with_both_ways_goes_through_rest_when_a_token_is_stored_even_with_acli():
    rests, ran = [], []
    answers = {("POST", "/rest/api/3/issueLink"): {}, ("PUT", "/rest/api/3/issue/AB-1"): {}, ("POST", "/rest/api/3/issue"): {"key": "AB-9"}}
    draft = {"description": "", "assignee": None, "priority": None, "labels": [], "parent": None, "sprint": None, "status": None}
    with (
        isolated(_email=["me@example.com"], rest=fake_rest(answers, rests)),
        mock.patch.object(jb, "acli", lambda *a: ran.append(a) or json.dumps({"key": "AB-10"})),
    ):
        with mock.patch.object(jb, "has_token", lambda email: True):  # acli is installed too, as in the tests everywhere
            assert jb.uses_acli() and jb.write_via_rest()
            jb.link_tickets("AB-1", "AB-2", "Blocks")
            jb.save_description("AB-1", jb.text_doc("text"))
            assert jb.create_ticket("AB", "Task", "Fix it", draft) == "AB-9"
            assert [r[:2] for r in rests] == [
                ("POST", "/rest/api/3/issueLink"),
                ("PUT", "/rest/api/3/issue/AB-1"),
                ("POST", "/rest/api/3/issue"),
            ]
            assert ran == []
        with mock.patch.object(jb, "has_token", lambda email: False):
            assert not jb.write_via_rest()
            jb.link_tickets("AB-1", "AB-2", "Blocks")
            assert jb.create_ticket("AB", "Task", "Fix it", draft) == "AB-10"
            assert [a[2] for a in ran] == ["link", "create"] and len(rests) == 3


def test_a_read_falls_back_to_rest_when_acli_fails_and_there_is_a_token_but_not_without_one():
    answer = {"values": [{"id": 7, "name": "Seven", "type": "kanban"}], "isLast": True}
    rest = lambda email, method, path, body=None: json.dumps(answer)  # noqa: E731
    with isolated(_email=["me@example.com"], rest=rest):
        with mock.patch.object(jb, "has_token", lambda email: True):
            assert jb.load_boards()[0]["name"] == "Seven"  # acli is no_jira here: it fails
        with mock.patch.object(jb, "has_token", lambda email: False):
            try:
                jb.load_boards()
                raise AssertionError("without a token the acli error stands")
            except RuntimeError as e:
                assert "tests never call Jira" in str(e)


def test_my_tickets_lists_the_users_open_tickets():
    issues = [{"key": "AB-1", "fields": {"summary": "Fix it", "status": {"name": "In Dev"}}}]
    seen = []
    with mock.patch.object(jb, "acli", lambda *a: seen.append(a) or json.dumps(issues)):
        assert jb.my_tickets() == [{"key": "AB-1", "summary": "Fix it", "status": "In Dev"}]
    assert "assignee = currentUser()" in seen[0][seen[0].index("--jql") + 1]


def send(method="GET", url="https://acme.example/x"):
    return jb.send_http(urllib.request.Request(url, method=method, data=b"{}" if method != "GET" else None), 15)


def test_reads_use_one_connection_and_a_read_on_a_closed_one_is_sent_again():
    connection, made = fake_connections([(200, {}, b"a"), (200, {}, b"b"), http.client.RemoteDisconnected("closed"), (200, {}, b"c")])
    with mock.patch.object(http.client, "HTTPSConnection", connection), mock.patch.object(urllib.request, "getproxies", dict):
        assert send() == b"a" and send() == b"b"
        assert len(made) == 1  # the second call saved the handshake
        assert send() == b"c"  # Jira had closed the kept connection: the read goes again on a new one
    assert len(made) == 2 and made[0].closed and len(made[0].sent) == 3 and len(made[1].sent) == 1


def test_a_write_is_never_sent_twice_and_uses_only_a_fresh_connection():
    connection, made = fake_connections([(200, {}, b"a"), (204, {}, b""), (200, {}, b"b"), http.client.RemoteDisconnected("closed")])
    with mock.patch.object(http.client, "HTTPSConnection", connection), mock.patch.object(urllib.request, "getproxies", dict):
        send()
        assert send("PUT") == b"" and len(made) == 1  # a write right after a read uses its connection
        send()
        host, used, kept = jb._idle[0]
        jb._idle[0] = (host, used - jb.WRITE_REUSE - 1, kept)
        try:
            send("POST")  # the kept connection is too old for a write: a new one, which fails
            raise AssertionError("the write must fail, not go again")
        except urllib.error.URLError:
            pass
    assert len(made) == 2 and len(made[1].sent) == 1


def test_http_errors_and_a_closing_answer_come_as_urlopen_gives_them():
    connection, made = fake_connections([(429, {"Retry-After": "3", "Connection": "close"}, b"slow down")])
    with mock.patch.object(http.client, "HTTPSConnection", connection), mock.patch.object(urllib.request, "getproxies", dict):
        try:
            send()
            raise AssertionError("expected an HTTPError")
        except urllib.error.HTTPError as e:
            assert e.code == 429 and jb.retry_wait(e, 0) == 3.0 and e.read() == b"slow down"
    assert made[0].closed and not jb._idle


def test_with_a_proxy_the_call_goes_through_urlopen():
    answer = mock.MagicMock()
    answer.__enter__.return_value.read.return_value = b"proxied"
    with (
        mock.patch.object(urllib.request, "getproxies", lambda: {"https": "http://proxy:8080"}),
        mock.patch.object(urllib.request, "urlopen", lambda req, timeout: answer),
        mock.patch.object(http.client, "HTTPSConnection", no_jira),
    ):
        assert send() == b"proxied"


def test_a_read_that_dies_on_the_urlopen_path_comes_as_a_runtime_error_from_rest():
    for error in (TimeoutError("timed out"), http.client.IncompleteRead(b"par"), ConnectionResetError("reset")):
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.side_effect = error
        with (
            mock.patch.object(urllib.request, "getproxies", lambda: {"https": "http://proxy:8080"}),
            mock.patch.object(urllib.request, "urlopen", lambda req, timeout, answer=answer: answer),
            mock.patch.object(jb, "api_token", lambda email: "token"),
            mock.patch.object(jb, "site", lambda: "https://acme.example"),
        ):
            try:
                send()
                raise AssertionError("expected a URLError")
            except urllib.error.URLError:
                pass
            try:
                REAL_REST("me@example.com", "GET", "/rest/api/3/myself")
                raise AssertionError("expected a RuntimeError")
            except RuntimeError as e:
                assert str(e), type(error)


def test_a_redirected_read_that_dies_comes_as_a_runtime_error_from_rest():
    connection, _made = fake_connections([(302, {"Location": "https://other.example/y"}, b"")])
    answer = mock.MagicMock()
    answer.__enter__.return_value.read.side_effect = http.client.IncompleteRead(b"")
    with (
        mock.patch.object(http.client, "HTTPSConnection", connection),
        mock.patch.object(urllib.request, "getproxies", dict),
        mock.patch.object(urllib.request, "urlopen", lambda req, timeout: answer),
        mock.patch.object(jb, "api_token", lambda email: "token"),
        mock.patch.object(jb, "site", lambda: "https://acme.example"),
    ):
        try:
            REAL_REST("me@example.com", "GET", "/rest/api/3/myself")
            raise AssertionError("expected a RuntimeError")
        except RuntimeError:
            pass


def test_board_columns_are_kept_for_a_while():
    loads = []
    with mock.patch.object(jb, "board_columns", lambda email, board: loads.append(board) or ([("To Do", ["To Do"])], {})):
        jb.recent_board_columns("me@example.com", "7", now=1000.0)
        jb.recent_board_columns("me@example.com", "7", now=1000.0 + jb.COLUMNS_TTL - 1)
        assert loads == ["7"]
        jb.recent_board_columns("me@example.com", "7", now=1000.0 + jb.COLUMNS_TTL)
        jb.recent_board_columns("me@example.com", "8", now=1000.0)
        assert loads == ["7", "7", "8"]
        jb.forget_board_columns()  # a login to another site
        jb.recent_board_columns("me@example.com", "8", now=1000.0)
        assert loads == ["7", "7", "8", "8"]


if __name__ == "__main__":
    run(globals())
