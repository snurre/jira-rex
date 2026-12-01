"""Which setup steps a login needs, and storing the API token. The steps run in a terminal (see onboarding); nothing here
draws or asks."""

import os
import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from . import cache, jira, system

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


def store_token(email: str, token: str, say: Callable[[str], None] = lambda text: None) -> str:
    """Stores the API token in the system's secret store and checks that Jira accepts it. `say` hears how it went on the way.
    Returns the name that Jira signs the token in as. Raises RuntimeError with the reason when the token is refused."""
    if not re.fullmatch(r"[\w=+/.\-]+", token):
        raise RuntimeError("The token has unexpected characters. Paste only the token.")
    failed = system.store_secret("rex-jira", email, token)
    if failed:
        raise RuntimeError(failed)
    jira._token.pop(email, None)  # read the stored token back, not one kept from before
    say(f"Stored {len(token)} characters; reading back {len(jira.api_token(email))}.")
    try:
        return jira.my_name(email)
    except (RuntimeError, ValueError, KeyError) as e:
        raise RuntimeError(f"Jira rejected the token: {e}") from e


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
