"""Rex: the board's status, palette requests, agent states on cards and the plugin's start step."""

import json
import os
import re
import subprocess
import tempfile
from unittest import mock

from support import agent, board, card, isolated, jb, run


def start_script():
    """START_SCRIPT from the Rex plugin: the shell step that starts the board."""
    lua = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "rex", "lua", "jira-rex", "init.lua")).read()
    found = re.search(r"local START_SCRIPT = \[\[\n(.*?)\]\]", lua, re.DOTALL)
    assert found, "START_SCRIPT is missing from init.lua"
    return found.group(1)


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


def test_the_state_that_matters_most_wins_for_an_agent_session():
    assert jb.agent_state([]) == "open"
    assert jb.agent_state([{"state": "working"}, {"state": "blocked"}, {"state": "done"}]) == "blocked"
    assert jb.agent_state([{"state": "idle"}, {"state": "mystery"}]) == "idle"
    assert jb.agent_mark("blocked", 0) == ("?", 1) and jb.agent_mark("", 0) == ("", 0)
    assert jb.agent_mark("working", 0)[0] in jb.SPINNER
    assert jb.agent_mark("open", 0) == jb.agent_mark("idle", 0, "mystery") == ("◆", 5)  # no icon for an unknown program
    assert jb.agent_mark("idle", 0, "claude-code") == ("✻", 5) and jb.agent_mark("open", 0, "OpenCode")[0] == "▣"
    assert jb.agent_mark("working", 0, "mystery")[0] == jb.spinner(0)
    claude = [jb.agent_mark("working", n / 7, "claude-code")[0] for n in range(10)]
    assert claude == list("·✢✳∗✻✽✻∗✳✢") and jb.agent_mark("working", 0, "claude-code")[1] == 6  # forward, then back
    assert jb.agent_mark("blocked", 0, "claude-code") == ("?", 1)  # the icon is for the calm states only


def test_a_label_names_the_ticket_keys_inside_it():
    assert jb.label_keys("flex-123") == ["flex-123"]
    assert jb.label_keys("flex-123-fix-login") == ["flex-123"]
    assert jb.label_keys("fix-login-FLEX-123") == ["flex-123"]
    assert jb.label_keys("ab-1-and-cd-2") == ["ab-1", "cd-2"]
    assert jb.label_keys("flex-123x") == [] and jb.label_keys(None) == []
    assert jb.claude_name(12345) == "" and jb.claude_name("../x") == ""


def test_cards_learn_the_state_of_their_agent_sessions_from_rex():
    blocks = {
        "s1": [{"block_id": "b1"}, {"block_id": "b2"}],  # a session whose label names AB-1
        "s2": [{"block_id": "b3", "label": "shell"}],  # a terminal that runs a Claude Code agent named after AB-2
        "s3": [{"block_id": "b4", "label": "ab-3-tab"}],  # a tab named after AB-3 that reports nothing
        "s4": [{"block_id": "b5", "label": "shell"}],  # an agent that reports nothing but sets the terminal title
    }
    titles = {"b5": "OC | AB-4 add metrics"}
    records = {
        "b1": [{"state": "done"}],
        "b2": [{"state": "working", "app": "claude-code", "msg": "Fixing it"}],
        "b3": [{"state": "idle", "owner": {"pid": 4242}}],
        "b4": [],
    }

    def fake_rex(*args):
        if args[0] == "ls":
            sessions = [("s1", "ab-1-fix-login"), ("s2", "other"), ("s3", "third"), ("s4", "fourth")]
            return json.dumps({"sessions": [{"session_id": sid, "label": label} for sid, label in sessions]})
        if args[:2] == ("block", "ls"):
            return json.dumps({"blocks": blocks[args[3]]})
        call = json.loads(args[-1])
        if call["method"] == "title":
            return json.dumps({"title": titles.get(call["block_id"], "zsh")})
        return json.dumps({"records": records.get(call["block_id"], [])})

    with tempfile.TemporaryDirectory() as claude:
        os.makedirs(os.path.join(claude, "sessions"))
        with open(os.path.join(claude, "sessions", "4242.json"), "w") as f:
            json.dump({"pid": 4242, "name": "AB-2 schedule metrics"}, f)
        env = {"REX_BLOCK": "board-block", "CLAUDE_CONFIG_DIR": claude}
        with mock.patch.object(jb, "rex", fake_rex), mock.patch.dict(os.environ, env):
            found = jb.look_at_agents(["AB-1", "AB-2", "AB-3", "AB-4", "AB-5"])
            assert {key: info["state"] for key, info in found.items()} == {
                "AB-1": "working",
                "AB-2": "idle",
                "AB-3": "open",
                "AB-4": "open",
            }
            assert found["AB-1"] == agent("working", session="ab-1-fix-login", title="zsh", msg="Fixing it", app="claude-code")
            assert found["AB-4"]["title"] == "OC | AB-4 add metrics" and found["AB-4"]["session"] == "fourth"
    b = board([card("AB-1", "In Dev")])
    with (
        mock.patch.dict(os.environ, {"REX_BLOCK": "blk"}),
        mock.patch.object(jb, "look_at_agents", lambda keys: {"AB-1": agent("blocked")}),
    ):
        jb.start_agent_look(b, 100.0)
        assert b.poll() and b.agents == {"AB-1": agent("blocked")}
        b.agents_pending = None
        jb.start_agent_look(b, 100.0 + jb.AGENTS_EVERY - 1)  # too soon: no new look
        assert b.agents_pending is None
    with mock.patch.dict(os.environ, {"REX_BLOCK": ""}):
        b.agents_at = 0
        jb.start_agent_look(b, 1000.0)  # outside Rex: never
        assert b.agents_pending is None


def test_a_request_written_while_the_board_takes_one_is_not_lost():
    real_load = json.load
    with isolated():
        os.makedirs(jb.cache_dir(), exist_ok=True)
        open(jb.request_file(), "w").write(json.dumps({"open": "ab-7"}))

        def load_while_the_plugin_writes(handle):
            request = real_load(handle)
            open(jb.request_file(), "w").write(json.dumps({"new": True}))
            return request

        with mock.patch.object(json, "load", load_while_the_plugin_writes):
            assert jb.take_request() == {"open": "ab-7"}
        assert jb.take_request() == {"new": True} and jb.take_request() is None
        assert [name for name in os.listdir(jb.cache_dir()) if name.startswith("request")] == []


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


def test_a_rejected_token_blocks_the_board_in_rex_like_a_logged_out_acli():
    b = board([card("A-1", "In Dev")])
    b.error = "Refresh failed: HTTP 401 Unauthorized"
    assert jb.board_status(b) == ("blocked", "Log in to Jira: the API token is missing or rejected", "auth")
    b.error = "Refresh failed: no API token: press p and choose Store a Jira API token"
    assert jb.board_status(b)[2] == "auth"


def test_only_one_board_runs_and_a_second_one_learns_where_it_is():
    with isolated(), mock.patch.object(jb, "_lock", []):
        with (
            mock.patch.dict(os.environ, {"REX_BLOCK": "blk"}),
            mock.patch.object(jb, "rex", lambda *a: json.dumps({"session_id": "session:s1"})),
        ):
            assert jb.take_board_lock(jb.own_session, "/opt/rex/rex") == (True, "")
            with open(os.path.join(jb.cache_dir(), "board.lock")) as lock_file:
                assert json.load(lock_file) == {"pid": os.getpid(), "session": "session:s1", "rex": "/opt/rex/rex"}
            assert jb.take_board_lock(jb.own_session) == (False, "session:s1")  # a second board (another open file) cannot lock
        assert jb.clear_cache() == 0 and os.path.exists(os.path.join(jb.cache_dir(), "board.lock"))  # clearing keeps the lock
        jb._lock.pop().close()
        assert jb.take_board_lock()[0]  # the first board ended: the lock is free
        jb._lock.pop().close()


def test_apply_request_selects_and_says_what_to_open():
    b = board([card("A-1", "To Do")])
    with mock.patch.object(jb, "REFRESH", 0):
        assert jb.apply_request(b, {"select": "a-1"}, 100.0) == ("", False) and b.view is not None
        assert jb.apply_request(b, {"open": "ab-7"}, 100.0) == ("AB-7", False) and b.wanted == "AB-7"  # not on the board yet
        assert jb.apply_request(b, {"new": True}, 100.0) == ("", True)
        assert jb.apply_request(b, {"open": "nonsense"}, 100.0) == ("", False) and b.msg == "Not a ticket key: NONSENSE"


def test_the_workdir_request_sets_where_agents_start_unless_repo_is_set():
    b = board([card("A-1", "To Do")])
    folder = tempfile.gettempdir()
    assert jb.ProjectSettings({}).repo == os.path.expanduser("~")
    jb.apply_request(b, {"workdir": "/nowhere/at/all"}, 100.0)
    assert jb.ProjectSettings({}).repo == os.path.expanduser("~")  # not a folder
    jb.apply_request(b, {"workdir": folder}, 100.0)
    assert jb.ProjectSettings({}).repo == folder
    assert jb.ProjectSettings({"REPO": "/code/web"}).repo == "/code/web"


def test_no_agent_look_starts_while_one_runs_or_the_window_is_hidden():
    looks, kept = [], []
    b = board([card("AB-1", "In Dev")])

    class Running:
        def is_alive(self):
            return True

    def keep(work):
        kept.append(work)
        return Running()

    with (
        mock.patch.dict(os.environ, {"REX_BLOCK": "blk"}),
        mock.patch.object(jb, "look_at_agents", lambda keys: looks.append(keys) or {}),
        mock.patch.object(jb, "background", keep),
    ):
        jb.start_agent_look(b, 100.0)
        jb.start_agent_look(b, 100.0 + jb.AGENTS_EVERY)  # the first look still runs: each look starts many rex processes
        assert len(kept) == 1
        b.agents_worker, b.agents_at = None, 0.0
        jb.HIDDEN = True
        jb.start_agent_look(b, 1000.0)
        assert len(kept) == 1 and b.agents_at == 0.0
        jb.HIDDEN = False
        jb.start_agent_look(b, 1000.0)
        assert len(kept) == 2


def test_the_name_of_a_claude_agent_is_read_again_only_when_its_file_changes():
    with tempfile.TemporaryDirectory() as claude:
        os.makedirs(os.path.join(claude, "sessions"))
        path = os.path.join(claude, "sessions", "7.json")
        with open(path, "w") as f:
            json.dump({"name": "AB-1 first"}, f)
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": claude}):
            assert jb.claude_name(7) == "AB-1 first"
            with mock.patch("builtins.open", side_effect=AssertionError("read again")):
                assert jb.claude_name(7) == "AB-1 first"
            with open(path, "w") as f:
                json.dump({"name": "AB-2 renamed"}, f)
            os.utime(path, ns=(1, 1))
            assert jb.claude_name(7) == "AB-2 renamed"


if __name__ == "__main__":
    run(globals())
