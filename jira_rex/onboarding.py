"""First run: installing tools and logging in."""

import curses
import getpass
import json
import os
import re
import shutil
import subprocess
from typing import TYPE_CHECKING

from . import cache, jira, paint, system

if TYPE_CHECKING:
    from . import workboard


def switch_login() -> None:
    """After a login: forgets the login state (reset_login), and clears the cache when the login is to another Jira
    site, so that the board never shows one site's cards, tickets or project keys for another."""
    before = jira._site[0] if jira._site else os.environ.get("JIRA_BOARD_SITE", "")
    jira.reset_login()
    try:
        after = jira.site()
    except RuntimeError:
        return
    if before and before.rstrip("/") != after:
        cache.clear_cache()


def login() -> int:
    """Stores an API token in the Keychain and checks that Jira accepts it.

    The token goes through `security -i` on stdin: the `-w` prompt of `security` is a password prompt
    that may cut long input, and Atlassian tokens are about 190 characters.
    """
    try:
        email = jira.my_email()
    except RuntimeError as e:
        print(f"Log in to Jira first, with `acli jira auth login --web` ({e}).")
        return 1
    if not re.fullmatch(r"[^\s\"\\@]+@[^\s\"\\@]+", email):
        print(f"The acli login has no usable email ({email!r}). Log in again with `acli jira auth login --web`.")
        return 1
    print(f"Storing an Atlassian API token for {email} in {system.SECRET_STORE}.")
    print(f"The token page opens in your browser: {TOKEN_PAGE}")
    print("Click 'Create API token' (not 'Create API token with scopes'), copy the token, and paste it here.")
    system.open_page(TOKEN_PAGE)
    token = getpass.getpass("API token (input hidden): ").strip()
    if not re.fullmatch(r"[\w=+/.\-]+", token):
        print("The token has unexpected characters. Paste only the token.")
        return 1
    failed = system.store_secret("rex-jira", email, token)
    if failed:
        print(failed)
        return 1
    jira._token.pop(email, None)  # read the stored token back, not one kept from before
    print(f"Stored {len(token)} characters; reading back {len(jira.api_token(email))}.")
    try:
        name = json.loads(jira.rest(email, "GET", "/rest/api/3/myself"))["displayName"]
    except (RuntimeError, ValueError, KeyError) as e:
        print(f"Jira rejected the token: {e}")
        return 1
    print(f"Jira accepts the token (signed in as {name}).")
    return 0


def auth_kind(message: str) -> str | None:
    """Which login an error message asks for: "acli" when acli is logged out, "token" when the API token is missing or
    rejected, else None."""
    text = message.lower()
    if "no api token" in text or "http 401" in text:  # a REST error; its text can say "Unauthorized" too
        return "token"
    return "acli" if "unauthorized" in text or "auth login" in text else None


def check_login() -> str | None:
    """ "acli" when acli is not logged in, else None. Some acli errors, such as "failed to fetch work item details", do not
    say that the login is the cause, so this asks acli directly."""
    try:
        jira.acli("jira", "auth", "status")
    except RuntimeError:
        return "acli"
    return None


TOKEN_PAGE = "https://id.atlassian.com/manage-profile/security/api-tokens"  # noqa: S105 (a web address)
LOGINS = {
    "brew": ("Get Homebrew", "The board installs its tools with Homebrew. Opens https://brew.sh"),
    "install-acli": ("Install acli and log in", "Installs acli, Atlassian's command-line tool, with Homebrew, then logs in to Jira"),
    "acli": ("Log in to Jira", "Runs `acli jira auth login --web` in your browser"),
    "token": ("Store a Jira API token", "Opens the token page, then asks for the token; for ranking, boards, sprints and more"),
    "gh": ("Install gh", "Installs GitHub's gh with Homebrew if needed, and logs in, for previews of pull requests"),
}


def installed(tool: str) -> bool:
    """Whether `tool` is on PATH. The Rex plugin puts Homebrew's folders on PATH."""
    return shutil.which(tool) is not None


def setup_step(kind: str) -> bool:
    """Runs setup step `kind` of LOGINS in the terminal and returns whether it worked. The installs use Homebrew, and
    each one goes on to the login that the tool needs, so one choice gets a tool ready."""
    if kind in ("install-acli", "gh") and not system.is_mac() and not (kind == "gh" and installed("gh")):
        tool = "acli" if kind == "install-acli" else "gh"
        system.open_page(system.INSTALL_PAGES[tool])
        print(f"Install {tool} with the steps on {system.INSTALL_PAGES[tool]}, which opened in your browser. Then open the board again.")
        return False
    if kind == "brew":
        system.open_page("https://brew.sh")
        print("Install Homebrew with the command on https://brew.sh, which opened in your browser. Then open the board again.")
        return False
    if kind == "install-acli":
        for cmd in (["brew", "tap", "atlassian/homebrew-acli"], ["brew", "install", "acli"]):
            print("$ " + " ".join(cmd))
            if subprocess.run(cmd, check=False).returncode:
                return False
        kind = "acli"
    if kind == "acli":
        print("$ acli jira auth login --web")
        return subprocess.run(["acli", "jira", "auth", "login", "--web"], check=False).returncode == 0
    if kind == "gh":
        if not installed("gh"):
            print("$ brew install gh")
            if subprocess.run(["brew", "install", "gh"], check=False).returncode:
                return False
        print("$ gh auth login")
        return subprocess.run(["gh", "auth", "login"], check=False).returncode == 0
    return login() == 0


def run_login(screen: curses.window, kind: str) -> bool:
    """Leaves curses to run setup step `kind` (an install or a login, see LOGINS) in the terminal. Returns whether it
    worked."""
    curses.endwin()
    os.write(1, paint.MOUSE_OFF)
    try:
        print(f"\n{LOGINS[kind][0]}…\n")
        ok = setup_step(kind)
        if ok:
            switch_login()
        input(f"\n{'Logged in' if ok else 'The login did not finish'}. Press Enter to go back to the board.")
    except (EOFError, KeyboardInterrupt, OSError, RuntimeError):
        ok = False
    finally:
        os.write(1, paint.MOUSE_ON)
        screen.refresh()
    return ok


def needed_logins(board: "workboard.Board", auth: str | None = None) -> list[tuple[str, bool]]:
    """The setup steps the board list offers, as (kind, optional): getting acli when it is missing (alone, as nothing
    works without it); else `auth`, the login the last error asks for and the acli login when acli is logged out; then
    the API token when the Keychain has none, and gh when it is missing. The token and gh are optional, so they come
    last."""
    if not installed("acli"):  # nothing works without acli, so getting it is the only step to offer
        return [("install-acli" if installed("brew") or not system.is_mac() else "brew", False)]
    kinds = [kind for kind in (auth, auth_kind(board.error), auth_kind(board.msg)) if kind]
    if "acli" not in kinds and board.error and check_login():
        kinds.append("acli")
    email = board.me or (jira._email[0] if jira._email else "")  # no acli call here: the list must open at once
    needed = [(kind, False) for kind in dict.fromkeys(kinds)]
    if email and "token" not in kinds and "acli" not in kinds and not jira.has_token(email):  # unknown email: cannot tell
        needed.append(("token", True))
    if (jira.GH_LOGIN and installed("gh")) or (not installed("gh") and (installed("brew") or not system.is_mac())):
        needed.append(("gh", True))
    return needed


def login_entry(kind: str) -> dict[str, str]:
    """The board list's entry that runs setup step `kind` (see LOGINS). With gh installed, its step only logs in."""
    name, detail = LOGINS[kind]
    if kind in ("install-acli", "gh") and not system.is_mac() and not (kind == "gh" and installed("gh")):
        tool = "acli" if kind == "install-acli" else "gh"
        name, detail = f"Get {tool}", f"Opens the install page of {tool}; install it, then open the board again"
    elif kind == "gh" and installed("gh"):
        name, detail = "Log in to GitHub", "Runs `gh auth login`, for previews of pull requests"
    return {"value": f"login:{kind}", "name": f"→ {name}", "detail": detail}
