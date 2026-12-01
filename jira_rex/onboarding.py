"""First run: installing tools and logging in."""

import curses
import getpass
import subprocess

from . import jira, logins, system, term


def logout() -> int:
    """Forgets the login that `login` stored (see logins.forget_login), and says what it did. To use another account or
    site, run this and then `login`."""
    return logins.forget_login(print)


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
        return 1

    try:
        email = jira.my_email()
    except RuntimeError:
        email, asked = input("Atlassian account email: ").strip(), True
    if not logins.valid_email(email):
        return refuse(f"The email {email!r} is not usable. Set the `email` option, or log in again with `acli jira auth login --web`.")
    try:
        site_url = jira.site()
    except RuntimeError:
        site_url, asked = jira.normalize_site(input("Jira site, for example https://acme.atlassian.net: ")), True
        if not site_url:
            return refuse("That is not a Jira site address.")
    print(f"Storing an Atlassian API token for {email} in {system.SECRET_STORE}.")
    print(f"The token page opens in your browser: {logins.TOKEN_PAGE}")
    print("Click 'Create API token' (not 'Create API token with scopes'), copy the token, and paste it here.")
    system.open_page(logins.TOKEN_PAGE)
    token = getpass.getpass("API token (input hidden): ").strip()
    try:
        name = logins.sign_in(email, site_url, token, asked, print)
    except RuntimeError as e:
        return refuse(str(e))
    print(f"Jira accepts the token (signed in as {name}).")
    return 0


def setup_step(kind: str) -> bool:
    """Runs setup step `kind` of LOGINS in the terminal and returns whether it worked. The installs use Homebrew, and
    each one goes on to the login that the tool needs, so one choice gets a tool ready."""
    page = logins.setup_page(kind)
    if page:
        system.open_page(page[0])
        print(page[1])
        return False
    commands = logins.setup_commands(kind)
    if not commands:
        return login() == 0
    for command in commands:
        print("$ " + " ".join(command))
        if subprocess.run(command, check=False).returncode:
            return False
    return True


def run_login(screen: curses.window, kind: str) -> bool:
    """Leaves curses to run setup step `kind` (an install or a login, see LOGINS) in the terminal. Returns whether it
    worked."""
    with term.outside_curses(screen):
        try:
            print(f"\n{logins.LOGINS[kind][0]}…\n")
            ok = setup_step(kind)
            if ok:
                logins.switch_login()
            input(f"\n{'Logged in' if ok else 'The login did not finish'}. Press Enter to go back to the board.")
        except (EOFError, KeyboardInterrupt, OSError, RuntimeError):
            ok = False
    return ok
