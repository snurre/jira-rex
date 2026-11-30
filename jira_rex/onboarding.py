"""First run: installing tools and logging in."""

import curses
import getpass
import os
import re
import subprocess
from typing import TYPE_CHECKING

from . import cache, jira, paint, system

if TYPE_CHECKING:
    from . import workboard


def switch_login() -> None:
    """After a login: forgets the login state (reset_login), and clears the cache when the login is to another Jira
    site than the one the cache holds, so that the board never shows one site's cards, tickets or project keys for
    another. The site of the cache is the recorded one, else the one this run used before."""
    before = cache.cached_site() or (jira._site[0] if jira._site else os.environ.get("JIRA_BOARD_SITE", ""))
    jira.reset_login()
    try:
        after = jira.site()
    except RuntimeError:
        return
    if before and before.rstrip("/") != after:
        cache.clear_cache()
    cache.note_site(after)


def logout() -> int:
    """Forgets the login that `login` stored: the API token in the secret store, the email and site, and the saved Jira
    data. It does not log acli out. To use another account or site, run this and then `login`."""
    try:
        email = jira.configured_email() or jira.my_email()
    except RuntimeError:
        email = ""
    stored = os.path.exists(jira.login_file())
    if not email and not stored:
        print("No login is stored.")
        return 0
    if email:
        failed = system.delete_secret("rex-jira", email)
        if failed:
            print(failed)
            return 1
        print(f"Removed the API token of {email} from {system.SECRET_STORE}.")
    if stored:
        os.remove(jira.login_file())
        print(f"Removed {jira.login_file()}.")
    cache.clear_cache()
    jira.reset_login()
    print("Cleared the saved Jira data. Run `login` to store another token. acli stays logged in.")
    return 0


def login() -> int:
    """Stores an API token in the system's secret store and checks that Jira accepts it.

    The email and the site come from the `email` and `site` options or from acli. When neither knows them, this asks
    for them and keeps them, once the token works, so that the board runs without acli.

    The token goes through `security -i` on stdin: the `-w` prompt of `security` is a password prompt
    that may cut long input, and Atlassian tokens are about 190 characters.
    """
    asked = False

    def refuse(message: str) -> int:
        print(message)
        if asked:
            jira.reset_login()  # the email and site typed for this try are not kept
        return 1

    try:
        email = jira.my_email()
    except RuntimeError:
        email, asked = input("Atlassian account email: ").strip(), True
    if not re.fullmatch(r"[^\s\"\\@]+@[^\s\"\\@]+", email):
        return refuse(f"The email {email!r} is not usable. Set the `email` option, or log in again with `acli jira auth login --web`.")
    try:
        site_url = jira.site()
    except RuntimeError:
        site_url, asked = jira.normalize_site(input("Jira site, for example https://acme.atlassian.net: ")), True
        if not site_url:
            return refuse("That is not a Jira site address.")
    if asked:
        jira.use_login(email, site_url)
    print(f"Storing an Atlassian API token for {email} in {system.SECRET_STORE}.")
    print(f"The token page opens in your browser: {TOKEN_PAGE}")
    print("Click 'Create API token' (not 'Create API token with scopes'), copy the token, and paste it here.")
    system.open_page(TOKEN_PAGE)
    token = getpass.getpass("API token (input hidden): ").strip()
    if not re.fullmatch(r"[\w=+/.\-]+", token):
        return refuse("The token has unexpected characters. Paste only the token.")
    failed = system.store_secret("rex-jira", email, token)
    if failed:
        return refuse(failed)
    jira._token.pop(email, None)  # read the stored token back, not one kept from before
    print(f"Stored {len(token)} characters; reading back {len(jira.api_token(email))}.")
    try:
        name = jira.my_name(email)
    except (RuntimeError, ValueError, KeyError) as e:
        return refuse(f"Jira rejected the token: {e}")
    print(f"Jira accepts the token (signed in as {name}).")
    if asked:
        jira.store_login(email, site_url)
        print(f"Kept {email} and {site_url} in {jira.login_file()}.")
    return 0


TOKEN_PAGE = "https://id.atlassian.com/manage-profile/security/api-tokens"  # noqa: S105 (a web address)
LOGINS = {
    "brew": ("Get Homebrew", "The board installs its tools with Homebrew. Opens https://brew.sh"),
    "install-acli": ("Install acli and log in", "Installs acli, Atlassian's command-line tool, with Homebrew, then logs in to Jira"),
    "acli": ("Log in to Jira", "Runs `acli jira auth login --web` in your browser"),
    "token": (
        "Store a Jira API token",
        "Opens the token page, then asks for the token; for ranking, boards, sprints and more, and a login of its own without acli",
    ),
    "gh": ("Install gh", "Installs GitHub's gh with Homebrew if needed, and logs in, for previews of pull requests"),
}


def setup_step(kind: str) -> bool:
    """Runs setup step `kind` of LOGINS in the terminal and returns whether it worked. The installs use Homebrew, and
    each one goes on to the login that the tool needs, so one choice gets a tool ready."""
    if kind in ("install-acli", "gh") and not system.is_mac() and not (kind == "gh" and system.installed("gh")):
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
        if not system.installed("gh"):
            print("$ brew install gh")
            if subprocess.run(["brew", "install", "gh"], check=False).returncode:
                return False
        print("$ gh auth login")
        return subprocess.run(["gh", "auth", "login"], check=False).returncode == 0
    return login() == 0


def run_login(screen: curses.window, kind: str) -> bool:
    """Leaves curses to run setup step `kind` (an install or a login, see LOGINS) in the terminal. Returns whether it
    worked."""
    with paint.outside_curses(screen):
        try:
            print(f"\n{LOGINS[kind][0]}…\n")
            ok = setup_step(kind)
            if ok:
                switch_login()
            input(f"\n{'Logged in' if ok else 'The login did not finish'}. Press Enter to go back to the board.")
        except (EOFError, KeyboardInterrupt, OSError, RuntimeError):
            ok = False
    return ok


def needed_logins(board: "workboard.Board", auth: str | None = None) -> list[tuple[str, bool]]:
    """The setup steps the board list offers, as (kind, optional): when there is no login at all, getting acli (unless the
    `auth` option turns acli off) and the API token, as either one lets the board start; else `auth`, the login the last
    error asks for and the acli login when acli is logged out; then the API token when the secret store has none, and gh
    when it is missing. The token and gh are optional, so they come last."""
    if not jira.login_available():
        getting_acli = (
            [("install-acli" if system.installed("brew") or not system.is_mac() else "brew", False)] if jira.acli_allowed() else []
        )
        return [*getting_acli, ("token", False)]
    kinds = [
        kind for kind in (auth, jira.auth_kind(board.error), jira.auth_kind(board.msg)) if kind and (kind != "acli" or jira.uses_acli())
    ]
    if "acli" not in kinds and board.error and jira.check_login():
        kinds.append("acli")
    email = board.me or (jira._email[0] if jira._email else "")  # no acli call here: the list must open at once
    needed = [(kind, False) for kind in dict.fromkeys(kinds)]
    if email and "token" not in kinds and "acli" not in kinds and not jira.has_token(email):  # unknown email: cannot tell
        needed.append(("token", True))
    if (jira.GH_LOGIN and system.installed("gh")) or (not system.installed("gh") and (system.installed("brew") or not system.is_mac())):
        needed.append(("gh", True))
    return needed


def login_entry(kind: str) -> dict[str, str]:
    """The board list's entry that runs setup step `kind` (see LOGINS). With gh installed, its step only logs in."""
    name, detail = LOGINS[kind]
    if kind in ("install-acli", "gh") and not system.is_mac() and not (kind == "gh" and system.installed("gh")):
        tool = "acli" if kind == "install-acli" else "gh"
        name, detail = f"Get {tool}", f"Opens the install page of {tool}; install it, then open the board again"
    elif kind == "gh" and system.installed("gh"):
        name, detail = "Log in to GitHub", "Runs `gh auth login`, for previews of pull requests"
    return {"value": f"login:{kind}", "name": f"→ {name}", "detail": detail}
