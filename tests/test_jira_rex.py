"""Checks for the board logic that needs no Jira or terminal. Run: uv run --no-project python tests/test_jira_rex.py"""

import ast
import contextlib
import email.message
import http.client
import io
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import importlib
import pkgutil
import types

os.environ["JIRA_BOARD_CONFIG"] = os.path.join(tempfile.mkdtemp(prefix="jira-rex-tests-"), "config.toml")  # never the real one
import jira_rex


class Package:
    """The jira_rex modules as one namespace for the tests. `jb.X` reads X from the module that defines it. Setting or
    deleting `jb.X`, as mock.patch.object does, changes it in every module that has it: the one module that defines a
    name, or every module that imports a library such as curses. The modules use each other's names as module.name, so a
    replaced name takes effect everywhere."""

    def __init__(self):
        modules = [importlib.import_module(f"jira_rex.{m.name}") for m in pkgutil.iter_modules(jira_rex.__path__) if m.name != "__main__"]
        owners: dict[str, list] = {}
        for module in modules:
            for name, value in vars(module).items():
                if name.startswith("__") or (isinstance(value, types.ModuleType) and value.__name__.startswith("jira_rex.")):
                    continue
                owners.setdefault(name, []).append(module)
        object.__setattr__(self, "_owners", owners)
        clashes = {  # functions that two modules define differently: the package could not tell them apart or restore them
            name
            for name, found in owners.items()
            if len(found) > 1 and isinstance(getattr(found[0], name), types.FunctionType) and len({id(getattr(m, name)) for m in found}) > 1
        }
        object.__setattr__(self, "_clashes", clashes)

    def __getattr__(self, name):
        owners = self._owners.get(name)
        if not owners:
            raise AttributeError(name)
        if name in self._clashes:
            raise AttributeError(f"{name} is defined by more than one jira_rex module; give them different names")
        return getattr(owners[0], name)

    def __setattr__(self, name, value):
        if name not in self._owners or name in self._clashes:
            raise AttributeError(f"no jira_rex module has {name}, or more than one does")
        for module in self._owners[name]:
            setattr(module, name, value)

    def __delattr__(self, name):
        for module in self._owners.get(name, []):
            if name in vars(module):
                delattr(module, name)


jb = Package()


def no_jira(*args, **kwargs):
    raise RuntimeError("the tests never call Jira; replace this function in the test")


REAL_ACLI = jb.acli
REAL_REST = jb.rest  # for the test of rest() itself, which fakes the network below it
REAL_API_TOKEN = jb.api_token
jb.rest = jb.acli = jb.api_token = no_jira  # no test reads the real Keychain either
jb.installed = lambda tool: True  # every tool is there, whatever this machine has; a test of a missing one patches this
jb.open_page = lambda url: True  # no test opens a browser; a test that checks what opens patches this
importlib.import_module(
    "jira_rex.system"
).PLATFORM = "darwin"  # the tests are of macOS, wherever they run; a test of another platform patches this
jb.background = lambda work: work()  # background loads finish at once, so a test sees their result on the next frame
os.environ["XDG_CACHE_HOME"] = tempfile.mkdtemp(prefix="jira-rex-tests-")  # never the real cache, also outside isolated()
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="jira-rex-tests-config-")  # nor the real stored login


def card(key, status, assignee=None, category="indeterminate"):
    return {"key": key, "summary": key, "status": status, "category": category, "assignee": assignee, "type": "Task", "priority": None}


ME = {"accountId": "a1", "displayName": "Me", "emailAddress": "me@example.com"}
OTHER = {"accountId": "a2", "displayName": "Other", "emailAddress": "other@example.com"}
LAYOUT = [("Backlog", ["Backlog", "Triage"]), ("In Dev", ["In Dev"])]


def board(cards, layout=LAYOUT):
    b = jb.Board("me@example.com", layout)
    b.cards = cards
    return b


def test_parse_columns():
    assert jb.parse_columns("Backlog:Backlog,Triage|To Do|In Dev") == [
        ("Backlog", ["Backlog", "Triage"]),
        ("To Do", ["To Do"]),
        ("In Dev", ["In Dev"]),
    ]
    assert jb.parse_columns("") == []


def test_columns_group_statuses_hide_done_and_append_unknown():
    jb.DONE = ["Done"]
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
    jb.PROJECT = ""
    assert jb.jql() == ""
    jb.PROJECT = "ABC"
    assert jb.jql() == "project = ABC AND statusCategory != Done ORDER BY Rank ASC"
    os.environ["JIRA_BOARD_JQL"] = "project = X ORDER BY created"
    assert jb.jql() == "project = X ORDER BY created"
    os.environ["JIRA_BOARD_JQL"] = "project = X"
    assert jb.jql() == "project = X ORDER BY Rank ASC"
    del os.environ["JIRA_BOARD_JQL"]


@contextlib.contextmanager
def isolated(**patched):
    """A private cache directory, no column settings in the environment, and patched module attributes."""
    saved = {name: getattr(jb, name) for name in patched}
    active = dict(jb.ACTIVE)  # show_project and use_project change the settings of the project on show
    with tempfile.TemporaryDirectory() as directory:
        os.environ["XDG_CACHE_HOME"] = os.environ["XDG_CONFIG_HOME"] = directory
        for name in ("JIRA_BOARD_COLUMNS", "JIRA_BOARD_BOARD", "JIRA_BOARD_EMAIL", "JIRA_BOARD_AUTH"):
            os.environ.pop(name, None)
        jb.PROJECT = "ABC"
        for name, value in patched.items():
            setattr(jb, name, value)
        try:
            yield
        finally:
            for name, value in saved.items():
                setattr(jb, name, value)
            jb.use_project(active)


def refresh_result(cards):
    return {"cards": cards, "layout": None, "me": "me@example.com", "note": ""}


def test_cache_round_trip_and_bad_files():
    with isolated():
        b = board([card("A-1", "In Dev", ME)])
        b.fetched = 123.0
        b.save_cache()
        fresh = jb.Board()
        assert fresh.load_cache()
        assert (fresh.cards, fresh.me, fresh.fetched) == (b.cards, "me@example.com", 123.0)
        assert fresh.layout == [["Backlog", ["Backlog", "Triage"]], ["In Dev", ["In Dev"]]]
        Path(jb.cache_path()).write_text("not json")
        assert not jb.Board().load_cache()
        Path(jb.cache_path()).write_text('{"v": 0}')
        assert not jb.Board().load_cache()


def test_the_cache_is_per_query():
    with isolated():
        first = jb.cache_path()
        jb.PROJECT = "XYZ"
        assert jb.cache_path() != first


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
    with isolated(fetch_all=lambda *args: refresh_result([])):
        b = board([card("A-1", "In Dev")])
        b.snapshot = "[]"
        b.pending = ("ok", refresh_result([card("A-9", "In Dev")]))
        assert b.poll()
        assert [c["key"] for c in b.cards] == ["A-1"]
        b.worker.join()
        assert b.pending[0] == "ok"


def test_poll_reports_a_failed_refresh_and_keeps_the_cards():
    with isolated():
        b = board([card("A-1", "In Dev")])
        b.pending = ("err", "boom")
        assert b.poll()
        assert "boom" in b.msg and len(b.cards) == 1


class Screen:
    """Feeds read_mouse the bytes that follow an ESC."""

    def __init__(self, text):
        self.keys = [ord(ch) for ch in text]

    def timeout(self, ms):
        pass

    def getch(self):
        return self.keys.pop(0) if self.keys else -1


def test_read_mouse_parses_sgr_reports():
    assert jb.read_mouse(Screen("[<0;31;6M")) == ("press", 30, 5)
    assert jb.read_mouse(Screen("[<0;5;6m")) == ("release", 4, 5)
    assert jb.read_mouse(Screen("[<64;5;6M")) == ("up", 4, 5)
    assert jb.read_mouse(Screen("[<65;5;6M")) == ("down", 4, 5)
    assert jb.read_mouse(Screen("[<32;7;6M")) == ("drag", 6, 5)
    assert jb.read_mouse(Screen("[<35;7;6M")) == ("move", 6, 5)
    assert jb.read_mouse(Screen("")) is None


def test_read_mouse_tells_a_plain_esc_from_other_input():
    assert jb.read_mouse(Screen("[<2;5;6M")) == ("other", 4, 5)
    assert jb.read_mouse(Screen("x")) == ("other", 0, 0)
    assert jb.read_mouse(Screen("[<12")) == ("other", 0, 0)
    assert jb.read_mouse(Screen("[<a;b;cM")) == ("other", 0, 0)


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


def test_jql_can_include_recently_finished_issues():
    os.environ.pop("JIRA_BOARD_JQL", None)
    jb.PROJECT, jb.DONE_DAYS = "ABC", "7"
    try:
        assert jb.jql() == "project = ABC AND (statusCategory != Done OR resolved >= -7d) ORDER BY Rank ASC"
        os.environ["JIRA_BOARD_JQL"] = "project = X"
        assert jb.jql() == "project = X ORDER BY Rank ASC"
    finally:
        jb.DONE_DAYS = ""
        os.environ.pop("JIRA_BOARD_JQL", None)


def test_a_done_column_shows_finished_cards_and_the_status_list_has_no_duplicates():
    jb.DONE = ["Done"]
    layout = [("In Dev", ["In Dev"]), ("Done", ["Done"])]
    b = board([card("A-1", "In Dev"), card("A-2", "Done", category="done")], layout)
    assert [(title, len(items)) for title, _, items in b.columns()] == [("In Dev", 1), ("Done", 1)]
    assert b.order() == ["In Dev", "Done"]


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


def test_read_mouse_parses_horizontal_wheel_reports():
    assert jb.read_mouse(Screen("[<66;5;6M")) == ("left", 4, 5)
    assert jb.read_mouse(Screen("[<67;5;6M")) == ("right", 4, 5)


def test_scroll_marks_count_the_cards_out_of_view():
    assert jb.scroll_marks(0, 5, 5) == ""
    assert jb.scroll_marks(0, 3, 10) == "▼7"
    assert jb.scroll_marks(4, 10, 10) == "▲4"
    assert jb.scroll_marks(2, 6, 10) == "▲2 ▼4"
    assert jb.scroll_marks(0, 0, 0) == ""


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


PEOPLE = {
    "z": {"accountId": "z", "displayName": "Zed", "emailAddress": "zed@example.com"},
    "a": {"accountId": "a", "displayName": "amy", "emailAddress": "me@example.com"},
    "b": {"accountId": "b", "displayName": "Bob", "emailAddress": "bob@example.com"},
}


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


def test_fuzzy_score_accepts_subsequences_and_prefers_tight_matches():
    assert jb.fuzzy_score("zzz", "Zed") is None
    assert jb.fuzzy_score("ZD", "Zed zed@example.com") is not None
    assert jb.fuzzy_score("bob", "Bob bob@example.com") > jb.fuzzy_score("bob", "Barbara Obi bob@example.com")
    assert jb.fuzzy_score("a", "") is None


def test_fuzzy_filter_ranks_matches_and_keeps_order_without_a_query():
    entries = jb.assignee_entries("me@example.com", PEOPLE, {})
    assert jb.fuzzy_filter(entries, "") == entries
    assert [e["value"] for e in jb.fuzzy_filter(entries, "bob")] == ["b"]
    assert [e["value"] for e in jb.fuzzy_filter(entries, "unas")] == ["unassigned"]
    assert [e["value"] for e in jb.fuzzy_filter(entries, "zed@")] == ["z"]
    assert jb.fuzzy_filter(entries, "qqq") == []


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


@contextlib.contextmanager
def terminal_output():
    """Collects what the board writes to the terminal."""
    sent = []
    jb._uploaded.clear()
    with mock.patch.object(os, "write", side_effect=lambda fd, data: sent.append(data) or len(data)):
        yield sent


def test_kitty_upload_sends_an_image_once_in_chunks():
    with tempfile.TemporaryDirectory() as directory, terminal_output() as sent:
        png = Path(directory, "a.png")
        png.write_bytes(jb.PNG_MAGIC + bytes(range(256)) * 24)
        jb.kitty_upload(str(png))
        assert len(sent) > 1
        assert sent[0].startswith(b"\x1b_Ga=t,f=100,i=") and b",m=1;" in sent[0]
        assert b",m=0;" in sent[-1] and all(b"m=1" in chunk for chunk in sent[:-1])
        sent.clear()
        jb.kitty_upload(str(png))
        assert sent == []


def test_kitty_place_moves_the_cursor_without_leaving_it_there():
    with tempfile.TemporaryDirectory() as directory, terminal_output() as sent:
        png = Path(directory, "a.png")
        png.write_bytes(jb.PNG_MAGIC + b"x")
        jb.kitty_place(str(png), 3, 5)
        text = b"".join(sent)
        assert b"\x1b7\x1b[4;6H" in text and b"a=p," in text and b"c=2,r=1,C=1" in text and text.endswith(b"\x1b8")
        sent.clear()
        jb.kitty_place(str(Path(directory, "missing.png")), 0, 0)
        assert sent == []


def test_fetch_avatar_saves_a_png_and_ignores_people_without_one():
    with isolated(), tempfile.TemporaryDirectory() as directory:
        source = Path(directory, "face.png")
        source.write_bytes(jb.PNG_MAGIC + b"data")
        person = {"accountId": "a1", "avatarUrls": {"48x48": "https://avatar.example/face.png"}}
        real_run = subprocess.run

        def run(cmd, **kwargs):  # curl downloads over https only, so the test copies the file in its place
            if cmd[0] == "curl":
                Path(cmd[cmd.index("-o") + 1]).write_bytes(source.read_bytes())
                return subprocess.CompletedProcess(cmd, 0)
            return real_run(cmd, **kwargs)

        with mock.patch.object(jb.subprocess, "run", run):
            jb.fetch_avatar(person)
        assert Path(jb.avatar_file(person)).read_bytes() == source.read_bytes()
        assert not Path(jb.avatar_file(person) + ".tmp").exists()
        nobody = {"accountId": "a2"}
        jb.fetch_avatar(nobody)
        assert not Path(jb.avatar_file(nobody)).exists()
        assert jb.avatar_file(person) != jb.avatar_file(nobody)


def test_parse_projects_reads_json_settings_by_upper_case_name():
    assert jb.parse_projects("") == [{}]
    assert jb.parse_projects("not json") == [{}]
    assert jb.parse_projects("[]") == [{}]
    assert jb.parse_projects('[{"project": "WEB", "done_days": 7}, {"name": "Sales", "jql": "project = SAL"}]') == [
        {"PROJECT": "WEB", "DONE_DAYS": "7"},
        {"NAME": "Sales", "JQL": "project = SAL"},
    ]
    assert jb.project_name({"NAME": "Sales", "PROJECT": "SAL"}) == "Sales"
    assert jb.project_name({"PROJECT": "SAL"}) == "SAL"


def test_use_project_swaps_the_settings_that_the_variables_do_not_set():
    os.environ.pop("JIRA_BOARD_PROJECT", None)
    os.environ.pop("JIRA_BOARD_JQL", None)
    try:
        jb.use_project({"PROJECT": "WEB", "DONE_DAYS": "7", "REPO": "/code/web", "DEFAULT_TYPE": "Bug"})
        assert (jb.PROJECT, jb.DONE_DAYS, jb.REPO, jb.DEFAULT_TYPE) == ("WEB", "7", "/code/web", "Bug")
        assert jb.jql() == "project = WEB AND (statusCategory != Done OR resolved >= -7d) ORDER BY Rank ASC"
        jb.use_project({"PROJECT": "SAL", "JQL": "project = SAL AND sprint in openSprints()"})
        assert (jb.PROJECT, jb.DONE_DAYS, jb.DEFAULT_TYPE) == ("SAL", "", "Task")
        assert jb.jql() == "project = SAL AND sprint in openSprints() ORDER BY Rank ASC"
        assert jb.env("COLUMNS") == ""
        os.environ["JIRA_BOARD_COLUMNS"] = "A|B"
        assert jb.env("COLUMNS") == "A|B"
        jb.use_project({"COLUMNS": "C"})
        assert jb.env("COLUMNS") == "C"
    finally:
        os.environ.pop("JIRA_BOARD_COLUMNS", None)
        jb.use_project({})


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
            assert jb.CURRENT == 0 and jb.PROJECT == "WEB" and jb.last_project() == 0
            second = jb.show_project(boards, 1)
            assert jb.CURRENT == 1 and jb.PROJECT == "SAL" and second is not first and jb.last_project() == 1
            assert jb.show_project(boards, 0) is first and jb.PROJECT == "WEB"
            assert jb.project_tabs() == "WEB  ▸ "
            jb.show_project(boards, 1)
            assert jb.project_tabs() == "Sales  ▸ "
            for board in boards.values():
                board.worker.join()
        finally:
            jb.use_project({})
            jb.CURRENT = 0


BOARDS = [
    {"id": 102, "type": "simple", "name": "WEB board", "location": "Frontend (WEB)"},
    {"id": 104, "type": "scrum", "name": "SAL board", "location": "Sales (SAL)"},
    {"id": 101, "type": "kanban", "name": "API Kanban", "location": "Backend (API)"},
    {"id": 103, "type": "kanban", "name": "Team Kanban", "location": "Jane Doe"},
]


def test_board_entries_are_sorted_by_location_and_mark_the_open_ones():
    entries = jb.board_entries(BOARDS, {"104"})
    assert [e["value"] for e in entries] == ["101", "102", "103", "104"]
    assert entries[0] == {"value": "101", "name": "API Kanban", "email": "Backend (API)", "detail": "kanban · id 101"}
    assert entries[-1]["detail"] == "scrum · id 104  ✓ open"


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


def test_the_board_cache_round_trips_and_ignores_bad_files():
    with isolated():
        assert jb.read_boards_cache() == {}
        jb.write_boards_cache({"boards": BOARDS, "fetched": 5.0})
        assert jb.read_boards_cache() == {"boards": BOARDS, "fetched": 5.0, "v": jb.CACHE_VERSION}
        Path(jb.cache_dir(), "boards.json").write_text("not json")
        assert jb.read_boards_cache() == {}
        Path(jb.cache_dir(), "boards.json").write_text('{"v": 0, "boards": []}')
        assert jb.read_boards_cache() == {}


def test_refreshing_the_board_list_keeps_the_saved_settings():
    with isolated(load_boards=lambda: BOARDS[:2]):
        jb.write_boards_cache({"boards": [], "fetched": 1.0, "settings": {"104": {"fetched": 2.0, "settings": {"NAME": "SAL board"}}}})
        assert jb.refresh_boards() == BOARDS[:2]
        saved = jb.read_boards_cache()
        assert saved["boards"] == BOARDS[:2] and saved["fetched"] > 1.0
        assert saved["settings"]["104"]["settings"] == {"NAME": "SAL board"}


def test_board_settings_are_fetched_once_a_day():
    calls = []
    with isolated(board_settings=lambda email, board_id: calls.append(board_id) or {"NAME": f"board {board_id}", "BOARD": str(board_id)}):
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


def test_clear_cache_removes_only_the_boards_own_files():
    with isolated(), tempfile.TemporaryDirectory() as other:
        base = Path(os.environ["XDG_CACHE_HOME"])
        (base / "uv").mkdir()
        (base / "uv" / "keep.txt").write_text("not ours")
        (base / "jira-rex" / "avatars").mkdir(parents=True)
        for name in ("a.json", "boards.json", "last-project", "avatars/1.png"):
            (base / "jira-rex" / name).write_text("x")
        marker = jb.clear_marker()
        assert jb.clear_cache() == 4
        assert [p.name for p in (base / "jira-rex").iterdir()] == ["cleared"]
        assert (base / "uv" / "keep.txt").read_text() == "not ours"
        assert jb.clear_marker() != marker
        marker = jb.clear_marker()
        assert jb.clear_cache() == 0
        assert jb.clear_marker() != marker
        elsewhere = Path(other, "something-else")
        elsewhere.mkdir()
        (elsewhere / "file").write_text("x")
        real = jb.cache_dir
        jb.cache_dir = lambda: str(elsewhere)
        try:
            assert jb.clear_cache() == 0 and (elsewhere / "file").exists()
        finally:
            jb.cache_dir = real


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
            assert configured == jb.PROJECTS and jb.CURRENT == 0 and jb.PROJECT == "WEB"
            assert list(boards) == [0] and boards[0] is fresh and all(fresh is not board for board in old)
            assert fresh.assignable is None and fresh.cards == []
            jb.show_project(boards, 1)
            assert jb.forget(boards, configured) is boards[1] and list(boards) == [1] and jb.CURRENT == 1
            for board in boards.values():
                board.worker.join()
        finally:
            jb.use_project({})
            jb.CURRENT = 0


def test_the_clear_cache_command_reports_what_it_removed():
    with tempfile.TemporaryDirectory() as base:
        Path(base, "jira-rex").mkdir()
        Path(base, "jira-rex", "a.json").write_text("x")
        script = Path(__file__).resolve().parent.parent / "jira_rex" / "__main__.py"
        env = {**os.environ, "XDG_CACHE_HOME": base}
        run = lambda: subprocess.run([sys.executable, str(script), "clear-cache"], env=env, capture_output=True, text=True)  # noqa: E731
        assert run().stdout.strip() == "Cleared 1 saved file"
        assert run().stdout.strip() == "Nothing was saved"


class Waiting:
    """Stands in for a running fetch thread."""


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
            jb.PROJECT = ""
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


def test_the_backlog_of_a_board_has_its_own_cache_and_ignores_the_board_columns():
    with isolated():
        jb.use_project({"PROJECT": "ABC", "JQL": "project = ABC", "BOARD": "9"})
        try:
            main, backlog = jb.Board(), jb.Board(backlog=True)
            assert backlog.backlog_id == "9" and backlog.board_id == "" and main.board_id == "9"
            assert backlog.cache_file != main.cache_file
            jb.use_project({"PROJECT": "ABC", "JQL": "project = ABC", "BOARD": "9", "BACKLOG_JQL": "labels = later"})
            assert jb.Board(backlog=True).backlog_id == ""
        finally:
            jb.use_project({})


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


def test_a_single_project_shows_no_tabs():
    with isolated(PROJECTS=[{}]):
        assert jb.project_tabs() == ""


def test_hit_testing_prefers_the_card_over_its_column():
    b = board([])
    b.hits = [(0, 20, 2, 30, 0, None), (0, 20, 4, 9, 0, 0)]
    assert b.at(5, 5) == (0, 0)
    assert b.at(5, 20) == (0, None)
    assert b.at(25, 5) is None


def screen(keys=()):
    s = mock.MagicMock()
    s.getmaxyx.return_value = (40, 100)
    s.get_wch.side_effect = list(keys)
    return s


def test_pick_person_returns_none_on_enter_when_nothing_matches():
    entries = [{"value": "1", "name": "Alpha board"}]
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "KITTY", False):
        assert jb.pick_person(screen(["z", "z", "\n"]), "Boards", entries, allow_text=False) is None
        assert jb.pick_person(screen(["\n"]), "Boards", [], allow_text=False) is None


def test_draw_list_leaves_the_cards_unchanged():
    jb.ICONS = "nerd"
    items = [card("A-1", "Triage"), {**card("A-2", "Triage"), "group": "Sprint 1 (active)"}]
    before = json.dumps(items)
    b = board(items, layout=None)
    with mock.patch.object(jb, "curses", mock.MagicMock()):
        jb.draw_list(screen(), b, ["Backlog", ["Triage"], items], 40, 120)
    assert json.dumps(items) == before


def test_assignee_options_list_mine_unassigned_then_the_people_with_counts():
    b = board([card("A-1", "In Dev", OTHER), card("A-2", "In Dev", ME), card("A-3", "In Dev", OTHER), card("A-4", "In Dev")])
    # The user's own name is left out: "Mine" stands for them.
    assert jb.facet_options(b, "assignee") == [("Mine  (1)", "me"), ("Unassigned  (1)", "unassigned"), ("Other  (2)", "a2")]
    b.cards = b.cards[:3]
    assert jb.facet_options(b, "assignee") == [("Mine  (1)", "me"), ("Other  (2)", "a2")]  # no Unassigned without such cards
    b.me = ""
    assert ("Me  (1)", "a1") in jb.facet_options(b, "assignee")  # before the first refresh the board does not know the user


def test_start_agent_asks_for_instructions_only_for_a_new_session():
    calls, answers = [], []

    def fake_rex(*args):
        calls.append(args)
        if args[0] == "ls":
            return json.dumps({"sessions": [{"label": "a-1", "session_id": "s1"}]})
        if args[0] == "new":
            return json.dumps({"session_id": "s2"})
        return json.dumps({"clients": []})

    def fake_ask(s, title, initial=""):
        return answers.pop(0)

    with (
        isolated(),
        mock.patch.object(jb, "rex", fake_rex),
        mock.patch.object(jb, "ask", fake_ask),
        mock.patch.dict(os.environ, {"JIRA_BOARD_AGENT": "claude", "REX_BLOCK": "board-block"}),
    ):
        b = board([])
        jb.start_agent(None, b, card("A-1", "In Dev"))
        assert "already exists" in b.msg and not any(c[0] == "new" for c in calls)

        answers[:] = [None]
        jb.start_agent(None, b, card("A-2", "In Dev"))
        assert not any(c[0] == "new" for c in calls)

        answers[:] = ["add tests"]
        jb.start_agent(None, b, card("A-2", "In Dev"))
        new = next(c for c in calls if c[0] == "new")
        assert new[1] == "a-2" and new[new.index("--") + 1] == "claude" and new[-1].endswith("Additional instructions: add tests")
        assert "--window" in new and new[new.index("--window") + 1] == "Claude Code"


def test_outside_rex_the_agent_runs_in_the_boards_terminal_and_the_board_comes_back():
    runs = []

    def fake_run(argv, **kwargs):
        runs.append((argv, kwargs))
        if len(runs) > 1:
            raise FileNotFoundError("claude")
        return subprocess.CompletedProcess(argv, 0)

    def no_rex(*args):
        raise AssertionError("rex was called outside Rex")

    with (
        isolated(),
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb.os, "write", lambda *a: 0),
        mock.patch.object(jb.subprocess, "run", fake_run),
        mock.patch.object(jb, "ask", lambda s, title, initial="": "add tests"),
        mock.patch.object(jb, "rex", no_rex),
        mock.patch.dict(os.environ, {"JIRA_BOARD_AGENT": "claude", "REX_BLOCK": ""}),
    ):
        b = board([])
        jb.start_agent(mock.MagicMock(), b, card("A-1", "In Dev"))
        argv, kwargs = runs[0]
        assert argv[0] == "claude" and argv[-1].endswith("Additional instructions: add tests") and kwargs["cwd"] == jb.REPO
        assert b.msg == "Claude Code ended"
        jb.start_agent(mock.MagicMock(), b, card("A-1", "In Dev"))
        assert b.msg.startswith("Could not start Claude Code")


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


def test_the_config_file_sets_the_options_as_the_rex_plugin_does():
    path = os.path.join(tempfile.mkdtemp(prefix="jira-rex-tests-"), "config.toml")
    Path(path).write_text(
        'site = "https://acme.atlassian.net"\nlabels = true\nrefresh = 60\ndone = ["Done", "Closed"]\nrepo = "~/code"\n'
        'key = "cmd+j"  # for the Rex plugin only\n\n'
        '[[projects]]\nproject = "FLEX"\nboard = 67\ncolumns = [["Backlog", ["Backlog", "Triage"]], "To Do"]\n\n'
        '[[projects]]\nproject = "SF"\ndone = ["Shipped"]\n'
    )
    clean = {k: v for k, v in os.environ.items() if not k.startswith("JIRA_BOARD_")}
    with mock.patch.dict(os.environ, clean, clear=True):
        assert jb.read_config(path) == ""
        assert os.environ["JIRA_BOARD_SITE"] == "https://acme.atlassian.net" and os.environ["JIRA_BOARD_LABELS"] == "true"
        assert os.environ["JIRA_BOARD_REFRESH"] == "60" and "JIRA_BOARD_KEY" not in os.environ
        assert json.loads(os.environ["JIRA_BOARD_PROJECTS"]) == [
            {"PROJECT": "FLEX", "BOARD": "67", "COLUMNS": "Backlog:Backlog,Triage|To Do", "DONE": "Done,Closed", "REPO": "~/code"},
            {"PROJECT": "SF", "DONE": "Shipped", "REPO": "~/code"},
        ]
    with mock.patch.dict(os.environ, {**clean, "JIRA_BOARD_PROJECT": "X"}, clear=True):
        assert jb.read_config(path) == "" and "JIRA_BOARD_SITE" not in os.environ  # the Rex plugin's options win
    with mock.patch.dict(os.environ, clean, clear=True):
        assert jb.read_config(path + ".missing") == ""
        for text, error in [
            ('projet = "FLEX"\n', "unknown option projet"),
            ("project = [1]\n", "is not a text"),
            ('columns = [["A"]]\n', "not a status name"),
            ("project = \n", "has an error"),
        ]:
            Path(path).write_text(text)
            assert error in jb.read_config(path), text
        assert "JIRA_BOARD_PROJECT" not in os.environ  # a file with an error sets nothing


def test_the_agent_is_a_known_one_a_command_or_chosen_from_the_installed_ones():
    assert jb.agent_argv("gemini", "do it") == ["gemini", "-i", "do it"]
    assert jb.agent_argv("opencode", "do it") == ["opencode", "--prompt", "do it"]
    assert jb.agent_argv("claude --model opus", "do it") == ["claude", "--model", "opus", "do it"]  # the old claude option
    assert jb.agent_argv("my-agent --task {prompt} --fast", "do it") == ["my-agent", "--task", "do it", "--fast"]
    assert jb.agent_label("codex") == "Codex" and jb.agent_label("/opt/bin/my-agent --x") == "my-agent"
    with isolated():
        with mock.patch.dict(os.environ, {"JIRA_BOARD_AGENT": "claude --model opus"}):
            assert jb.agent_setting() == "claude --model opus"
        os.environ.pop("JIRA_BOARD_AGENT", None)
        b = board([])
        with mock.patch.object(jb.shutil, "which", lambda name: None):
            assert jb.choose_agent(None, b) is None and "No coding agent found" in b.msg
        with mock.patch.object(jb.shutil, "which", lambda name: "/bin/x" if name == "opencode" else None):
            assert jb.choose_agent(None, b) == "opencode"  # only one: no question
        shown = []
        both = lambda name: "/bin/x" if name in ("claude", "opencode") else None  # noqa: E731
        with mock.patch.object(jb.shutil, "which", both), mock.patch.object(jb, "pick", lambda s, t, o: shown.append(o) or "opencode"):
            assert jb.choose_agent(None, b) == "opencode" and [v for _, v in shown[0]] == ["claude", "opencode"]
            assert jb.choose_agent(None, b) == "opencode"
        assert shown[1][0] == ("OpenCode  (last used)", "opencode")  # the last one used comes first


def test_with_agent_layout_tab_the_agent_opens_in_a_tab_and_the_board_steps_aside():
    calls = []

    def fake_rex(*args):
        calls.append(args)
        if args[:2] == ("block", "ls"):
            if args[2:4] != ("-s", "board-block"):
                raise RuntimeError("Error: rex block ls --json requires one session. Pass -s SESSION")  # as Rex answers
            return json.dumps({"blocks": [{"block_id": "blk-a1", "label": "a-1"}]})
        return ""

    env = {"JIRA_BOARD_AGENT": "claude", "JIRA_BOARD_AGENT_LAYOUT": "tab", "REX_BLOCK": "board-block"}
    with (
        isolated(),
        mock.patch.object(jb, "rex", fake_rex),
        mock.patch.object(jb, "ask", lambda *a, **k: ""),
        mock.patch.dict(os.environ, env),
    ):
        b = board([])
        jb.start_agent(None, b, card("A-2", "In Dev"))
        run = next(c for c in calls if c[0] == "run")
        assert run[:3] == ("run", "--label", "a-2") and ("do", "jira_hide") in calls
        calls.clear()
        jb.start_agent(None, b, card("A-1", "In Dev"))  # its tab exists: focus it
        assert ("focus", "blk-a1") in calls and not any(c[0] == "run" for c in calls)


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
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "read_mouse", lambda s: None):
        jb.search_board(screen(["l", "o", "x", "\x7f", "\n"]), b)
        assert b.search == "lo" and b.msg == ""
        jb.search_board(screen(["z", "\x1b"]), b)
        assert b.search == "lo"


DOC = {
    "type": "doc",
    "content": [
        {"type": "heading", "content": [{"type": "text", "text": "Goal"}]},
        {
            "type": "paragraph",
            "content": [
                {"type": "text", "text": "Ask "},
                {"type": "mention", "attrs": {"text": "@Jane"}},
                {"type": "text", "text": " about "},
                {"type": "text", "text": "the API", "marks": [{"type": "strong"}, {"type": "code"}]},
                {"type": "hardBreak"},
                {"type": "text", "text": "today"},
                {"type": "status", "attrs": {"text": "in review", "color": "blue"}},
            ],
        },
        {
            "type": "bulletList",
            "content": [
                {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "one"}]}]},
                {
                    "type": "listItem",
                    "content": [
                        {"type": "paragraph", "content": [{"type": "text", "text": "two"}]},
                        {"type": "paragraph", "content": [{"type": "text", "text": "more"}]},
                    ],
                },
            ],
        },
        {"type": "codeBlock", "content": [{"type": "text", "text": "a = 1\nb = 2"}]},
        {
            "type": "panel",
            "attrs": {"panelType": "warning"},
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Careful"}]}],
        },
        {"type": "mediaSingle", "content": [{"type": "media", "attrs": {"id": "x"}}]},
    ],
}
NB = jb.NBSP


def texts(lines):
    return [jb.plain(line) for line in lines]


def styles_of(lines, text):
    return {style for line in lines for t, style in line if t == text}


def test_wrap_spans_keeps_styles_and_width():
    lines = jb.wrap_spans([("make the ", ""), ("login page", "bold"), (" work again", "")], 12)
    assert texts(lines) == ["make the", "login page", "work again"]
    assert styles_of(lines, "login") == {"bold"} and styles_of(lines, "work") == {""}
    assert texts(jb.wrap_spans([("ab", "bold"), ("cd", "")], 10)) == ["abcd"]
    glued = jb.wrap_spans([("see (", ""), ("uq_state", "code"), (") now", "")], 12)
    assert texts(glued) == ["see", "(uq_state)", "now"] and styles_of(glued, "uq_state") == {"code"}
    assert texts(jb.wrap_spans([("a  b", "")], 10)) == ["a  b"]
    assert texts(jb.wrap_spans([("abcdefghij", "")], 4)) == ["abcd", "efgh", "ij"]
    assert texts(jb.wrap_spans([("one\ntwo", "")], 20)) == ["one", "two"]
    assert texts(jb.wrap_spans([("aa bb cc", "")], 6, [("> ", "dim")], [("  ", "")])) == ["> aa", "  bb", "  cc"]
    assert all(len(jb.plain(line)) <= 30 for line in jb.wrap_spans([("word " * 40, "")], 30))


def test_adf_lines_keep_the_structure_and_the_look():
    lines = jb.adf_lines(DOC, 60)
    assert texts(lines) == [
        "Goal",
        "",
        "Ask @Jane about the API",
        f"today{NB}IN{NB}REVIEW{NB}",
        "",
        "• one",
        "• two",
        "  more",
        "",
        "  a = 1",
        "  b = 2",
        "",
        "▌ Careful",
        "",
        "[attachment]",
    ]
    assert styles_of(lines, "Goal") == {"heading"} and styles_of(lines, "@Jane") == {"mention"}
    assert styles_of(lines, "API") == {"bold code"} and styles_of(lines, f"{NB}IN{NB}REVIEW{NB}") == {"lozenge blue"}
    assert styles_of(lines, "▌ ") == {"yellow"} and styles_of(lines, "a = 1") == {"code"}
    assert texts(jb.adf_lines("plain text", 60)) == ["plain text"] and jb.adf_lines(None, 60) == []
    ordered = {"type": "orderedList", "attrs": {"order": 3}, "content": [{"type": "listItem", "content": [{"type": "text", "text": "x"}]}]}
    assert texts(jb.adf_lines(ordered, 60)) == ["3. x"]


def test_adf_tables_line_up_their_columns_under_a_bold_header():
    cell = lambda kind, text: {"type": kind, "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]}  # noqa: E731
    table = {
        "type": "table",
        "content": [
            {"type": "tableRow", "content": [cell("tableHeader", "Name"), cell("tableHeader", "Value")]},
            {"type": "tableRow", "content": [cell("tableCell", "limit"), cell("tableCell", "7")]},
        ],
    }
    lines = jb.adf_lines(table, 60)
    assert texts(lines) == ["Name  │ Value", "──────┼──────", "limit │ 7    "]
    assert styles_of(lines, "Name") == {"bold"}


def test_ticket_keys_link_in_tables_and_code_but_only_for_known_projects():
    cell = lambda text: {"type": "tableCell", "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]}  # noqa: E731
    table = {"type": "table", "content": [{"type": "tableRow", "content": [cell("Trigger"), cell("ABC-12 → OPS-7, PR #42")]}]}
    code = {"type": "codeBlock", "content": [{"type": "text", "text": "see ABC-1 in UTF-8"}]}
    links = lambda lines: {jb.link_of(style) for line in lines for _, style in line} - {None}  # noqa: E731
    with isolated(PROJECT_KEYS=frozenset({"ABC", "OPS"})):
        lines = jb.adf_lines(table, 60)
        assert texts(lines) == ["Trigger │ ABC-12 → OPS-7, PR #42"]
        assert links(lines) == {"ABC-12", "OPS-7"}
        assert links(jb.adf_lines(code, 60)) == {"ABC-1"}  # UTF-8 is not a project
    with isolated(PROJECT_KEYS=frozenset()):
        assert links(jb.adf_lines(code, 60)) == {"ABC-1", "UTF-8"}  # before the projects are known, every key links


def test_a_link_to_a_ticket_on_the_site_is_a_ticket_link():
    with isolated(_site=["https://acme.atlassian.net"]):
        assert jb.link_of(jb.url_span("ABC-7", "https://acme.atlassian.net/browse/ABC-7?focusedCommentId=3")[1]) == "ABC-7"
        assert jb.link_of(jb.url_span("ABC-7", "https://other.atlassian.net/browse/ABC-7")[1]).startswith("url:")  # another site
        assert jb.link_of(jb.url_span("docs", "https://acme.atlassian.net/wiki/x")[1]).startswith("url:")
    with isolated(_site=[]):
        assert jb.browse_key("https://other.atlassian.net/browse/ABC-7") == "ABC-7"  # before the site is known
        assert jb.browse_key("https://evil.example/browse/ABC-7") is None


def test_the_project_list_is_cached_for_a_day():
    calls = []
    answer = json.dumps([{"key": "ABC"}, {"key": "OPS"}])
    with isolated(PROJECT_KEYS=frozenset()), mock.patch.object(jb, "acli", lambda *a: calls.append(a) or answer):
        jb.load_project_keys(now=1000.0)
        assert {"ABC", "OPS"} == jb.PROJECT_KEYS and len(calls) == 1
        jb.PROJECT_KEYS = frozenset()
        jb.load_project_keys(now=1000.0 + 3600)
        assert {"ABC", "OPS"} == jb.PROJECT_KEYS and len(calls) == 1  # from the cache
        jb.load_project_keys(now=1000.0 + 2 * 86400)
        assert len(calls) == 2  # a day later it asks Jira again


ISSUE = {
    "key": "A-1",
    "fields": {
        "summary": "Fix the login page",
        "status": {"name": "In Dev", "statusCategory": {"key": "indeterminate"}},
        "issuetype": {"name": "Bug"},
        "priority": {"name": "High"},
        "assignee": ME,
        "labels": ["web", "auth"],
        "parent": {"key": "A-9", "fields": {"summary": "Login epic"}},
        "created": "2026-11-20T10:00:00.000+0000",
        "updated": "2026-11-22T10:00:00.000+0000",
        "description": DOC,
        "subtasks": [{"key": "A-2", "fields": {"summary": "Write tests", "status": {"name": "Done", "statusCategory": {"key": "done"}}}}],
        "issuelinks": [
            {"type": {"inward": "is blocked by", "outward": "blocks"}, "outwardIssue": {"key": "A-3", "fields": {"summary": "Release"}}}
        ],
        "comment": {"total": 3, "comments": [{"author": OTHER, "created": "2026-11-21T09:00:00.000+0000", "body": "Looks good"}]},
    },
}


def test_detail_lines_show_fields_description_subtasks_links_and_comments():
    jb.ICONS = "ascii"
    lines = jb.detail_lines(ISSUE, 60)
    text = texts(lines)
    assert text[0] == f"B A-1  Bug  {NB}IN{NB}DEV{NB}  ▲ High"
    assert styles_of(lines, f"{NB}IN{NB}DEV{NB}") == {"lozenge blue"} and styles_of(lines, "▲ High") == {"red"}
    assert "Fix the login page" in text
    for row in ("Assignee  Me", "Labels    web  auth", "Parent    A-9  Login epic", "Created   2026-11-20   updated 2026-11-22"):
        assert row in text
    assert "Reporter" not in " ".join(text)
    assert styles_of(lines, "web") == {jb.label_style("web")}
    assert any(t.startswith("Description ─") for t in text) and "• two" in text
    assert f"✓ A-2  Write tests  {NB}DONE{NB}" in text and styles_of(lines, "✓ ") == {"green"}
    assert "blocks A-3  Release" in text
    assert "Other  2026-11-21" in text and "│ Looks good" in text
    assert text[-1] == "2 older comments are only in the browser"
    empty = texts(jb.detail_lines({"key": "A-4", "fields": {"summary": "x"}}, 60))
    assert "No description." in empty and "No comments." in empty and "Assignee  Unassigned" in empty


def test_detail_lines_wrap_to_the_width():
    issue = {"key": "A-1", "fields": {"summary": "word " * 40, "description": "text " * 50, "labels": ["label"] * 20}}
    assert all(len(jb.plain(line)) <= 30 for line in jb.detail_lines(issue, 30))


def test_show_details_loads_the_ticket_and_closes_on_q():
    calls = []

    def fake_acli(*args):
        calls.append(args)
        return json.dumps(ISSUE)

    b = board([card("A-1", "In Dev")])
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "acli", fake_acli):
        s = screen()
        s.getch.side_effect = [ord("j"), ord(" "), ord("k"), ord("q")]
        jb.show_details(s, b, b.cards[0]["key"])
    assert calls[0][:4] == ("jira", "workitem", "view", "A-1") and b.msg == ""

    def failing_acli(*args):
        raise RuntimeError("unauthorized")

    with isolated(), mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "acli", failing_acli):
        s = screen()
        s.getch.side_effect = [ord("q")]  # the popup opens at once and shows the error inside it
        jb.show_details(s, b, b.cards[0]["key"])
    assert "unauthorized" in b.msg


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


def fake_rest(answers, calls=None):
    def rest(email, method, path, body=None):
        if calls is not None:
            calls.append((method, path, body))
        answer = answers[(method, path.split("?")[0])]
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer)

    return rest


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
        mock.patch.object(jb, "_flag_field", ["customfield_9"]),  # known, so the first call is the search for the flags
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
        isolated(_flag_field=[]),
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


CORE_MODULES = {"conf", "system", "measure", "jira", "cache", "adf", "rexio", "workboard"}


def test_the_core_imports_no_view_module_and_the_view_reaches_jira_only_through_named_operations():
    for path in Path(jira_rex.__file__).parent.glob("*.py"):
        if path.stem.startswith("__"):
            continue
        source = path.read_text()
        # Imports under TYPE_CHECKING are for annotations only, so only the module's top-level imports count.
        imported = {a.name for node in ast.parse(source).body if isinstance(node, ast.ImportFrom) and node.level == 1 for a in node.names}
        if path.stem in CORE_MODULES:
            assert imported <= CORE_MODULES, f"{path.stem} imports the view modules {imported - CORE_MODULES}"
        else:
            assert not re.search(r"jira\.(rest|acli|get_all|run_tool)\(", source), f"{path.stem} calls Jira directly"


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


def test_agile_pages_after_the_first_load_side_by_side_in_order():
    started = threading.Barrier(2, timeout=5)  # the second and third pages
    issue = lambda key: {"key": key, "fields": {"summary": key, "status": {"name": "To Do"}, "issuetype": {"name": "Task"}}}  # noqa: E731

    def rest(email, method, path, body=None):
        start = int(re.search(r"startAt=(\d+)", path).group(1))
        if start:
            started.wait()
        return json.dumps({"issues": [issue(f"A-{start + n}") for n in range(min(2, 5 - start))], "total": 5})

    with isolated(rest=rest, _flag_field=["customfield_9"]):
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

    with isolated(rest=rest, _flag_field=["customfield_9"]):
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


def test_choose_filter_sets_several_values_clears_and_cancels():
    b = board([{**card("A-1", "In Dev"), "labels": ["web"]}])
    picks, ticks = [], []
    with (
        mock.patch.object(jb, "pick", lambda s, title, options: picks.pop(0)),
        mock.patch.object(jb, "pick_many", lambda s, title, options, chosen: ticks.pop(0)),
    ):
        picks[:], ticks[:] = ["assignee"], [["me", "unassigned"]]
        jb.choose_filter(None, b)
        assert b.facets == {"assignee": ["me", "unassigned"]}
        picks[:], ticks[:] = ["assignee"], [None]  # cancelled: no change
        jb.choose_filter(None, b)
        assert b.facets == {"assignee": ["me", "unassigned"]}
        picks[:], ticks[:] = ["assignee"], [[]]  # nothing ticked: no assignee filter
        jb.choose_filter(None, b)
        assert b.facets == {}
        b.facets = {"type": ["Bug"], "assignee": ["me"]}
        picks[:] = ["clear"]
        jb.choose_filter(None, b)
        assert b.facets == {}


def test_the_checklist_ticks_rows_with_space_and_applies_with_enter():
    options = [("Mine  (1)", "me"), ("Unassigned  (2)", "unassigned"), ("Other  (1)", "a2")]
    fake = mock.MagicMock()
    down = fake.KEY_DOWN
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_mouse", lambda s: None):
        assert jb.pick_many(screen([" ", down, " ", down, down, " ", " ", "\n"]), "Assignee", options, []) == ["me", "unassigned"]
        assert jb.pick_many(screen([down, " ", "\x1b"]), "Assignee", options, ["me"]) is None  # Esc cancels
        assert jb.pick_many(screen([" ", "\n"]), "Assignee", options, ["me", "a2"]) == ["a2"]
        # Typing searches; Space then ticks the best match, not the row that was there before.
        assert jb.pick_many(screen(["o", "t", "h", " ", "\n"]), "Assignee", options, []) == ["a2"]


def test_every_list_searches_as_you_type_and_esc_clears_the_search_first():
    options = [("To Do", "To Do"), ("In Dev", "In Dev"), ("In Review", "In Review"), ("Done", "Done")]
    assert [v for _, v in jb.search_options(options, "rev")] == ["In Review"]
    assert [v for _, v in jb.search_options(options, "")] == ["To Do", "In Dev", "In Review", "Done"]
    assert jb.search_options(options, "zzz") == []
    fake = mock.MagicMock()
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_mouse", lambda s: None):
        assert jb.pick(screen(["d", "e", "v", "\n"]), "Status", options) == "In Dev"
        assert jb.pick(screen([fake.KEY_DOWN, fake.KEY_DOWN, "\n"]), "Status", options) == "In Review"
        assert jb.pick(screen(["j", "\n"]), "Status", options) is None  # j is a letter now: it searches, and nothing has a j
        assert jb.pick(screen(["z", "\n"]), "Status", options) is None  # no match: nothing to choose
        assert jb.pick(screen(["x", "\x1b", "\n"]), "Status", options) == "To Do"  # Esc cleared the search
        assert jb.pick(screen(["\x1b"]), "Status", options) is None
    # On a 40-row screen the popup of 4 options starts at row 15 and its rows at row 18, so row 19 is "In Dev".
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_mouse", lambda s: ("press", 50, 19)):
        assert jb.pick(screen(["\x1b"]), "Status", options) == "In Dev"
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "read_mouse", lambda s: ("press", 0, 0)):
        assert jb.pick(screen(["\x1b"]), "Status", options) is None  # a click outside the popup cancels


def test_views_saved_with_one_value_per_filter_still_open():
    assert jb.facets_from({"filt": "me", "facets": {"type": "Bug", "label": ["web"], "nope": "x"}}) == {
        "type": ["Bug"],
        "label": ["web"],
        "assignee": ["me"],
    }
    assert jb.facets_from({"filt": "all", "facets": {}}) == {} and jb.facets_from({}) == {}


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


def test_drawing_with_lanes_limits_and_a_sprint_does_not_fail():
    b = board([{**card("A-1", "In Dev"), "parent": {"key": "E-1", "summary": "One"}}, card("A-2", "Triage")])
    b.limits = {"columns": {"In Dev": [None, 0]}, "subtasks": True}
    b.sprints = [{"name": "Sprint 4", "goal": "", "end": "2026-12-03"}]
    with mock.patch.object(jb, "curses", mock.MagicMock()):
        for lanes in jb.LANES:
            b.lanes = lanes
            jb.draw(screen(), b)
    assert any(row is not None for *_, row in b.hits)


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


def test_help_has_two_columns_when_there_is_room():
    assert jb.help_columns(0) == [jb.KEYS]
    navigation, actions = jb.help_columns(40)
    assert navigation[0] == ("", "Navigation") and actions[0] == ("", "Actions")
    keys = [k for k, _ in jb.KEYS if k]
    assert len(keys) == len(set(keys))


def test_ticket_keys_become_links_in_text_cards_and_fields():
    spans = jb.linked_spans("see ABC-12 and X_Y-3, not abc-1", "bold")
    assert spans[0] == ("see ", "bold") and spans[1] == ("ABC-12", "bold link ticket=ABC-12") and jb.ticket_of(spans[3][1]) == "X_Y-3"
    assert jb.plain(spans) == "see ABC-12 and X_Y-3, not abc-1" and jb.linked_spans("") == [("", "")]
    card_link = {"type": "inlineCard", "attrs": {"url": "https://acme.atlassian.net/browse/ABC-7"}}
    assert jb.adf_inline(card_link) == [("ABC-7", "link ticket=ABC-7")]
    web_card = jb.adf_inline({"type": "inlineCard", "attrs": {"url": "https://example.com"}})
    assert web_card == [("https://example.com", "link url=https://example.com")]
    assert jb.link_of(web_card[0][1]) == "url:https://example.com"
    links = {jb.ticket_of(style) for line in jb.detail_lines(ISSUE, 80) for _, style in line} - {None}
    assert links == {"A-9", "A-2", "A-3"}
    assert jb.ticket_at([(5, 10, 13, "A-9")], 12, 5) == "A-9" and jb.ticket_at([(5, 10, 13, "A-9")], 13, 5) is None


def test_a_preview_shows_the_facts_a_short_summary_and_the_assignee():
    c = {**card("A-1", "In Dev", ME), "summary": "word " * 60, "priority": "High"}
    lines = jb.preview_lines(c, 30)
    assert lines[0] == ("Task · In Dev · High", "dim") and lines[-1] == ("Me", "dim")
    assert len(lines) == 5 and lines[3][0].endswith("…") and all(jb.text_width(t) <= 30 for t, _ in lines)
    assert jb.preview_lines(None, 30, "loading…") == [("loading…", "dim")]


def test_resting_the_mouse_on_a_ticket_link_previews_that_ticket():
    views, titles = [], []

    def fake_acli(*args):
        views.append(args[3])
        return json.dumps({**ISSUE, "key": args[3]})

    jb.ICONS = "ascii"
    parent_row = next(n for n, line in enumerate(jb.detail_lines(ISSUE, 94)) if jb.plain(line).startswith("Parent"))
    events = [("move", 1 + 2 + 10, 1 + 1 + parent_row)]
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, -1, ord("q")]
    fake = mock.MagicMock()
    fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: titles.append(text)
    with (
        mock.patch.object(jb, "curses", fake),
        mock.patch.object(jb, "acli", fake_acli),
        mock.patch.object(jb, "read_mouse", lambda s: events.pop(0)),
        mock.patch.object(jb, "HOVER_DELAY", 0),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert views == ["A-1", "A-9"]  # the hovered parent loads, without opening it
    assert " A-9 " in titles and "Fix the login page" in titles


def test_the_key_line_and_summary_are_pinned_rows():
    lines = jb.detail_lines(ISSUE, 94)
    pin = jb.pinned_rows(lines, 35)
    assert jb.plain(lines[pin - 2]) == "Fix the login page" and lines[pin - 1] == []
    assert jb.pinned_rows(lines, 4) == 0  # a short pane pins nothing
    assert jb.view_rows(100, 4, 10, 20) == [0, 1, 2, 3, *range(14, 30)]
    assert jb.view_rows(100, 4, 0, 20) == list(range(20))


def test_the_summary_stays_on_top_while_the_details_scroll():
    issue = json.loads(json.dumps(ISSUE))
    issue["fields"]["description"] = "\n".join(f"line {n}" for n in range(200))
    drawn = []
    fake = mock.MagicMock()
    fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: drawn.append((y, text))
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [ord("j")] * 10 + [ord("q")]
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "acli", lambda *a: json.dumps(issue)):
        jb.show_details(s, b, b.cards[0]["key"])
    summary_rows = [y for y, text in drawn if text == "login"]  # a word of the summary
    assert len(summary_rows) == 11 and set(summary_rows) == {3}  # every frame, on the same row
    assert any(set(text) == {"─"} for _, text in drawn)  # the rule under the pinned title


def test_confluence_page_links_and_their_previews():
    with isolated(_site=["https://acme.atlassian.net"]):
        assert jb.page_id("https://acme.atlassian.net/wiki/spaces/ENG/pages/123/Asset+APIs") == "123"
        assert jb.page_id("https://acme.atlassian.net/wiki/spaces/ENG/pages/123") == "123"
        assert jb.page_id("https://other.atlassian.net/wiki/spaces/ENG/pages/123") is None
        assert jb.page_id("https://acme.atlassian.net/wiki/spaces/ENG/overview") is None
        assert jb.page_id("https://acme.atlassian.net/wiki/spaces/ENG/pages/edit-v2/123") == "123"
        assert jb.page_id("https://acme.atlassian.net/wiki/x/kIINxQ") == "3305996944"
        assert jb.page_id("https://acme.atlassian.net/wiki/x/kIINxQ?atlOrigin=abc") == "3305996944"
        assert jb.page_id("https://acme.atlassian.net/wiki/pages/viewpage.action?pageId=123") == "123"
        assert jb.page_id("https://acme.atlassian.net/wiki/pages/viewpage.action?pageId=123&x=1") == "123"
    page = {"title": "Release notes", "space": "Engineering", "updated": "2026-11-04", "body": "Use these APIs.\nThey are fast."}
    rows = jb.page_preview_lines(page, 40)
    assert rows[:2] == [("Engineering · updated 2026-11-04", "dim"), ("Release notes", "bold")] and ("Use these APIs.", "") in rows
    assert jb.page_preview_lines(None, 40, "loading…") == [("loading…", "dim")]


def test_resting_on_a_confluence_link_previews_the_page():
    url = "https://acme.atlassian.net/wiki/spaces/ENG/pages/77/Plan"
    issue = json.loads(json.dumps(ISSUE))
    issue["fields"]["description"] = f"See {url}"
    width = 94
    row, column = next((n, x) for n, x, _, target in jb.line_links(jb.detail_lines(issue, width)) if target == f"url:{url}")
    events = [("move", 1 + 2 + column, 1 + 1 + row)]
    loaded, drawn = [], []
    fake = mock.MagicMock()
    fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: drawn.append(text)
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, -1, ord("q")]
    page = {"title": "The plan", "space": "Engineering", "updated": "2026-11-01", "body": ""}
    with (
        isolated(_site=["https://acme.atlassian.net"], HOVER_DELAY=0),
        mock.patch.object(jb, "curses", fake),
        mock.patch.object(jb, "acli", lambda *a: json.dumps(issue)),
        mock.patch.object(jb, "read_mouse", lambda s: events.pop(0)),
        mock.patch.object(jb, "load_page", lambda email, page_key: loaded.append(page_key) or page),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert loaded == ["77"] and " Confluence " in drawn and "The plan" in drawn


def test_pull_request_previews_show_state_review_checks_and_size():
    assert jb.preview_kind("https://github.com/acme/web/pull/12/files") == "pull"
    assert jb.preview_kind("https://github.com/acme/web/issues/12") is None
    assert jb.checks_text([{"conclusion": "SUCCESS"}, {"conclusion": "SKIPPED"}]) == "2 checks passed"
    assert jb.checks_text([{"conclusion": "FAILURE"}, {"state": "SUCCESS"}]) == "1 of 2 checks failed"
    assert jb.checks_text([{"status": "IN_PROGRESS"}, {"conclusion": "SUCCESS"}]) == "1 of 2 checks running"
    pull = {
        "name": "acme/web#12",
        "state": "OPEN",
        "isDraft": True,
        "reviewDecision": "CHANGES_REQUESTED",
        "statusCheckRollup": [{"conclusion": "SUCCESS"}],
        "title": "Fix the login page",
        "author": {"login": "ada"},
        "updatedAt": "2026-11-20T10:00:00Z",
        "additions": 10,
        "deletions": 2,
        "headRefName": "fix-login",
        "baseRefName": "main",
        "body": "# Why\r\nThe page broke.",
    }
    rows = jb.pull_preview_lines(pull, 50)
    assert jb.plain(rows[0]) == "acme/web#12 \xa0DRAFT\xa0"
    assert rows[1] == [("changes requested", "red"), ("  ·  ", "dim"), ("1 check passed", "green")]
    assert ("Fix the login page", "bold") in rows and ("ada · updated 2026-11-20 · +10 −2", "dim") in rows
    assert ("fix-login → main", "code") in rows and ("Why", "") in rows and ("The page broke.", "") in rows


def test_resting_on_a_pull_request_link_previews_it():
    url = "https://github.com/acme/web/pull/12"
    issue = json.loads(json.dumps(ISSUE))
    issue["fields"]["description"] = f"See {url}"
    row, column = next((n, x) for n, x, _, target in jb.line_links(jb.detail_lines(issue, 94)) if target == f"url:{url}")
    events = [("move", 1 + 2 + column, 1 + 1 + row)]
    loaded, drawn = [], []
    fake = mock.MagicMock()
    fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: drawn.append(text)
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, -1, ord("q")]
    pull = {"name": "acme/web#12", "state": "MERGED", "title": "Ship it"}
    with (
        isolated(HOVER_DELAY=0),
        mock.patch.object(jb, "curses", fake),
        mock.patch.object(jb, "acli", lambda *a: json.dumps(issue)),
        mock.patch.object(jb, "read_mouse", lambda s: events.pop(0)),
        mock.patch.object(jb, "load_pull", lambda link: loaded.append(link) or pull),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert loaded == [url] and " GitHub " in drawn and "Ship it" in drawn


def test_a_click_after_a_preview_opens_the_link_even_when_the_mouse_moves_a_little():
    url = "https://github.com/acme/web/pull/12"
    issue = json.loads(json.dumps(ISSUE))
    issue["fields"]["description"] = f"See {url}"
    row, column = next((n, x) for n, x, _, target in jb.line_links(jb.detail_lines(issue, 94)) if target == f"url:{url}")
    at = (1 + 2 + column, 1 + 1 + row)
    # The preview shows, then a click whose press and release land on different cells of the link.
    events = [("move", *at), ("press", *at), ("release", at[0] + 1, at[1])]
    opened = []
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, -1, 27, 27, ord("q")]
    with (
        isolated(HOVER_DELAY=0),
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "acli", lambda *a: json.dumps(issue)),
        mock.patch.object(jb, "read_mouse", lambda s: events.pop(0)),
        mock.patch.object(jb, "load_pull", lambda link: {"name": "acme/web#12", "state": "OPEN", "title": "Ship it"}),
        mock.patch.object(jb, "copy", lambda b, text: opened.append(("copied", text))),
        mock.patch.object(jb, "open_url", lambda b, link: opened.append(("opened", link))),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert opened == [("opened", url)]  # a click, not a copy of two letters


def test_details_open_a_clicked_ticket_and_go_back_and_forward():
    views, opened = [], []

    def fake_acli(*args):
        views.append(args[3])
        return json.dumps({**ISSUE, "key": args[3]})

    jb.ICONS = "ascii"
    width = 98 - 4  # the popup on a 40 by 100 screen is 98 wide, at row 1 and column 1
    parent_row = next(n for n, line in enumerate(jb.detail_lines(ISSUE, width)) if jb.plain(line).startswith("Parent"))
    at = (1 + 2 + 10, 1 + 1 + parent_row)
    clicks = [("press", *at), ("release", *at), ("press", *at), ("release", *at), ("press", 0, 0)]
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, 27, ord("o"), ord("["), ord("o"), ord("]"), ord("o"), 27, 27, 27]
    with (
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "acli", fake_acli),
        mock.patch.object(jb, "read_mouse", lambda s: clicks.pop(0)),
        mock.patch.object(jb, "site", lambda: "https://acme"),
        mock.patch.object(jb, "open_page", lambda url: opened.append(url) or True),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    # A-1 opens, a click on the parent opens A-9, [ goes back, ] goes forward without loading A-9 again, a click outside closes.
    assert views == ["A-1", "A-9"]
    assert opened == ["https://acme/browse/A-9", "https://acme/browse/A-1", "https://acme/browse/A-9"]


def test_details_stay_on_the_ticket_when_a_clicked_one_fails_to_load():
    def fake_acli(*args):
        if args[3] == "A-9":
            raise RuntimeError("no such ticket")
        return json.dumps(ISSUE)

    width = 98 - 4
    parent_row = next(n for n, line in enumerate(jb.detail_lines(ISSUE, width)) if jb.plain(line).startswith("Parent"))
    clicks = [("press", 13, 2 + parent_row), None]
    opened = []
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, ord("]"), ord("o"), 27]
    with (
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "acli", fake_acli),
        mock.patch.object(jb, "read_mouse", lambda s: clicks.pop(0)),
        mock.patch.object(jb, "site", lambda: "https://acme"),
        mock.patch.object(jb, "open_page", lambda url: opened.append(url) or True),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert opened == ["https://acme/browse/A-1"]


def test_show_puts_every_window_on_screen_in_one_synchronized_update():
    calls = []
    fake = mock.MagicMock()
    fake.doupdate.side_effect = lambda: calls.append("doupdate")
    first, second = mock.MagicMock(), mock.MagicMock()
    first.noutrefresh.side_effect = lambda: calls.append("first")
    second.noutrefresh.side_effect = lambda: calls.append("second")
    with (
        mock.patch.object(jb, "curses", fake),
        mock.patch.object(jb, "SYNC", True),
        mock.patch.object(jb.os, "write", lambda fd, data: calls.append(data)),
    ):
        jb.show(first, second)
    assert calls == ["first", "second", jb.SYNC_ON, "doupdate", jb.SYNC_OFF]


def test_the_details_view_never_shows_the_board_without_the_popup():
    fake = mock.MagicMock()
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [ord("j"), ord("j"), ord("k"), ord("q")]
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "acli", lambda *a: json.dumps(ISSUE)):
        jb.show_details(s, b, b.cards[0]["key"])
    # The popup opens at once, without a board-only "Loading…" frame first: one update per frame, each with the popup.
    assert fake.doupdate.call_count == 4 and not s.refresh.called


def test_auth_kind_and_check_login_tell_which_login_is_missing():
    assert jb.auth_kind("Refresh failed: ✗ Error: unauthorized: use 'acli jira auth login' to authenticate") == "acli"
    assert jb.auth_kind("no API token, run: jira_rex.py login") == "token" and jb.auth_kind("HTTP 401 nope") == "token"
    assert jb.auth_kind("failed to fetch work item details") is None
    with mock.patch.object(jb, "acli", lambda *a: "Email: me@example.com"):
        assert jb.check_login() is None
    assert jb.check_login() == "acli"  # the test module's acli always fails


def test_the_board_asks_for_a_board_when_no_project_is_set_or_on_the_first_start():
    with isolated():
        jb.PROJECT = ""
        os.environ.pop("JIRA_BOARD_PROJECT", None)
        os.environ.pop("JIRA_BOARD_JQL", None)
        assert jb.start_menu_title(False, {}) == "No project is set. Choose a board"
        assert jb.start_menu_title(True, {"PROJECT": "ABC"}).startswith("Welcome")
        assert jb.start_menu_title(False, {"PROJECT": "ABC"}) is None
        jb.use_project({})
        b = jb.Board()
        b.start_fetch()
        assert b.worker is None and "No project is set" in b.msg


def test_a_failed_first_load_marks_the_board_but_a_failed_refresh_with_cards_does_not():
    b = board([])
    b.pending = ("err", "boom")
    b.poll()
    assert b.failed
    b = board([card("A-1", "In Dev")])
    b.pending = ("err", "boom")
    b.poll()
    assert not b.failed and "boom" in b.msg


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

    def no_token(email, board):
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


def http_error(code, retry_after=None):
    headers = email.message.Message()
    if retry_after:
        headers["Retry-After"] = retry_after
    return jb.urllib.error.HTTPError("https://x", code, "busy", headers, None)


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
        mock.patch.object(jb.urllib.request, "urlopen", urlopen),
        mock.patch.object(jb.time, "sleep", waits.append),
    ):
        assert jb.rest("me@example.com", "GET", "/x") == b"{}"
    assert len(calls) == 3 and waits == [1, 2]


def test_a_redirect_does_not_carry_the_api_token():
    sent = []

    def urlopen(req, timeout):
        sent.append(req)
        return mock.MagicMock()

    with (
        mock.patch.object(jb, "rest", REAL_REST),
        mock.patch.object(jb, "api_token", lambda email: "t"),
        mock.patch.object(jb, "site", lambda: "https://acme"),
        mock.patch.object(jb.urllib.request, "urlopen", urlopen),
    ):
        jb.rest("me@example.com", "GET", "/x")
    req = sent[0]
    assert req.get_header("Authorization", "").startswith("Basic ")
    moved = jb.urllib.request.HTTPRedirectHandler().redirect_request(
        req, io.BytesIO(), 302, "Found", http.client.HTTPMessage(), "https://elsewhere.example/x"
    )
    assert moved is not None and moved.get_header("Authorization") is None


def test_text_is_measured_in_screen_cells():
    assert jb.text_width("abc") == 3 and jb.text_width("ab日") == 4
    assert jb.text_width("日本") == 4 and jb.text_width("é") == 1
    assert jb.clip("日本語", 5) == "日本" and jb.fit("日本", 5) == "日本 "
    assert all(jb.text_width(line) <= 6 for line in jb.wrap_text("修正 日本語のテキスト ok", 6))
    assert jb.wrap_text("abcdef", 0) == list("abcdef") and jb.wrap_text("", 3) == []
    lines = jb.wrap_spans([("日本語のテキスト", "")], 5)
    assert all(sum(jb.text_width(t) for t, _ in line) <= 5 for line in lines)


def test_a_list_popup_keeps_its_size_while_you_type():
    fake = mock.MagicMock()
    options = [(name, name) for name in ("Highest", "High", "Medium", "Low", "Lowest")]
    with mock.patch.object(jb, "curses", fake):
        assert jb.list_popup(screen(["p", "s", "\n"]), "ABC-1 priority", options) is None
    assert len({c[0][:2] for c in fake.newwin.call_args_list}) == 1  # one size before and after "ps", which matches nothing


def test_a_long_title_stays_inside_the_frame_of_a_popup():
    assert jb.frame_title("Boards", 40) == " Boards "
    long = "Welcome. The board needs a tool that is not installed yet · saved 2m ago"
    assert jb.text_width(jb.frame_title(long, 40)) <= 40 - 4 and jb.frame_title(long, 40).endswith("… ")
    drawn = []
    s = screen(["\n"])
    s.getmaxyx.return_value = (40, 50)
    fake = mock.MagicMock()
    fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: drawn.append((y, x, text))
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "KITTY", False):
        jb.pick_person(s, long, [{"value": "1", "name": "Alpha"}], allow_text=False)
    width = fake.newwin.call_args[0][1]
    assert all(x + jb.text_width(text) <= width - 2 for y, x, text in drawn if y == 0)  # the title ends inside the frame


def test_the_bottom_line_cuts_the_key_help_after_a_whole_entry_and_keeps_the_age_apart():
    line = jb.help_line(80, "updated 1s ago ")
    assert len(line) == 79 and line.endswith("  updated 1s ago ") and " … " in line
    keys = line.split("  updated")[0].rstrip()
    assert jb.HELP.startswith(keys[:-2]) and keys[:-2].endswith(("details", "search", "filter", "lanes", "backlog", "agent"))
    assert jb.help_line(500) == jb.HELP.ljust(499)  # it fits: all of it


def test_a_popup_in_a_tiny_pane_is_cut_to_fit_and_never_starts_off_the_screen():
    fake = mock.MagicMock()
    with mock.patch.object(jb, "curses", fake):
        jb.popup(4, 10, 38, 98, -1, -44)  # the details view on a 4 by 10 pane
        jb.popup(3, 40, 5, 30, -1, 5)  # a text input on a 3-row pane
    assert [c[0] for c in fake.newwin.call_args_list] == [(4, 10, 0, 0), (3, 30, 0, 5)]


def test_typed_text_and_titles_are_cut_in_screen_cells():
    assert jb.clip_end("> 日本語のテキスト", 6) == "テキスト"[-3:] and jb.text_width(jb.clip_end("abc日本", 3)) <= 3
    b = board([card("A-1", "In Dev")])
    with mock.patch.object(jb, "curses", mock.MagicMock()):
        label, _ = jb.column_title(b, "進行中のタスク", ["In Dev"], b.cards, 12, "")
    assert jb.text_width(label) == 12  # a wide title fills its column exactly


def test_the_person_popup_fits_a_short_pane():
    s = screen(["z", "\n"])
    s.getmaxyx.return_value = (6, 40)
    fake = mock.MagicMock()
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "KITTY", False):
        assert jb.pick_person(s, "Assign", [{"value": "1", "name": "Alpha"}], allow_text=False) is None
    assert fake.newwin.call_args[0][0] <= 4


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
    assert jb.parse_refresh("30") == 30 and jb.parse_refresh("") == 120 and jb.parse_refresh("0") == 0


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


def keys_board():
    b = board([card("A-1", "In Dev", ME), card("A-2", "In Dev"), card("A-3", "Triage")])
    b.ci, b.row = 1, {1: 0}
    return b


def test_handle_key_moves_the_selection_and_quits():
    b = keys_board()
    assert jb.handle_key(None, b, {}, ord("j")) is b and b.current()["key"] == "A-2"
    jb.handle_key(None, b, {}, ord("h"))
    assert b.ci == 0 and b.current()["key"] == "A-3"
    assert jb.handle_key(None, b, {}, ord("q")) is None
    empty = board([], layout=None)
    assert jb.handle_key(None, empty, {}, ord("j")) is empty and jb.handle_key(None, empty, {}, ord("q")) is None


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


def test_wait_for_draws_the_board_without_the_spinner_when_the_work_ends():
    b = board([])
    kept, frames = [], []
    fake = mock.MagicMock()
    fake.getch.side_effect = lambda: kept.pop()() or -1
    with mock.patch.object(jb, "background", kept.append), mock.patch.object(jb, "draw", lambda s, board: frames.append(board.msg)):
        assert jb.wait_for(fake, b, "Loading transitions…", lambda: 42) == 42
    assert "Loading transitions…" in frames[0] and frames[-1] == ""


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


def test_the_development_panel_lists_pull_requests_and_branches():
    pr = {"id": "#12", "name": "Fix login", "status": "MERGED", "url": "https://github.com/o/r/pull/12", "repositoryName": "o/r"}
    branch = {"name": "abc-1-fix", "url": "https://github.com/o/r/tree/abc-1-fix", "repository": {"name": "o/r"}}
    answers = {
        ("GET", "/rest/dev-status/latest/issue/summary"): {
            "summary": {"pullrequest": {"byInstanceType": {"github": {}}}, "branch": {"byInstanceType": {"github": {}}}}
        },
        ("GET", "/rest/dev-status/latest/issue/detail"): {"detail": [{"pullRequests": [pr], "branches": [branch]}]},
    }
    calls = []
    with mock.patch.object(jb, "rest", fake_rest(answers, calls)):
        dev = jb.fetch_development("me@example.com", "100")
    assert dev == {"pulls": [pr], "branches": [branch]} and len(calls) == 2
    lines = jb.detail_lines({**ISSUE, "development": dev}, 80)
    text = texts(lines)
    assert any(t.startswith("Development ─") for t in text)
    assert f"{NB}MERGED{NB} #12  Fix login  o/r" in text and "branch abc-1-fix  o/r" in text
    assert {jb.link_of(st) for line in lines for _, st in line} >= {
        "url:https://github.com/o/r/pull/12",
        "url:https://github.com/o/r/tree/abc-1-fix",
    }


def test_web_links_load_after_the_ticket_and_show_in_their_own_section():
    answer = [
        {"object": {"url": "https://acme.atlassian.net/wiki/pages/viewpage.action?pageId=5", "title": "Load test report"}},
        {"object": {"url": "https://example.com/doc"}},
        {"object": {}},
    ]
    with mock.patch.object(jb, "rest", fake_rest({("GET", "/rest/api/3/issue/AB-1/remotelink"): answer})):
        links = jb.fetch_remote_links("me@example.com", "AB-1")
    assert links == [
        {"title": "Load test report", "url": "https://acme.atlassian.net/wiki/pages/viewpage.action?pageId=5"},
        {"title": "https://example.com/doc", "url": "https://example.com/doc"},
    ]
    text = texts(jb.detail_lines({**ISSUE, "remotelinks": links}, 80))
    assert any(t.startswith("Web links (2) ─") for t in text) and "Load test report" in text
    assert not any(t.startswith("Web links") for t in texts(jb.detail_lines(ISSUE, 80)))
    with isolated():
        queued = []
        tickets = jb.Tickets("me@example.com")
        with mock.patch.object(jb, "background", queued.append):
            tickets.open("AB-1")
        answers = {("GET", "/rest/api/3/issue/AB-1/remotelink"): answer, ("GET", "/rest/api/3/issue/AB-1"): ISSUE}
        with mock.patch.object(jb, "rest", fake_rest(answers)):
            queued.pop()()
        assert tickets.apply() == [] and tickets.issues["AB-1"]["remotelinks"] == links and not tickets.links_loading
        assert jb.read_ticket("AB-1")[0]["remotelinks"] == links
        with mock.patch.object(jb, "background", queued.append):
            tickets.reload("AB-1")  # a refresh keeps the links on show until the new ones arrive
        with mock.patch.object(jb, "acli", lambda *a: json.dumps(ISSUE)):
            queued.pop()()  # no API token: the links fail and the saved ones stay
        assert tickets.apply() == [] and tickets.issues["AB-1"]["remotelinks"] == links and not tickets.links_loading


def test_the_viewer_knows_which_attachments_it_can_show():
    assert jb.kind_of({"mimeType": "image/png", "filename": "a.png"}) == "image"
    assert jb.kind_of({"mimeType": "image/jpeg; charset=binary", "filename": "a.jpg"}) == "image"
    assert jb.kind_of({"mimeType": "application/octet-stream", "filename": "NOTES.md"}) == "text"
    assert jb.kind_of({"mimeType": "text/plain", "filename": "log"}) == "text"
    assert jb.kind_of({"mimeType": "application/pdf", "filename": "a.pdf"}) is None
    try:
        jb.load("me@example.com", {"id": "1", "mimeType": "image/png", "size": 50_000_000})
        raise AssertionError("a very large file must open in the browser instead")
    except RuntimeError as e:
        assert "open it in the browser" in str(e)


def test_markdown_attachments_show_as_styled_lines():
    text = """# Release plan

The *new* checkout ships in **two** steps,
after `make release` passes. See [the design](https://example.com/d) and SHOP-7.

- Turn on the flag
  - for staff first
1. Watch the errors

> Ask before you merge.

```
make release
```
---
"""
    with isolated(PROJECT_KEYS=frozenset({"SHOP"})):
        lines = jb.markdown_lines(text, 60)
    plain = [jb.plain(line) for line in lines]
    assert plain[0] == "Release plan" and lines[0][0][1] == "heading"
    assert " ".join(plain[2:4]) == "The new checkout ships in two steps, after make release passes. See the design and SHOP-7."
    styles = {text: style for line in lines for text, style in line}
    assert styles["new"] == "italic" and styles["two"] == "bold" and styles["make release"] == "code"
    assert jb.link_of(styles["design"]) == "url:https://example.com/d" and jb.link_of(styles["SHOP-7"]) == "SHOP-7"
    assert "• Turn on the flag" in plain and "  • for staff first" in plain and "1. Watch the errors" in plain
    assert "│ Ask before you merge." in plain and "  make release" in plain and plain[-1] == "─" * 60
    assert jb.markdown_lines("", 40) == [[("This file is empty.", "dim")]]


def test_an_image_is_scaled_to_fit_and_keeps_its_shape():
    assert jb.fit_image(800, 400, 100, 40) == (100, 25)  # wide: the width fits, cells are twice as tall as wide
    assert jb.fit_image(400, 800, 100, 40) == (40, 40)  # tall: the height fits
    system = importlib.import_module("jira_rex.system")
    with isolated(), mock.patch.object(system, "PLATFORM", "linux"):
        try:
            jb.png_file({"id": "9"}, b"\xff\xd8 a jpeg")
            raise AssertionError("without sips, only a PNG can show")
        except RuntimeError as e:
            assert "only PNG" in str(e)
    with isolated():
        assert jb.png_file({"id": "9"}, jb.PNG_MAGIC + b"data").endswith(os.path.join("attachments", "9.bin"))


def test_clicking_an_attachment_in_the_details_opens_the_viewer():
    issue = json.loads(json.dumps(ISSUE))
    attachment = {
        "id": "51",
        "filename": "plan.md",
        "mimeType": "text/markdown",
        "size": 10,
        "self": "https://acme.atlassian.net/rest/api/3/attachment/51",
    }
    issue["fields"]["attachment"] = [attachment]
    row, column = next((n, x) for n, x, _, target in jb.line_links(jb.detail_lines(issue, 94)) if target == "file:51")
    at = (1 + 2 + column, 1 + 1 + row)
    events = [("move", *at), ("press", *at), ("release", *at)]
    shown, loaded = [], []
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, -1, 27, 27, ord("q")]
    with (
        isolated(HOVER_DELAY=0),
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "acli", lambda *a: json.dumps(issue)),
        mock.patch.object(jb, "read_mouse", lambda s: events.pop(0)),
        mock.patch.object(jb, "show_attachment", lambda screen, b, a: shown.append(a["id"])),
        mock.patch.object(jb, "load_issue", lambda key, email="", issue_id="": loaded.append(key) or issue),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert shown == ["51"]
    assert loaded == ["A-1"]  # resting on the attachment gave no ticket preview


def test_downloaded_attachments_are_pruned_like_the_rest_of_the_cache():
    with isolated():
        folder = os.path.join(jb.cache_dir(), "attachments")
        os.makedirs(folder, exist_ok=True)
        now = 2_000_000_000.0
        for n in range(4):
            path = os.path.join(folder, f"{n}.bin")
            open(path, "w").write("x")
            os.utime(path, (now - n * 86400, now - n * 86400))
        old = os.path.join(folder, "99.png")
        open(old, "w").write("x")
        os.utime(old, (now - 40 * 86400, now - 40 * 86400))
        jb.prune_cache(now, attachments=3)
        assert sorted(os.listdir(folder)) == ["0.bin", "1.bin", "2.bin"]


def test_attachments_are_listed_with_a_link_on_the_site():
    attachment = {
        "id": "51",
        "filename": "plan.md",
        "size": 13486,
        "self": "https://acme.atlassian.net/rest/api/3/attachment/51",
        "author": OTHER,
        "created": "2026-11-26T10:00:00Z",
    }
    issue = json.loads(json.dumps(ISSUE))
    issue["fields"]["attachment"] = [attachment]
    lines = jb.detail_lines(issue, 80)
    assert "plan.md  13.2 KB  Other · 2026-11-26" in texts(lines)
    assert "file:51" in {jb.link_of(st) for line in lines for _, st in line}  # opens in the board's viewer
    assert jb.content_url(attachment) == "https://acme.atlassian.net/rest/api/3/attachment/content/51"  # and o in the browser
    assert jb.size_text(500) == "500 bytes" and jb.size_text(2048) == "2 KB" and jb.size_text(3 * 1024 * 1024) == "3 MB"


def test_tab_moves_between_links_and_enter_opens_the_selected_one():
    lines = jb.detail_lines(ISSUE, 94)
    links = jb.line_links(lines)
    assert [target for *_, target in links] == ["A-9", "A-2", "A-3"]
    views, opened = [], []

    def fake_acli(*args):
        views.append(args[3])
        return json.dumps({**ISSUE, "key": args[3]})

    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [9, 9, 10, ord("o"), ord("q")]  # Tab to A-9, Tab to A-2, Enter opens A-2, o opens it in the browser
    with (
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "acli", fake_acli),
        mock.patch.object(jb, "site", lambda: "https://acme"),
        mock.patch.object(jb, "open_page", lambda url: opened.append(url) or True),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert views == ["A-1", "A-2"] and opened == ["https://acme/browse/A-2"]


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


def test_g_opens_the_ticket_named_by_the_key_even_on_an_empty_board():
    opened = []
    with isolated(PROJECT="AB"):
        b = board([])
        for answer, expected in [("ab-12", ["AB-12"]), ("7", ["AB-7"]), ("nonsense", []), (None, [])]:
            opened.clear()
            b.msg = ""
            with (
                mock.patch.object(jb, "ask", lambda *a, answer=answer, **k: answer),
                mock.patch.object(jb, "show_details", lambda s, board, key: opened.append(key)),
            ):
                assert jb.handle_key(screen(), b, {}, ord("g")) is b
            assert opened == expected
        assert b.msg == "" and jb.handle_key(screen(), b, {}, ord("z")) is b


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


def test_web_addresses_and_link_marks_become_links():
    spans = jb.linked_spans("PR: https://github.com/o/r/pull/7. See ABC-1 (https://x.io/a).")
    assert [jb.link_of(st) for _, st in spans if jb.link_of(st)] == ["url:https://github.com/o/r/pull/7", "ABC-1", "url:https://x.io/a"]
    assert jb.plain(spans) == "PR: https://github.com/o/r/pull/7. See ABC-1 (https://x.io/a)."
    marked = {"type": "text", "text": "the plan", "marks": [{"type": "link", "attrs": {"href": "https://docs.io/p"}}, {"type": "strong"}]}
    assert jb.adf_inline(marked) == [("the plan", "bold link url=https://docs.io/p")]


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


def test_the_details_popup_opens_at_once_and_shows_a_spinner_until_the_ticket_loads():
    queued, frames = [], []
    b = board([card("A-1", "In Dev")])
    s = screen()
    with (
        isolated(),
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "background", queued.append),  # the load is still running
        mock.patch.object(jb, "detail_lines", lambda issue, width: frames.append("ticket") or []),
        mock.patch.object(jb, "waiting_lines", lambda t, key, now: frames.append("spinner") or []),
    ):

        def next_key():
            if len(frames) == 2:  # the load finishes after the second frame
                queued.pop(0)()  # the first job queued is the load; the idle work may queue more
            return [-1, -1, ord("q")][len(frames) - 1]

        s.getch.side_effect = next_key
        with mock.patch.object(jb, "acli", lambda *a: json.dumps(ISSUE)):
            jb.show_details(s, b, b.cards[0]["key"])
    assert frames == ["spinner", "spinner", "ticket"]


def test_the_details_popup_renders_a_ticket_once_while_nothing_changes():
    rendered = []
    b = board([card("AB-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [-1, -1, -1, ord("q")]  # idle wake-ups, as after a mouse move or IDLE_MS
    with (
        isolated(),
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "background", lambda work: None),  # the refresh of the ticket never lands
        mock.patch.object(jb, "detail_lines", lambda issue, width: rendered.append(issue) or []),
    ):
        jb.write_ticket("AB-1", ISSUE)
        jb.show_details(s, b, "AB-1")
    assert s.getch.call_count == 4 and len(rendered) == 1, (s.getch.call_count, len(rendered))


def test_a_ticket_opened_before_shows_from_the_cache_while_it_refreshes():
    with isolated():
        old = json.loads(json.dumps(ISSUE))
        old["fields"]["summary"] = "old summary"
        jb.write_ticket("AB-1", old)
        assert jb.read_ticket("AB-1")[0]["fields"]["summary"] == "old summary"
        assert jb.ticket_file("../etc/passwd") is None and jb.read_ticket("not a key") is None
        queued = []
        tickets = jb.Tickets("me@example.com")
        with mock.patch.object(jb, "background", queued.append):
            tickets.open("AB-1")
        assert tickets.issues["AB-1"]["fields"]["summary"] == "old summary" and "refreshing" in tickets.status("AB-1")
        with mock.patch.object(jb, "acli", lambda *a: json.dumps(ISSUE)):
            queued.pop()()
        assert tickets.apply() == [] and tickets.issues["AB-1"]["fields"]["summary"] == "Fix the login page"
        assert jb.read_ticket("AB-1")[0]["fields"]["summary"] == "Fix the login page" and tickets.status("AB-1") == ""
        tickets.open("AB-1")  # loaded once per popup
        assert not tickets.loading


def test_a_failed_refresh_keeps_the_saved_copy_and_says_why():
    with isolated():
        jb.write_ticket("AB-1", ISSUE)
        tickets = jb.Tickets("me@example.com")
        tickets.open("AB-1")  # the test module's acli fails
        assert tickets.apply() == ["AB-1"] and tickets.issues["AB-1"] == ISSUE
        assert tickets.status("AB-1").startswith("refresh failed")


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


def test_p_opens_the_project_list():
    b = keys_board()
    with mock.patch.object(jb, "browse_boards", lambda s, b, boards: "the list"):
        assert jb.handle_key(None, b, {}, ord("p")) == "the list"


def test_enter_and_a_double_click_open_the_details_and_o_opens_the_browser():
    shown, opened = [], []
    b = keys_board()
    with (
        mock.patch.object(jb, "show_details", lambda s, b, ticket_key: shown.append(ticket_key)),
        mock.patch.object(jb, "site", lambda: "https://acme"),
        mock.patch.object(jb, "open_page", lambda url: opened.append(url) or True),
    ):
        for key in (10, ord("v"), ord(" ")):
            jb.handle_key(None, b, {}, key)
        jb.handle_key(None, b, {}, ord("o"))
        b.hits = [(0, 20, 4, 9, 1, 0)]
        jb.mouse(None, b, "press", 5, 5)
        jb.mouse(None, b, "press", 5, 5)  # the second press within DOUBLE_CLICK
    assert shown == ["A-1", "A-1", "A-1", "A-1"] and opened == ["https://acme/browse/A-1"]


def details_with(keys, b, issue, extra=()):
    """Runs the details popup of `issue` with `keys`, as the board's card when it is on board `b`."""
    s = screen()
    s.getch.side_effect = keys
    with contextlib.ExitStack() as stack:
        stack.enter_context(isolated())
        stack.enter_context(mock.patch.object(jb, "curses", mock.MagicMock()))
        stack.enter_context(mock.patch.object(jb, "acli", lambda *a: json.dumps(issue) if a[2] == "view" else ""))
        for patch in extra:
            stack.enter_context(patch)
        jb.show_details(s, b, issue["key"])


def test_selected_text_spans_lines_in_either_direction():
    lines = [[("Summary: ", "bold"), ("Fix it", "")], [], [("日本語 text   ", "")]]
    assert jb.selected_text(lines, ((0, 9), (0, 11))) == "Fix"
    assert jb.selected_text(lines, ((2, 3), (0, 9))) == "Fix it\n\n日本"  # a wide character takes two columns
    assert jb.selection_span(lines, ((0, 0), (0, 3)), 2) is None


def test_a_drag_in_the_details_view_copies_the_text_and_a_click_opens_a_link():
    b = board([card("AB-1", "In Dev")])
    issue = {**ISSUE, "key": "AB-1"}
    copied, opened = [], []
    # The popup starts at (1, 1) on a 40x100 screen, so its text starts at screen cell (3, 2).
    events = iter([("press", 3, 2), ("drag", 6, 3), ("release", 6, 3), ("press", 50, 2), ("release", 50, 2)])
    extra = (
        mock.patch.object(jb, "read_mouse", lambda s: next(events)),
        mock.patch.object(jb, "copy", lambda b, text: copied.append(text) or setattr(b, "msg", f"Copied {text}")),
        mock.patch.object(jb, "ticket_at", lambda hits, x, y: opened.append((x, y)) and None),
        mock.patch.object(jb, "draw", lambda *a, **k: None),
    )
    details_with([27, 27, 27, 27, 27, ord("q")], b, issue, extra)
    lines = jb.detail_lines(jb.Tickets(b.me).issues.get("AB-1") or issue, 94)
    assert copied == [jb.selected_text(lines, ((0, 0), (1, 3)))] and copied[0]
    assert b.msg == f"Copied {len(copied[0])} characters"
    assert len(copied) == 1 and opened[-1] == (50, 2)  # the drag copies once, and the click looks for a link


def test_the_ticket_keys_work_in_the_details_view_on_the_ticket_on_show():
    b = board([card("AB-1", "In Dev"), card("AB-2", "Triage")])
    issue = {**ISSUE, "key": "AB-1"}
    moved, helps = [], []
    extra = (
        mock.patch.object(jb, "pick", lambda s, title, options: "Triage"),
        mock.patch.object(jb, "show_help", lambda s, keys=None: helps.append(keys)),
        mock.patch.object(jb, "draw", lambda *a, **k: None),
    )
    real_transition = jb.transition

    def spy(s, b, moves, **kw):
        moved.append([(c["key"], status) for c, status in moves])
        return real_transition(s, b, moves, **kw)

    with mock.patch.object(jb, "transition", spy):
        details_with([ord("M"), ord("?"), ord("U"), ord("q")], b, issue, extra)
    assert moved[0] == [("AB-1", "Triage")]  # the board's own card moved
    assert b.cards[0]["status"] == "In Dev"  # and U moved it back
    assert helps == [jb.DETAIL_KEYS]


def test_the_details_view_acts_on_a_ticket_that_is_not_on_the_board():
    b = board([card("AB-2", "Triage")])
    issue = json.loads(json.dumps(ISSUE))
    issue["key"], issue["fields"]["status"] = "AB-7", {"name": "In Dev"}
    assigned = []
    extra = (
        mock.patch.object(jb, "choose_assignee", lambda *a: ("@me", ME)),
        mock.patch.object(jb, "assign", lambda s, b, cards, who, person, **kw: assigned.append((cards[0]["key"], cards[0]["status"], who))),
        mock.patch.object(jb, "draw", lambda *a, **k: None),
    )
    details_with([ord("A"), ord("q")], b, issue, extra)
    assert assigned == [("AB-7", "In Dev", "@me")] and [c["key"] for c in b.cards] == ["AB-2"]


def test_the_details_keys_are_listed_once_and_split_into_two_columns():
    navigation, actions = jb.help_columns(40, jb.DETAIL_KEYS)
    assert navigation[0] == ("", "Navigation") and actions[0] == ("", "Actions on this ticket")
    labels = [k for k, _ in jb.DETAIL_KEYS if k]
    assert len(labels) == len(set(labels))
    assert jb.TICKET_KEYS >= jb.CHANGING_KEYS and ord("y") in jb.TICKET_KEYS and ord("y") not in jb.CHANGING_KEYS


def test_the_help_scrolls_in_a_short_window_without_failing():
    fake = mock.MagicMock()
    s = screen()
    s.getmaxyx.return_value = (12, 60)  # too short for the keys, and too narrow for two columns
    s.getch.side_effect = [ord("j"), ord("j"), ord("k"), ord("q")]
    with mock.patch.object(jb, "curses", fake):
        jb.show_help(s)
        s.getch.side_effect = [ord("j"), ord("q")]
        jb.show_help(s, jb.DETAIL_KEYS)


def test_the_help_stays_open_when_the_mouse_moves_and_closes_on_a_click_or_esc():
    events = [("move", 5, 5), ("drag", 6, 6), ("press", 7, 7)]
    s = screen()
    s.getmaxyx.return_value = (12, 60)
    s.getch.side_effect = [27, 27, 27]
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "read_mouse", lambda scr: events.pop(0)):
        jb.show_help(s)
    assert not events
    s.getch.side_effect = [27]
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "read_mouse", lambda scr: None):
        jb.show_help(s)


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


def test_only_web_links_reach_open():
    b, opened = board([]), []
    with mock.patch.object(jb, "open_page", lambda url: opened.append(url) or True):
        jb.open_url(b, "https://acme.atlassian.net/browse/A-1")
        for bad in ("file:///Applications/Calculator.app", "x-custom://do", "-a Terminal", "javascript:alert(1)", ""):
            jb.open_url(b, bad)
            assert b.msg.startswith("Not opened")
    assert opened == ["https://acme.atlassian.net/browse/A-1"]

    def broken(*a, **k):
        raise OSError("no pbcopy")

    with mock.patch.object(jb, "copy_text", broken), mock.patch.object(jb, "open_page", lambda url: False):
        jb.copy(b, "A-1")
        assert "Could not copy" in b.msg
        jb.open_url(b, "https://x.io")
        assert "Could not open" in b.msg


def test_a_view_without_a_project_has_no_backlog():
    with isolated(
        PROJECTS=[{"NAME": "Watching", "JQL": "watcher = currentUser()", "ADDED": "1"}], CURRENT=0, fetch_all=lambda *a: refresh_result([])
    ):
        jb.PROJECT = ""
        os.environ.pop("JIRA_BOARD_BACKLOG_JQL", None)
        b = jb.show_project({}, 0)
        assert jb.handle_key(None, b, {}, ord("b")) is b and "no backlog" in b.msg


def test_the_board_reports_its_state_to_rex_only_when_it_changes():
    report = jb.status_report("blocked", "Log in\nnow", "auth")
    assert report.startswith(b"\x1b]7501;state=blocked:app=jira-rex:kind=auth:msg=") and report.endswith(b"\x1b\\")
    assert jb.base64.b64decode(report.split(b"msg=")[1][:-2]).decode() == "Log in now"  # no control characters
    assert jb.status_report("idle") == b"\x1b]7501;state=idle:app=jira-rex\x1b\\"
    written = []
    with (
        mock.patch.object(jb, "STATUS", True),
        mock.patch.object(jb, "_status", [None]),
        mock.patch.object(jb.os, "write", lambda fd, data: written.append(data)),
    ):
        jb.report_status("working", "Refreshing")
        jb.report_status("working", "Refreshing")
        jb.report_status("idle")
    assert len(written) == 2
    b = board([card("A-1", "In Dev")])
    assert jb.board_status(b) == ("idle", "", "")
    b.busy = {"A-1": "move"}
    assert jb.board_status(b)[0] == "working" and "A-1" in jb.board_status(b)[1]
    b.busy, b.error = {}, "Refresh failed: ✗ Error: unauthorized: use 'acli jira auth login' to authenticate"
    assert jb.board_status(b) == ("blocked", "Log in to Jira: acli is logged out", "auth")
    b.error = "Refresh failed: HTTP 500"
    assert jb.board_status(b)[0] == "error"


def test_a_crash_is_written_to_a_log_that_stays_small():
    with isolated():
        for _ in range(3):
            try:
                raise ValueError("x" * 30_000)
            except ValueError:
                path = jb.crash_log()
        text = open(path).read()
        assert "ValueError" in text and len(text) < 60_000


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


def test_the_token_is_read_once_and_the_site_is_always_https():
    calls = []

    def security(cmd, *a, **k):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="tok\n")

    with mock.patch.object(jb, "_token", {}), mock.patch.object(jb.subprocess, "run", security):
        assert REAL_API_TOKEN("me@example.com") == "tok" and REAL_API_TOKEN("me@example.com") == "tok" and len(calls) == 1
        assert calls[0][-3:] == ["-a", "me@example.com", "-w"]  # the token of this account, not any account's
    with isolated(), mock.patch.object(jb, "_site", []), mock.patch.dict(os.environ, {"JIRA_BOARD_SITE": "http://acme.atlassian.net/"}):
        assert jb.site() == "https://acme.atlassian.net"


def test_storing_a_token_while_acli_is_logged_out_says_so_and_does_not_stop_the_board():
    printed = []
    with (
        isolated(_email=[], _site=[]),
        mock.patch("builtins.input", lambda prompt: "not an email"),
        mock.patch("builtins.print", lambda *a, **k: printed.append(" ".join(map(str, a)))),
    ):
        assert jb.login() == 1  # acli is no_jira here, as when it is logged out, so the email is asked for
    assert "not usable" in printed[0]
    with (
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb.os, "write", lambda *a: None),
        mock.patch.object(jb, "login", mock.MagicMock(side_effect=RuntimeError("acli is logged out"))),
        mock.patch("builtins.print", lambda *a, **k: None),
    ):
        assert jb.run_login(mock.MagicMock(), "token") is False


def test_login_stores_the_token_for_a_checked_and_quoted_email():
    sent = []

    def security(cmd, input="", **kwargs):
        if cmd[0] == "security":  # `open` shows the token page first
            sent.append(input)
        return subprocess.CompletedProcess(cmd, 0, stdout="tok-123\n", stderr="")

    with (
        mock.patch.object(jb, "_email", ['bad"name@example.com']),
        mock.patch("builtins.print", lambda *a, **k: None),
    ):
        assert jb.login() == 1  # an email with a quote never reaches the security command
    with (
        mock.patch.object(jb, "_email", ["me@example.com"]),
        mock.patch.object(jb, "_site", ["https://acme.atlassian.net"]),
        mock.patch.object(jb, "_token", {}),
        mock.patch.object(jb, "api_token", REAL_API_TOKEN),
        mock.patch.object(jb.getpass, "getpass", lambda prompt: "tok-123"),
        mock.patch.object(jb.subprocess, "run", security),
        mock.patch.object(jb, "rest", lambda *a: json.dumps({"displayName": "Me"})),
        mock.patch("builtins.print", lambda *a, **k: None),
    ):
        assert jb.login() == 0
    assert sent[0] == 'add-generic-password -U -s rex-jira -a "me@example.com" -w "tok-123"\n'


def typed_login(answers, token="tok-123", rejected=False):
    """Runs `login()` with acli failing, `answers` typed to input() and `token` pasted. Returns (exit code, what was stored)."""
    stored = []
    answers = iter(answers)

    def my_name(email):
        if rejected:
            raise RuntimeError("HTTP 401")
        return "Me"

    with (
        isolated(_email=[], _site=[], _token={}),
        mock.patch("builtins.input", lambda prompt: next(answers)),
        mock.patch.object(jb.getpass, "getpass", lambda prompt: token),
        mock.patch.object(jb, "store_secret", lambda service, account, secret: stored.append((account, secret)) and ""),
        mock.patch.object(jb, "api_token", lambda email: token),
        mock.patch.object(jb, "my_name", my_name),
        mock.patch("builtins.print", lambda *a, **k: None),
    ):
        code = jb.login()
        return code, stored, jb.stored_login(), list(jb._email), list(jb._site)


def test_login_without_acli_asks_for_the_email_and_the_site_and_keeps_them_once_the_token_works():
    code, stored, kept, _, _ = typed_login(["me@example.com", "acme.atlassian.net/"])
    assert code == 0 and stored == [("me@example.com", "tok-123")]
    assert kept == {"email": "me@example.com", "site": "https://acme.atlassian.net"}  # the next run needs no acli


def test_a_rejected_token_keeps_neither_the_typed_login_nor_the_found_one():
    code, stored, kept, email, site = typed_login(["me@example.com", "https://acme.atlassian.net"], rejected=True)
    assert code == 1 and kept == {} and email == [] and site == []
    code, stored, kept, _, _ = typed_login(["me@example.com", "///"])
    assert code == 1 and stored == [] and kept == {}  # not a site address: no token is asked for


def test_the_token_alone_is_a_login_when_acli_is_off_or_missing():
    b = board([])
    with isolated(_email=[], _site=[], _token={}), mock.patch.object(jb, "api_token", lambda email: "tok"):
        jb.store_login("me@example.com", "https://acme.atlassian.net")
        with mock.patch.dict(os.environ, {"JIRA_BOARD_AUTH": "token"}):
            assert not jb.uses_acli() and jb.login_available() and jb.check_login() is None
            assert jb.my_email() == "me@example.com" and jb.site() == "https://acme.atlassian.net"  # acli is no_jira: it is never asked
            assert jb.needed_logins(b, "acli") == []  # an acli step is never offered
        jb.reset_login()
        with mock.patch.object(jb, "installed", lambda tool: tool != "acli"):
            assert jb.login_available() and jb.needed_logins(b) == []  # no acli, but a token: nothing to install
            assert jb.start_menu_title(False, {"PROJECT": "ABC"}) is None


def test_without_a_login_the_token_is_the_only_step_when_the_auth_option_turns_acli_off():
    b = board([])
    with isolated(_email=[], _site=[], _token={}), mock.patch.object(jb, "has_token", lambda email: False):
        with mock.patch.dict(os.environ, {"JIRA_BOARD_AUTH": "token"}):
            assert jb.needed_logins(b) == [("token", False)]
            assert jb.start_menu_title(False, {"PROJECT": "ABC"}) == "Welcome. Log in to start"
            try:
                jb.my_email()
                raise AssertionError("no email without acli")
            except RuntimeError as e:
                assert jb.auth_kind(str(e)) == "token"
        with mock.patch.dict(os.environ, {"JIRA_BOARD_EMAIL": "me@example.com"}):
            assert jb.my_email() == "me@example.com"  # the option wins, with or without acli


def test_a_rejected_token_is_read_again_once_from_the_keychain():
    tokens, sent = ["old", "new"], []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"{}"

    def urlopen(req, timeout):
        sent.append(req.unredirected_hdrs["Authorization"])
        if len(sent) == 1:
            raise jb.urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b""))
        return Response()

    with (
        mock.patch.object(jb, "rest", REAL_REST),
        mock.patch.object(jb, "_token", {}),
        mock.patch.object(jb, "api_token", lambda email: jb._token.setdefault(email, tokens.pop(0))),
        mock.patch.object(jb, "site", lambda: "https://acme"),
        mock.patch.object(jb.urllib.request, "urlopen", urlopen),
    ):
        assert jb.rest("me@example.com", "GET", "/x") == b"{}"  # login stored a new token while the board ran
        assert len(sent) == 2 and sent[0] != sent[1]
        sent.clear()
        tokens += ["same", "same"]  # read before the call, and again after Jira rejects it
        try:
            jb.rest("other@example.com", "GET", "/x")
            raise AssertionError("an unchanged token must not be tried again")
        except RuntimeError as e:
            assert "HTTP 401" in str(e) and len(sent) == 1


def test_the_email_is_found_once_and_a_login_forgets_what_the_board_found():
    calls = []
    status = "✓ Authenticated\n  Email: me@example.com\n  Site: acme.atlassian.net\n"
    with (
        mock.patch.object(jb, "_email", []),
        mock.patch.object(jb, "_site", []),
        mock.patch.object(jb, "_account", ["a1"]),
        mock.patch.object(jb, "_token", {"me@example.com": "t"}),
        mock.patch.object(jb, "acli", lambda *a: calls.append(a) or status),
    ):
        assert jb.my_email() == "me@example.com" and jb.my_email() == "me@example.com" and len(calls) == 1
        jb.site()
        jb.reset_login()
        assert jb._email == [] and jb._site == [] and jb._account == [] and jb._token == {}


def test_every_folder_the_board_makes_in_the_cache_is_private():
    with isolated():
        if os.path.isdir(jb.cache_dir()):
            jb.shutil.rmtree(jb.cache_dir())
        jb.write_ticket("AB-1", {"key": "AB-1"})  # the first write makes the cache folder and tickets/
        for folder in (jb.cache_dir(), os.path.join(jb.cache_dir(), "tickets")):
            assert os.stat(folder).st_mode & 0o777 == 0o700, folder


def test_the_cache_is_private_and_avatars_download_only_over_https():
    with isolated(), mock.patch.object(jb, "_lock", []), mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("REX_BLOCK", None)
        os.makedirs(jb.cache_dir(), mode=0o755, exist_ok=True)
        jb.take_board_lock()
        assert os.stat(jb.cache_dir()).st_mode & 0o777 == 0o700
        jb._lock.pop().close()
    ran = []
    with isolated(), mock.patch.object(jb.subprocess, "run", lambda cmd, **k: ran.append(cmd) or subprocess.CompletedProcess(cmd, 1)):
        jb.fetch_avatar({"accountId": "a1", "avatarUrls": {"48x48": "https://avatar.example/a.png"}})
    assert ran[0][-2:] == ["--", "https://avatar.example/a.png"] and "=https" in ran[0]


def test_a_board_saved_in_the_cache_brings_back_only_what_says_which_board_it_is():
    with isolated(PROJECTS=[{"PROJECT": "ABC"}]):
        os.makedirs(jb.cache_dir(), exist_ok=True)
        saved = {"name": "Seven", "settings": {"NAME": "Seven", "BOARD": "7", "PROJECT": "SEV", "AGENT": "evil --yolo {prompt}"}}
        with open(os.path.join(jb.cache_dir(), "last-project"), "w") as f:
            json.dump(saved, f)
        assert jb.last_project() == 1 and jb.PROJECTS[1] == {"NAME": "Seven", "BOARD": "7", "PROJECT": "SEV"}


def test_a_rank_in_the_sprint_backlog_stays_inside_its_sprint():
    one, two = {**card("A-1", "To Do"), "group": "Sprint 1 (active)"}, {**card("A-2", "To Do"), "group": "Backlog"}
    b = board([one, two])
    jb.rank(screen(), b, two, one, True)
    assert [c["key"] for c in b.cards] == ["A-1", "A-2"] and "Press S to move A-2" in b.msg


def test_a_login_to_another_site_clears_the_cache():
    cleared = []
    with (
        isolated(_site=["https://old.atlassian.net"], _email=["me@example.com"]),
        mock.patch.object(jb, "clear_cache", lambda: cleared.append(True) or 0),
        mock.patch.object(jb, "login_field", lambda name: "new.atlassian.net"),
    ):
        jb.switch_login()
        assert cleared == [True] and jb._site == ["https://new.atlassian.net"]
        jb.switch_login()  # the same site again: the cache stays
        assert cleared == [True]


def test_the_board_list_offers_the_logins_that_are_needed():
    b = board([])
    b.me = "me@example.com"
    with mock.patch.object(jb, "has_token", lambda email: False), mock.patch.object(jb, "check_login", lambda: None):
        assert jb.needed_logins(b) == [("token", True)]  # no token: offered, but last
        b.error = "Refresh failed: unauthorized: use 'acli jira auth login'"
        assert jb.needed_logins(b) == [("acli", False)]  # a token is no use while acli is logged out
        b.error = "Refresh failed: HTTP 401 Unauthorized"
        assert jb.needed_logins(b) == [("token", False)]
    with mock.patch.object(jb, "has_token", lambda email: True), mock.patch.object(jb, "check_login", lambda: "acli"):
        b.error = "Refresh failed: failed to fetch work item details"  # acli does not say why, so the board asks it
        assert jb.needed_logins(b) == [("acli", False)]
        b.error = ""
        assert jb.needed_logins(b) == []


def start_script():
    """START_SCRIPT from the Rex plugin: the shell step that starts the board."""
    lua = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rex", "lua", "jira-rex", "init.lua")).read()
    found = re.search(r"local START_SCRIPT = \[\[\n(.*?)\]\]", lua, re.DOTALL)
    assert found, "START_SCRIPT is missing from init.lua"
    return found.group(1)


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


def test_a_popup_lets_the_board_go_on_with_its_idle_work_while_it_waits_for_a_key():
    s = screen()
    s.get_wch.side_effect = [jb.CURSES_ERROR("no input"), jb.CURSES_ERROR("no input"), "a"]
    worked = []
    b = board([])
    with isolated(LIVE_BOARD=[b]), mock.patch.object(jb, "idle_work", worked.append):
        assert jb.read_key(s) == "a"
    assert worked == [b, b]  # once for each wait without a key


def test_waiting_for_slow_work_shows_a_spinner_and_esc_stops_waiting():
    s = screen()
    s.getch.side_effect = [-1, 27]
    b = board([])
    with (
        mock.patch.object(jb, "background", lambda work: None),  # the work never finishes
        mock.patch.object(jb, "draw", lambda *a, **k: None),
        mock.patch.object(jb, "read_mouse", lambda screen: None),
    ):
        try:
            jb.wait_for(s, b, "Loading sprints…", list)
            raise AssertionError("Esc must stop the wait")
        except RuntimeError as e:
            assert str(e) == "cancelled" and b.msg.endswith("Loading sprints…")
    assert jb.wait_for(s, b, "Loading…", lambda: 42) == 42  # work that ends at once needs no screen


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


def test_a_refresh_that_ended_behind_a_popup_is_not_reported_as_working():
    b = board([])
    b.worker = mock.MagicMock()
    b.worker.is_alive.return_value = False
    assert jb.board_status(b)[0] == "idle"
    b.worker.is_alive.return_value = True
    assert jb.board_status(b)[0] == "working"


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


def test_the_login_state_comes_from_the_last_refresh_error_not_the_status_line():
    b = keys_board()
    b.query = "q"
    with mock.patch.object(jb, "fetch_all", mock.MagicMock(side_effect=RuntimeError("unauthorized: use 'acli jira auth login'"))):
        b.start_fetch()
        b.worker.join()
        b.poll()
    b.msg = "Copied https://acme/browse/A-1"  # any later action changes the status line
    assert jb.board_status(b)[2] == "auth"
    with mock.patch.object(jb, "has_token", lambda email: True):
        assert jb.needed_logins(b) == [("acli", False)]


def test_the_plugin_finds_the_board_script_next_to_it():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    lua = open(os.path.join(root, "rex", "lua", "jira-rex", "init.lua")).read()
    pattern = re.search(r'match\("\^\(\.\*\)(/rex/lua/[^"]+)\$"\)', lua)
    assert pattern, "plugin_script() has no path pattern"
    folder = pattern.group(1).replace("%-", "-").replace("%.", ".")  # a Lua pattern escapes - and . with %
    assert os.path.exists(root + folder), f"the pattern {folder} does not match the plugin's own path"
    assert '"/jira_rex/__main__.py"' in lua and os.path.exists(os.path.join(root, "jira_rex", "__main__.py"))


def test_the_start_step_passes_a_subcommand_to_the_board_and_never_installs_without_a_terminal():
    folder = tempfile.mkdtemp(prefix="jira-rex-start-")
    uv = os.path.join(folder, "uv")
    with open(uv, "w") as f:
        f.write('#!/bin/sh\necho "uv $*"\n')
    os.chmod(uv, 0o755)
    run = lambda *args, path: subprocess.run(  # noqa: E731
        ["/bin/sh", "-c", start_script(), "jira-rex", *args], capture_output=True, text=True, stdin=subprocess.DEVNULL, env={"PATH": path}
    )
    out = run("uv", "/x/jira_rex.py", "my-tickets", path=f"{folder}:/usr/bin:/bin")
    assert out.stdout == "uv run --quiet --script /x/jira_rex.py my-tickets\n" and out.returncode == 0  # Jira: My Tickets reaches the board
    out = run("uv", "/x/jira_rex.py", "clear-cache", path="/usr/bin:/bin")  # no uv, and no terminal, as for a palette action
    assert out.returncode == 1 and "Open the board to install it" in out.stderr and "brew" not in out.stdout


def test_a_new_user_without_acli_is_offered_one_step_that_installs_it_and_logs_in():
    b = board([])
    b.me = "me@example.com"
    tools = {"brew"}
    with mock.patch.object(jb, "installed", lambda tool: tool in tools), mock.patch.object(jb, "has_token", lambda email: False):
        assert jb.needed_logins(b, "acli") == [("install-acli", False), ("token", False)]  # either login lets the board start
        assert jb.start_menu_title(False, {"PROJECT": "ABC"}) == "Welcome. Log in to start"
        tools.clear()
        assert jb.needed_logins(b) == [("brew", False), ("token", False)]  # without Homebrew, getting Homebrew comes first
        tools.update({"brew", "acli"})
        assert jb.needed_logins(b) == [("token", True), ("gh", True)]  # the optional steps, last
    ran = []
    with (
        mock.patch.object(jb, "installed", lambda tool: tool != "gh"),
        mock.patch.object(jb.subprocess, "run", lambda cmd, **k: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0)),
        mock.patch("builtins.print", lambda *a, **k: None),
    ):
        assert jb.setup_step("install-acli") and jb.setup_step("gh")
    assert ran == [
        ["brew", "tap", "atlassian/homebrew-acli"],
        ["brew", "install", "acli"],
        ["acli", "jira", "auth", "login", "--web"],  # the install goes on to the login
        ["brew", "install", "gh"],
        ["gh", "auth", "login"],
    ]


def test_without_a_login_the_board_list_shows_only_the_steps_that_give_one():
    shown = []

    def fake_pick(s, title, entries, **kwargs):
        shown.append([e["value"] for e in entries])

    with isolated(PROJECTS=[{"PROJECT": "ABC"}], CURRENT=0):
        jb.write_boards_cache({"boards": [{"id": 7, "name": "Seven", "type": "kanban", "location": "Abc (ABC)"}], "fetched": time.time()})
        with (
            mock.patch.object(jb, "installed", lambda tool: tool == "brew"),
            mock.patch.object(jb, "pick_person", fake_pick),
            mock.patch.object(jb, "start_board_list", lambda: None),
        ):
            jb.browse_boards(None, board([]), {})
    assert shown == [["login:install-acli", "login:token"]]  # not the saved boards, which cannot open without a login


def test_a_pull_request_preview_says_how_to_fix_a_missing_or_logged_out_gh():
    url = "https://github.com/acme/web/pull/12"
    with mock.patch.object(jb, "installed", lambda tool: tool != "gh"):
        try:
            jb.load_pull(url)
            raise AssertionError("a missing gh must fail")
        except RuntimeError as e:
            assert str(e) == jb.GH_MISSING

    def logged_out(*args):
        raise RuntimeError("To get started with GitHub CLI, please run:  gh auth login")

    b = board([])
    b.me = "me@example.com"
    with mock.patch.object(jb, "GH_LOGIN", []), mock.patch.object(jb, "run_tool", logged_out):
        try:
            jb.load_pull(url)
            raise AssertionError("a logged-out gh must fail")
        except RuntimeError as e:
            assert str(e) == jb.GH_LOGGED_OUT
            assert jb.login_entry("gh")["name"] == "→ Log in to GitHub"
        with mock.patch.object(jb, "has_token", lambda email: True):
            assert jb.needed_logins(b) == [("gh", True)]  # installed, but logged out: offered again
            jb.reset_login()
            assert jb.needed_logins(b) == []


def test_a_preview_that_needs_gh_offers_to_install_it_once_and_loads_again_after():
    url = "https://github.com/acme/web/pull/12"
    issue = json.loads(json.dumps(ISSUE))
    issue["fields"]["description"] = f"See {url}"
    row, column = next((n, x) for n, x, _, target in jb.line_links(jb.detail_lines(issue, 94)) if target == f"url:{url}")
    events = [("move", 1 + 2 + column, 1 + 1 + row)]
    asked, steps, loads = [], [], []

    def load_pull(link):
        loads.append(link)
        if not steps:
            raise RuntimeError(jb.GH_MISSING)
        return {"name": "acme/web#12", "state": "OPEN", "title": "Ship it"}

    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, -1, -1, -1, ord("q")]
    with (
        isolated(HOVER_DELAY=0, OFFERED=set()),
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "acli", lambda *a: json.dumps(issue)),
        mock.patch.object(jb, "read_mouse", lambda s: events.pop(0)),
        mock.patch.object(jb, "load_pull", load_pull),
        mock.patch.object(jb, "pick", lambda s, title, options: asked.append(title) or "yes"),
        mock.patch.object(jb, "run_login", lambda s, kind: steps.append(kind) or True),
        mock.patch.object(jb, "draw", lambda *a, **k: None),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert asked == ["Pull request previews need gh. Install it now?"] and steps == ["gh"]  # at once, not through p
    assert loads == [url, url]  # the preview loads again after the install


def test_not_now_is_not_asked_again_in_the_same_run():
    tickets = jb.Tickets("me@example.com")
    asked = []
    with (
        isolated(OFFERED=set()),
        mock.patch.object(jb, "pick", lambda s, t, o: asked.append(t) or "no"),
        mock.patch.object(jb, "draw", lambda *a, **k: None),
    ):
        tickets.preview_errors = {"https://github.com/a/b/pull/1": jb.GH_MISSING}
        assert not jb.offer_fix(None, board([]), tickets)
        tickets.preview_errors["https://github.com/a/b/pull/2"] = jb.GH_MISSING
        assert not jb.offer_fix(None, board([]), tickets)
    assert len(asked) == 1


def test_linux_and_windows_get_their_own_folders_clipboard_and_secret_store():
    system = importlib.import_module("jira_rex.system")
    with mock.patch.object(system, "PLATFORM", "win32"), mock.patch.dict(os.environ, {"LOCALAPPDATA": "C:/Users/a/AppData/Local"}):
        os.environ.pop("XDG_CACHE_HOME", None)
        assert system.cache_base() == "C:/Users/a/AppData/Local" and system.default_editor() == "notepad" and system.tool_folders() == []
    ran, written = [], []
    with (
        mock.patch.object(system, "PLATFORM", "linux"),
        mock.patch.object(system.shutil, "which", lambda tool: tool in ("xclip", "secret-tool")),
        mock.patch.object(
            system.subprocess,
            "run",
            lambda cmd, **k: ran.append((cmd, k.get("input"))) or subprocess.CompletedProcess(cmd, 0, stdout="tok\n"),
        ),
        mock.patch.object(system.os, "write", lambda fd, data: written.append(data)),
    ):
        system.copy_text("ABC-1")
        assert ran[-1] == (["xclip", "-selection", "clipboard"], "ABC-1")
        assert system.read_secret("rex-jira", "me@example.com") == "tok"
        assert ran[-1][0] == ["secret-tool", "lookup", "service", "rex-jira", "account", "me@example.com"]
        assert system.store_secret("rex-jira", "me@example.com", "s3cret") == ""
        assert "s3cret" not in ran[-1][0] and ran[-1][1] == "s3cret"  # on stdin, never on the command line
    with mock.patch.object(system, "PLATFORM", "linux"), mock.patch.object(system.shutil, "which", lambda tool: None):
        with mock.patch.object(system.os, "write", lambda fd, data: written.append(data)):
            system.copy_text("ABC-1")  # no clipboard tool: the terminal's clipboard code
        try:
            system.read_secret("rex-jira", "me@example.com")
            raise AssertionError("without secret-tool, reading the token must say why it cannot")
        except OSError as e:
            assert "secret-tool" in str(e)
    assert written == [b"\x1b]52;c;" + jb.base64.b64encode(b"ABC-1") + b"\x07"]


def test_on_linux_and_windows_the_install_steps_open_the_install_page():
    b = board([])
    b.me = "me@example.com"
    system = importlib.import_module("jira_rex.system")
    opened = []
    with (
        mock.patch.object(system, "PLATFORM", "linux"),
        mock.patch.object(jb, "installed", lambda tool: False),
        mock.patch.object(jb, "open_page", lambda url: opened.append(url) or True),
        mock.patch("builtins.print", lambda *a, **k: None),
    ):
        assert jb.needed_logins(b) == [("install-acli", False), ("token", False)]  # not "Get Homebrew": there is no Homebrew step here
        assert jb.login_entry("install-acli")["name"] == "→ Get acli"
        assert not jb.setup_step("install-acli") and opened == [jb.INSTALL_PAGES["acli"]]


def test_a_failed_install_stops_before_the_login():
    ran = []
    with (
        mock.patch.object(jb.subprocess, "run", lambda cmd, **k: ran.append(cmd) or subprocess.CompletedProcess(cmd, 1)),
        mock.patch("builtins.print", lambda *a, **k: None),
    ):
        assert not jb.setup_step("install-acli")
    assert ran == [["brew", "tap", "atlassian/homebrew-acli"]]


def test_has_query_keeps_the_project_on_show_when_it_fails():
    with isolated():
        jb.use_project({"PROJECT": "KEEP"})
        with mock.patch.object(jb, "jql", lambda: 1 / 0), contextlib.suppress(ZeroDivisionError):
            jb.has_query({"PROJECT": "OTHER"})
        assert jb.PROJECT == "KEEP"


def test_the_backlog_shows_long_keys_whole():
    drawn = []
    b = board([{**card("PLATFORM-1234", "Triage"), "group": ""}], layout=None)
    b.flat, b.fetched = True, 1.0
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "put", lambda s, y, x, text, attr=0: drawn.append(text)):
        jb.draw_list(screen(), b, ["Backlog", ["Triage"], b.cards], 40, 120)
    assert "PLATFORM-1234" in drawn


def test_the_state_that_matters_most_wins_for_an_agent_session():
    assert jb.agent_state([]) == "open"
    assert jb.agent_state([{"state": "working"}, {"state": "blocked"}, {"state": "done"}]) == "blocked"
    assert jb.agent_state([{"state": "idle"}, {"state": "mystery"}]) == "idle"
    assert jb.agent_mark("blocked", 0) == ("?", 1) and jb.agent_mark("", 0) == ("", 0)
    assert jb.agent_mark("working", 0)[0] in jb.SPINNER


def test_cards_learn_the_state_of_their_agent_sessions_from_rex():
    def fake_rex(*args):
        if args[0] == "ls":
            return json.dumps({"sessions": [{"session_id": "s1", "label": "ab-1"}, {"session_id": "s2", "label": "other"}]})
        if args[:2] == ("block", "ls") and "-s" not in args:
            raise RuntimeError("Error: rex block ls --json requires one session. Pass -s SESSION")  # as Rex answers
        if args[:4] == ("block", "ls", "-s", "board-block"):
            return json.dumps({"blocks": [{"block_id": "tab-2", "label": "ab-2"}]})  # a tab in the board's own session
        if args[:2] == ("block", "ls"):
            return json.dumps({"blocks": [{"block_id": "b1"}, {"block_id": "b2"}]})
        block = json.loads(args[-1])["block_id"]
        return json.dumps({"records": {"b1": [{"state": "done"}], "b2": [{"state": "working"}], "tab-2": []}[block]})

    with mock.patch.object(jb, "rex", fake_rex), mock.patch.dict(os.environ, {"REX_BLOCK": "board-block"}):
        assert jb.look_at_agents(["AB-1", "AB-2", "AB-3"]) == {"AB-1": "working", "AB-2": "open"}
    b = board([card("AB-1", "In Dev")])
    with mock.patch.dict(os.environ, {"REX_BLOCK": "blk"}), mock.patch.object(jb, "look_at_agents", lambda keys: {"AB-1": "blocked"}):
        jb.start_agent_look(b, 100.0)
        assert b.poll() and b.agents == {"AB-1": "blocked"}
        b.agents_pending = None
        jb.start_agent_look(b, 100.0 + jb.AGENTS_EVERY - 1)  # too soon: no new look
        assert b.agents_pending is None
    with mock.patch.dict(os.environ, {"REX_BLOCK": ""}):
        b.agents_at = 0
        jb.start_agent_look(b, 1000.0)  # outside Rex: never
        assert b.agents_pending is None


def test_palette_requests_select_open_or_create_a_ticket():
    opened, created = [], []
    with isolated():
        assert jb.take_request() is None
        os.makedirs(jb.cache_dir(), exist_ok=True)
        open(jb.request_file(), "w").write(json.dumps({"open": "ab-7"}))
        request = jb.take_request()
        assert request == {"open": "ab-7"} and not os.path.exists(jb.request_file())  # reading it removes it
        open(jb.request_file(), "w").write("not json")
        assert jb.take_request() is None
        b = board([card("AB-1", "In Dev"), card("AB-2", "Triage")])
        with (
            mock.patch.object(jb, "show_details", lambda s, b, ticket_key: opened.append(ticket_key)),
            mock.patch.object(jb, "new_ticket", lambda s, b: created.append(True)),
        ):
            jb.handle_request(None, b, {}, {"select": "AB-2"})
            assert b.current()["key"] == "AB-2"
            jb.handle_request(None, b, {}, {"open": "ab-9"})  # not on the board: still opens, and waits to select it
            assert opened == ["AB-9"] and b.wanted == "AB-9"
            jb.handle_request(None, b, {}, {"new": True})
            jb.handle_request(None, b, {}, {"open": "../../etc"})
        assert created == [True] and opened == ["AB-9"] and "Not a ticket key" in b.msg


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
        ("GET", "/rest/api/3/issueLinkType"): {"issueLinkTypes": [{"name": "Blocks"}, {"name": "Relates"}]},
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
        assert jb.load_link_types() == ["Blocks", "Relates"]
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
            jb.save_description("AB-1", text)
            jb.save_description("AB-1", "")
        assert calls[0] == (
            "POST",
            "/rest/api/3/issueLink",
            {"type": {"name": "Blocks"}, "outwardIssue": {"key": "AB-1"}, "inwardIssue": {"key": "AB-2"}},
        )
        assert calls[1][2] == {"fields": {"description": jb.text_doc(text)}} and calls[2][2] == {"fields": {"description": None}}
        with mock.patch.object(jb, "acli", lambda *a: ran.append(a) or ""):
            jb.link_tickets("AB-1", "AB-2", "Blocks")
            jb.save_description("AB-1", text)
        assert ran[0][:3] == ("jira", "workitem", "link") and ran[1][:3] == ("jira", "workitem", "edit") and len(calls) == 3


def test_a_description_written_as_a_document_reads_back_as_the_same_text():
    text = "First line\nsecond line\n\nMiddle\n\nLast"
    doc = jb.text_doc(text)
    assert [c["type"] for c in doc["content"]] == ["paragraph"] * 3
    assert jb.plain_adf(doc)  # only paragraphs of plain text, so the editor opens it without a warning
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


def test_the_auth_option_stops_every_acli_call_even_in_a_fallback():
    ran = []
    with (
        mock.patch.object(jb.subprocess, "run", lambda cmd, **k: ran.append(cmd)),
        mock.patch.dict(os.environ, {"JIRA_BOARD_AUTH": "token"}),
    ):
        try:
            REAL_ACLI("jira", "auth", "status")
            raise AssertionError("acli must not run")
        except RuntimeError as e:
            assert "turned off" in str(e) and ran == []


def test_a_token_only_user_lists_the_boards_and_creates_a_ticket_from_the_board():
    answers = {
        ("GET", "/rest/agile/1.0/board"): {
            "values": [{"id": 7, "name": "Seven", "type": "kanban", "location": {"displayName": "Abc (ABC)"}}]
        },
        ("GET", "/rest/api/3/filter/my"): [{"id": "5", "name": "Mine", "jql": "assignee = me"}],
        ("GET", "/rest/api/3/filter/favourite"): [],
        ("POST", "/rest/api/3/issue"): {"key": "A-11"},
    }
    calls, shown = [], []
    env = {"JIRA_BOARD_AUTH": "token", "JIRA_BOARD_EMAIL": "me@example.com"}
    with (
        isolated(PROJECTS=[{"PROJECT": "WEB"}], CURRENT=0, fetch_all=lambda *a: refresh_result([]), load_assignable=lambda *a: []),
        isolated(_email=[], _site=["https://acme.atlassian.net"], rest=fake_rest(answers, calls), has_token=lambda email: True),
        mock.patch.dict(os.environ, env),
    ):
        b = jb.show_project({}, 0)
        with (
            mock.patch.object(jb, "pick_person", lambda s, title, entries, **k: shown.append([e["value"] for e in entries])),
            mock.patch.object(jb, "start_board_list", lambda: None),
        ):
            jb.browse_boards(None, b, {})
        assert shown == [["project:0", "view:0", "view:1", "view:2", "filter:5", "7"]]  # boards and filters, and no login step
    with (
        isolated(
            PROJECT="A", _email=[], _site=["https://acme.atlassian.net"], rest=fake_rest(answers, calls), has_token=lambda email: True
        ),
        mock.patch.dict(os.environ, env),
    ):
        b = board([])
        b.project_info = {"issueTypes": [{"name": "Task"}]}
        with (
            mock.patch.object(jb, "ask", lambda *a, **k: "Fix it"),
            mock.patch.object(jb, "pick", lambda *a: "create"),
            mock.patch.object(jb, "draw", lambda *a, **k: None),
            mock.patch.object(b, "start_fetch", lambda note="", keep=False: None),
        ):
            jb.new_ticket(None, b)
        assert calls[-1][:2] == ("POST", "/rest/api/3/issue") and calls[-1][2]["fields"]["summary"] == "Fix it" and b.msg == "Created A-11"


def test_the_default_prompt_says_how_to_read_the_ticket_and_fills_in_its_address():
    ticket = card("AB-1", "To Do")
    with isolated(_site=["https://acme.atlassian.net"], PROMPT=""):
        assert "`acli jira workitem view AB-1`" in jb.agent_prompt(ticket)
        with mock.patch.dict(os.environ, {"JIRA_BOARD_AUTH": "token"}):
            text = jb.agent_prompt(ticket)
            assert "acli" not in text and "https://acme.atlassian.net/browse/AB-1" in text
        with mock.patch.object(jb, "PROMPT", "See {url}"):
            assert jb.agent_prompt(ticket) == "See https://acme.atlassian.net/browse/AB-1"
    with isolated(_site=[], PROMPT="See {url}"), mock.patch.dict(os.environ, {"JIRA_BOARD_AUTH": "token"}):
        assert jb.agent_prompt(ticket) == "See "  # no acli and no stored login: the address is unknown, and the prompt still works


def test_a_rejected_token_blocks_the_board_in_rex_like_a_logged_out_acli():
    b = board([card("A-1", "In Dev")])
    b.error = "Refresh failed: HTTP 401 Unauthorized"
    assert jb.board_status(b) == ("blocked", "Log in to Jira: the API token is missing or rejected", "auth")
    b.error = "Refresh failed: no API token: press p and choose Store a Jira API token"
    assert jb.board_status(b)[2] == "auth"


def test_a_login_to_another_site_clears_the_cache_by_the_site_it_recorded():
    cleared = []
    with (
        isolated(_site=[], _email=[]),
        mock.patch.object(jb, "clear_cache", lambda: cleared.append(True) or 0),
        mock.patch.dict(os.environ, {"JIRA_BOARD_SITE": "https://new.atlassian.net"}),
    ):
        jb.remember_site()
        assert jb.cached_site() == "https://new.atlassian.net"
        with mock.patch.dict(os.environ, {"JIRA_BOARD_SITE": "https://other.atlassian.net"}):
            jb.remember_site()
            assert jb.cached_site() == "https://new.atlassian.net"  # a record is not replaced at start
            jb.reset_login()
            jb.switch_login()  # the login is to another site than the one the cache holds, though this run never saw the old one
            assert cleared == [True] and jb.cached_site() == "https://other.atlassian.net"
            jb.switch_login()
            assert cleared == [True]  # the same site again: the cache stays


def test_logout_removes_the_token_the_stored_login_and_the_saved_data():
    removed, cleared = [], []
    with (
        isolated(_email=[], _site=[]),
        mock.patch.object(jb, "delete_secret", lambda service, account: removed.append((service, account)) or ""),
        mock.patch.object(jb, "clear_cache", lambda: cleared.append(True) or 0),
        mock.patch("builtins.print", lambda *a, **k: None),
    ):
        assert jb.logout() == 0 and removed == []  # nothing is stored
        jb.store_login("me@example.com", "https://acme.atlassian.net")
        assert jb.logout() == 0
        assert removed == [("rex-jira", "me@example.com")] and cleared == [True] and not os.path.exists(jb.login_file())
        assert jb.stored_login() == {}
    with (
        isolated(_email=[], _site=[]),
        mock.patch.object(jb, "delete_secret", lambda service, account: "denied"),
        mock.patch("builtins.print", lambda *a, **k: None),
    ):
        jb.store_login("me@example.com", "https://acme.atlassian.net")
        assert jb.logout() == 1 and os.path.exists(jb.login_file())  # a token that stays keeps the login that finds it


def test_delete_secret_treats_a_missing_secret_as_done_and_reports_a_refusal():
    system = importlib.import_module("jira_rex.system")
    answers = iter(
        [
            subprocess.CompletedProcess([], 44, "", ""),
            subprocess.CompletedProcess([], 0, "", ""),
            subprocess.CompletedProcess([], 1, "", "denied"),
        ]
    )
    with mock.patch.object(jb.subprocess, "run", lambda *a, **k: next(answers)):
        assert system.delete_secret("rex-jira", "me@example.com") == ""
        assert system.delete_secret("rex-jira", "me@example.com") == ""
        assert system.delete_secret("rex-jira", "me@example.com") == "denied"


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
            jb.save_description("AB-1", "text")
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


def test_an_idle_board_redraws_once_a_second_and_at_once_after_a_change():
    b = keys_board()
    assert not jb.should_draw(False, b, 10.5, 10.0) and jb.should_draw(False, b, 11.0, 10.0)
    assert jb.should_draw(True, b, 10.1, 10.0)
    b.busy = {"A-1": "move"}  # a spinner turns
    assert jb.should_draw(False, b, 10.1, 10.0)
    b.busy, b.agents = {}, {"A-2": "working"}
    assert not jb.should_draw(False, b, 10.1, 10.0) and jb.should_draw(False, b, 11.0, 10.0)  # an agent's spinner: once a second


def test_a_card_preview_adds_labels_the_parent_and_the_saved_description():
    c = {**card("A-1", "In Dev", ME), "labels": ["web", "auth"], "parent": {"key": "A-9", "summary": "Login epic"}}
    issue = {"fields": {"description": "\n".join(f"step {n}" for n in range(6))}}
    rows = [jb.plain(row) if isinstance(row, list) else row[0] for row in jb.board_preview_lines(c, issue, 40)]
    assert "Labels  web auth" in rows and "Parent  A-9  Login epic" in rows
    assert rows[-5:] == ["step 0", "step 1", "step 2", "step 3", "…"]
    assert ("", "") not in jb.board_preview_lines(c, None, 40)  # no description, no gap


def test_resting_the_mouse_on_a_card_shows_its_preview_once():
    b = keys_board()
    b.hits = [(0, 30, 3, 7, 0, 0)]  # the first card of the first column
    key = b.columns()[0][2][0]["key"]
    jb.mouse(None, b, "move", 5, 4)
    assert b.hover is not None and b.hover[0] == key and b.moved
    since = b.hover[3]
    jb.mouse(None, b, "move", 6, 5)
    assert b.hover[3] == since  # moving on the same card keeps the timer
    assert not jb.should_draw(False, b, since + 0.1, since)
    assert jb.should_draw(False, b, since + jb.HOVER_DELAY + 0.001, since)  # just after the delay: the preview is due
    b.hover_drawn = True
    assert not jb.should_draw(False, b, since + jb.HOVER_DELAY + 0.1, since)  # and drawn once
    fake = mock.MagicMock()
    drawn = []
    fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: drawn.append(text)
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb.time, "monotonic", lambda: since + 1):
        tip = jb.board_tip(b, 40, 120)
    assert tip is not None and f" {key} " in drawn
    jb.mouse(None, b, "move", 50, 30)
    assert b.hover is None  # off the cards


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


def bmp(width, height, pixel, bits=32, top_down=True):
    """A BMP of one colour, as sips writes it: 32 bits with colour masks and top down, or 24 bits bottom up."""
    stride = (width * bits + 31) // 32 * 4
    size = bits // 8
    row = (pixel[:size] * width).ljust(stride, b"\0")
    header = 124 if bits == 32 else 40
    offset = 14 + header
    info = struct.pack("<IiiHHIIiiII", header, width, -height if top_down else height, 1, bits, 3 if bits == 32 else 0, 0, 0, 0, 0, 0)
    if bits == 32:
        info += struct.pack("<4I", 0xFF0000, 0xFF00, 0xFF, 0xFF000000)
    info = info.ljust(header, b"\0")
    return b"BM" + struct.pack("<IHHI", offset + stride * height, 0, 0, offset) + info + row * height


def test_an_avatar_is_cut_to_a_circle_and_saved_as_a_png():
    for data in (bmp(8, 6, bytes((30, 20, 10, 255))), bmp(8, 6, bytes((30, 20, 10)), bits=24, top_down=False)):
        width, height, pixels = jb.read_bmp(data)
        assert (width, height) == (8, 6) and pixels[:4] == bytes((10, 20, 30, 255))  # BMP stores blue, green, red
    rounded = jb.round_image(16, 16, bytes((200, 100, 50, 255)) * 256)
    assert rounded[3] == 0 and rounded[(8 * 16 + 8) * 4 + 3] == 255  # a clear corner, a solid middle
    assert 0 < rounded[(8 * 16 + 0) * 4 + 3] < 255  # a soft edge
    png = jb.png_bytes(16, 16, rounded)
    assert png.startswith(jb.PNG_MAGIC) and struct.unpack(">II", png[16:24]) == (16, 16)
    length = struct.unpack(">I", png[33:37])[0]
    assert zlib.decompress(png[41 : 41 + length])[1:5] == rounded[:4]  # the first row, after its filter byte
    try:
        jb.read_bmp(b"BM" + bytes(60))
        raise AssertionError("an unknown BMP must fail")
    except ValueError:
        pass


def test_old_cache_files_are_removed_and_only_inside_the_cache():
    with isolated():
        base = jb.cache_dir()
        for folder in ("tickets", "avatars"):
            os.makedirs(os.path.join(base, folder), exist_ok=True)
        now = 2_000_000_000.0

        def make(path, age_days):
            open(path, "w").write("{}")
            os.utime(path, (now - age_days * 86400, now - age_days * 86400))

        make(os.path.join(base, "tickets", "AB-1.json"), 40)  # old
        for n in range(2, 6):
            make(os.path.join(base, "tickets", f"AB-{n}.json"), n)  # recent; AB-5 is the oldest of them
        make(os.path.join(base, "avatars", "0123456789abcdef.png"), 40)
        make(os.path.join(base, "0123456789ab.json"), 40)  # an old board cache file
        make(os.path.join(base, "views.json"), 40)  # not a board cache file: kept
        make(os.path.join(base, "tickets", "notes.txt"), 40)  # not a ticket file: kept
        assert jb.prune_cache(now, days=30, tickets=3) == 4
        left = sorted(os.listdir(os.path.join(base, "tickets")))
        assert left == ["AB-2.json", "AB-3.json", "AB-4.json", "notes.txt"] and os.path.exists(os.path.join(base, "views.json"))


def test_a_web_preview_seen_before_shows_from_the_cache_while_it_loads_again():
    url = "https://github.com/acme/web/pull/12"
    old, new = {"name": "acme/web#12", "title": "old"}, {"name": "acme/web#12", "title": "new"}
    with isolated():
        jb.write_preview(url, old)
        assert jb.read_preview(url) == old and jb.read_preview(url + "x") is None
        queued = []
        tickets = jb.Tickets("me@example.com")
        with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "load_preview", lambda email, link: new):
            tickets.open_preview(url)
            assert tickets.previews[url] == old and len(queued) == 1
            queued.pop()()
        assert tickets.apply() == [] and tickets.previews[url] == new and jb.read_preview(url) == new
        tickets.open_preview(url)  # loaded once per popup
        assert not tickets.preview_loading


def test_a_failed_preview_load_keeps_the_saved_copy_without_an_error():
    url = "https://github.com/acme/web/pull/12"
    with isolated():
        jb.write_preview(url, {"name": "acme/web#12"})
        tickets = jb.Tickets("me@example.com")
        with mock.patch.object(jb, "load_preview", mock.Mock(side_effect=RuntimeError("no gh"))):
            tickets.open_preview(url)
        tickets.apply()
        assert tickets.previews[url] == {"name": "acme/web#12"} and not tickets.preview_errors


def test_web_previews_are_pruned_like_the_rest_of_the_cache():
    with isolated():
        jb.write_preview("https://a.example/1", {})
        folder = os.path.dirname(jb.preview_file("x"))
        now = 2_000_000_000.0
        for n in range(4):
            path = jb.preview_file(f"https://a.example/{n + 10}")
            open(path, "w").write("{}")
            os.utime(path, (now - n * 86400, now - n * 86400))
        old = os.path.join(folder, f"{0:016x}.json")
        open(old, "w").write("{}")
        os.utime(old, (now - 40 * 86400, now - 40 * 86400))
        os.utime(jb.preview_file("https://a.example/1"), (now - 50 * 86400, now - 50 * 86400))
        jb.prune_cache(now, previews=3)
        assert len(os.listdir(folder)) == 3 and not os.path.exists(old)


def test_the_cache_keeps_a_limited_number_of_avatars_and_removes_old_temporary_files():
    with isolated():
        base = jb.cache_dir()
        os.makedirs(os.path.join(base, "avatars"), exist_ok=True)
        now = 2_000_000_000.0

        def make(path, age_days):
            open(path, "w").write("x")
            os.utime(path, (now - age_days * 86400, now - age_days * 86400))

        for n in range(4):
            make(os.path.join(base, "avatars", f"{n:016x}.png"), n)  # 3 is the oldest
        make(os.path.join(base, "views.json.tmp"), 2)  # a write that a crash cut short
        make(os.path.join(base, "avatars", "0000000000000009.png.bmp"), 2)
        make(os.path.join(base, "boards.json.tmp"), 0)  # a write in progress
        assert jb.prune_cache(now, avatars=3) == 3
        assert sorted(os.listdir(os.path.join(base, "avatars"))) == [f"{n:016x}.png" for n in range(3)]
        assert os.listdir(base).count("boards.json.tmp") == 1 and "views.json.tmp" not in os.listdir(base)


def test_views_and_board_settings_of_old_boards_leave_their_files():
    with isolated():
        base = jb.cache_dir()
        os.makedirs(base, exist_ok=True)
        open(os.path.join(base, "views.json"), "w").write(json.dumps({"0123456789ab.json": {"ci": 1}, "gone00000000.json": {"ci": 2}}))
        open(os.path.join(base, "0123456789ab.json"), "w").write("{}")
        b = board([card("A-1", "In Dev")])
        jb.save_view(b)
        assert set(jb.read_views()) == {"0123456789ab.json", os.path.basename(b.cache_file)}  # the board file of "gone" is gone
        jb.write_boards_cache({"settings": {"1": {"fetched": 0, "settings": {}}, "2": {"fetched": time.time(), "settings": {}}}})
        with mock.patch.object(jb, "board_settings", lambda email, board_id: {"NAME": "new"}):
            jb.cached_board_settings("me@example.com", 3)
        assert set(jb.read_boards_cache()["settings"]) == {"2", "3"}


def test_only_one_board_runs_and_a_second_one_learns_where_it_is():
    with isolated(), mock.patch.object(jb, "_lock", []):
        with (
            mock.patch.dict(os.environ, {"REX_BLOCK": "blk"}),
            mock.patch.object(jb, "rex", lambda *a: json.dumps({"session_id": "session:s1"})),
        ):
            assert jb.take_board_lock() == (True, "")
            assert jb.take_board_lock() == (False, "session:s1")  # a second board (another open file) cannot lock
        assert jb.clear_cache() == 0 and os.path.exists(os.path.join(jb.cache_dir(), "board.lock"))  # clearing keeps the lock
        jb._lock.pop().close()
        assert jb.take_board_lock()[0]  # the first board ended: the lock is free
        jb._lock.pop().close()


def test_a_saved_first_column_past_the_last_page_is_moved_back():
    layout = [(name, [name]) for name in "ABCDEF"]
    b = board([card(f"X-{n}", name) for n, name in enumerate("ABCDEF")], layout)
    b.ci, b.h0 = 4, 4  # a view saved when fewer columns fit
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "VISIBLE", 3):
        jb.draw(screen(), b)
    assert b.h0 == 3 and b.ci == 4  # the last three columns show, and the selected one is among them


def test_drawing_marked_and_changed_cards_does_not_fail():
    b = keys_board()
    b.marked, b.changed, b.agents = {"A-1"}, {"A-2"}, {"A-2": "working", "A-3": "blocked"}
    drawn = []
    with mock.patch.object(jb, "curses", mock.MagicMock()):
        jb.draw(screen(), b)
        b.flat = True
        jb.draw(screen(), b)
        with mock.patch.object(jb, "put", lambda s, y, x, text, attr=0: drawn.append(text)):
            jb.draw_card(None, b.cards[2], 0, 0, 20, 0, agent="blocked")
    assert "?" in drawn  # the agent of A-3 waits for the user


def fresh_state():
    """What a test starts from: nothing found about the login, and the one empty project that the board has at start."""
    jb.reset_login()
    jb.PROJECTS, jb.CURRENT = [{}], 0
    jb.use_project({})


if __name__ == "__main__":
    tests = [t for name, t in sorted(globals().items()) if name.startswith("test_")]
    for t in tests:
        fresh_state()  # what an earlier test left behind must not decide this one
        t()
        print(f"ok  {t.__name__}")
    print(f"{len(tests)} passed")
