"""A ticket as plain data: what the details view holds, before any frontend lays it out."""

import copy
from unittest import mock

from support import ISSUE, ME, OTHER, isolated, jb, run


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


def test_a_picture_is_linked_to_the_newest_image_attachment_of_its_file_name():
    media = {"type": "media", "attrs": {"id": "u", "alt": "a.png", "width": 10, "height": 10}}
    doc = {"type": "doc", "content": [{"type": "mediaSingle", "content": [media]}]}
    files = [
        {"id": "1", "filename": "a.png", "mimeType": "image/png"},
        {"id": "2", "filename": "a.png", "mimeType": "image/png"},
        {"id": "3", "filename": "b.pdf", "mimeType": "application/pdf"},
    ]
    issue = {"key": "A-1", "fields": {"description": doc, "attachment": files, "comment": {"comments": [{"body": doc}]}}}
    item = jb.of_issue(issue)
    assert [p.attrs["attachment"] for p in jb.pictures_in(item.description)] == ["2"]
    assert [p.attrs["attachment"] for p in jb.pictures_in(item.comments[0].body)] == ["2"]
    assert [a["id"] for a in jb.picture_files(item)] == ["2"]
    odd = {"type": "media", "attrs": {"id": "u", "alt": "none.png", "width": 10, "height": 10}}
    unmatched = jb.of_issue(
        {"key": "A-1", "fields": {"description": {"type": "doc", "content": [{"type": "mediaSingle", "content": [odd]}]}}}
    )
    assert "attachment" not in jb.pictures_in(unmatched.description)[0].attrs


def test_the_tickets_a_ticket_links_to_load_into_the_cache_ahead_and_fail_silently():
    loaded = []

    def load_issue(key, email="", saved_id=""):
        loaded.append(key)
        if key == "AB-4":
            raise RuntimeError("no such ticket")
        return {"key": key, "fields": {"summary": f"about {key}"}}

    tickets = jb.Tickets("me@example.com")
    fresh = {"key": "AB-3", "fields": {}}
    with isolated(), mock.patch.object(jb, "load_issue", load_issue):
        jb.write_ticket("AB-3", fresh)  # saved a moment ago: not loaded again
        tickets.preload(["AB-2", "AB-2", "AB-3", "AB-4"])
        assert sorted(loaded) == ["AB-2", "AB-4"]
        assert jb.read_ticket("AB-2")[0]["fields"]["summary"] == "about AB-2" and jb.read_ticket("AB-4") is None
        tickets.preload(["AB-2", "AB-4"])
        assert sorted(loaded) == ["AB-2", "AB-4"]  # not again in the same popup
        assert tickets.errors == {} and "AB-4" not in tickets.loaded  # opening AB-4 later loads it as usual
        tickets.open("AB-2")
        assert tickets.issues["AB-2"]["fields"]["summary"] == "about AB-2"  # shows at once, from the cache
    many = [f"AB-{n}" for n in range(100, 140)]
    loaded.clear()
    with isolated(), mock.patch.object(jb, "load_issue", load_issue):
        jb.Tickets("me@example.com").preload(many)
    assert len(loaded) == jb.PRELOAD_MOST


if __name__ == "__main__":
    run(globals())
