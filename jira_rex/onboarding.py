"""First run: installing tools and logging in."""

import curses
import getpass
import os
import re
import subprocess

from . import cache, jira, logins, paint, system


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
    print(f"The token page opens in your browser: {logins.TOKEN_PAGE}")
    print("Click 'Create API token' (not 'Create API token with scopes'), copy the token, and paste it here.")
    system.open_page(logins.TOKEN_PAGE)
    token = getpass.getpass("API token (input hidden): ").strip()
    try:
        name = logins.store_token(email, token, print)
    except RuntimeError as e:
        return refuse(str(e))
    print(f"Jira accepts the token (signed in as {name}).")
    if asked:
        jira.store_login(email, site_url)
        print(f"Kept {email} and {site_url} in {jira.login_file()}.")
    return 0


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
            print(f"\n{logins.LOGINS[kind][0]}…\n")
            ok = setup_step(kind)
            if ok:
                logins.switch_login()
            input(f"\n{'Logged in' if ok else 'The login did not finish'}. Press Enter to go back to the board.")
        except (EOFError, KeyboardInterrupt, OSError, RuntimeError):
            ok = False
    return ok
