"""Logging in: the API token, acli, the stored login, the setup steps and the secret store."""

import http.client
import importlib
import io
import json
import os
import subprocess
import threading
import time
import urllib.request
from unittest import mock

from support import (
    REAL_ACLI,
    REAL_API_TOKEN,
    REAL_REST,
    board,
    fake_connections,
    fake_rest,
    isolated,
    jb,
    keys_board,
    refresh_result,
    run,
)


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


def test_auth_kind_and_check_login_tell_which_login_is_missing():
    assert jb.auth_kind("Refresh failed: ✗ Error: unauthorized: use 'acli jira auth login' to authenticate") == "acli"
    assert jb.auth_kind("no API token, run: jira_rex.py login") == "token" and jb.auth_kind("HTTP 401 nope") == "token"
    assert jb.auth_kind("failed to fetch work item details") is None
    with mock.patch.object(jb, "acli", lambda *a: "Email: me@example.com"):
        assert jb.check_login() is None
    assert jb.check_login() == "acli"  # the test module's acli always fails


def test_a_redirect_does_not_carry_the_api_token():
    connection, made = fake_connections([(303, {"Location": "https://media.example/file"}, b"")])
    followed = []

    def urlopen(req, timeout):
        followed.append(req)
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.return_value = b"the file"
        return answer

    with (
        mock.patch.object(jb, "rest", REAL_REST),
        mock.patch.object(jb, "api_token", lambda email: "t"),
        mock.patch.object(jb, "site", lambda: "https://acme.example"),
        mock.patch.object(http.client, "HTTPSConnection", connection),
        mock.patch.object(urllib.request, "getproxies", dict),
        mock.patch.object(urllib.request, "urlopen", urlopen),
    ):
        assert jb.rest("me@example.com", "GET", "/rest/api/3/attachment/content/1") == b"the file"
    assert made[0].sent[0][2]["Authorization"].startswith("Basic ")
    assert followed[0].full_url == "https://media.example/file" and not followed[0].has_header("Authorization")
    assert followed[0].get_header("Authorization") is None and "Authorization" not in followed[0].unredirected_hdrs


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
        mock.patch.object(jb, "send_http", lambda req, timeout: urlopen(req, timeout).read()),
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


def test_acli_calls_run_one_at_a_time_so_they_do_not_renew_the_login_together():
    running, most = [0], [0]

    def run(cmd, **k):
        running[0] += 1
        most[0] = max(most[0], running[0])
        time.sleep(0.02)
        running[0] -= 1
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with mock.patch.object(jb.subprocess, "run", run):
        threads = [threading.Thread(target=REAL_ACLI, args=("jira", "auth", "status")) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert most[0] == 1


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


def test_store_token_checks_the_token_stores_it_and_names_who_jira_says_it_is():
    said = []
    with isolated(store_secret=lambda *a: "", api_token=lambda email: "tok123", my_name=lambda email: "Ruben"):
        assert jb.store_token("me@example.com", "tok123", said.append) == "Ruben"
        assert said == ["Stored 6 characters; reading back 6."]
        try:
            jb.store_token("me@example.com", "not a token!")
            raise AssertionError("expected RuntimeError")
        except RuntimeError as e:
            assert "unexpected characters" in str(e)

    def rejected(email):
        raise RuntimeError("HTTP 401")

    with isolated(store_secret=lambda *a: "", api_token=lambda email: "t", my_name=rejected):
        try:
            jb.store_token("me@example.com", "t")
            raise AssertionError("expected RuntimeError")
        except RuntimeError as e:
            assert str(e) == "Jira rejected the token: HTTP 401"
    with isolated(store_secret=lambda *a: "The Keychain refused"):
        try:
            jb.store_token("me@example.com", "t")
            raise AssertionError("expected RuntimeError")
        except RuntimeError as e:
            assert str(e) == "The Keychain refused"


def test_valid_email_and_the_setup_steps_say_what_they_run():
    assert jb.valid_email("me@example.com") and not jb.valid_email("me@") and not jb.valid_email("a b@c.d") and not jb.valid_email("a@b@c")
    with mock.patch.object(jb, "is_mac", lambda: True), mock.patch.object(jb, "installed", lambda tool: tool != "gh"):
        assert jb.setup_page("acli") is None and jb.setup_page("install-acli") is None
        assert [c[:2] for c in jb.setup_commands("install-acli")] == [["brew", "tap"], ["brew", "install"], ["acli", "jira"]]
        assert jb.setup_commands("gh") == [["brew", "install", "gh"], ["gh", "auth", "login"]]
        assert jb.setup_commands("token") == [] and jb.setup_commands("brew") == []
        assert jb.setup_page("brew")[0] == "https://brew.sh"
    with mock.patch.object(jb, "is_mac", lambda: False), mock.patch.object(jb, "installed", lambda tool: True):
        page, text = jb.setup_page("install-acli")
        assert page == jb.INSTALL_PAGES["acli"] and "Install acli" in text
        assert jb.setup_page("gh") is None and jb.setup_commands("gh") == [["gh", "auth", "login"]]  # gh is there: only the login


def test_sign_in_keeps_a_new_login_only_when_the_token_works():
    said = []
    with isolated(store_secret=lambda *a: "", api_token=lambda email: "tok", my_name=lambda email: "Ruben", _email=[], _site=[]):
        with mock.patch.object(jb, "store_login", lambda email, site: said.append(("kept", email, site))):
            assert jb.sign_in("me@example.com", "https://acme.atlassian.net", "tok", keep=True, say=said.append) == "Ruben"
            assert ("kept", "me@example.com", "https://acme.atlassian.net") in said
            said.clear()
            assert jb.sign_in("me@example.com", "https://acme.atlassian.net", "tok", keep=False) == "Ruben" and said == []
        with mock.patch.object(jb, "store_login", lambda email, site: said.append("kept")):
            try:
                jb.sign_in("me@example.com", "https://acme.atlassian.net", "not a token!", keep=True)
                raise AssertionError("expected RuntimeError")
            except RuntimeError:
                assert "kept" not in said and jb._email == []  # a failed try leaves nothing behind


def test_a_ticket_address_uses_the_site_the_cache_remembers_when_acli_cannot_say():
    def unauthorized(*args, **kwargs):
        raise RuntimeError("unauthorized: use acli jira auth login")

    with (
        isolated(_site=[], SITE_FALLBACK=lambda: "https://cached.atlassian.net/"),
        mock.patch.object(jb, "acli", unauthorized),
        mock.patch.object(jb, "stored_login", dict),
        mock.patch.dict(os.environ, {"JIRA_BOARD_SITE": ""}),
    ):
        assert jb.ticket_url("A-1") == "https://cached.atlassian.net/browse/A-1"
        assert jb._site == []  # the fallback is not kept, so a login that works later wins
    with (
        isolated(_site=[], SITE_FALLBACK=lambda: ""),
        mock.patch.object(jb, "acli", unauthorized),
        mock.patch.object(jb, "stored_login", dict),
        mock.patch.dict(os.environ, {"JIRA_BOARD_SITE": ""}),
    ):
        try:
            jb.ticket_url("A-1")
            raise AssertionError("with no site known, ticket_url() must raise")
        except RuntimeError as e:
            assert "unauthorized" in str(e)


def test_the_cached_site_is_only_for_ticket_addresses_so_a_login_still_asks_for_the_site():
    with mock.patch.object(jb, "SITE_FALLBACK", lambda: "https://cached.atlassian.net"):
        code, _, kept, _, _ = typed_login(["me@example.com", "other.atlassian.net"])
        assert code == 0 and kept == {"email": "me@example.com", "site": "https://other.atlassian.net"}  # it asked, and used the answer
    with (
        isolated(_site=[], SITE_FALLBACK=lambda: "http://cached.atlassian.net/"),
        mock.patch.object(jb, "acli", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("unauthorized"))),
        mock.patch.object(jb, "stored_login", dict),
        mock.patch.dict(os.environ, {"JIRA_BOARD_SITE": ""}),
    ):
        assert jb.ticket_url("A-1") == "https://cached.atlassian.net/browse/A-1"  # plain http is made https, as for any site
        try:
            jb.site()
            raise AssertionError("site() must stay strict, so that rest() and login() never use the cached site")
        except RuntimeError as e:
            assert "unauthorized" in str(e)


if __name__ == "__main__":
    run(globals())
