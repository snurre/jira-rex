"""What a hover preview shows, as plain data."""

from support import ISSUE, card, jb, run


def test_a_card_preview_holds_the_facts_the_labels_and_the_description_blocks():
    c = {**card("A-1", "In Dev"), "summary": "Fix the login", "type": "Bug", "priority": "High", "labels": ["web"]}
    preview = jb.card_preview(c, ISSUE)
    assert (preview.type, preview.status["name"], preview.status["statusCategory"], preview.priority) == (
        "Bug",
        "In Dev",
        {"key": "indeterminate"},
        "High",
    )
    assert (preview.summary, preview.assignee, preview.labels) == (
        "Fix the login",
        "unassigned",
        ["web"],
    )
    assert preview.description and preview.description[0].kind == "group"
    assert jb.card_preview(c).description == [] and jb.card_preview(None) is None and jb.card_preview({"key": "A-1"}) is None


def test_a_page_preview_holds_the_title_the_facts_and_the_body_blocks():
    page = {"title": "Runbook", "space": "OPS", "updated": "2026-11-20", "body": {"type": "doc", "content": []}}
    preview = jb.page_preview(page)
    assert (preview.facts, preview.title) == ("OPS · updated 2026-11-20", "Runbook") and jb.page_preview(None) is None


def test_a_pull_preview_holds_the_state_the_health_and_the_branches():
    pull = {
        "name": "acme/web#12",
        "title": "Fix it",
        "state": "OPEN",
        "isDraft": True,
        "author": {"login": "amy"},
        "updatedAt": "2026-11-21T10:00:00Z",
        "additions": 3,
        "deletions": 1,
        "headRefName": "fix",
        "baseRefName": "main",
        "body": "## Why",
    }
    preview = jb.pull_preview(pull)
    assert preview.state == ("draft", "dim") and preview.branches == "fix → main" and preview.about == "amy · updated 2026-11-21 · +3 −1"
    assert jb.pull_preview({**pull, "headRefName": ""}).branches == "" and jb.pull_preview(None) is None


if __name__ == "__main__":
    run(globals())
