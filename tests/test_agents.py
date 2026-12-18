"""The coding agents that `i` starts."""

import json
import os
import subprocess
import tempfile
from unittest import mock

from support import board, card, isolated, jb, run, screen


def test_start_agent_asks_for_instructions_only_for_a_new_session():
    calls, answers = [], []

    def fake_rex(*args):
        calls.append(args)
        if args[0] == "ls":
            return json.dumps({"sessions": [{"label": "a-1", "session_id": "s1"}]})
        if args[0] == "new":
            return json.dumps({"session_id": "s2"})
        return json.dumps({"clients": []})

    def fake_ask(s, title, initial="", **kwargs):
        return answers.pop(0)

    with (
        isolated(),
        mock.patch.object(jb, "rex", fake_rex),
        mock.patch.object(jb, "ask", fake_ask),
        mock.patch.object(jb, "pick", lambda *a, **k: ""),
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


def test_the_dialog_shows_the_prompt_and_tab_saves_an_edited_one_for_every_ticket():
    ticket = card("AB-1", "To Do")
    shown = []

    def fake_ask(screen, title, initial="", *, context, edit):
        shown.append(context)
        shown.append(edit())
        return ""

    with (
        isolated(_site=["https://acme.atlassian.net"], PROMPT="Do {key}"),
        mock.patch.dict(os.environ, {"JIRA_BOARD_AGENT": "my-agent {prompt}"}),
        mock.patch.object(jb, "ask", fake_ask),
        mock.patch.object(jb, "edit_text", lambda screen, board, name, text, suffix=".txt": shown.append(text) or "Fix {key} fast"),
    ):
        command = jb.ask_agent(None, board([]), ticket)[1]
        assert shown == ["Do AB-1", "Do {key}", "Fix AB-1 fast"]  # the editor gets the template, the dialog the filled prompt
        assert jb.prompt_template() == "Fix {key} fast" and command == ["my-agent", "Fix AB-1 fast"]
        jb.save_prompt("")
        assert jb.prompt_template() == "Do {key}"  # an empty prompt goes back to the option


def test_a_new_agent_session_gets_the_ticket_in_a_pane_beside_the_agent():
    calls = []
    created = {"session_id": "s2", "initial_windows": [{"block_ids": ["agent-block"]}]}

    def fake_rex(*args):
        calls.append(args)
        if args[0] == "ls":
            return json.dumps({"sessions": []})
        if args[0] == "new":
            return json.dumps(created)
        if args[0] == "split":
            raise RuntimeError("no room")
        return json.dumps({"clients": []})

    env = {"JIRA_BOARD_AGENT": "claude", "REX_BLOCK": "board-block", "JIRA_BOARD_REPO": "/work"}
    with (
        isolated(),
        mock.patch.object(jb, "rex", fake_rex),
        mock.patch.object(jb, "ask", lambda *a, **k: ""),
        mock.patch.object(jb, "pick", lambda *a, **k: ""),
        mock.patch.dict(os.environ, env),
    ):
        b = board([])
        jb.start_agent(None, b, card("A-2", "In Dev"))
        split = next(c for c in calls if c[0] == "split")
        assert split[:5] == ("split", "-b", "agent-block", "--focus=false", "--") and split[-2:] == ("view", "A-2")
        assert "could not open the ticket in a pane: no room" in b.msg
        calls.clear()
        created.pop("initial_windows")
        jb.start_agent(None, b, card("A-3", "In Dev"))
        assert not any(c[0] == "split" for c in calls)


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
        mock.patch.object(jb, "ask", lambda s, title, initial="", **kwargs: "add tests"),
        mock.patch.object(jb, "pick", lambda s, title, rows: "opus" if "model" in title else "high"),
        mock.patch.object(jb, "rex", no_rex),
        mock.patch.dict(os.environ, {"JIRA_BOARD_AGENT": "claude", "REX_BLOCK": ""}),
    ):
        b = board([])
        b.settings = jb.ProjectSettings({"REPO": "/code/web"})  # the board's own project, not the one on show
        jb.start_agent(mock.MagicMock(), b, card("A-1", "In Dev"))
        argv, kwargs = runs[0]
        assert argv[0] == "claude" and argv[-1].endswith("Additional instructions: add tests") and kwargs["cwd"] == "/code/web"
        assert argv[1:5] == ["--model", "opus", "--effort", "high"]
        assert jb.flag_choices("claude", "model")[0] == ("opus  (last used)", "opus")  # chosen values come first next time
        assert b.msg == "Claude Code ended"
        jb.start_agent(mock.MagicMock(), b, card("A-1", "In Dev"))
        assert b.msg.startswith("Could not start Claude Code")


def test_c_starts_a_review_session_only_when_the_ticket_has_an_open_pull_request():
    calls = []
    open_pull = {"id": "#1", "name": "fix", "status": "OPEN", "url": "https://github.com/acme/web-service/pull/7"}
    pulls = {"A-1": [open_pull], "A-3": [open_pull], "A-2": [{"id": "#2", "name": "old", "status": "MERGED"}]}

    def fake_rex(*args):
        calls.append(args)
        if args[0] == "ls":
            return json.dumps({"sessions": [{"label": "a-1", "session_id": "s1"}, {"label": "a-3-review", "session_id": "s3"}]})
        if args[0] == "new":
            return json.dumps({"session_id": "s2"})
        return json.dumps({"clients": []})

    def fake_issue(key, email="", issue_id=""):
        return {"key": key, "fields": {}, "development": {"pulls": pulls.get(key, [])}}

    clones = tempfile.mkdtemp()
    os.mkdir(os.path.join(clones, "web-service"))
    env = {"REX_BLOCK": "board-block", "JIRA_BOARD_REPOS": clones}
    with (
        isolated(),
        mock.patch.object(jb, "rex", fake_rex),
        mock.patch.object(jb, "load_issue", fake_issue),
        mock.patch.object(jb, "installed_agents", lambda: ["claude"]),
        mock.patch.dict(os.environ, env),
    ):

        def press(key):
            b = board([card(key, "In Dev")])
            b.ci = 1
            jb.handle_key(None, b, {}, ord("c"))
            return b

        for key in ("A-2", "A-4"):
            msg = press(key).msg
            assert msg == f"{key} has no open pull request" and not any(c[0] == "new" for c in calls), msg
        press("A-1")  # a-1 is the ticket's own session, not its review session
        new = next(c for c in calls if c[0] == "new")
        assert new[1] == "a-1-review" and new[-1] == "/code-review https://github.com/acme/web-service/pull/7"
        assert new[new.index("--") + 1] == "claude" and new[new.index("-c") + 1] == os.path.join(clones, "web-service")
        with mock.patch.dict(os.environ, {"JIRA_BOARD_REPOS": os.path.join(clones, "nowhere")}):
            assert jb.pull_repo_dir("https://github.com/acme/web-service/pull/7", "/default") == "/default"
        calls.clear()
        assert "already exists" in press("A-3").msg and not any(c[0] == "new" for c in calls)
        with mock.patch.object(jb, "installed_agents", list):
            assert "not installed" in press("A-1").msg


def test_a_pull_request_address_never_points_the_agent_outside_the_repos_folder():
    with tempfile.TemporaryDirectory() as clones:
        os.makedirs(os.path.join(clones, "web-service"))
        with mock.patch.dict(os.environ, {"JIRA_BOARD_REPOS": clones}):
            assert jb.pull_repo_dir("https://github.com/acme/web-service/pull/7", "/default") == os.path.join(clones, "web-service")
            for url in (
                "https://github.com/acme/../pull/1",
                "https://github.com/acme/./pull/1",
                "https://github.com/../web-service/pull/1",
                "https://github.com/acme//pull/1",
                "https://github.com/acme/%2e%2e/pull/1",
                "https://github.com/acme/a%2Fb/pull/1",
                "https://github.com/acme/web%00service/pull/1",
            ):
                assert jb.pull_repo_dir(url, "/default") == "/default", url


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
        if args[0] == "ls":
            return json.dumps({"sessions": [{"session_id": "s1", "label": "main"}]})
        if args[:2] == ("block", "ls"):
            return json.dumps({"blocks": [{"block_id": "blk-a1", "label": "a-1"}]})
        if args[0] == "client":
            return json.dumps({"clients": []})
        return ""

    env = {"JIRA_BOARD_AGENT": "claude", "JIRA_BOARD_AGENT_LAYOUT": "tab", "REX_BLOCK": "board-block"}
    with (
        isolated(),
        mock.patch.object(jb, "rex", fake_rex),
        mock.patch.object(jb, "ask", lambda *a, **k: ""),
        mock.patch.object(jb, "pick", lambda *a, **k: ""),
        mock.patch.dict(os.environ, env),
    ):
        b = board([])
        jb.start_agent(None, b, card("A-2", "In Dev"))
        run = next(c for c in calls if c[0] == "run")
        assert run[:3] == ("run", "--label", "a-2") and ("do", "jira_hide") in calls
        calls.clear()
        jb.start_agent(None, b, card("A-1", "In Dev"))  # its tab exists: focus it
        assert ("focus", "blk-a1") in calls and not any(c[0] == "run" for c in calls)


def test_i_goes_to_the_terminal_whose_claude_agent_is_named_after_the_ticket():
    calls = []

    def fake_rex(*args):
        calls.append(args)
        if args[0] == "ls":
            return json.dumps({"sessions": [{"session_id": "s1", "label": "humming-basin"}]})
        if args[:2] == ("block", "ls"):
            return json.dumps({"blocks": [{"block_id": "b1", "label": "shell"}]})
        if args[:3] == ("api", "call", "-s"):
            return json.dumps({"records": [{"state": "idle", "owner": {"pid": 77}}]})
        if args[0] == "client":
            return json.dumps({"clients": [{"client_id": "c1", "info": {"kind": "app"}}]})
        return ""

    with tempfile.TemporaryDirectory() as claude, isolated():
        os.makedirs(os.path.join(claude, "sessions"))
        with open(os.path.join(claude, "sessions", "77.json"), "w") as f:
            json.dump({"pid": 77, "name": "A-5 schedule metrics"}, f)
        env = {"JIRA_BOARD_AGENT": "claude", "REX_BLOCK": "board-block", "CLAUDE_CONFIG_DIR": claude}
        with mock.patch.object(jb, "rex", fake_rex), mock.patch.dict(os.environ, env):
            jb.start_agent(None, board([]), card("A-5", "In Dev"))
        assert ("-C", "c1", "do", "session.select", "session_id=s1") in calls and not any(c[0] == "new" for c in calls)


def test_the_board_hides_before_the_agent_session_or_tab_loads_and_shows_again_when_it_fails():
    calls = []

    def fake_rex(*args):
        calls.append(args)
        if args[0] == "ls":
            return json.dumps({"sessions": [{"label": "a-1", "session_id": "s1"}]})
        if args[0] == "new":
            return json.dumps({"session_id": "s2"})
        if args[0] == "run" and failing:
            raise RuntimeError("rex run failed")
        return json.dumps({"clients": []})

    failing = False
    env = {"JIRA_BOARD_AGENT": "claude", "REX_BLOCK": "board-block"}
    with (
        isolated(),
        mock.patch.object(jb, "rex", fake_rex),
        mock.patch.object(jb, "ask", lambda *a, **k: ""),
        mock.patch.object(jb, "pick", lambda *a, **k: ""),
    ):
        b = board([])
        with mock.patch.dict(os.environ, env):
            jb.start_agent(None, b, card("A-2", "In Dev"))  # a new session: hidden before it is made
            assert [c[:2] for c in calls if c[0] in ("do", "new")] == [("do", "jira_hide"), ("new", "a-2")]
            calls.clear()
            jb.start_agent(None, b, card("A-1", "In Dev"))  # an existing one: hidden before the Rex app moves to it
            assert calls.index(("do", "jira_hide")) < next(i for i, c in enumerate(calls) if c[:2] == ("client", "ls"))
            calls.clear()
        with mock.patch.dict(os.environ, {**env, "JIRA_BOARD_AGENT_LAYOUT": "tab"}):
            jb.start_agent(None, b, card("A-3", "In Dev"))
            assert [c[0] for c in calls if c[0] in ("do", "run")] == ["do", "run"]
            calls.clear()
            failing = True
            jb.start_agent(None, b, card("A-4", "In Dev"))  # it fails after the board hid: the board shows the reason
            assert [c for c in calls if c[0] == "do"] == [("do", "jira_hide"), ("do", "jira_open")]
            assert "failed" in b.msg and "rex run failed" in b.msg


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


def test_agent_or_choices_names_the_agent_lists_several_and_raises_when_there_is_none():
    with isolated():
        with mock.patch.object(jb, "agent_setting", lambda: "my-tool --x"):
            assert jb.agent_or_choices() == "my-tool --x"
        with mock.patch.object(jb, "agent_setting", lambda: "auto"):
            with mock.patch.object(jb, "installed_agents", list):
                try:
                    jb.agent_or_choices()
                    raise AssertionError("expected RuntimeError")
                except RuntimeError as e:
                    assert "No coding agent found" in str(e)
            with mock.patch.object(jb, "installed_agents", lambda: ["codex"]):
                assert jb.agent_or_choices() == "codex"
            with mock.patch.object(jb, "installed_agents", lambda: ["claude", "codex"]):
                jb.remember_agent("codex")
                assert jb.agent_or_choices() == [("Codex  (last used)", "codex"), ("Claude Code", "claude")]


def test_run_here_runs_the_agent_in_the_terminal_and_says_when_it_ended():
    b, ran, suspended = board([card("A-1", "To Do")]), [], []

    class Suspend:
        def __enter__(self):
            suspended.append("in")

        def __exit__(self, *exc):
            suspended.append("out")

    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("REX_BLOCK", None)
        with mock.patch.object(jb.subprocess, "run", lambda argv, **k: ran.append(argv)):
            jb.run_here(b, lambda: ("claude", ["claude", "go"]), Suspend)
            assert ran == [["claude", "go"]] and suspended == ["in", "out"] and b.msg == "Claude Code ended"
            jb.run_here(b, lambda: None, Suspend)  # cancelled: nothing runs
    assert ran == [["claude", "go"]]


def test_the_opencode_models_are_saved_offered_in_the_model_question_and_loaded_again_by_a_key():
    listing = ["anthropic/claude-opus", "openai/gpt-5", "Using cache", "openai/gpt-5"]
    only_opencode = lambda name: "/bin/x" if name == "opencode" else None  # noqa: E731
    with isolated(), mock.patch.object(jb.shutil, "which", only_opencode):
        assert jb.flag_choices("opencode", "model") == []  # nothing saved yet: no question
        with mock.patch.object(jb, "run_tool", lambda *a: "\n".join(listing)):
            jb.prefetch_opencode_models()
        assert jb.opencode_models() == ["anthropic/claude-opus", "openai/gpt-5"]  # noise and duplicates are dropped
        with mock.patch.object(jb, "run_tool", mock.Mock(side_effect=AssertionError("asked again"))):
            jb.prefetch_opencode_models()  # models are saved, so opencode is not asked again
        assert jb.opencode_models() == ["anthropic/claude-opus", "openai/gpt-5"]
        jb.remember_flag("opencode", "model", "openai/gpt-5")
        assert [v for _, v in jb.flag_choices("opencode", "model")] == ["openai/gpt-5", "", "anthropic/claude-opus"]
        assert jb.agent_argv("opencode", "go", model="openai/gpt-5") == ["opencode", "--model", "openai/gpt-5", "--prompt", "go"]

        b = board([])
        with mock.patch.object(jb, "run_tool", lambda *a: "a/b\nc/d\ne/f"):
            assert jb.handle_key(screen(), b, {}, ord("$")) is b
        assert b.msg == "3 opencode models loaded" and len(jb.opencode_models()) == 3

        def fail(*a):
            raise RuntimeError("opencode failed")

        with mock.patch.object(jb, "run_tool", fail):
            jb.handle_key(screen(), b, {}, ord("$"))
        assert "opencode failed" in b.msg and len(jb.opencode_models()) == 3  # a failed load keeps the saved models
        assert "reload_models" not in jb.unavailable(b)
        with mock.patch.object(jb.shutil, "which", lambda name: None):
            assert jb.unavailable(b)["reload_models"] == "opencode is not installed"


if __name__ == "__main__":
    run(globals())
