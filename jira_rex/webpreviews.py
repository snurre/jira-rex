"""The data of web previews: Confluence pages through the REST API and GitHub pull requests through gh."""

import base64
import json
import re
from typing import Any, TypeVar

from . import jira, system

T = TypeVar("T")


PAGE_URL = re.compile(
    r"https://([^/?#]+)/wiki/(?:spaces/[^/?#]+/pages/(?:edit-v2/)?(\d+)|x/([\w-]+)|pages/viewpage\.action\?pageId=(\d+))(?:[/?#&].*)?"
)


PULL_URL = re.compile(r"https://github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)(?:[/?#].*)?")


PULL_FIELDS = "title,state,isDraft,author,updatedAt,reviewDecision,additions,deletions,headRefName,baseRefName,body,statusCheckRollup"


GH_MISSING, GH_LOGGED_OUT = "gh is not installed", "gh is logged out"


def page_id(url: str) -> str | None:
    """The id of a Confluence page that `url` links to on the Atlassian site, or None. It reads the long form
    (https://acme.atlassian.net/wiki/spaces/ENG/pages/123/Title), the edit form, the short form (/wiki/x/kIINxQ, which
    encodes the id) and the old viewpage.action?pageId=123 form. Before the site is known, any atlassian.net site
    counts."""
    match = PAGE_URL.fullmatch(url)
    if not match or not jira.on_site(match.group(1)):
        return None
    if match.group(3):
        try:
            return str(int.from_bytes(base64.urlsafe_b64decode(match.group(3) + "=" * (-len(match.group(3)) % 4)), "little"))
        except ValueError:
            return None
    return match.group(2) or match.group(4)


def load_page(email: str, page: str | None) -> dict[str, Any]:
    """A Confluence page for a hover preview, as {title, space, updated, body}: its title, the name of its space, the
    date of its last version and the first blocks of its body (ADF). Needs the API token."""
    data = json.loads(jira.rest(email, "GET", f"/wiki/api/v2/pages/{page}?body-format=atlas_doc_format&include-version=true"))
    try:
        space = json.loads(jira.rest(email, "GET", f"/wiki/api/v2/spaces/{data['spaceId']}")).get("name", "")
    except (RuntimeError, ValueError, KeyError):
        space = ""
    try:
        body = json.loads(((data.get("body") or {}).get("atlas_doc_format") or {}).get("value") or "{}")
    except ValueError:
        body = {}
    return {
        "title": data.get("title", ""),
        "space": space,
        "updated": ((data.get("version") or {}).get("createdAt") or "")[:10],
        "body": {"type": "doc", "content": (body.get("content") or [])[:8]},  # enough for a preview, cheap to draw
    }


def load_pull(url: str) -> dict[str, Any]:
    """A GitHub pull request for a hover preview, from `gh pr view`, with the fields in PULL_FIELDS and its "name",
    such as acme/web#12. When gh is missing or logged out, the error says how to fix it from the board."""
    match = PULL_URL.fullmatch(url)
    if not match:
        raise RuntimeError("not a pull request link")
    owner, repo, number = match.groups()
    if not system.installed("gh"):
        raise RuntimeError(GH_MISSING)
    try:
        pull = json.loads(jira.run_tool("gh", "pr", "view", number, "-R", f"{owner}/{repo}", "--json", PULL_FIELDS))
    except RuntimeError as e:
        if "auth login" in str(e) or "not logged" in str(e).lower() or "HTTP 401" in str(e):
            jira.GH_LOGIN[:] = [True]
            raise RuntimeError(GH_LOGGED_OUT) from e
        raise
    return {**pull, "name": f"{owner}/{repo}#{number}"}


def preview_kind(url: str) -> str | None:
    """The kind of web preview a link has: "page" for a Confluence page, "pull" for a GitHub pull request, else None."""
    return "page" if page_id(url) else "pull" if PULL_URL.fullmatch(url) else None


def load_preview(email: str, url: str) -> dict[str, Any]:
    """The data of the web preview of `url`: a Confluence page (needs the API token) or a GitHub pull request (needs
    `gh`)."""
    return load_page(email, page_id(url)) if preview_kind(url) == "page" else load_pull(url)


PULL_STATES = {"OPEN": ("open", "green"), "DRAFT": ("draft", "dim"), "MERGED": ("merged", "magenta"), "CLOSED": ("closed", "red")}


def pull_state(pull: dict[str, Any]) -> tuple[str, str]:
    """The state of a pull request from load_pull as (word, colour name), such as ("draft", "dim"), or ("", "")."""
    draft = pull.get("isDraft") and pull.get("state") == "OPEN"
    return PULL_STATES.get("DRAFT" if draft else pull.get("state", ""), ("", ""))


def checks_text(checks: list[dict[str, Any]] | None) -> str:
    """A pull request's checks in a few words, such as "18 checks passed" or "2 of 19 checks failed"."""
    results = [(check.get("conclusion") or check.get("state") or check.get("status") or "").upper() for check in checks or []]
    if not results:
        return ""
    failed = sum(r in ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE") for r in results)
    done = sum(r in ("SUCCESS", "NEUTRAL", "SKIPPED") for r in results)
    total = f"{len(results)} check{'s' if len(results) > 1 else ''}"
    if failed:
        return f"{failed} of {total} failed"
    return f"{total} passed" if done == len(results) else f"{len(results) - done} of {total} running"


def pull_health(pull: dict[str, Any]) -> list[tuple[str, str]]:
    """The review and the checks of a pull request as (text, colour name): red when something is wrong, green when all is
    well, else dim."""
    parts = []
    for part in ((pull.get("reviewDecision") or "").replace("_", " ").lower(), checks_text(pull.get("statusCheckRollup"))):
        if part:
            bad, good = "failed" in part or part == "changes requested", part == "approved" or part.endswith("passed")
            parts.append((part, "red" if bad else "green" if good else "dim"))
    return parts
