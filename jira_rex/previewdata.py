"""What a hover preview shows, as plain data: for a ticket, a Confluence page and a GitHub pull request. A frontend lays it
out in its own way."""

from dataclasses import dataclass, field
from typing import Any

from . import adf, conf, ticket, webpreviews, workboard


@dataclass
class CardPreview:
    key: str
    type: str
    status: dict[str, Any] | None  # Jira's status record: the name and the category
    priority: str
    summary: str
    assignee: str  # the display name, or "unassigned"
    assignee_id: str = ""  # the account ID, for the avatar; empty when nobody holds the ticket
    flagged: bool = False
    labels: list[str] = field(default_factory=list)
    parent: dict[str, str] | None = None  # {"key", "summary"}
    description: list[adf.Block] = field(default_factory=list)  # only when the ticket is saved


@dataclass
class PagePreview:
    facts: str  # the space and the last update
    title: str
    body: list[adf.Block] = field(default_factory=list)


@dataclass
class PullPreview:
    name: str  # owner/repo#number
    state: tuple[str, str]  # (word, colour name), or ("", "")
    health: list[tuple[str, str]]  # the review and the checks as (text, colour name)
    title: str
    about: str  # who opened it, when it changed and how big it is
    branches: str  # "head → base", or ""
    body: str  # the description, as Markdown text


def card_preview(card: conf.Card | None, issue: dict[str, Any] | None = None) -> CardPreview | None:
    """The preview of a ticket's card, with the start of the description when the ticket is saved (`issue`). None without a
    card, or for a card with no summary."""
    if not card or "summary" not in card:
        return None
    description = ((issue or {}).get("fields") or {}).get("description")
    return CardPreview(
        key=card.get("key") or "",
        type=card.get("type") or "",
        status={"name": card["status"], "statusCategory": {"key": card.get("category", "")}} if card.get("status") else None,
        priority=card.get("priority") or "",
        flagged=bool(card.get("flagged")),
        summary=card["summary"],
        assignee=(card.get("assignee") or {}).get("displayName", "unassigned"),
        assignee_id=(card.get("assignee") or {}).get("accountId", ""),
        labels=list(card.get("labels") or []),
        parent=card.get("parent"),
        description=adf.parse(description) if description else [],
    )


def page_preview(page: dict[str, Any] | None) -> PagePreview | None:
    """The preview of a Confluence page from webpreviews.load_page. None without a page."""
    if not page:
        return None
    facts = " · ".join(x for x in (page.get("space"), f"updated {page['updated']}" if page.get("updated") else "") if x)
    return PagePreview(facts, page.get("title") or "", adf.parse(page.get("body") or {}))


def pull_preview(pull: dict[str, Any] | None) -> PullPreview | None:
    """The preview of a pull request from webpreviews.load_pull. None without a pull request."""
    if not pull:
        return None
    who = (pull.get("author") or {}).get("login", "")
    size = f"+{pull.get('additions', 0)} −{pull.get('deletions', 0)}"
    return PullPreview(
        name=pull.get("name", ""),
        state=webpreviews.pull_state(pull),
        health=webpreviews.pull_health(pull),
        title=pull.get("title") or "",
        about=" · ".join(x for x in (who, f"updated {(pull.get('updatedAt') or '')[:10]}", size) if x),
        branches=f"{pull['headRefName']} → {pull.get('baseRefName', '')}" if pull.get("headRefName") else "",
        body=pull.get("body") or "",
    )


def preview_card(board: "workboard.Board", tickets: "ticket.Tickets", key: str) -> conf.Card | None:
    """The card a hover preview shows for `key`: the board's own, else one made from the ticket loaded or saved."""
    issue = tickets.issues.get(key)
    try:
        return workboard.card_for(board, key, issue) if issue or any(c["key"] == key for c in board.cards) else None
    except (KeyError, TypeError):
        return None
