"""What every test file shares: the jira_rex modules as one namespace (`jb`), the replacements that keep the tests away from Jira,
the real Keychain and the real cache, and the helpers that more than one test file uses."""

import contextlib
import http.client
import json
import os
import sys
import tempfile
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
jb.rest = jb.acli = jb.api_token = jb.rex = no_jira  # no test reads the real Keychain, or drives the real Rex, either
jb.installed = lambda tool: True  # every tool is there, whatever this machine has; a test of a missing one patches this
jb.open_page = lambda url: True  # no test opens a browser; a test that checks what opens patches this
importlib.import_module(
    "jira_rex.system"
).PLATFORM = "darwin"  # the tests are of macOS, wherever they run; a test of another platform patches this
jb.background = lambda work: work()  # background loads finish at once, so a test sees their result on the next frame
os.environ.pop("REX_BLOCK", None)  # a test of Rex sets it itself, as the board runs in Rex only when it is set
os.environ["XDG_CACHE_HOME"] = tempfile.mkdtemp(prefix="jira-rex-tests-")  # never the real cache, also outside isolated()
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="jira-rex-tests-config-")  # nor the real stored login


def card(key, status, assignee=None, category="indeterminate"):
    return {"key": key, "summary": key, "status": status, "category": category, "assignee": assignee, "type": "Task", "priority": None}


def agent(state, **more):
    """What the board holds of a ticket's agent session (a conf.AgentInfo)."""
    return {"state": state, "app": "", "session": "", "title": "", "msg": "", **more}


ME = {"accountId": "a1", "displayName": "Me", "emailAddress": "me@example.com"}


OTHER = {"accountId": "a2", "displayName": "Other", "emailAddress": "other@example.com"}


LAYOUT = [("Backlog", ["Backlog", "Triage"]), ("In Dev", ["In Dev"])]


def board(cards, layout=LAYOUT):
    b = jb.Board("me@example.com", layout)
    b.cards = cards
    return b


@contextlib.contextmanager
def isolated(**patched):
    """A private cache directory, no column settings in the environment, and patched module attributes."""
    project = patched.pop("PROJECT", "ABC")  # the project on show, which the boards made inside take their settings from
    saved = {name: getattr(jb, name) for name in patched}
    active = dict(jb.ACTIVE)  # show_project and use_project change the settings of the project on show
    with tempfile.TemporaryDirectory() as directory:
        os.environ["XDG_CACHE_HOME"] = os.environ["XDG_CONFIG_HOME"] = directory
        for name in ("JIRA_BOARD_COLUMNS", "JIRA_BOARD_BOARD", "JIRA_BOARD_EMAIL", "JIRA_BOARD_AUTH"):
            os.environ.pop(name, None)
        jb.use_project({**active, "PROJECT": project})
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


PEOPLE = {
    "z": {"accountId": "z", "displayName": "Zed", "emailAddress": "zed@example.com"},
    "a": {"accountId": "a", "displayName": "amy", "emailAddress": "me@example.com"},
    "b": {"accountId": "b", "displayName": "Bob", "emailAddress": "bob@example.com"},
}


BOARDS = [
    {"id": 102, "type": "simple", "name": "WEB board", "location": "Frontend (WEB)"},
    {"id": 104, "type": "scrum", "name": "SAL board", "location": "Sales (SAL)"},
    {"id": 101, "type": "kanban", "name": "API Kanban", "location": "Backend (API)"},
    {"id": 103, "type": "kanban", "name": "Team Kanban", "location": "Jane Doe"},
]


def screen(keys=()):
    s = mock.MagicMock()
    s.getmaxyx.return_value = (40, 100)
    s.get_wch.side_effect = list(keys)
    return s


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


def fake_connections(answers):
    """A stand-in for http.client.HTTPSConnection, and the list of connections made with it. Each request takes the next
    of `answers`: (status, headers, body), or an exception that the request raises."""
    made = []

    class Connection:
        def __init__(self, host, timeout=None):
            self.host, self.sent, self.closed = host, [], False
            made.append(self)

        def request(self, method, target, body=None, headers=None):
            self.sent.append((method, target, headers or {}))
            self.answer = answers.pop(0)
            if isinstance(self.answer, Exception):
                raise self.answer

        def getresponse(self):
            status, headers, body = self.answer
            message = http.client.HTTPMessage()
            for name, value in headers.items():
                message[name] = value
            response = mock.MagicMock(status=status, reason="Reason", headers=message, will_close=headers.get("Connection") == "close")
            response.read.return_value = body
            response.getheader = message.get
            return response

        def close(self):
            self.closed = True

    return Connection, made


def fake_rest(answers, calls=None):
    def rest(email, method, path, body=None):
        if calls is not None:
            calls.append((method, path, body))
        answer = answers[(method, path.split("?")[0])]
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer)

    return rest


def keys_board():
    b = board([card("A-1", "In Dev", ME), card("A-2", "In Dev"), card("A-3", "Triage")])
    b.ci, b.row = 1, {1: 0}
    return b


def fresh_state():
    """What a test starts from: nothing found about the login, and the one empty project that the board has at start."""
    jb.reset_login()
    jb.forget_board_columns()
    jb._claude_names.clear()
    jb.PROJECTS, jb.CURRENT = [{}], 0
    jb.HIDE_UNASSIGNED = jb.HIDDEN = False
    jb.WORKDIR = ""
    jb.use_project({})


def run(namespace, summary=True):
    """Runs the tests (the `test_*` functions) of `namespace` by name, each from a fresh state, and returns how many ran."""
    tests = [(name, test) for name, test in sorted(namespace.items()) if name.startswith("test_")]
    for name, test in tests:
        fresh_state()  # what an earlier test left behind must not decide this one
        test()
        print(f"ok  {name}")
    if summary:
        print(f"{len(tests)} passed")
    return len(tests)
