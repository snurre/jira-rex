"""The ticket details view, the previews, the attachments and the mouse."""

import contextlib
import json
import os
import struct
import tempfile
from pathlib import Path
from unittest import mock

from support import ISSUE, ME, NB, OTHER, agent, board, card, fake_rest, isolated, jb, keys_board, run, screen, styles_of, texts


def details_with(keys, b, issue, extra=()):
    """Runs the details popup of `issue` with `keys`, as the board's card when it is on board `b`."""
    s = screen()
    s.getch.side_effect = keys
    with contextlib.ExitStack() as stack:
        stack.enter_context(isolated())
        stack.enter_context(mock.patch.object(jb, "curses", mock.MagicMock()))
        stack.enter_context(mock.patch.object(jb, "acli", lambda *a: json.dumps(issue) if a[2] == "view" else ""))
        for patch in extra:
            stack.enter_context(patch)
        jb.show_details(s, b, issue["key"])


def test_a_filling_details_view_draws_no_board_and_takes_the_whole_screen():
    b = board([card("A-1", "In Dev")])
    sizes, drawn = [], []
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "acli", lambda *a: json.dumps(ISSUE)):
        for fill in (False, True):
            drawn.clear()
            s = screen()
            s.getch.side_effect = [ord("q")]
            with (
                mock.patch.object(jb, "popup", lambda h, w, ph, pw, y0, x0: sizes.append((ph, pw, y0, x0)) or mock.MagicMock()),
                mock.patch.object(jb, "draw", lambda *a, **k: drawn.append(1)),
            ):
                jb.show_details(s, b, "A-1", fill=fill)
            assert bool(drawn) is not fill
    h, w = s.getmaxyx()
    assert sizes[-1] == (h, w, 0, 0) and sizes[0] != sizes[-1]


def test_detail_lines_show_fields_description_subtasks_links_and_comments():
    jb.ICONS = "ascii"
    lines = jb.detail_lines(ISSUE, 60)
    text = texts(lines)
    assert text[0] == f"B A-1  Bug  {NB}IN{NB}DEV{NB}  ▲ High"
    assert styles_of(lines, f"{NB}IN{NB}DEV{NB}") == {"lozenge blue"} and styles_of(lines, "▲ High") == {"red"}
    assert "Fix the login page" in text
    for row in ("Assignee  Me", "Labels    web  auth", "Parent    A-9  Login epic", "Created   2026-11-20   updated 2026-11-22"):
        assert row in text
    assert "Reporter" not in " ".join(text)
    assert styles_of(lines, "web") == {jb.label_style("web")}
    assert any(t.startswith("Description ─") for t in text) and "• two" in text
    assert f"✓ A-2  Write tests  {NB}DONE{NB}" in text and styles_of(lines, "✓ ") == {"green"}
    assert "blocks A-3  Release" in text
    assert "Other  2026-11-21" in text and "│ Looks good" in text
    assert text[-1] == "2 older comments are only in the browser"
    empty = texts(jb.detail_lines({"key": "A-4", "fields": {"summary": "x"}}, 60))
    assert "No description." in empty and "No comments." in empty and "Assignee  Unassigned" in empty


def test_detail_lines_leave_a_blank_for_the_avatar_of_each_person_when_images_show():
    issue = json.loads(json.dumps(ISSUE))
    issue["fields"]["reporter"] = OTHER
    with isolated(KITTY=True):
        lines = jb.detail_lines(issue, 60)
    spans = [span for line in lines for span in line if jb.avatar_of(span[1])]
    assert [jb.avatar_of(style) for _, style in spans] == [ME["accountId"], OTHER["accountId"], OTHER["accountId"]]
    assert {text for text, _ in spans} == {"   "}  # the assignee, the reporter and the comment author
    with isolated(KITTY=False):
        assert not any(jb.avatar_of(style) for line in jb.detail_lines(issue, 60) for _, style in line)


def test_detail_lines_wrap_to_the_width():
    issue = {"key": "A-1", "fields": {"summary": "word " * 40, "description": "text " * 50, "labels": ["label"] * 20}}
    assert all(len(jb.plain(line)) <= 30 for line in jb.detail_lines(issue, 30))


def test_show_details_loads_the_ticket_and_closes_on_q():
    calls = []

    def fake_acli(*args):
        calls.append(args)
        return json.dumps(ISSUE)

    b = board([card("A-1", "In Dev")])
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "acli", fake_acli):
        s = screen()
        s.getch.side_effect = [ord("j"), ord(" "), ord("k"), ord("q")]
        jb.show_details(s, b, b.cards[0]["key"])
    assert calls[0][:4] == ("jira", "workitem", "view", "A-1") and b.msg == ""

    def failing_acli(*args):
        raise RuntimeError("unauthorized")

    with isolated(), mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "acli", failing_acli):
        s = screen()
        s.getch.side_effect = [ord("q")]  # the popup opens at once and shows the error inside it
        jb.show_details(s, b, b.cards[0]["key"])
    assert "unauthorized" in b.msg


def test_a_preview_shows_the_facts_a_short_summary_and_the_assignee():
    c = {**card("A-1", "In Dev", ME), "summary": "word " * 60, "priority": "High"}
    lines = jb.preview_lines(c, 30)
    with isolated(ICONS="ascii"):
        assert (
            jb.plain(jb.preview_lines(c, 30)[0]) == f"T {NB}IN{NB}DEV{NB}  ▲"
        )  # the key is in the title of the window, the priority an icon
    assert lines[-1] == ("Me", "dim")
    assert len(lines) == 5 and lines[3][0].endswith("…") and all(jb.text_width(t) <= 30 for t, _ in lines[1:])
    assert jb.preview_lines(None, 30, "loading…") == [[], [(" " * 11, ""), ("loading…", "dim")], []]  # in the middle of the window


def test_a_preview_shows_the_agent_session_of_the_ticket():
    c = card("A-1", "In Dev")
    assert jb.preview_lines(c, 30) == jb.preview_lines(c, 30, agent=None)
    rows = jb.preview_lines(
        c, 30, agent=agent("working", app="opencode", session="a-1", title="OC | A-1", msg="Reading the ticket and then " * 4)
    )
    assert [t for t, _ in rows[-6:]][:4] == ["", "Agent    opencode · working", "Session  a-1", "Title    OC | A-1"]
    assert len(rows) == len(jb.preview_lines(c, 30)) + 1 + 3 + 2 and all(jb.text_width(t) <= 30 for t, _ in rows[1:])
    assert jb.preview_lines(c, 30, agent=agent("open"))[-1] == ("Agent    open", "dim")


def cached_avatars(*people):
    for person in people:
        path = jb.avatar_path(person["accountId"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Path(path).write_bytes(b"png")


def test_hiding_unassigned_leaves_the_line_out_of_the_preview_of_an_unassigned_ticket():
    nobody = {**card("A-1", "In Dev"), "summary": "Fix"}
    with isolated(HIDE_UNASSIGNED=False):
        assert jb.preview_lines(nobody, 30)[-1] == ("unassigned", "dim")
    with isolated(HIDE_UNASSIGNED=True):
        assert jb.preview_lines(nobody, 30)[-1] == ("Fix", "bold")
        assert jb.preview_lines({**nobody, "assignee": ME}, 30)[-1] == ("Me", "dim")


def test_the_spinner_of_a_ticket_that_loads_is_in_the_middle_of_the_window():
    tickets = jb.Tickets("me@example.com")
    lines = jb.waiting_lines(tickets, "A-1", 0.0, 21, 9)
    assert len(lines) == 5 and lines[:4] == [[]] * 4  # four blank rows above it, as many below in a window of nine
    assert lines[4][0] == (" " * 10, "") and lines[4][1][1] == "bold"
    tickets.errors["A-1"] = "boom"
    assert jb.waiting_lines(tickets, "A-1", 0.0, 21, 9)[0] == [("Could not load A-1", "bold red")]


def test_a_preview_starts_with_the_same_line_as_the_details_view():
    for icons in ("nerd", "ascii"):
        with isolated(ICONS=icons):
            c = jb.card_for(board([]), "A-1", {**ISSUE, "flagged": True})
            shown = jb.detail_lines({**ISSUE, "flagged": True}, 60)[0]
            tip = jb.preview_lines(c, 40)[0]
            assert tip[:3] == [shown[0], shown[1], shown[4]]  # the icon and the status lozenge, without the key and the name of the type
            assert shown[-1] == (f"{jb.FLAG} Flagged", "bold red") and tip[-1] == (jb.FLAG, "bold red")
            assert tip[-3] == ("▲", "bold red") and shown[-3] == ("▲ High", "red")
            medium = {**c, "priority": "Medium", "flagged": False}
            assert [text for text, _ in jb.preview_lines(medium, 40)[0]][-1] == f"{NB}IN{NB}DEV{NB}"  # no icon for a medium priority


def test_a_preview_has_the_avatar_of_the_assignee_when_images_show():
    c = {**card("A-1", "In Dev", ME), "summary": "Fix", "priority": "High"}
    with isolated(KITTY=True):
        cached_avatars(ME)
        rows = jb.preview_lines(c, 30)
        assert rows[-1] == [("   ", f"avatar:{ME['accountId']}"), ("Me", "dim")]
        fake = mock.MagicMock()
        fake.newwin.return_value.getbegyx.return_value = (6, 8)
        fake.newwin.return_value.getmaxyx.return_value = (5, 40)
        jb.begin_avatars()
        jb._wanted.append(("under the preview", 7, 9, 2, 1))
        with mock.patch.object(jb, "curses", fake):
            jb.preview_window("A-1", rows, 10, 5, 40, 100)
        assert jb._wanted == [
            (jb.avatar_path(ME["accountId"]), 6 + 1 + len(rows) - 1, 8 + 2, 2, 1)
        ]  # the avatar under the preview is dropped
    assert jb.preview_lines(c, 30)[-1] == ("Me", "dim")


def test_the_details_view_keeps_the_avatars_of_the_board_that_it_does_not_cover():
    s = screen()
    s.getmaxyx.return_value = (40, 200)  # the board shows on both sides of the 100 wide popup
    s.getch.side_effect = [ord("q")]
    sent = []
    fake = mock.MagicMock()
    fake.newwin.return_value.getbegyx.return_value = (1, 50)
    fake.newwin.return_value.getmaxyx.return_value = (38, 50)  # the popup covers the first column of the board, not the second
    with (
        isolated(KITTY=True),
        mock.patch.object(jb, "curses", fake),
        mock.patch.object(jb, "acli", lambda *a: json.dumps(ISSUE) if a[2] == "view" else ""),
        mock.patch.object(os, "write", side_effect=lambda fd, data: sent.append(data) or len(data)),
    ):
        cached_avatars(ME, OTHER)
        jb.show_details(s, keys_board(), "A-1")
    placed = [data for data in sent if data.startswith(b"\x1b7")]
    assert any(data.endswith(b";102H") for data in placed)  # the card of the board that the popup leaves free
    assert any(data.endswith(b";63H") for data in placed) and any(data.endswith(b";53H") for data in placed)  # and the details' people


def test_resting_the_mouse_on_a_ticket_link_previews_that_ticket():
    views, titles = [], []

    def fake_acli(*args):
        views.append(args[3])
        return json.dumps({**ISSUE, "key": args[3]})

    jb.ICONS = "ascii"
    parent_row = next(n for n, line in enumerate(jb.detail_lines(ISSUE, 94)) if jb.plain(line).startswith("Parent"))
    events = [("move", 1 + 2 + 10, 1 + 1 + parent_row)]
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, -1, ord("q")]
    fake = mock.MagicMock()
    fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: titles.append(text)
    with (
        mock.patch.object(jb, "curses", fake),
        mock.patch.object(jb, "acli", fake_acli),
        mock.patch.object(jb, "read_mouse", lambda s: events.pop(0)),
        mock.patch.object(jb, "HOVER_DELAY", 0),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert views[0] == "A-1" and "A-9" in views  # the hovered parent loads, without opening it
    assert " A-9 " in titles and "Fix the login page" in titles


def test_the_key_line_and_summary_are_pinned_rows():
    lines = jb.detail_lines(ISSUE, 94)
    pin = jb.pinned_rows(lines, 35)
    assert jb.plain(lines[pin - 2]) == "Fix the login page" and lines[pin - 1] == []
    assert jb.pinned_rows(lines, 4) == 0  # a short pane pins nothing
    assert jb.view_rows(100, 4, 10, 20) == [0, 1, 2, 3, *range(14, 30)]
    assert jb.view_rows(100, 4, 0, 20) == list(range(20))


def test_the_summary_stays_on_top_while_the_details_scroll():
    issue = json.loads(json.dumps(ISSUE))
    issue["fields"]["description"] = "\n".join(f"line {n}" for n in range(200))
    drawn = []
    fake = mock.MagicMock()
    fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: drawn.append((y, text))
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [ord("j")] * 10 + [ord("q")]
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "acli", lambda *a: json.dumps(issue)):
        jb.show_details(s, b, b.cards[0]["key"])
    summary_rows = [y for y, text in drawn if text == "login"]  # a word of the summary
    assert len(summary_rows) == 11 and set(summary_rows) == {3}  # every frame, on the same row
    assert any(set(text) == {"─"} for _, text in drawn)  # the rule under the pinned title


def test_find_matches_ignores_case_and_finds_each_place_in_reading_order():
    lines = [[("Fix the ", ""), ("Login", "bold")], [], [("login, then LOGIN again", "")]]
    assert jb.find_matches(lines, "login") == [(0, 8, 13), (2, 0, 5), (2, 12, 17)]
    assert jb.find_matches(lines, "") == [] and jb.find_matches(lines, "a.c") == []  # not a pattern
    assert jb.find_matches(lines, "ag") == [(2, 18, 20)]


def test_scroll_to_moves_only_when_the_line_is_off_screen_and_keeps_the_pinned_lines():
    assert jb.scroll_to(1, pin=3, top=40, page=20) == 40  # a pinned line is always on show
    assert jb.scroll_to(50, pin=3, top=40, page=20) == 40  # on show: lines 43 to 59
    assert jb.scroll_to(100, pin=3, top=40, page=20) == 100 - 3 - 6
    assert jb.scroll_to(5, pin=3, top=40, page=20) == 0  # above: a third of a page from the top, never below 0


def test_find_in_the_ticket_jumps_to_a_match_cycles_with_n_and_b_and_ends_with_esc_before_closing():
    issue = json.loads(json.dumps(ISSUE))
    issue["fields"]["description"] = "\n".join(f"word{n}" for n in range(200))
    b = board([card("A-1", "In Dev")])
    drawn = []
    fake = mock.MagicMock()
    fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: drawn.append(text)
    s = screen([*"word150", "\n"])
    s.addstr.side_effect = lambda y, x, text, attr=0: drawn.append(text)  # the bottom row of the screen
    keys = [ord("/"), ord("n"), ord("b"), 27, 27]
    s.getch.side_effect = keys
    with (
        mock.patch.object(jb, "curses", fake),
        mock.patch.object(jb, "acli", lambda *a: json.dumps(issue)),
        mock.patch.object(jb, "read_mouse", lambda screen: None),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert "word150" in drawn  # the view scrolled to the match
    assert any("/word150 1/1" in text for text in drawn)  # the status line counts the matches
    assert s.getch.call_count == len(keys)  # the first Esc ended the search, the second closed the ticket


def test_n_without_a_search_says_how_to_start_one():
    issue = json.loads(json.dumps(ISSUE))
    b = board([card("A-1", "In Dev")])
    drawn = []
    fake = mock.MagicMock()
    fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: drawn.append(text)
    s = screen()
    s.addstr.side_effect = lambda y, x, text, attr=0: drawn.append(text)
    s.getch.side_effect = [ord("n"), ord("q")]
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "acli", lambda *a: json.dumps(issue)):
        jb.show_details(s, b, b.cards[0]["key"])
    assert any("Press / to find text in the ticket" in text for text in drawn)


def test_space_at_the_end_of_a_ticket_does_not_close_it():
    issue = json.loads(json.dumps(ISSUE))
    issue["fields"]["description"] = "\n".join(f"word{n}" for n in range(200))
    b = board([card("A-1", "In Dev")])
    s = screen()
    keys = [ord(" ")] * 30 + [ord("q")]  # far more pages than the ticket has
    s.getch.side_effect = keys
    with mock.patch.object(jb, "curses", mock.MagicMock()), mock.patch.object(jb, "acli", lambda *a: json.dumps(issue)):
        jb.show_details(s, b, b.cards[0]["key"])
    assert s.getch.call_count == len(keys)  # only q ended it


def test_home_and_end_scroll_the_details_to_the_top_and_the_bottom():
    issue = json.loads(json.dumps(ISSUE))
    issue["fields"]["description"] = "\n".join(f"word{n}" for n in range(200))
    b = board([card("A-1", "In Dev")])

    def frames(keys):
        drawn = []
        fake = mock.MagicMock()
        fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: drawn.append(text)
        s = screen()
        named = {"HOME": fake.KEY_HOME, "END": fake.KEY_END}
        s.getch.side_effect = [named.get(key, key) for key in keys] + [ord("q")]
        with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "acli", lambda *a: json.dumps(issue)):
            jb.show_details(s, b, b.cards[0]["key"])
        return drawn

    assert "word199" not in frames([ord("j")])
    assert "word199" in frames(["END"])
    after_end = frames(["END", "HOME"])
    assert "word0" in after_end[after_end.index("word199") :]


def test_home_and_end_scroll_a_text_attachment_to_the_top_and_the_bottom():
    attachment = {"id": "7", "filename": "notes.md", "mimeType": "text/markdown", "size": 10}
    text = "\n\n".join(f"word{n}" for n in range(200))
    b = board([card("A-1", "In Dev")])
    drawn = []
    fake = mock.MagicMock()
    fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: drawn.append(text)
    s = screen()
    s.getch.side_effect = [fake.KEY_END, fake.KEY_HOME, fake.KEY_END, ord("q")]
    with (
        mock.patch.object(jb, "curses", fake),
        mock.patch.object(jb, "load", lambda email, record: ("text", text)),
        mock.patch.object(jb, "draw", lambda *a, **k: None),
        mock.patch.object(jb, "wait_for", lambda screen, board, note, work: work()),
    ):
        jb.show_attachment(s, b, attachment)
    first = drawn.index("word199")
    assert "word0" in drawn[first:] and "word199" in drawn[drawn.index("word0", first) :]  # the bottom, the top, the bottom


def test_confluence_page_links_and_their_previews():
    with isolated(_site=["https://acme.atlassian.net"]):
        assert jb.page_id("https://acme.atlassian.net/wiki/spaces/ENG/pages/123/Asset+APIs") == "123"
        assert jb.page_id("https://acme.atlassian.net/wiki/spaces/ENG/pages/123") == "123"
        assert jb.page_id("https://other.atlassian.net/wiki/spaces/ENG/pages/123") is None
        assert jb.page_id("https://acme.atlassian.net/wiki/spaces/ENG/overview") is None
        assert jb.page_id("https://acme.atlassian.net/wiki/spaces/ENG/pages/edit-v2/123") == "123"
        assert jb.page_id("https://acme.atlassian.net/wiki/x/kIINxQ") == "3305996944"
        assert jb.page_id("https://acme.atlassian.net/wiki/x/kIINxQ?atlOrigin=abc") == "3305996944"
        assert jb.page_id("https://acme.atlassian.net/wiki/pages/viewpage.action?pageId=123") == "123"
        assert jb.page_id("https://acme.atlassian.net/wiki/pages/viewpage.action?pageId=123&x=1") == "123"
    page = {"title": "Release notes", "space": "Engineering", "updated": "2026-11-04", "body": "Use these APIs.\nThey are fast."}
    rows = jb.page_preview_lines(page, 40)
    assert rows[:2] == [("Engineering · updated 2026-11-04", "dim"), ("Release notes", "bold")] and ("Use these APIs.", "") in rows
    assert jb.page_preview_lines(None, 40, "loading…") == jb.loading_rows("loading…", 40)


def test_resting_on_a_confluence_link_previews_the_page():
    url = "https://acme.atlassian.net/wiki/spaces/ENG/pages/77/Plan"
    issue = json.loads(json.dumps(ISSUE))
    issue["fields"]["description"] = f"See {url}"
    width = 94
    row, column = next((n, x) for n, x, _, target in jb.line_links(jb.detail_lines(issue, width)) if target == f"url:{url}")
    events = [("move", 1 + 2 + column, 1 + 1 + row)]
    loaded, drawn = [], []
    fake = mock.MagicMock()
    fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: drawn.append(text)
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, -1, ord("q")]
    page = {"title": "The plan", "space": "Engineering", "updated": "2026-11-01", "body": ""}
    with (
        isolated(_site=["https://acme.atlassian.net"], HOVER_DELAY=0),
        mock.patch.object(jb, "curses", fake),
        mock.patch.object(jb, "acli", lambda *a: json.dumps(issue)),
        mock.patch.object(jb, "read_mouse", lambda s: events.pop(0)),
        mock.patch.object(jb, "load_page", lambda email, page_key: loaded.append(page_key) or page),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert loaded == ["77"] and " Confluence " in drawn and "The plan" in drawn


def test_pull_request_previews_show_state_review_checks_and_size():
    assert jb.preview_kind("https://github.com/acme/web/pull/12/files") == "pull"
    assert jb.preview_kind("https://github.com/acme/web/issues/12") is None
    assert jb.checks_text([{"conclusion": "SUCCESS"}, {"conclusion": "SKIPPED"}]) == "2 checks passed"
    assert jb.checks_text([{"conclusion": "FAILURE"}, {"state": "SUCCESS"}]) == "1 of 2 checks failed"
    assert jb.checks_text([{"status": "IN_PROGRESS"}, {"conclusion": "SUCCESS"}]) == "1 of 2 checks running"
    pull = {
        "name": "acme/web#12",
        "state": "OPEN",
        "isDraft": True,
        "reviewDecision": "CHANGES_REQUESTED",
        "statusCheckRollup": [{"conclusion": "SUCCESS"}],
        "title": "Fix the login page",
        "author": {"login": "ada"},
        "updatedAt": "2026-11-20T10:00:00Z",
        "additions": 10,
        "deletions": 2,
        "headRefName": "fix-login",
        "baseRefName": "main",
        "body": "# Why\r\nThe page broke.",
    }
    rows = jb.pull_preview_lines(pull, 50)
    assert jb.plain(rows[0]) == "acme/web#12 \xa0DRAFT\xa0"
    assert rows[1] == [("changes requested", "red"), ("  ·  ", "dim"), ("1 check passed", "green")]
    assert ("Fix the login page", "bold") in rows and ("ada · updated 2026-11-20 · +10 −2", "dim") in rows
    assert ("fix-login → main", "code") in rows and ("Why", "") in rows and ("The page broke.", "") in rows


def test_resting_on_a_pull_request_link_previews_it():
    url = "https://github.com/acme/web/pull/12"
    issue = json.loads(json.dumps(ISSUE))
    issue["fields"]["description"] = f"See {url}"
    row, column = next((n, x) for n, x, _, target in jb.line_links(jb.detail_lines(issue, 94)) if target == f"url:{url}")
    events = [("move", 1 + 2 + column, 1 + 1 + row)]
    loaded, drawn = [], []
    fake = mock.MagicMock()
    fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: drawn.append(text)
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, -1, ord("q")]
    pull = {"name": "acme/web#12", "state": "MERGED", "title": "Ship it"}
    with (
        isolated(HOVER_DELAY=0),
        mock.patch.object(jb, "curses", fake),
        mock.patch.object(jb, "acli", lambda *a: json.dumps(issue)),
        mock.patch.object(jb, "read_mouse", lambda s: events.pop(0)),
        mock.patch.object(jb, "load_pull", lambda link: loaded.append(link) or pull),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert loaded == [url] and " GitHub " in drawn and "Ship it" in drawn


def test_a_click_after_a_preview_opens_the_link_even_when_the_mouse_moves_a_little():
    url = "https://github.com/acme/web/pull/12"
    issue = json.loads(json.dumps(ISSUE))
    issue["fields"]["description"] = f"See {url}"
    row, column = next((n, x) for n, x, _, target in jb.line_links(jb.detail_lines(issue, 94)) if target == f"url:{url}")
    at = (1 + 2 + column, 1 + 1 + row)
    # The preview shows, then a click whose press and release land on different cells of the link.
    events = [("move", *at), ("press", *at), ("release", at[0] + 1, at[1])]
    opened = []
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, -1, 27, 27, ord("q")]
    with (
        isolated(HOVER_DELAY=0),
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "acli", lambda *a: json.dumps(issue)),
        mock.patch.object(jb, "read_mouse", lambda s: events.pop(0)),
        mock.patch.object(jb, "load_pull", lambda link: {"name": "acme/web#12", "state": "OPEN", "title": "Ship it"}),
        mock.patch.object(jb, "copy", lambda b, text: opened.append(("copied", text))),
        mock.patch.object(jb, "open_url", lambda b, link: opened.append(("opened", link))),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert opened == [("opened", url)]  # a click, not a copy of two letters


def test_details_open_a_clicked_ticket_and_go_back_and_forward():
    views, opened = [], []

    def fake_acli(*args):
        views.append(args[3])
        return json.dumps({**ISSUE, "key": args[3]})

    jb.ICONS = "ascii"
    width = 98 - 4  # the popup on a 40 by 100 screen is 98 wide, at row 1 and column 1
    parent_row = next(n for n, line in enumerate(jb.detail_lines(ISSUE, width)) if jb.plain(line).startswith("Parent"))
    at = (1 + 2 + 10, 1 + 1 + parent_row)
    clicks = [("press", *at), ("release", *at), ("press", *at), ("release", *at), ("press", 0, 0)]
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, 27, ord("o"), ord("["), ord("o"), ord("]"), ord("o"), 27, 27, 27]
    with (
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "acli", fake_acli),
        mock.patch.object(jb, "read_mouse", lambda s: clicks.pop(0)),
        mock.patch.object(jb, "site", lambda: "https://acme"),
        mock.patch.object(jb, "open_page", lambda url: opened.append(url) or True),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    # A-1 opens and loads the tickets it links to ahead, a click on the parent opens A-9, [ goes back, ] goes forward without
    # loading A-9 again (it loaded once ahead and once on the click), a click outside closes.
    assert views[0] == "A-1" and views.count("A-9") == 2 and views.count("A-1") == 1
    assert opened == ["https://acme/browse/A-9", "https://acme/browse/A-1", "https://acme/browse/A-9"]


def test_details_stay_on_the_ticket_when_a_clicked_one_fails_to_load():
    def fake_acli(*args):
        if args[3] == "A-9":
            raise RuntimeError("no such ticket")
        return json.dumps(ISSUE)

    width = 98 - 4
    parent_row = next(n for n, line in enumerate(jb.detail_lines(ISSUE, width)) if jb.plain(line).startswith("Parent"))
    clicks = [("press", 13, 2 + parent_row), None]
    opened = []
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, ord("]"), ord("o"), 27]
    with (
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "acli", fake_acli),
        mock.patch.object(jb, "read_mouse", lambda s: clicks.pop(0)),
        mock.patch.object(jb, "site", lambda: "https://acme"),
        mock.patch.object(jb, "open_page", lambda url: opened.append(url) or True),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert opened == ["https://acme/browse/A-1"]


def test_the_details_view_never_shows_the_board_without_the_popup():
    fake = mock.MagicMock()
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [ord("j"), ord("j"), ord("k"), ord("q")]
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb, "acli", lambda *a: json.dumps(ISSUE)):
        jb.show_details(s, b, b.cards[0]["key"])
    # The popup opens at once, without a board-only "Loading…" frame first: one update per frame, each with the popup.
    assert fake.doupdate.call_count == 4 and not s.refresh.called


def test_the_development_panel_lists_pull_requests_and_branches():
    pr = {"id": "#12", "name": "Fix login", "status": "MERGED", "url": "https://github.com/o/r/pull/12", "repositoryName": "o/r"}
    branch = {"name": "abc-1-fix", "url": "https://github.com/o/r/tree/abc-1-fix", "repository": {"name": "o/r"}}
    answers = {
        ("GET", "/rest/dev-status/latest/issue/summary"): {
            "summary": {"pullrequest": {"byInstanceType": {"github": {}}}, "branch": {"byInstanceType": {"github": {}}}}
        },
        ("GET", "/rest/dev-status/latest/issue/detail"): {"detail": [{"pullRequests": [pr], "branches": [branch]}]},
    }
    calls = []
    with mock.patch.object(jb, "rest", fake_rest(answers, calls)):
        dev = jb.fetch_development("me@example.com", "100")
    assert dev == {"pulls": [pr], "branches": [branch]} and len(calls) == 2
    lines = jb.detail_lines({**ISSUE, "development": dev}, 80)
    text = texts(lines)
    assert any(t.startswith("Development ─") for t in text)
    assert f"{NB}MERGED{NB} #12  Fix login  o/r" in text and "branch abc-1-fix  o/r" in text
    assert {jb.link_of(st) for line in lines for _, st in line} >= {
        "url:https://github.com/o/r/pull/12",
        "url:https://github.com/o/r/tree/abc-1-fix",
    }


def test_web_links_load_after_the_ticket_and_show_in_their_own_section():
    answer = [
        {"object": {"url": "https://acme.atlassian.net/wiki/pages/viewpage.action?pageId=5", "title": "Load test report"}},
        {"object": {"url": "https://example.com/doc"}},
        {"object": {}},
    ]
    with mock.patch.object(jb, "rest", fake_rest({("GET", "/rest/api/3/issue/AB-1/remotelink"): answer})):
        links = jb.fetch_remote_links("me@example.com", "AB-1")
    assert links == [
        {"title": "Load test report", "url": "https://acme.atlassian.net/wiki/pages/viewpage.action?pageId=5"},
        {"title": "https://example.com/doc", "url": "https://example.com/doc"},
    ]
    text = texts(jb.detail_lines({**ISSUE, "remotelinks": links}, 80))
    assert any(t.startswith("Web links (2) ─") for t in text) and "Load test report" in text
    assert not any(t.startswith("Web links") for t in texts(jb.detail_lines(ISSUE, 80)))
    with isolated():
        queued = []
        tickets = jb.Tickets("me@example.com")
        with mock.patch.object(jb, "background", queued.append):
            tickets.open("AB-1")
        answers = {("GET", "/rest/api/3/issue/AB-1/remotelink"): answer, ("GET", "/rest/api/3/issue/AB-1"): ISSUE}
        with mock.patch.object(jb, "rest", fake_rest(answers)):
            queued.pop()()
        assert tickets.apply() == [] and tickets.issues["AB-1"]["remotelinks"] == links and not tickets.links_loading
        assert jb.read_ticket("AB-1")[0]["remotelinks"] == links
        with mock.patch.object(jb, "background", queued.append):
            tickets.reload("AB-1")  # a refresh keeps the links on show until the new ones arrive
        with mock.patch.object(jb, "acli", lambda *a: json.dumps(ISSUE)):
            queued.pop()()  # no API token: the links fail and the saved ones stay
        assert tickets.apply() == [] and tickets.issues["AB-1"]["remotelinks"] == links and not tickets.links_loading


def test_the_viewer_knows_which_attachments_it_can_show():
    assert jb.kind_of({"mimeType": "image/png", "filename": "a.png"}) == "image"
    assert jb.kind_of({"mimeType": "image/jpeg; charset=binary", "filename": "a.jpg"}) == "image"
    assert jb.kind_of({"mimeType": "application/octet-stream", "filename": "NOTES.md"}) == "text"
    assert jb.kind_of({"mimeType": "text/plain", "filename": "log"}) == "text"
    assert jb.kind_of({"mimeType": "application/pdf", "filename": "a.pdf"}) is None
    try:
        jb.load("me@example.com", {"id": "1", "mimeType": "image/png", "size": 50_000_000})
        raise AssertionError("a very large file must open in the browser instead")
    except RuntimeError as e:
        assert "open it in the browser" in str(e)


def test_markdown_attachments_show_as_styled_lines():
    text = """# Release plan

The *new* checkout ships in **two** steps,
after `make release` passes. See [the design](https://example.com/d) and SHOP-7.

- Turn on the flag
  - for staff first
1. Watch the errors

> Ask before you merge.

```
make release
```
---
"""
    with isolated(PROJECT_KEYS=frozenset({"SHOP"})):
        lines = jb.markdown_lines(text, 60)
    plain = [jb.plain(line) for line in lines]
    assert plain[0] == "Release plan" and lines[0][0][1] == "heading"
    assert " ".join(plain[2:4]) == "The new checkout ships in two steps, after make release passes. See the design and SHOP-7."
    styles = {text: style for line in lines for text, style in line}
    assert styles["new"] == "italic" and styles["two"] == "bold" and styles["make release"] == "code"
    assert jb.link_of(styles["design"]) == "url:https://example.com/d" and jb.link_of(styles["SHOP-7"]) == "SHOP-7"
    assert "• Turn on the flag" in plain and "  • for staff first" in plain and "1. Watch the errors" in plain
    assert "│ Ask before you merge." in plain and "  make release" in plain and plain[-1] == "─" * 60
    assert jb.markdown_lines("", 40) == [[("This file is empty.", "dim")]]


def test_clicking_an_attachment_in_the_details_opens_the_viewer():
    issue = json.loads(json.dumps(ISSUE))
    attachment = {
        "id": "51",
        "filename": "plan.md",
        "mimeType": "text/markdown",
        "size": 10,
        "self": "https://acme.atlassian.net/rest/api/3/attachment/51",
    }
    issue["fields"]["attachment"] = [attachment]
    row, column = next((n, x) for n, x, _, target in jb.line_links(jb.detail_lines(issue, 94)) if target == "file:51")
    at = (1 + 2 + column, 1 + 1 + row)
    events = [("move", *at), ("press", *at), ("release", *at)]
    shown, loaded = [], []
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, -1, 27, 27, ord("q")]
    with (
        isolated(HOVER_DELAY=0),
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "acli", lambda *a: json.dumps(issue)),
        mock.patch.object(jb, "read_mouse", lambda s: events.pop(0)),
        mock.patch.object(jb, "show_attachment", lambda screen, b, a: shown.append(a["id"])),
        mock.patch.object(jb, "load_issue", lambda key, email="", issue_id="": loaded.append(key) or issue),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert shown == ["51"]
    assert loaded.count("A-1") == 1 and set(loaded) <= {"A-1", "A-2", "A-3", "A-9"}  # resting on the attachment loaded no ticket


def test_attachments_are_listed_with_a_link_on_the_site():
    attachment = {
        "id": "51",
        "filename": "plan.md",
        "size": 13486,
        "self": "https://acme.atlassian.net/rest/api/3/attachment/51",
        "author": OTHER,
        "created": "2026-11-26T10:00:00Z",
    }
    issue = json.loads(json.dumps(ISSUE))
    issue["fields"]["attachment"] = [attachment]
    lines = jb.detail_lines(issue, 80)
    assert "plan.md  13.2 KB  Other · 2026-11-26" in texts(lines)
    assert "file:51" in {jb.link_of(st) for line in lines for _, st in line}  # opens in the board's viewer
    assert jb.content_url(attachment) == "https://acme.atlassian.net/rest/api/3/attachment/content/51"  # and o in the browser
    assert jb.size_text(500) == "500 bytes" and jb.size_text(2048) == "2 KB" and jb.size_text(3 * 1024 * 1024) == "3 MB"


def test_tab_moves_between_links_and_enter_opens_the_selected_one():
    lines = jb.detail_lines(ISSUE, 94)
    links = jb.line_links(lines)
    assert [target for *_, target in links] == ["A-9", "A-2", "A-3"]
    views, opened = [], []

    def fake_acli(*args):
        views.append(args[3])
        return json.dumps({**ISSUE, "key": args[3]})

    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [9, 9, 10, ord("o"), ord("q")]  # Tab to A-9, Tab to A-2, Enter opens A-2, o opens it in the browser
    with (
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "acli", fake_acli),
        mock.patch.object(jb, "site", lambda: "https://acme"),
        mock.patch.object(jb, "open_page", lambda url: opened.append(url) or True),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert views[0] == "A-1" and "A-2" in views and opened == ["https://acme/browse/A-2"]


def test_the_details_popup_opens_at_once_and_shows_a_spinner_until_the_ticket_loads():
    queued, frames = [], []
    b = board([card("A-1", "In Dev")])
    s = screen()
    with (
        isolated(),
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "background", queued.append),  # the load is still running
        mock.patch.object(jb, "detail_lines", lambda issue, width: frames.append("ticket") or []),
        mock.patch.object(jb, "waiting_lines", lambda t, key, now, width, page: frames.append("spinner") or []),
    ):

        def next_key():
            if len(frames) == 2:  # the load finishes after the second frame
                queued.pop(0)()  # the first job queued is the load; the idle work may queue more
            return [-1, -1, ord("q")][len(frames) - 1]

        s.getch.side_effect = next_key
        with mock.patch.object(jb, "acli", lambda *a: json.dumps(ISSUE)):
            jb.show_details(s, b, b.cards[0]["key"])
    assert frames == ["spinner", "spinner", "ticket"]


def test_the_details_popup_renders_a_ticket_once_while_nothing_changes():
    rendered = []
    b = board([card("AB-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [-1, -1, -1, ord("q")]  # idle wake-ups, as after a mouse move or IDLE_MS
    with (
        isolated(),
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "background", lambda work: None),  # the refresh of the ticket never lands
        mock.patch.object(jb, "detail_lines", lambda issue, width: rendered.append(issue) or []),
    ):
        jb.write_ticket("AB-1", ISSUE)
        jb.show_details(s, b, "AB-1")
    assert s.getch.call_count == 4 and len(rendered) == 1, (s.getch.call_count, len(rendered))


def test_a_ticket_opened_before_shows_from_the_cache_while_it_refreshes():
    with isolated():
        old = json.loads(json.dumps(ISSUE))
        old["fields"]["summary"] = "old summary"
        jb.write_ticket("AB-1", old)
        assert jb.read_ticket("AB-1")[0]["fields"]["summary"] == "old summary"
        assert jb.ticket_file("../etc/passwd") is None and jb.read_ticket("not a key") is None
        queued = []
        tickets = jb.Tickets("me@example.com")
        with mock.patch.object(jb, "background", queued.append):
            tickets.open("AB-1")
        assert (
            tickets.issues["AB-1"]["fields"]["summary"] == "old summary"
            and "refreshing" in tickets.refreshing("AB-1")
            and tickets.problem("AB-1") == ""
        )
        with mock.patch.object(jb, "acli", lambda *a: json.dumps(ISSUE)):
            queued.pop()()
        assert tickets.apply() == [] and tickets.issues["AB-1"]["fields"]["summary"] == "Fix the login page"
        assert (
            jb.read_ticket("AB-1")[0]["fields"]["summary"] == "Fix the login page"
            and tickets.refreshing("AB-1") == ""
            and tickets.problem("AB-1") == ""
        )
        tickets.open("AB-1")  # loaded once per popup
        assert not tickets.loading


def test_enter_and_a_double_click_open_the_details_and_o_opens_the_browser():
    shown, opened = [], []
    b = keys_board()
    with (
        mock.patch.object(jb, "show_details", lambda s, b, ticket_key: shown.append(ticket_key)),
        mock.patch.object(jb, "site", lambda: "https://acme"),
        mock.patch.object(jb, "open_page", lambda url: opened.append(url) or True),
    ):
        for key in (10, ord(" ")):
            jb.handle_key(None, b, {}, key)
        jb.handle_key(None, b, {}, ord("o"))
        b.view.hits = [(0, 20, 4, 9, 1, 0)]
        jb.mouse(None, b, "press", 5, 5)
        jb.mouse(None, b, "press", 5, 5)  # the second press within DOUBLE_CLICK
    assert shown == ["A-1", "A-1", "A-1"] and opened == ["https://acme/browse/A-1"]


def test_selected_text_spans_lines_in_either_direction():
    lines = [[("Summary: ", "bold"), ("Fix it", "")], [], [("日本語 text   ", "")]]
    assert jb.selected_text(lines, ((0, 9), (0, 11))) == "Fix"
    assert jb.selected_text(lines, ((2, 3), (0, 9))) == "Fix it\n\n日本"  # a wide character takes two columns
    assert jb.selection_span(lines, ((0, 0), (0, 3)), 2) is None


def test_a_drag_in_the_details_view_copies_the_text_and_a_click_opens_a_link():
    b = board([card("AB-1", "In Dev")])
    issue = {**ISSUE, "key": "AB-1"}
    copied, opened = [], []
    # The popup starts at (1, 1) on a 40x100 screen, so its text starts at screen cell (3, 2).
    events = iter([("press", 3, 2), ("drag", 6, 3), ("release", 6, 3), ("press", 50, 2), ("release", 50, 2)])
    extra = (
        mock.patch.object(jb, "read_mouse", lambda s: next(events)),
        mock.patch.object(jb, "copy", lambda b, text: copied.append(text) or setattr(b, "msg", f"Copied {text}")),
        mock.patch.object(jb, "ticket_at", lambda hits, x, y: opened.append((x, y)) and None),
        mock.patch.object(jb, "draw", lambda *a, **k: None),
    )
    details_with([27, 27, 27, 27, 27, ord("q")], b, issue, extra)
    lines = jb.detail_lines(jb.Tickets(b.me).issues.get("AB-1") or issue, 94)
    assert copied == [jb.selected_text(lines, ((0, 0), (1, 3)))] and copied[0]
    assert b.msg == f"Copied {len(copied[0])} characters"
    assert len(copied) == 1 and opened[-1] == (50, 2)  # the drag copies once, and the click looks for a link


def test_the_ticket_keys_work_in_the_details_view_on_the_ticket_on_show():
    b = board([card("AB-1", "In Dev"), card("AB-2", "Triage")])
    issue = {**ISSUE, "key": "AB-1"}
    moved, helps = [], []
    extra = (
        mock.patch.object(jb, "pick", lambda s, title, options: "Triage"),
        mock.patch.object(jb, "show_help", lambda s, keys=None: helps.append(keys)),
        mock.patch.object(jb, "draw", lambda *a, **k: None),
    )
    real_transition = jb.transition

    def spy(b, moves, **kw):
        moved.append([(c["key"], status) for c, status in moves])
        return real_transition(b, moves, **kw)

    with mock.patch.object(jb, "transition", spy):
        details_with([ord("M"), ord("?"), ord("U"), ord("q")], b, issue, extra)
    assert moved[0] == [("AB-1", "Triage")]  # the board's own card moved
    assert b.cards[0]["status"] == "In Dev"  # and U moved it back
    assert helps == [jb.detail_help("", True, False, frozenset(jb.unavailable(b)))]


def test_the_details_view_acts_on_a_ticket_that_is_not_on_the_board():
    b = board([card("AB-2", "Triage")])
    issue = json.loads(json.dumps(ISSUE))
    issue["key"], issue["fields"]["status"] = "AB-7", {"name": "In Dev"}
    assigned = []
    extra = (
        mock.patch.object(jb, "choose_assignee", lambda *a: ("@me", ME)),
        mock.patch.object(jb, "assign", lambda b, cards, who, person, **kw: assigned.append((cards[0]["key"], cards[0]["status"], who))),
        mock.patch.object(jb, "draw", lambda *a, **k: None),
    )
    details_with([ord("A"), ord("q")], b, issue, extra)
    assert assigned == [("AB-7", "In Dev", "@me")] and [c["key"] for c in b.cards] == ["AB-2"]


def test_the_details_keys_are_listed_once_and_split_into_two_columns():
    navigation, actions = jb.help_columns(40, jb.DETAIL_KEYS)
    assert navigation[0] == ("", "Move") and actions[0] == ("", "Actions on this ticket")
    labels = [k for k, _ in jb.DETAIL_KEYS if k]
    assert len(labels) == len(set(labels))
    assert jb.TICKET_KEYS >= jb.CHANGING_KEYS and ord("y") in jb.TICKET_KEYS and ord("y") not in jb.CHANGING_KEYS


def test_only_web_links_reach_open():
    b, opened = board([]), []
    with mock.patch.object(jb, "open_page", lambda url: opened.append(url) or True):
        jb.open_url(b, "https://acme.atlassian.net/browse/A-1")
        for bad in ("file:///Applications/Calculator.app", "x-custom://do", "-a Terminal", "javascript:alert(1)", ""):
            jb.open_url(b, bad)
            assert b.msg.startswith("Not opened")
    assert opened == ["https://acme.atlassian.net/browse/A-1"]

    def broken(*a, **k):
        raise OSError("no pbcopy")

    with mock.patch.object(jb, "copy_text", broken), mock.patch.object(jb, "open_page", lambda url: False):
        jb.copy(b, "A-1")
        assert "Could not copy" in b.msg
        jb.open_url(b, "https://x.io")
        assert "Could not open" in b.msg


def test_a_pull_request_preview_says_how_to_fix_a_missing_or_logged_out_gh():
    url = "https://github.com/acme/web/pull/12"
    with mock.patch.object(jb, "installed", lambda tool: tool != "gh"):
        try:
            jb.load_pull(url)
            raise AssertionError("a missing gh must fail")
        except RuntimeError as e:
            assert str(e) == jb.GH_MISSING

    def logged_out(*args):
        raise RuntimeError("To get started with GitHub CLI, please run:  gh auth login")

    b = board([])
    b.me = "me@example.com"
    with mock.patch.object(jb, "GH_LOGIN", []), mock.patch.object(jb, "run_tool", logged_out):
        try:
            jb.load_pull(url)
            raise AssertionError("a logged-out gh must fail")
        except RuntimeError as e:
            assert str(e) == jb.GH_LOGGED_OUT
            assert jb.login_entry("gh")["name"] == "→ Log in to GitHub"
        with mock.patch.object(jb, "has_token", lambda email: True):
            assert jb.needed_logins(b) == [("gh", True)]  # installed, but logged out: offered again
            jb.reset_login()
            assert jb.needed_logins(b) == []


def test_a_preview_that_needs_gh_offers_to_install_it_once_and_loads_again_after():
    url = "https://github.com/acme/web/pull/12"
    issue = json.loads(json.dumps(ISSUE))
    issue["fields"]["description"] = f"See {url}"
    row, column = next((n, x) for n, x, _, target in jb.line_links(jb.detail_lines(issue, 94)) if target == f"url:{url}")
    events = [("move", 1 + 2 + column, 1 + 1 + row)]
    asked, steps, loads = [], [], []

    def load_pull(link):
        loads.append(link)
        if not steps:
            raise RuntimeError(jb.GH_MISSING)
        return {"name": "acme/web#12", "state": "OPEN", "title": "Ship it"}

    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, -1, -1, -1, ord("q")]
    with (
        isolated(HOVER_DELAY=0, OFFERED=set()),
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "acli", lambda *a: json.dumps(issue)),
        mock.patch.object(jb, "read_mouse", lambda s: events.pop(0)),
        mock.patch.object(jb, "load_pull", load_pull),
        mock.patch.object(jb, "pick", lambda s, title, options: asked.append(title) or "yes"),
        mock.patch.object(jb, "run_login", lambda s, kind: steps.append(kind) or True),
        mock.patch.object(jb, "draw", lambda *a, **k: None),
    ):
        jb.show_details(s, b, b.cards[0]["key"])
    assert asked == ["Pull request previews need gh. Install it now?"] and steps == ["gh"]  # at once, not through p
    assert loads == [url, url]  # the preview loads again after the install


def test_not_now_is_not_asked_again_in_the_same_run():
    tickets = jb.Tickets("me@example.com")
    asked = []
    with (
        isolated(OFFERED=set()),
        mock.patch.object(jb, "pick", lambda s, t, o: asked.append(t) or "no"),
        mock.patch.object(jb, "draw", lambda *a, **k: None),
    ):
        tickets.preview_errors = {"https://github.com/a/b/pull/1": jb.GH_MISSING}
        assert not jb.offer_fix(None, board([]), tickets)
        tickets.preview_errors["https://github.com/a/b/pull/2"] = jb.GH_MISSING
        assert not jb.offer_fix(None, board([]), tickets)
    assert len(asked) == 1


def test_a_card_preview_adds_labels_the_parent_and_the_saved_description():
    c = {**card("A-1", "In Dev", ME), "labels": ["web", "auth"], "parent": {"key": "A-9", "summary": "Login epic"}}
    issue = {"fields": {"description": "\n".join(f"step {n}" for n in range(6))}}
    rows = [jb.plain(row) if isinstance(row, list) else row[0] for row in jb.board_preview_lines(c, issue, 40)]
    assert "web auth" in rows and "Parent  A-9  Login epic" in rows and not any("Labels" in row for row in rows)
    assert "web auth" not in [
        jb.plain(row) if isinstance(row, list) else row[0] for row in jb.board_preview_lines({**c, "labels": []}, issue, 40)
    ]
    assert rows[-5:] == ["step 0", "step 1", "step 2", "step 3", "…"]
    assert ("", "") not in jb.board_preview_lines(c, None, 40)  # no description, no gap


def test_resting_the_mouse_on_a_card_shows_its_preview_once():
    b = keys_board()
    b.view.hits = [(0, 30, 3, 7, 0, 0)]  # the first card of the first column
    key = b.columns()[0][2][0]["key"]
    jb.mouse(None, b, "move", 5, 4)
    assert b.view.hover is not None and b.view.hover[0] == key and b.view.moved
    since = b.view.hover[3]
    jb.mouse(None, b, "move", 6, 5)
    assert b.view.hover[3] == since  # moving on the same card keeps the timer
    assert not jb.should_draw(False, b, since + 0.1, since)
    assert jb.should_draw(False, b, since + jb.HOVER_DELAY + 0.001, since)  # just after the delay: the preview is due
    b.view.hover_drawn = True
    assert not jb.should_draw(False, b, since + jb.HOVER_DELAY + 0.1, since)  # and drawn once
    fake = mock.MagicMock()
    drawn = []
    fake.newwin.return_value.addstr.side_effect = lambda y, x, text, attr=0: drawn.append(text)
    with mock.patch.object(jb, "curses", fake), mock.patch.object(jb.time, "monotonic", lambda: since + 1):
        tip = jb.board_tip(b, 40, 120)
    assert tip is not None and f" {key} " in drawn
    jb.mouse(None, b, "move", 50, 30)
    assert b.view.hover is None  # off the cards


def test_a_web_preview_seen_before_shows_from_the_cache_while_it_loads_again():
    url = "https://github.com/acme/web/pull/12"
    old, new = {"name": "acme/web#12", "title": "old"}, {"name": "acme/web#12", "title": "new"}
    with isolated():
        jb.write_preview(url, old)
        assert jb.read_preview(url) == old and jb.read_preview(url + "x") is None
        queued = []
        tickets = jb.Tickets("me@example.com")
        with mock.patch.object(jb, "background", queued.append), mock.patch.object(jb, "load_preview", lambda email, link: new):
            tickets.open_preview(url)
            assert tickets.previews[url] == old and len(queued) == 1
            queued.pop()()
        assert tickets.apply() == [] and tickets.previews[url] == new and jb.read_preview(url) == new
        tickets.open_preview(url)  # loaded once per popup
        assert not tickets.preview_loading


def test_a_failed_preview_load_keeps_the_saved_copy_without_an_error():
    url = "https://github.com/acme/web/pull/12"
    with isolated():
        jb.write_preview(url, {"name": "acme/web#12"})
        tickets = jb.Tickets("me@example.com")
        with mock.patch.object(jb, "load_preview", mock.Mock(side_effect=RuntimeError("no gh"))):
            tickets.open_preview(url)
        tickets.apply()
        assert tickets.previews[url] == {"name": "acme/web#12"} and not tickets.preview_errors


def test_a_pull_request_has_a_state_and_a_health_in_plain_words():
    assert jb.pull_state({"state": "OPEN", "isDraft": True}) == ("draft", "dim") and jb.pull_state({"state": "MERGED"}) == (
        "merged",
        "magenta",
    )
    assert jb.pull_state({}) == ("", "")
    pull = {"reviewDecision": "CHANGES_REQUESTED", "statusCheckRollup": [{"conclusion": "SUCCESS"}]}
    assert jb.pull_health(pull) == [("changes requested", "red"), ("1 check passed", "green")]
    assert jb.pull_health({"reviewDecision": "REVIEW_REQUIRED"}) == [("review required", "dim")]


def test_the_details_view_draws_again_only_when_something_changed():
    drawn = []
    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [27, -1, 27, ord("q")]  # a move over no link, a wake-up with nothing new, the same move again
    with (
        isolated(),
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "acli", lambda *a: json.dumps(ISSUE)),
        mock.patch.object(jb, "read_mouse", lambda screen: ("move", 0, 0)),
        mock.patch.object(jb, "draw", lambda screen, board, flush=True: drawn.append(flush)),
    ):
        jb.show_details(s, b, "A-1")
    assert drawn == [False]


PICTURE_ISSUE = {
    "key": "A-1",
    "fields": {
        "summary": "Shot",
        "description": {
            "type": "doc",
            "content": [
                {
                    "type": "mediaSingle",
                    "content": [
                        {"type": "media", "attrs": {"id": "uuid", "type": "file", "alt": "shot.png", "width": 1600, "height": 400}}
                    ],
                }
            ],
        },
        "attachment": [
            {
                "id": "51",
                "filename": "shot.png",
                "mimeType": "image/png",
                "size": 10,
                "self": "https://acme.atlassian.net/rest/api/3/attachment/51",
            }
        ],
    },
}


def test_a_picture_in_the_description_keeps_lines_for_its_image_when_images_show():
    with isolated(KITTY=True):
        lines = jb.detail_lines(PICTURE_ISSUE, 60)
    at = next(n for n, line in enumerate(lines) if line and jb.picture_of(line[0][1]))
    assert jb.plain(lines[at]) == "[shot.png]" and jb.picture_of(lines[at][0][1]) == ("51", 8, 60)  # 4:1 across 60 columns
    assert [jb.plain(line) for line in lines[at + 1 : at + 8]] == [""] * 7 and all(jb.in_picture(line) for line in lines[at : at + 8])
    with isolated(KITTY=False):
        plain = [jb.plain(line) for line in jb.detail_lines(PICTURE_ISSUE, 60)]
        assert "[shot.png]" in plain and not any(jb.picture_of(style) for line in jb.detail_lines(PICTURE_ISSUE, 60) for _, style in line)


def test_pictures_load_into_the_cache_and_show_only_when_all_their_lines_are_on_screen():
    b = board([card("A-1", "In Dev")])
    with isolated(KITTY=True, FILES={}, LOADING=set()):
        item = jb.of_issue(PICTURE_ISSUE)
        with mock.patch.object(jb, "load", lambda email, attachment: ("image", f"/cache/{attachment['id']}.png")):
            jb.fetch_pictures(b, item)
        assert jb.FILES == {"51": ("image", "/cache/51.png")} and not jb.LOADING
        lines = jb.detail_lines(PICTURE_ISSUE, 60)
        at = next(n for n, line in enumerate(lines) if line and jb.picture_of(line[0][1]))
        wanted = []

        def place(rows):
            with mock.patch.object(jb, "want_picture", lambda path, row, col, cells: wanted.append((path, row, col, cells)) or True):
                return jb.place_pictures(rows, lines, 3, 5)

        assert place(list(range(at - 2, at + 10))) == set(range(at, at + 8))
        assert wanted == [("/cache/51.png", 3 + 1 + 2, 5 + 2, (60, 8))]
        assert place(list(range(at - 2, at + 4))) == set()  # cut off by the bottom edge
        assert place([0, 1, *range(at + 1, at + 9)]) == set()  # starts below the top edge
        with mock.patch.object(jb, "want_picture", lambda *a: False):  # the image is not in the cache: the caption stays
            assert jb.place_pictures(list(range(at - 2, at + 10)), lines, 3, 5) == set()


def test_the_hover_preview_covers_only_the_attachments_it_can_show():
    png = {"id": "1", "filename": "a.png", "mimeType": "image/png"}
    note = {"id": "2", "filename": "notes.md", "mimeType": "text/markdown"}
    pdf = {"id": "3", "filename": "a.pdf", "mimeType": "application/pdf"}
    with isolated(KITTY=True):
        assert [jb.previewable(a) for a in (png, note, pdf, None)] == [True, True, False, False]
    with isolated(KITTY=False):
        assert [jb.previewable(a) for a in (png, note)] == [False, True]


def test_the_hover_preview_of_an_attachment_shows_text_an_image_a_spinner_or_the_failure():
    note = {"id": "2", "filename": "notes.md", "mimeType": "text/markdown"}
    png = {"id": "1", "filename": "a.png", "mimeType": "image/png"}
    b = board([card("A-1", "In Dev")])
    shown, wanted = [], []
    tip = mock.MagicMock()
    tip.getbegyx.return_value = (4, 6)

    def window(title, rows, x, y, h, w):
        shown.append((title, rows))
        return tip

    with tempfile.TemporaryDirectory() as directory:
        image = os.path.join(directory, "a.png")
        with open(image, "wb") as f:
            f.write(jb.PNG_MAGIC + struct.pack(">I4sII", 13, b"IHDR", 800, 400))
        with (
            isolated(KITTY=True, FILES={}, LOADING=set()),
            mock.patch.object(jb, "preview_window", window),
            mock.patch.object(jb, "fetch_files", lambda *a: None),
            mock.patch.object(jb, "want_picture", lambda path, row, col, cells: wanted.append((path, row, col, cells))),
        ):
            jb.attachment_tip(b, note, 0, 0, 40, 80)
            assert "…" not in [jb.plain(row) for row in shown[-1][1]] and "|" not in jb.plain(
                shown[-1][1][0]
            )  # a spinner, nothing to read yet
            jb.FILES["2"] = ("text", "\n\n".join(f"line {n}" for n in range(30)))
            jb.attachment_tip(b, note, 0, 0, 40, 80)
            title, rows = shown[-1]
            assert title == "notes.md" and len(rows) == jb.PREVIEW_ROWS + 1 and jb.plain(rows[-1]) == "…" and jb.plain(rows[0]) == "line 0"
            jb.FILES["1"] = ("image", image)
            jb.attachment_tip(b, png, 0, 0, 40, 80)
            assert len(shown[-1][1]) == 12 and wanted == [(image, 5, 8, (48, 12))]  # 2:1, so the 12 lines set the size
            jb.FILES["1"] = ("error", "no token")
            jb.attachment_tip(b, png, 0, 0, 40, 80)
            assert any("could not load: no token" in jb.plain(row) for row in shown[-1][1])


def test_pictures_bigger_than_the_automatic_limit_are_not_downloaded_by_themselves():
    big = json.loads(json.dumps(PICTURE_ISSUE))
    big["fields"]["attachment"][0]["size"] = jb.AUTO_BYTES + 1
    b = board([card("A-1", "In Dev")])
    asked = []
    with isolated(KITTY=True, FILES={}, LOADING=set()), mock.patch.object(jb, "fetch_files", lambda board, wanted: asked.append(wanted)):
        jb.fetch_pictures(b, jb.of_issue(big))
        jb.fetch_pictures(b, jb.of_issue(PICTURE_ISSUE))
    assert [[a["id"] for a in wanted] for wanted in asked] == [[], ["51"]]


def test_enter_in_the_details_says_why_when_the_site_cannot_be_found_and_does_not_stop_the_board():
    def unauthorized(*args, **kwargs):
        raise RuntimeError("unauthorized: use acli jira auth login")

    b = board([card("A-1", "In Dev")])
    s = screen()
    s.getch.side_effect = [10, ord("q")]
    with (
        isolated(),
        mock.patch.object(jb, "curses", mock.MagicMock()),
        mock.patch.object(jb, "acli", unauthorized),
        mock.patch.object(jb, "stored_login", dict),
        mock.patch.dict(os.environ, {"JIRA_BOARD_SITE": ""}),
        mock.patch.object(jb, "open_url") as opened,
    ):
        jb.reset_login()
        jb.show_details(s, b, "A-1")
    assert not opened.called and "unauthorized" in b.msg


if __name__ == "__main__":
    run(globals())
