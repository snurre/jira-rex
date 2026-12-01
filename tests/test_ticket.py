"""A ticket as plain data: what the details view holds, before any frontend lays it out."""

import copy

from support import ISSUE, ME, OTHER, jb, run


def test_a_ticket_holds_the_facts_of_the_issue_as_plain_data():
    item = jb.of_issue({**ISSUE, "flagged": True, "remotelinks": [{"title": "Spec", "url": "https://x.io/spec"}]})
    assert (item.key, item.type, item.priority, item.flagged) == ("A-1", "Bug", "High", True)
    assert item.assignee == ME["displayName"] and item.reporter == "" and item.labels == ["web", "auth"]
    assert item.parent == {"key": "A-9", "summary": "Login epic"} and (item.created, item.updated) == ("2026-11-20", "2026-11-22")
    assert [(t.key, t.category) for t in item.subtasks] == [("A-2", "done")]
    assert [(link.verb, link.key, link.summary) for link in item.links] == [("blocks", "A-3", "Release")]
    assert item.web_links == [("Spec", "https://x.io/spec")]


def test_the_comments_keep_their_text_unwrapped_and_say_how_many_are_missing():
    item = jb.of_issue(ISSUE)
    assert item.comment_total == 3 and [c.author for c in item.comments] == [OTHER["displayName"]]
    assert item.comments[0].created == "2026-11-21" and item.comments[0].body[0].spans == [("Looks good", "")]


def test_a_ticket_names_the_accounts_of_its_people_once():
    issue = copy.deepcopy(ISSUE)
    issue["fields"]["reporter"] = ME
    item = jb.of_issue(issue)
    assert (item.assignee_id, item.reporter_id, item.comments[0].author_id) == (ME["accountId"], ME["accountId"], OTHER["accountId"])
    assert [p["accountId"] for p in item.people] == [ME["accountId"], OTHER["accountId"]]
    assert jb.of_issue({"key": "A-4", "fields": {"summary": "x"}}).people == []


def test_development_and_a_bare_issue_need_no_fields():
    item = jb.of_issue(
        {
            "key": "A-5",
            "development": {
                "pulls": [{"id": "#7", "url": "https://g/7", "name": "Fix", "status": "open", "repositoryName": "web"}],
                "branches": [{"name": "a-5", "url": "https://g/b", "repository": {"name": "web"}}],
            },
        }
    )
    assert [(p.id, p.status, p.repository) for p in item.pulls] == [("#7", "OPEN", "web")]
    assert [(b.name, b.repository) for b in item.branches] == [("a-5", "web")]
    assert item.summary == "" and item.description == [] and item.parent is None and item.comment_total == 0


if __name__ == "__main__":
    run(globals())
