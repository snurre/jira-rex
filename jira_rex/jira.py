"""Jira access: acli, the REST API with the API token, the site and the login."""

import base64
import http.client
import io
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any, TypeVar

from . import conf, system

T = TypeVar("T")


TOOL_TIMEOUT = 120  # seconds a command-line tool may take; a hung one must not stop refreshes for good


def run_tool(name: str, *args: str) -> str:
    """Runs a command-line tool and returns its output. Raises RuntimeError with the tool's last line of output when it
    fails, when it takes longer than TOOL_TIMEOUT, and when it is not installed, so callers need to handle only one kind
    of error. The tool gets no input: a tool that asks a question fails at once instead of reading the board's keys."""
    try:
        r = subprocess.run([name, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=TOOL_TIMEOUT, check=False)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"{os.path.basename(name)} did not answer within {TOOL_TIMEOUT} seconds") from e
    except OSError as e:
        raise RuntimeError(f"cannot run {os.path.basename(name)} ({e.strerror or e}); is it installed?") from e
    if r.returncode:
        out = (r.stdout + r.stderr).strip()
        raise RuntimeError(out.splitlines()[-1] if out else f"{os.path.basename(name)} failed")
    return r.stdout


_acli_lock = threading.Lock()


def acli(*args: str) -> str:
    """Runs acli, one call at a time. Raises RuntimeError without running it when the `auth` option turns acli off, so a
    fallback to acli fails at once."""
    if not acli_allowed():
        raise RuntimeError("acli is turned off by the auth option")
    # Calls that renew an expired login at the same time leave acli's Keychain key and its config file out of step,
    # which logs acli out until its config is removed.
    with _acli_lock:
        return run_tool("acli", *args)


NO_LOGIN = "no Jira login: press p and choose Store a Jira API token"


def acli_allowed() -> bool:
    """Whether the `auth` option leaves acli on. With "token", the board never runs acli, for example where policy forbids it."""
    return os.environ.get("JIRA_BOARD_AUTH", "").strip().lower() != "token"


def uses_acli() -> bool:
    """Whether the board runs acli: the `auth` option allows it and it is installed."""
    return acli_allowed() and system.installed("acli")


def login_file() -> str:
    return os.path.join(system.config_base(), "jira-rex", "login.json")


def stored_login() -> dict[str, str]:
    """The email and site that `login` stored when acli could not tell them, or {}."""
    try:
        with open(login_file()) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return {name: data[name] for name in ("email", "site") if isinstance(data.get(name), str)} if isinstance(data, dict) else {}


def store_login(email: str, site_url: str) -> None:
    """Keeps the email and site of a login without acli, so that the next run finds the API token."""
    path = login_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(f"{path}.tmp", "w") as f:
        json.dump({"email": email, "site": site_url}, f)
    os.replace(f"{path}.tmp", path)


def normalize_site(text: str) -> str:
    """The https address of the Jira site that the user typed, such as "acme.atlassian.net", or "" when it has no host."""
    host = urllib.parse.urlsplit(text if "//" in text else f"//{text.strip()}").hostname
    return f"https://{host}" if host else ""


def configured_email() -> str:
    """The email that needs no acli: the `email` option, else the one `login` stored."""
    return os.environ.get("JIRA_BOARD_EMAIL", "").strip() or stored_login().get("email", "")


def token_ready() -> bool:
    """Whether an API token is stored for the email that needs no acli."""
    return has_token(configured_email())


def write_via_rest() -> bool:
    """Whether a write that has both ways goes through the REST API: when the board does not run acli, or an API token is
    stored. Decided before the write starts and never again after a failure, so a write is not done twice."""
    if not uses_acli():
        return True
    try:
        return has_token(my_email())
    except RuntimeError:
        return False


def login_available() -> bool:
    """Whether the board has a login to use: acli, or an API token for a known email."""
    return uses_acli() or token_ready()


def use_login(email: str, site_url: str) -> None:
    """Makes `email` and `site_url` the login of this run, before they are stored."""
    _email[:] = [email]
    _site[:] = [site_url]


def login_field(name: str) -> str:
    """A field of `acli jira auth status`, such as Email or Site. Raises RuntimeError when the board does not run acli."""
    if not uses_acli():
        raise RuntimeError(NO_LOGIN)
    for line in acli("jira", "auth", "status").splitlines():
        if line.strip().startswith(f"{name}:"):
            return line.split(":", 1)[1].strip()
    return ""


FLAG_FIELD_ID: list[str] = []  # the id of the site's "Flagged" field, found once per run
GH_LOGIN = []  # set when gh said it is logged out, so the board list offers to log in again

_email = []  # the email of the acli login, found once per run: each `acli jira auth status` takes over a second


def my_email() -> str:
    """The email of the account: the `email` option, else the one `login` stored, else the acli login. Found once per run,
    until reset_login()."""
    if not _email:
        _email.append(configured_email() or login_field("Email"))
    return _email[0]


def reset_login() -> None:
    """Forgets what the board found about the login: the email, the site, the account ID and the API token. After a
    login, the next call finds them again, so a login to another site or account takes effect at once."""
    for found in (_email, _site, _account, FLAG_FIELD_ID, GH_LOGIN):
        found.clear()
    _token.clear()
    _no_token.clear()
    forget_connections()


_account = []  # the user's Jira account ID, found once per run


def my_account(email: str) -> str:
    """The user's Jira account ID, or "" when it cannot be found. From the REST API when the token works, else from one of
    the user's own tickets through acli. Found once per run."""
    if _account:  # found, or known not to be findable (""), in this run
        return _account[0]
    found = ""
    try:
        found = json.loads(rest(email, "GET", "/rest/api/3/myself")).get("accountId") or ""
    except (RuntimeError, ValueError):
        try:
            issues = json.loads(
                acli("jira", "workitem", "search", "--jql", "assignee = currentUser()", "--fields", "assignee", "--limit", "1", "--json")
            )
            found = ((issues[0].get("fields") or {}).get("assignee") or {}).get("accountId", "") if issues else ""
        except (RuntimeError, ValueError, IndexError, AttributeError):
            pass
    _account.append(found)  # also "": an account with no ticket of its own, so a search on every refresh finds nothing
    return found


def my_name(email: str) -> str:
    """The user's display name, from the REST API. Needs the API token, so it also checks that Jira accepts the token."""
    try:
        return json.loads(rest(email, "GET", "/rest/api/3/myself"))["displayName"]
    except (ValueError, KeyError) as e:
        raise RuntimeError(f"unexpected answer from Jira ({e})") from e


def auth_kind(message: str) -> str | None:
    """Which login an error message asks for: "acli" when acli is logged out, "token" when the API token is missing or
    rejected or the account is unknown without acli, else None."""
    text = message.lower()
    if "no api token" in text or "no jira login" in text or "http 401" in text:  # a REST error; its text can say "Unauthorized" too
        return "token"
    return "acli" if "unauthorized" in text or "auth login" in text else None


def check_login() -> str | None:
    """ "acli" when acli is not logged in, else None. Some acli errors, such as "failed to fetch work item details", do not
    say that the login is the cause, so this asks acli directly. None when the board does not run acli."""
    if not uses_acli():
        return None
    try:
        acli("jira", "auth", "status")
    except RuntimeError:
        return "acli"
    return None


_site = []
SITE_FALLBACK: Callable[[], str] | None = None  # set by a frontend: the site that the cache remembers, for when acli cannot say


def site() -> str:
    """The Jira site URL: JIRA_BOARD_SITE, else the one `login` stored, else the site of the acli login. Raises RuntimeError
    when none is known, and then `login` asks for the site. The site is one option for all projects, so this reads the
    environment, not the project on show, and threads may call it."""
    if not _site:
        url = os.environ.get("JIRA_BOARD_SITE") or stored_login().get("site") or f"https://{login_field('Site')}"
        _site.append(re.sub(r"^http://", "https://", url))  # the API token goes to this site, so never over plain http
    return _site[0].rstrip("/")


def ticket_url(key: str) -> str:
    """The address of ticket `key` on the Jira site. While the site cannot be found, for example when acli is logged out, it
    uses the site that the cache remembers (`SITE_FALLBACK`), because an address only opens a page. Raises RuntimeError when
    no site is known."""
    try:
        base = site()
    except RuntimeError:
        remembered = SITE_FALLBACK() if SITE_FALLBACK else ""
        if not remembered:
            raise
        base = re.sub(r"^http://", "https://", remembered).rstrip("/")
    return f"{base}/browse/{key}"


def on_site(host: str) -> bool:
    """Whether `host` is the Jira site's host. Before the site is known, any atlassian.net site counts."""
    site_host = urllib.parse.urlsplit(_site[0]).hostname if _site else None
    return host == site_host or (not site_host and host.endswith(".atlassian.net"))


_token: dict[str, str] = {}  # email: the API token of that account, read from the Keychain once per run


NO_TOKEN = "no API token: press p and choose Store a Jira API token"  # noqa: S105 (a message, not a token)


_no_token: dict[str, float] = {}  # email: when the Keychain last had no token for it


def api_token(email: str) -> str:
    """The API token of the account `email`, from the system's secret store (system.read_secret: the Keychain on macOS).
    Read once, because each read starts a process. The token is stored per account (`login` stores it with the email),
    so another account's token is never sent. When there is none, that answer holds for a minute, so features that need
    a token do not ask every time."""
    if email in _no_token and time.monotonic() - _no_token[email] < 60:
        raise RuntimeError(NO_TOKEN)
    if email not in _token:
        try:
            token = system.read_secret("rex-jira", email)
        except OSError as e:
            raise RuntimeError(f"cannot read {system.SECRET_STORE} ({e})") from e
        if not token:
            _no_token[email] = time.monotonic()
            raise RuntimeError(NO_TOKEN)
        _token[email] = token
    return _token[email]


def has_token(email: str) -> bool:
    """Whether the Keychain holds an API token for `email`."""
    try:
        return bool(email and api_token(email))
    except RuntimeError:
        return False


RETRIES = 3  # extra tries after HTTP 429 (too many requests) or, for a read, 503 (unavailable)


RETRY_WAIT_MAX = 10.0  # seconds; a longer Retry-After gives up instead of freezing the board


def retry_wait(error: urllib.error.HTTPError, attempt: int, method: str = "GET") -> float | None:
    """Seconds to wait before trying again after `error`, or None to give up: Jira's Retry-After when it sends one, else
    1, 2, 4 seconds. A read is tried again after HTTP 429 and 503, a write only after 429, because a gateway can answer 503
    after it ran the write. At most RETRIES times."""
    retried = (429, 503) if method in ("GET", "HEAD") else (429,)
    if error.code not in retried or attempt >= RETRIES:
        return None
    try:
        wait = float(error.headers.get("Retry-After") or 2**attempt)
    except ValueError:
        wait = 2.0**attempt
    return wait if wait <= RETRY_WAIT_MAX else None


KEEP_ALIVE = 20.0  # seconds an unused connection is used again for a read; Jira closes idle ones after a while
WRITE_REUSE = 2.0  # seconds: a write uses only a connection used just before, which Jira has not closed, so it is never sent twice
IDLE_MAX = 8  # open connections kept for reuse
_idle: list[tuple[str, float, http.client.HTTPSConnection]] = []  # (host, when it was last used, connection)
_idle_lock = threading.Lock()


def take_connection(host: str, within: float) -> http.client.HTTPSConnection | None:
    """An open connection to `host` that was used less than `within` seconds ago, or None. Closes the ones too old to use."""
    now = time.monotonic()
    with _idle_lock:
        for at in range(len(_idle) - 1, -1, -1):
            idle_host, used, connection = _idle[at]
            if now - used >= KEEP_ALIVE:
                del _idle[at]
                connection.close()
            elif idle_host == host and now - used < within:
                del _idle[at]
                return connection
    return None


def give_back(host: str, connection: http.client.HTTPSConnection) -> None:
    """Keeps `connection` for the next call to `host`, or closes it when IDLE_MAX are kept already."""
    with _idle_lock:
        if len(_idle) < IDLE_MAX:
            _idle.append((host, time.monotonic(), connection))
            return
    connection.close()


def forget_connections() -> None:
    """Closes the connections kept for reuse."""
    with _idle_lock:
        for _, _, connection in _idle:
            connection.close()
        _idle.clear()


def read_through_urlopen(req: urllib.request.Request, timeout: float) -> bytes:
    """The body of the answer to `req` through urlopen. A read that dies halfway (a timeout, a reset or a cut-off body)
    raises urllib.error.URLError, as a failed connection does, so that rest() turns it into a RuntimeError. An HTTP error
    still raises urllib.error.HTTPError."""
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (the URL is the user's Jira site)
            return resp.read()
    except urllib.error.URLError:
        raise
    except (OSError, http.client.HTTPException) as e:
        raise urllib.error.URLError(e) from e


def send_http(req: urllib.request.Request, timeout: float) -> bytes:
    """The body of the answer to `req`, as urlopen gives it: raises urllib.error.HTTPError for an HTTP error, and URLError
    when the host cannot be reached. Uses a connection that an earlier call left open when it can, which saves the TCP and
    TLS handshake. A read on a connection that Jira closed meanwhile is sent again on a new one. A redirect of a read is
    followed through urlopen without the Authorization header, as urlopen does with an unredirected header. With a proxy
    set, the call goes through urlopen, because http.client does not use one."""
    url = urllib.parse.urlsplit(req.full_url)
    if url.scheme != "https" or urllib.request.getproxies().get("https"):
        return read_through_urlopen(req, timeout)
    method = req.get_method()
    reused = take_connection(url.netloc, KEEP_ALIVE if method == "GET" else WRITE_REUSE)
    connection = reused or http.client.HTTPSConnection(url.netloc, timeout=timeout)
    try:
        connection.request(
            method, url.path + (f"?{url.query}" if url.query else ""), body=req.data, headers={**req.headers, **req.unredirected_hdrs}
        )
        resp = connection.getresponse()
        body = resp.read()
    except (http.client.HTTPException, OSError) as e:
        connection.close()
        if reused and method == "GET":
            return send_http(req, timeout)
        raise urllib.error.URLError(e) from e
    if resp.will_close:
        connection.close()
    else:
        give_back(url.netloc, connection)
    location = resp.getheader("Location")
    if resp.status in (301, 302, 303, 307, 308) and method == "GET" and location:
        moved = urllib.request.Request(urllib.parse.urljoin(req.full_url, location), headers=dict(req.headers))  # noqa: S310
        return read_through_urlopen(moved, timeout)
    if resp.status >= 300:
        raise urllib.error.HTTPError(req.full_url, resp.status, resp.reason, resp.headers, io.BytesIO(body))
    return body


def rest(email: str, method: str, path: str, body: dict[str, Any] | str | None = None) -> bytes:
    """Calls the Jira REST API and returns the response body. `body` is sent as JSON: an object, or a string for the
    endpoints that take one. Tries again when Jira says it is busy (HTTP 429, or 503 for a read), and once with the token in the
    Keychain when Jira rejects the one read before (HTTP 401), because `login` may have stored a new one meanwhile."""
    token = api_token(email)
    auth = base64.b64encode(f"{email}:{token}".encode()).decode()
    attempt, reread = 0, False
    while True:
        req = urllib.request.Request(  # noqa: S310 (the URL is the user's Jira site)
            f"{site()}{path}",
            data=json.dumps(body).encode() if body else None,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        req.add_unredirected_header("Authorization", f"Basic {auth}")  # urllib copies other headers to a redirect, maybe to another host
        try:
            return send_http(req, 15)
        except urllib.error.HTTPError as e:
            if e.code == 401 and not reread:
                reread = True
                _token.pop(email, None)
                try:
                    fresh = api_token(email)
                except RuntimeError:
                    fresh = token
                if fresh != token:
                    token, auth = fresh, base64.b64encode(f"{email}:{fresh}".encode()).decode()
                    continue
            wait = retry_wait(e, attempt, method)
            if wait is None:
                raise RuntimeError(f"HTTP {e.code} {e.read()[:150].decode(errors='replace')}") from e
            time.sleep(wait)
            attempt += 1
        except urllib.error.URLError as e:
            raise RuntimeError(str(e.reason)) from e


def either(with_acli: Callable[[], T], with_rest: Callable[[], T]) -> T:
    """Reads through `with_acli` when the board runs acli, else through `with_rest`, which needs the API token. When acli
    fails and a token is stored, `with_rest` runs instead, so a logged-out acli does not stop a read. For reads only: a
    write that fails must not run twice."""
    if not uses_acli():
        return with_rest()
    try:
        return with_acli()
    except RuntimeError:
        try:
            usable = has_token(my_email())
        except RuntimeError:
            usable = False
        if not usable:
            raise
        return with_rest()


def get_pages(email: str, path: str) -> list[Any]:
    """Every item of a paged REST list, one request per page, that answers {"values": [...], "isLast": bool}. Needs the
    API token."""
    items: list[Any] = []
    while True:
        page = json.loads(rest(email, "GET", f"{path}?maxResults=50&startAt={len(items)}"))
        found = page.get("values") or []
        items += found
        if page.get("isLast", True) or not found:
            return items


def get_all(email: str, paths: list[str]) -> list[Any]:
    """The JSON answers to GET requests of `paths`, which do not depend on each other, loaded side by side. Needs the API
    token."""
    return conf.side_by_side(lambda path: json.loads(rest(email, "GET", path)), paths)
