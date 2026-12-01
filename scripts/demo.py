"""Runs jira-rex on made-up tickets, without Jira or any login, to try it out and to make screenshots:

    uv run --no-project python scripts/demo.py

Every ticket, person and link here is invented. Jira, Confluence and GitHub are replaced by the functions below, and the
board keeps its data in a temporary folder, so the demo never touches your cache or your account.
"""

import datetime
import json
import os
import sys
import tempfile
from typing import Any, NoReturn

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

CACHE = tempfile.mkdtemp(prefix="jira-rex-demo-")
os.environ["XDG_CACHE_HOME"] = CACHE
os.environ.update(
    {
        "JIRA_BOARD_PROJECT": "SHOP",
        "JIRA_BOARD_COLUMNS": "To Do|In Progress|In Review|Done",
        "JIRA_BOARD_LABELS": "true",
        "JIRA_BOARD_REFRESH": "0",
        "JIRA_BOARD_SITE": "https://example.atlassian.net",
    }
)
os.makedirs(os.path.join(CACHE, "jira-rex"), exist_ok=True)
with open(os.path.join(CACHE, "jira-rex", "last-project"), "w") as f:  # start on the board, not on the welcome list
    json.dump({"name": "SHOP", "settings": {"PROJECT": "SHOP"}, "backlog": False}, f)

from jira_rex import images, jira, mainloop, reads, system, webpreviews  # noqa: E402

PEOPLE = {name: {"accountId": f"demo-{n}", "displayName": name} for n, name in enumerate(["Ada Lovelace", "Alan Turing", "Grace Hopper"])}
ME = {**PEOPLE["Ada Lovelace"], "emailAddress": "ada@example.com"}
EPICS = {"SHOP-1": "New checkout", "SHOP-2": "Faster search"}
FACES = {
    "Ada Lovelace": ((203, 166, 247), (245, 194, 231)),
    "Alan Turing": ((137, 180, 250), (148, 226, 213)),
    "Grace Hopper": ((250, 179, 135), (249, 226, 175)),
}
CATEGORY = {"To Do": "new", "In Progress": "indeterminate", "In Review": "indeterminate", "Done": "done"}

TICKETS = [
    ("SHOP-14", "Show delivery dates on the basket page", "To Do", "Story", "Medium", None, ["web"], "SHOP-1"),
    ("SHOP-15", "Remember the last payment method", "To Do", "Story", "Low", "Alan Turing", ["payments"], "SHOP-1"),
    ("SHOP-16", "Search results jump while images load", "To Do", "Bug", "High", None, ["web", "search"], "SHOP-2"),
    ("SHOP-11", "Apple Pay on the checkout page", "In Progress", "Story", "High", "Ada Lovelace", ["payments", "web"], "SHOP-1"),
    ("SHOP-12", "Cache search suggestions for an hour", "In Progress", "Task", "Medium", "Grace Hopper", ["search"], "SHOP-2"),
    ("SHOP-9", "Retry a payment when the bank times out", "In Review", "Bug", "Highest", "Alan Turing", ["payments"], "SHOP-1"),
    ("SHOP-10", "Typo-tolerant product search", "In Review", "Story", "Medium", "Ada Lovelace", ["search"], "SHOP-2"),
    ("SHOP-7", "Move order emails to the new template", "Done", "Task", "Low", "Grace Hopper", ["email"], None),
    ("SHOP-8", "Sort search results by price", "Done", "Story", "Medium", "Ada Lovelace", ["search"], "SHOP-2"),
]


def card(
    key: str, summary: str, status: str, kind: str, priority: str, who: str | None, labels: list[str], epic: str | None
) -> dict[str, Any]:
    return {
        "key": key,
        "summary": summary,
        "status": status,
        "category": CATEGORY[status],
        "assignee": PEOPLE.get(who),
        "type": kind,
        "priority": priority,
        "labels": labels,
        "parent": {"key": epic, "summary": EPICS[epic]} if epic else None,
    }


CARDS = [card(*ticket) for ticket in TICKETS]
CARDS[5]["flagged"] = True  # SHOP-9 is stuck on the bank


def fake_fetch_all(me: str, query: str, *args: object, **kwargs: object) -> dict[str, Any]:
    end = (datetime.date.today() + datetime.timedelta(days=5)).isoformat()
    return {
        "cards": [dict(c) for c in CARDS],
        "layout": None,
        "me": ME["emailAddress"],
        "account": ME["accountId"],
        "note": "",
        "limits": {},
        "sprints": [{"name": "Sprint 14", "end": end, "goal": "Pay with Apple Pay"}],
    }


def draw_face(background: tuple[int, int, int], skin: tuple[int, int, int], size: int = 64) -> bytes:
    """A round avatar, 64 pixels wide: a head and shoulders on a coloured background, as RGBA bytes."""
    pixels = bytearray()
    for y in range(size):
        for x in range(size):
            dx, dy = x + 0.5 - size / 2, y + 0.5 - size / 2
            head = dx * dx + (dy + size * 0.12) ** 2 < (size * 0.2) ** 2
            shoulders = (dx / (size * 0.38)) ** 2 + ((dy - size * 0.5) / (size * 0.3)) ** 2 < 1
            pixels += bytes((*(skin if head or shoulders else background), 255))
    return bytes(pixels)


def save_avatars() -> None:
    """Writes a made-up avatar for each person into the cache, so the board shows them without any download."""
    faces = os.path.join(CACHE, "faces")  # a copy by name, for scripts/screenshot.py, which draws the avatars itself
    for folder in (os.path.dirname(images.avatar_path("x")), faces):
        os.makedirs(folder, exist_ok=True)
    for name, (background, skin) in FACES.items():
        png = images.png_bytes(64, 64, images.round_image(64, 64, draw_face(background, skin)))
        for path in (images.avatar_file(PEOPLE[name]), os.path.join(faces, f"{name}.png")):
            with open(path, "wb") as f:
                f.write(png)


PAGE = "https://example.atlassian.net/wiki/spaces/SHOP/pages/1001/Checkout"


def fake_issue(key: str, email: str = "", issue_id: str = "") -> dict[str, Any]:
    c = next((c for c in CARDS if c["key"] == key), None) or card(
        key, EPICS.get(key, "A ticket"), "In Progress", "Epic", "Medium", None, [], None
    )
    link = "https://github.com/example/shop/pull/42"
    return {
        "key": key,
        "id": "1",
        "flagged": bool(c.get("flagged")),
        "fields": {
            "summary": c["summary"],
            "status": {"name": c["status"], "statusCategory": {"key": c["category"]}},
            "issuetype": {"name": c["type"]},
            "priority": {"name": c["priority"]},
            "assignee": c["assignee"],
            "reporter": PEOPLE["Grace Hopper"],
            "labels": c["labels"],
            "parent": {"key": c["parent"]["key"], "fields": {"summary": c["parent"]["summary"]}} if c["parent"] else None,
            "created": "2026-11-02T09:00:00.000+0000",
            "updated": "2026-11-27T15:30:00.000+0000",
            "description": "Customers ask for this in most support chats.\n\n"
            f"The design is on {PAGE} and the work is in {link}. It builds on SHOP-7.",
            "subtasks": [],
            "issuelinks": [
                {
                    "type": {"inward": "is blocked by", "outward": "blocks"},
                    "outwardIssue": {"key": "SHOP-15", "fields": {"summary": "Remember the last payment method"}},
                }
            ],
            "comment": {
                "total": 1,
                "comments": [
                    {"author": PEOPLE["Alan Turing"], "created": "2026-11-26T10:12:00.000+0000", "body": "The bank's test cards work now."}
                ],
            },
            "attachment": [],
        },
        "development": {
            "pulls": [{"id": "#42", "name": "Add Apple Pay", "status": "OPEN", "url": link, "repositoryName": "example/shop"}],
            "branches": [],
        },
    }


def fake_pull(url: str) -> dict[str, Any]:
    return {
        "name": "example/shop#42",
        "state": "OPEN",
        "isDraft": False,
        "reviewDecision": "APPROVED",
        "statusCheckRollup": [{"conclusion": "SUCCESS"}] * 12,
        "title": "Add Apple Pay to the checkout",
        "author": {"login": "ada"},
        "updatedAt": "2026-11-27T15:00:00Z",
        "additions": 412,
        "deletions": 37,
        "headRefName": "shop-11-apple-pay",
        "baseRefName": "main",
        "body": "Adds Apple Pay next to the card form.\nThe button shows only on devices that support it.",
    }


def fake_page(email: str, page: str | None) -> dict[str, Any]:
    return {
        "title": "Checkout",
        "space": "Shop",
        "updated": "2026-11-20",
        "body": "How a customer pays, step by step.\nThe card form, Apple Pay, and what happens when a payment fails.",
    }


def offline(*args: object, **kwargs: object) -> NoReturn:
    raise RuntimeError("the demo has no Jira")


reads.fetch_all = fake_fetch_all
reads.load_issue = fake_issue
jira.acli = jira.rest = offline
jira.my_email = lambda: ME["emailAddress"]
jira.my_account = lambda email: ME["accountId"]
jira.has_token = lambda email: True
system.installed = lambda tool: True  # the demo needs no acli, gh or login
webpreviews.load_pull = fake_pull
webpreviews.load_page = fake_page

save_avatars()
mainloop.main()
