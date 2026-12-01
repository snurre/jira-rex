"""Ticket text, links and text width."""

import json
from unittest import mock

from support import DOC, ISSUE, NB, isolated, jb, run, styles_of, texts


def test_wrap_spans_keeps_styles_and_width():
    lines = jb.wrap_spans([("make the ", ""), ("login page", "bold"), (" work again", "")], 12)
    assert texts(lines) == ["make the", "login page", "work again"]
    assert styles_of(lines, "login") == {"bold"} and styles_of(lines, "work") == {""}
    assert texts(jb.wrap_spans([("ab", "bold"), ("cd", "")], 10)) == ["abcd"]
    glued = jb.wrap_spans([("see (", ""), ("uq_state", "code"), (") now", "")], 12)
    assert texts(glued) == ["see", "(uq_state)", "now"] and styles_of(glued, "uq_state") == {"code"}
    assert texts(jb.wrap_spans([("a  b", "")], 10)) == ["a  b"]
    assert texts(jb.wrap_spans([("abcdefghij", "")], 4)) == ["abcd", "efgh", "ij"]
    assert texts(jb.wrap_spans([("one\ntwo", "")], 20)) == ["one", "two"]
    assert texts(jb.wrap_spans([("aa bb cc", "")], 6, [("> ", "dim")], [("  ", "")])) == ["> aa", "  bb", "  cc"]
    assert all(len(jb.plain(line)) <= 30 for line in jb.wrap_spans([("word " * 40, "")], 30))


def test_adf_lines_keep_the_structure_and_the_look():
    lines = jb.adf_lines(DOC, 60)
    assert texts(lines) == [
        "Goal",
        "",
        "Ask @Jane about the API",
        f"today{NB}IN{NB}REVIEW{NB}",
        "",
        "• one",
        "• two",
        "  more",
        "",
        "  a = 1",
        "  b = 2",
        "",
        "▌ Careful",
        "",
        "[attachment]",
    ]
    assert styles_of(lines, "Goal") == {"heading"} and styles_of(lines, "@Jane") == {"mention"}
    assert styles_of(lines, "API") == {"bold code"} and styles_of(lines, f"{NB}IN{NB}REVIEW{NB}") == {"lozenge blue"}
    assert styles_of(lines, "▌ ") == {"yellow"} and styles_of(lines, "a = 1") == {"code"}
    assert texts(jb.adf_lines("plain text", 60)) == ["plain text"] and jb.adf_lines(None, 60) == []
    ordered = {"type": "orderedList", "attrs": {"order": 3}, "content": [{"type": "listItem", "content": [{"type": "text", "text": "x"}]}]}
    assert texts(jb.adf_lines(ordered, 60)) == ["3. x"]


def test_adf_tables_line_up_their_columns_under_a_bold_header():
    cell = lambda kind, text: {"type": kind, "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]}  # noqa: E731
    table = {
        "type": "table",
        "content": [
            {"type": "tableRow", "content": [cell("tableHeader", "Name"), cell("tableHeader", "Value")]},
            {"type": "tableRow", "content": [cell("tableCell", "limit"), cell("tableCell", "7")]},
        ],
    }
    lines = jb.adf_lines(table, 60)
    assert texts(lines) == ["Name  │ Value", "──────┼──────", "limit │ 7    "]
    assert styles_of(lines, "Name") == {"bold"}


def test_ticket_keys_link_in_tables_and_code_but_only_for_known_projects():
    cell = lambda text: {"type": "tableCell", "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]}  # noqa: E731
    table = {"type": "table", "content": [{"type": "tableRow", "content": [cell("Trigger"), cell("ABC-12 → OPS-7, PR #42")]}]}
    code = {"type": "codeBlock", "content": [{"type": "text", "text": "see ABC-1 in UTF-8"}]}
    links = lambda lines: {jb.link_of(style) for line in lines for _, style in line} - {None}  # noqa: E731
    with isolated(PROJECT_KEYS=frozenset({"ABC", "OPS"})):
        lines = jb.adf_lines(table, 60)
        assert texts(lines) == ["Trigger │ ABC-12 → OPS-7, PR #42"]
        assert links(lines) == {"ABC-12", "OPS-7"}
        assert links(jb.adf_lines(code, 60)) == {"ABC-1"}  # UTF-8 is not a project
    with isolated(PROJECT_KEYS=frozenset()):
        assert links(jb.adf_lines(code, 60)) == {"ABC-1", "UTF-8"}  # before the projects are known, every key links


def test_a_link_to_a_ticket_on_the_site_is_a_ticket_link():
    with isolated(_site=["https://acme.atlassian.net"]):
        assert jb.link_of(jb.url_span("ABC-7", "https://acme.atlassian.net/browse/ABC-7?focusedCommentId=3")[1]) == "ABC-7"
        assert jb.link_of(jb.url_span("ABC-7", "https://other.atlassian.net/browse/ABC-7")[1]).startswith("url:")  # another site
        assert jb.link_of(jb.url_span("docs", "https://acme.atlassian.net/wiki/x")[1]).startswith("url:")
    with isolated(_site=[]):
        assert jb.browse_key("https://other.atlassian.net/browse/ABC-7") == "ABC-7"  # before the site is known
        assert jb.browse_key("https://evil.example/browse/ABC-7") is None


def test_the_project_list_is_cached_for_a_day():
    calls = []
    answer = json.dumps([{"key": "ABC"}, {"key": "OPS"}])
    with isolated(PROJECT_KEYS=frozenset()), mock.patch.object(jb, "acli", lambda *a: calls.append(a) or answer):
        jb.load_project_keys(now=1000.0)
        assert {"ABC", "OPS"} == jb.PROJECT_KEYS and len(calls) == 1
        jb.PROJECT_KEYS = frozenset()
        jb.load_project_keys(now=1000.0 + 3600)
        assert {"ABC", "OPS"} == jb.PROJECT_KEYS and len(calls) == 1  # from the cache
        jb.load_project_keys(now=1000.0 + 2 * 86400)
        assert len(calls) == 2  # a day later it asks Jira again


def test_ticket_keys_become_links_in_text_cards_and_fields():
    spans = jb.linked_spans("see ABC-12 and X_Y-3, not abc-1", "bold")
    assert spans[0] == ("see ", "bold") and spans[1] == ("ABC-12", "bold link ticket=ABC-12") and jb.ticket_of(spans[3][1]) == "X_Y-3"
    assert jb.plain(spans) == "see ABC-12 and X_Y-3, not abc-1" and jb.linked_spans("") == [("", "")]
    card_link = {"type": "inlineCard", "attrs": {"url": "https://acme.atlassian.net/browse/ABC-7"}}
    assert jb.adf_inline(card_link) == [("ABC-7", "link ticket=ABC-7")]
    web_card = jb.adf_inline({"type": "inlineCard", "attrs": {"url": "https://example.com"}})
    assert web_card == [("https://example.com", "link url=https://example.com")]
    assert jb.link_of(web_card[0][1]) == "url:https://example.com"
    links = {jb.ticket_of(style) for line in jb.detail_lines(ISSUE, 80) for _, style in line} - {None}
    assert links == {"A-9", "A-2", "A-3"}
    assert jb.ticket_at([(5, 10, 13, "A-9")], 12, 5) == "A-9" and jb.ticket_at([(5, 10, 13, "A-9")], 13, 5) is None


def test_text_is_measured_in_screen_cells():
    assert jb.text_width("abc") == 3 and jb.text_width("ab日") == 4
    assert jb.text_width("日本") == 4 and jb.text_width("é") == 1
    assert jb.clip("日本語", 5) == "日本" and jb.fit("日本", 5) == "日本 "
    assert all(jb.text_width(line) <= 6 for line in jb.wrap_text("修正 日本語のテキスト ok", 6))
    assert jb.wrap_text("abcdef", 0) == list("abcdef") and jb.wrap_text("", 3) == []
    lines = jb.wrap_spans([("日本語のテキスト", "")], 5)
    assert all(sum(jb.text_width(t) for t, _ in line) <= 5 for line in lines)


def test_web_addresses_and_link_marks_become_links():
    spans = jb.linked_spans("PR: https://github.com/o/r/pull/7. See ABC-1 (https://x.io/a).")
    assert [jb.link_of(st) for _, st in spans if jb.link_of(st)] == ["url:https://github.com/o/r/pull/7", "ABC-1", "url:https://x.io/a"]
    assert jb.plain(spans) == "PR: https://github.com/o/r/pull/7. See ABC-1 (https://x.io/a)."
    marked = {"type": "text", "text": "the plan", "marks": [{"type": "link", "attrs": {"href": "https://docs.io/p"}}, {"type": "strong"}]}
    assert jb.adf_inline(marked) == [("the plan", "bold link url=https://docs.io/p")]


def test_parse_keeps_the_blocks_unwrapped_and_nested():
    long = "word " * 40
    doc = {
        "type": "doc",
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": long}]},
            {
                "type": "bulletList",
                "content": [{"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "one"}]}]}],
            },
            {
                "type": "table",
                "content": [
                    {
                        "type": "tableRow",
                        "content": [
                            {"type": "tableHeader", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "H"}]}]}
                        ],
                    }
                ],
            },
        ],
    }
    (group,) = jb.parse(doc)
    paragraph, bullets, table = group.children
    assert group.kind == "group" and paragraph.kind == "paragraph" and jb.plain(paragraph.spans) == long
    assert (
        bullets.kind == "list"
        and bullets.attrs == {"ordered": False, "start": 1}
        and bullets.children[0].children[0].spans == [("one", "")]
    )
    assert table.children[0].children[0].attrs == {"header": True}
    assert jb.parse(None) == [] and jb.parse({"type": "paragraph"}) == []
    assert len(jb.layout(group.children, 20)) > 3  # wrapping happens only when a frontend asks for it


def test_plain_lines_give_the_text_of_blocks_without_wrapping():
    def para(text):
        return {"type": "paragraph", "content": [{"type": "text", "text": text}]}

    doc = {
        "type": "doc",
        "content": [
            para("word " * 30),
            {"type": "orderedList", "attrs": {"order": 3}, "content": [{"type": "listItem", "content": [para("one"), para("two")]}]},
            {"type": "blockquote", "content": [para("quoted")]},
        ],
    }
    lines = jb.plain_lines(jb.parse(doc))
    assert lines[0] == ("word " * 30).strip() and lines[1] == ""
    assert lines[2:] == ["3. one", "   two", "", "│ quoted"]
    assert jb.plain_lines(jb.parse(None)) == []


if __name__ == "__main__":
    run(globals())
