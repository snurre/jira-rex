"""A description as Markdown and back."""

from support import jb, run


def text(value, *marks):
    node = {"type": "text", "text": value}
    if marks:
        node["marks"] = [{"type": mark} if isinstance(mark, str) else mark for mark in marks]
    return node


def link(href):
    return {"type": "link", "attrs": {"href": href}}


def para(*content):
    return {"type": "paragraph", "content": list(content)}


def doc(*blocks):
    return {"type": "doc", "version": 1, "content": list(blocks)}


def item(*blocks):
    return {"type": "listItem", "content": list(blocks)}


def cell(kind, *content):
    return {"type": kind, "attrs": {}, "content": [para(*content)] if content else [{"type": "paragraph"}]}


def row(*cells):
    return {"type": "tableRow", "content": list(cells)}


def test_a_paragraph_with_bold_code_and_a_link_is_written_as_markdown():
    description = doc(
        para(text("bold", "strong"), text(" and "), text("code", "code"), text(" and "), text("link", link("https://example.com")))
    )
    assert jb.to_markdown(description)[0] == "**bold** and `code` and [link](https://example.com)"
    marks = doc(para(text("a", "em"), text(" "), text("b", "strike"), text(" "), text("c", "strong", "em")))
    assert jb.to_markdown(marks)[0] == "*a* ~~b~~ ***c***"
    assert jb.to_markdown(doc(para(text("pad ", "strong"), text("x"))))[0] == "**pad** x"
    assert jb.to_markdown(doc(para(text("a`b", "code"))))[0] == "``a`b``"
    assert jb.to_markdown(doc(para(text("a*b", "code"))))[0] == "`a*b`"


def test_headings_lists_quotes_rules_and_code_blocks_are_written_as_markdown():
    description = doc(
        {"type": "heading", "attrs": {"level": 2}, "content": [text("Title")]},
        {"type": "bulletList", "content": [item(para(text("a")), {"type": "bulletList", "content": [item(para(text("b")))]})]},
        {"type": "orderedList", "attrs": {"order": 3}, "content": [item(para(text("x"))), item(para(text("y")))]},
        {"type": "blockquote", "content": [para(text("quote"))]},
        {"type": "rule"},
        {"type": "codeBlock", "attrs": {"language": "python"}, "content": [text("print(1)\nprint(2)")]},
        {"type": "codeBlock", "content": [text("plain")]},
        para(text("one"), {"type": "hardBreak"}, text("two")),
    )
    assert jb.to_markdown(description)[0] == (
        "## Title\n\n- a\n  - b\n\n3. x\n4. y\n\n> quote\n\n---\n\n```python\nprint(1)\nprint(2)\n```\n\n```\nplain\n```\n\none\\\ntwo"
    )
    wide = {
        "type": "orderedList",
        "attrs": {"order": 9},
        "content": [item(para(text("a"))), item(para(text("b"), {"type": "hardBreak"}, text("c")))],
    }
    assert jb.to_markdown(doc(wide))[0] == "9. a\n10. b\\\n    c"
    two_paragraphs = {"type": "bulletList", "content": [item(para(text("a")), para(text("b")))]}
    assert jb.to_markdown(doc(two_paragraphs))[0] == "- a\n\n  b"
    assert jb.to_markdown(doc({"type": "blockquote", "content": [para(text("a")), para(text("b"))]}))[0] == "> a\n>\n> b"
    assert jb.to_markdown(doc({"type": "codeBlock", "content": [text("a ``` b\n```")]}))[0] == "````\na ``` b\n```\n````"


def test_a_smart_link_is_written_as_an_autolink_and_a_link_mark_as_a_markdown_link():
    card = {"type": "inlineCard", "attrs": {"url": "https://example.atlassian.net/browse/FLEX-1"}}
    markdown, originals = jb.to_markdown(doc(para(text("see "), card)))
    assert markdown == "see <https://example.atlassian.net/browse/FLEX-1>" and originals == []
    assert jb.to_markdown(doc(para(text("x", link("https://example.com/a b")))))[0] == "[x](<https://example.com/a b>)"
    assert jb.to_markdown(doc(para(text("x", link("https://example.com/a_(b)")))))[0] == "[x](<https://example.com/a_(b)>)"
    assert jb.to_markdown(doc(para(text("x", "code", link("https://e.com")))))[0] == "[`x`](https://e.com)"
    assert jb.to_markdown(doc(para({"type": "inlineCard", "attrs": {"data": {}}})))[1] == [{"type": "inlineCard", "attrs": {"data": {}}}]


def test_text_that_looks_like_markdown_is_escaped():
    assert jb.to_markdown(doc(para(text("snake_case 2 * 3 # x [y] <z> a | b"))))[0] == r"snake\_case 2 \* 3 # x \[y\] \<z\> a \| b"
    assert jb.to_markdown(doc(para(text("# not a heading"))))[0] == r"\# not a heading"
    assert jb.to_markdown(doc(para(text("- not a list"))))[0] == r"\- not a list"
    assert jb.to_markdown(doc(para(text("+ not a list"))))[0] == r"\+ not a list"
    assert jb.to_markdown(doc(para(text("> not a quote"))))[0] == r"\> not a quote"
    assert jb.to_markdown(doc(para(text("1. not a list"))))[0] == r"1\. not a list"
    assert jb.to_markdown(doc(para(text("a"), {"type": "hardBreak"}, text("# b"))))[0] == "a\\\n\\# b"
    assert jb.to_markdown(doc(para(text(r"back\slash `tick` ~tilde~"))))[0] == r"back\\slash \`tick\` \~tilde\~"
    assert jb.to_markdown(doc(para(text("a_b*c", "code"))))[0] == "`a_b*c`"
    assert jb.to_markdown(doc({"type": "heading", "attrs": {"level": 1}, "content": [text("- x")]}))[0] == r"# - x"


def test_a_one_line_table_is_a_pipe_table_and_a_table_with_a_two_paragraph_cell_is_a_marker():
    table = {
        "type": "table",
        "content": [
            row(cell("tableHeader", text("Name")), cell("tableHeader", text("Note", "strong"))),
            row(cell("tableCell", text("a | b")), cell("tableCell")),
        ],
    }
    assert jb.to_markdown(doc(table)) == ("| Name | **Note** |\n| --- | --- |\n| a \\| b |  |", [])
    two_paragraphs = {
        "type": "table",
        "content": [row(cell("tableHeader", text("H"))), row({"type": "tableCell", "content": [para(text("a")), para(text("b"))]})],
    }
    assert jb.to_markdown(doc(two_paragraphs)) == ("<!-- adf:0 -->", [two_paragraphs])
    broken = {"type": "table", "content": [row(cell("tableHeader", text("H"), {"type": "hardBreak"}, text("x")))]}
    assert jb.to_markdown(doc(broken)) == ("<!-- adf:0 -->", [broken])
    uneven = {
        "type": "table",
        "content": [row(cell("tableHeader", text("H")), cell("tableHeader", text("I"))), row(cell("tableCell", text("a")))],
    }
    assert jb.to_markdown(doc(uneven))[1] == [uneven]
    spanning = {"type": "table", "content": [row({"type": "tableHeader", "attrs": {"colspan": 2}, "content": [para(text("H"))]})]}
    assert jb.to_markdown(doc(spanning))[1] == [spanning]


def test_a_panel_an_image_a_mention_and_an_unsupported_mark_become_markers():
    panel = {"type": "panel", "attrs": {"panelType": "info"}, "content": [para(text("note"))]}
    assert jb.to_markdown(doc(panel)) == ("<!-- adf:0 -->", [panel])
    mention = {"type": "mention", "attrs": {"id": "1", "text": "@Jane"}}
    assert jb.to_markdown(doc(para(text("Hi "), mention))) == ("Hi <!-- adf:0 -->", [mention])
    underlined = para(text("under", {"type": "underline"}), text(" and "), {"type": "mention", "attrs": {"id": "2"}})
    assert jb.to_markdown(doc(underlined)) == ("<!-- adf:0 -->", [underlined])
    image = {"type": "mediaSingle", "content": [{"type": "media", "attrs": {"id": "x", "type": "file"}}]}
    emoji = {"type": "emoji", "attrs": {"shortName": ":smile:"}}
    status = {"type": "status", "attrs": {"text": "DONE", "color": "green"}}
    date = {"type": "date", "attrs": {"timestamp": "1"}}
    inline_media = {"type": "mediaInline", "attrs": {"id": "m"}}
    whole = doc(panel, para(text("Hi "), mention), underlined, image, para(emoji, status, date, inline_media))
    markdown, originals = jb.to_markdown(whole)
    inline_markers = "<!-- adf:4 --><!-- adf:5 --><!-- adf:6 --><!-- adf:7 -->"
    assert markdown == f"<!-- adf:0 -->\n\nHi <!-- adf:1 -->\n\n<!-- adf:2 -->\n\n<!-- adf:3 -->\n\n{inline_markers}"
    assert originals == [panel, mention, underlined, image, emoji, status, date, inline_media]
    in_list = {"type": "bulletList", "content": [item(para(text("a")), panel)]}
    assert jb.to_markdown(doc(in_list)) == ("<!-- adf:0 -->", [in_list])
    empty = {"type": "paragraph"}
    in_item = {"type": "bulletList", "content": [item(empty)]}
    assert jb.to_markdown(doc(in_item)) == ("-", [])
    unknown = {"type": "taskList", "content": []}
    assert jb.to_markdown(doc(unknown)) == ("<!-- adf:0 -->", [unknown])


def test_the_key_of_a_block_numbers_its_markers_from_zero():
    mention = {"type": "mention", "attrs": {"id": "1"}}
    block = para(text("Hi "), mention)
    assert jb.to_markdown(doc({"type": "rule"}, {"type": "panel", "content": []}, block))[0].endswith("Hi <!-- adf:1 -->")
    assert jb._key(block) == "Hi <!-- adf:0 -->"
    originals = [{"type": "rule"}]
    assert jb._block_text(block, originals) == "Hi <!-- adf:1 -->" and originals == [{"type": "rule"}, mention]


def test_empty_top_level_paragraphs_are_left_out():
    empties = [{"type": "paragraph"}, {"type": "paragraph", "content": []}, {"type": "paragraph", "content": None}]
    for empty in empties:
        assert jb.to_markdown(doc(para(text("a")), empty, para(text("b")))) == ("a\n\nb", [])
        assert jb.to_markdown(doc(empty, para(text("a")), empty)) == ("a", [])
    assert jb.to_markdown(doc(*empties)) == ("", [])
    panel = {"type": "panel", "content": []}
    assert jb.to_markdown(doc(empties[0], panel, empties[1])) == ("<!-- adf:0 -->", [panel])
    assert jb._key(empties[0]) == ""


def test_none_gives_empty_text():
    assert jb.to_markdown(None) == ("", [])
    assert jb.to_markdown(doc()) == ("", [])


def without_local_ids(node):
    """A copy of an ADF node without the `localId` attributes, which the parser never makes."""
    if isinstance(node, list):
        return [without_local_ids(child) for child in node]
    if not isinstance(node, dict):
        return node
    copy = {key: without_local_ids(value) for key, value in node.items()}
    if isinstance(node.get("attrs"), dict) and "localId" in node["attrs"]:
        attrs = {key: value for key, value in copy["attrs"].items() if key != "localId"}
        if attrs:
            copy["attrs"] = attrs
        else:
            del copy["attrs"]
    return copy


def round_trip(description):
    return jb.from_markdown(*jb.to_markdown(description))


def assert_round_trips(description):
    assert round_trip(description) == without_local_ids(description)


def heading(level, *content):
    return {"type": "heading", "attrs": {"level": level}, "content": list(content)}


def test_markdown_written_by_to_markdown_reads_back_as_the_same_document():
    url = "https://example.com"
    assert_round_trips(doc(para(text("bold", "strong"), text(" and "), text("code", "code"), text(" and "), text("link", link(url)))))
    assert_round_trips(doc(para(text("a", "em"), text(" "), text("b", "strike"), text(" "), text("c", "strong", "em"))))
    assert_round_trips(
        doc(para(text("x", link(url), "strong"), text(" "), text("y", link(url), "code"), text(" "), text("z", "em", "code")))
    )
    assert_round_trips(doc(para(text("all", "strong", "em", "strike"), text("one"), text("two", "strong"))))
    assert_round_trips(doc({"type": "paragraph", "attrs": {"localId": "p1"}, "content": [text("kept")]}))
    assert_round_trips(doc(*[heading(level, text("Title", "strong"), text(" x")) for level in range(1, 7)]))
    assert_round_trips(doc(para(text("one"), {"type": "hardBreak"}, text("two"), {"type": "hardBreak"}, text("three", "strong"))))
    assert_round_trips(doc(para(text("see "), {"type": "inlineCard", "attrs": {"url": "https://example.atlassian.net/browse/FLEX-1"}})))
    assert_round_trips(doc(para(text("x", link("https://example.com/a b")), text(" "), text("y", link("https://example.com/a_(b)")))))
    assert_round_trips(
        doc(para(text("a`b", "code"), text(" "), text("`edge", "code"), text(" "), text(" pad ", "code"), text(" "), text("a*b", "code")))
    )
    assert_round_trips(doc({"type": "rule"}, para(text("after"))))


def test_lists_quotes_and_code_blocks_read_back_as_the_same_document():
    nested = {
        "type": "bulletList",
        "content": [item(para(text("a")), {"type": "bulletList", "content": [item(para(text("b")))]}), item(para(text("c")))],
    }
    ordered = {"type": "orderedList", "attrs": {"order": 3}, "content": [item(para(text("x"))), item(para(text("y")))]}
    first = {"type": "orderedList", "attrs": {"order": 1}, "content": [item(para(text("x")))]}
    wide = {
        "type": "orderedList",
        "attrs": {"order": 9},
        "content": [item(para(text("a"))), item(para(text("b"), {"type": "hardBreak"}, text("c")))],
    }
    mixed = {
        "type": "bulletList",
        "content": [item(para(text("a")), {"type": "orderedList", "attrs": {"order": 1}, "content": [item(para(text("n")))]})],
    }
    two_paragraphs = {"type": "bulletList", "content": [item(para(text("a")), para(text("b")))]}
    with_code = {"type": "bulletList", "content": [item(para(text("a")), {"type": "codeBlock", "content": [text("x\n\ny")]})]}
    in_item = {"type": "bulletList", "content": [item({"type": "bulletList", "content": [item(para(text("deep")))]})]}
    for node in (nested, ordered, first, wide, mixed, two_paragraphs, with_code, in_item):
        assert_round_trips(doc(node))
    assert_round_trips(doc(para(text("before")), nested, ordered, para(text("after"))))
    quote = {"type": "blockquote", "content": [para(text("a")), para(text("b", "strong"))]}
    quote_with_list = {"type": "blockquote", "content": [para(text("a")), nested, {"type": "codeBlock", "content": [text("q\n\nr")]}]}
    nested_quote = {"type": "blockquote", "content": [{"type": "blockquote", "content": [para(text("deep"))]}]}
    for node in (quote, quote_with_list, nested_quote):
        assert_round_trips(doc(node))
    code = {"type": "codeBlock", "attrs": {"language": "python"}, "content": [text("print(1)\n\n    print(2)  \n")]}
    plain = {"type": "codeBlock", "content": [text("plain")]}
    fenced = {"type": "codeBlock", "content": [text("a ``` b\n```")]}
    empty = {"type": "codeBlock", "attrs": {"language": "go"}}
    for node in (code, plain, fenced, empty):
        assert_round_trips(doc(node, para(text("after"))))


def test_a_pipe_table_reads_back_as_the_same_document():
    table = {
        "type": "table",
        "content": [
            row(cell("tableHeader", text("Name")), cell("tableHeader", text("Note", "strong"), text(" "), text("x", "code"))),
            row(cell("tableCell", text("a | b")), cell("tableCell")),
            row(cell("tableCell", text("c", link("https://e.com"))), cell("tableCell", text("d"))),
        ],
    }
    assert_round_trips(doc(table, para(text("after"))))
    single = {"type": "table", "content": [row(cell("tableHeader")), row(cell("tableCell", text("a")))]}
    assert_round_trips(doc(single))
    assert (
        jb.from_markdown("a | b\n--- | ---\nc | d", [])["content"][0]["content"][1]["content"][1]["content"][0]["content"][0]["text"] == "d"
    )
    short = jb.from_markdown("| a | b |\n| --- | --- |\n| c |\n| d | e | f |", [])["content"][0]["content"]
    assert [len(table_row["content"]) for table_row in short] == [2, 2, 2]


def test_markers_read_back_as_the_original_nodes():
    panel = {"type": "panel", "attrs": {"panelType": "info", "localId": "x"}, "content": [para(text("note"))]}
    mention = {"type": "mention", "attrs": {"id": "1", "text": "@Jane"}}
    underlined = para(text("under", {"type": "underline"}), text(" and "), {"type": "mention", "attrs": {"id": "2"}})
    image = {"type": "mediaSingle", "content": [{"type": "media", "attrs": {"id": "x", "type": "file"}}]}
    two_paragraphs = {
        "type": "table",
        "content": [row(cell("tableHeader", text("H"))), row({"type": "tableCell", "content": [para(text("a")), para(text("b"))]})],
    }
    inline_nodes = [
        mention,
        {"type": "emoji", "attrs": {"shortName": ":smile:"}},
        {"type": "status", "attrs": {"text": "DONE", "color": "green"}},
        {"type": "date", "attrs": {"timestamp": "1"}},
        {"type": "mediaInline", "attrs": {"id": "m"}},
    ]
    for node in (panel, underlined, image, two_paragraphs):
        assert round_trip(doc(node)) == doc(node)
    assert round_trip(doc(para(text("Hi "), mention))) == doc(para(text("Hi "), mention))
    assert round_trip(doc(para(mention))) == doc(para(mention))
    assert round_trip(doc(para(*inline_nodes))) == doc(para(*inline_nodes))
    whole = doc(panel, para(text("Hi "), mention, text(" "), text("there", "strong")), underlined, image, para(text("x")), two_paragraphs)
    assert round_trip(whole) == whole
    in_list = {"type": "bulletList", "content": [item(para(text("a")), panel)]}
    assert round_trip(doc(in_list)) == doc(in_list)
    in_quote = {"type": "blockquote", "content": [para(text("a")), panel]}
    assert round_trip(doc(in_quote)) == doc(in_quote)


def test_text_that_looks_like_markdown_reads_back_as_the_same_text():
    values = [
        "snake_case 2 * 3 # x [y] <z> a | b",
        "# not a heading",
        "- not a list",
        "+ not a list",
        "* not a list",
        "> not a quote",
        "1. not a list",
        "1) not a list",
        "---",
        "***",
        "```",
        "~~~ ~~x~~",
        r"back\slash `tick` ~tilde~",
        "ends with a backslash \\",
        "<!-- adf:0 -->",
        "<https://example.com> and ![img](x)",
        "**not bold** *not em*",
        "[not](a link)",
        "&amp; & < >",
    ]
    for value in values:
        assert_round_trips(doc(para(text(value))))
        assert_round_trips(doc(heading(2, text(value))))
        assert_round_trips(doc({"type": "bulletList", "content": [item(para(text(value)))]}))
    assert_round_trips(
        doc(para(text("a"), {"type": "hardBreak"}, text("# b"), {"type": "hardBreak"}, text("1. c"), {"type": "hardBreak"}, text("- d")))
    )
    assert_round_trips(doc(para(text("a_b*c", "code"))))
    assert_round_trips(doc({"type": "table", "content": [row(cell("tableHeader", text("a|b"))), row(cell("tableCell", text("c\\|d")))]}))


def test_any_backslash_before_punctuation_gives_that_character_and_other_backslashes_stay():
    assert jb.from_markdown(r"a \& b \! \\ \a", []) == doc(para(text("a & b ! \\ \\a")))


def test_markdown_that_a_person_writes_is_read():
    assert jb.from_markdown("**a** *b* ~~c~~ `d` [e](https://x.com)", []) == doc(
        para(
            text("a", "strong"),
            text(" "),
            text("b", "em"),
            text(" "),
            text("c", "strike"),
            text(" "),
            text("d", "code"),
            text(" "),
            text("e", link("https://x.com")),
        )
    )
    assert jb.from_markdown("*a **b** c*", []) == doc(para(text("a ", "em"), text("b", "strong", "em"), text(" c", "em")))
    assert jb.from_markdown("* a\n+ b\n- c\n\n1) x\n2) y", []) == doc(
        {"type": "bulletList", "content": [item(para(text(name))) for name in "abc"]},
        {"type": "orderedList", "attrs": {"order": 1}, "content": [item(para(text("x"))), item(para(text("y")))]},
    )
    assert jb.from_markdown("one\r\ntwo   \r\n\r\n\r\nthree  ", []) == doc(para(text("one\ntwo")), para(text("three")))
    assert jb.from_markdown("text\n# Heading\n- item\n> quote\n---\nmore", []) == doc(
        para(text("text")),
        heading(1, text("Heading")),
        {"type": "bulletList", "content": [item(para(text("item")))]},
        {"type": "blockquote", "content": [para(text("quote"))]},
        {"type": "rule"},
        para(text("more")),
    )
    assert jb.from_markdown("```py\ncode\n", []) == doc({"type": "codeBlock", "attrs": {"language": "py"}, "content": [text("code\n")]})
    assert jb.from_markdown("#", []) == doc({"type": "heading", "attrs": {"level": 1}})
    assert jb.from_markdown("- \n\n>\n", []) == doc({"type": "bulletList", "content": [item({"type": "paragraph"})]})


def test_a_delimiter_that_does_not_close_is_plain_text():
    assert jb.from_markdown("2 * 3 and 4 * 5", []) == doc(para(text("2 * 3 and 4 * 5")))
    assert jb.from_markdown("**open and `tick and [x](", []) == doc(para(text("**open and `tick and [x](")))
    assert jb.from_markdown("a ~ b ~~c", []) == doc(para(text("a ~ b ~~c")))
    assert jb.from_markdown("[a](b c)", []) == doc(para(text("[a](b c)")))
    stray = "*a " * 300
    assert jb.from_markdown(stray, []) == doc(para(text(stray.strip())))


def test_a_marker_with_no_original_raises_value_error():
    for markdown in ("<!-- adf:3 -->", "text <!-- adf:3 -->", "- <!-- adf:3 -->", "| a |\n| --- |\n| <!-- adf:3 --> |"):
        try:
            jb.from_markdown(markdown, [])
        except ValueError as error:
            assert "marker 3" in str(error)
        else:
            raise AssertionError(markdown)
    try:
        jb.from_markdown("<!-- adf:1 -->", [{"type": "rule"}])
    except ValueError as error:
        assert str(error) == "marker 1 has no original"
    else:
        raise AssertionError("no error")


def test_the_same_marker_twice_gives_two_copies_and_a_deleted_marker_gives_none():
    panel = {"type": "panel", "content": [para(text("note"))]}
    result = jb.from_markdown("<!-- adf:0 -->\n\n<!-- adf:0 -->", [panel])
    assert result["content"] == [panel, panel]
    assert result["content"][0] is not result["content"][1] and result["content"][0] is not panel
    result["content"][0]["content"].clear()
    assert panel["content"] and result["content"][1]["content"]
    assert jb.from_markdown("a", [panel]) == doc(para(text("a")))
    assert jb.from_markdown("<!-- adf:1 -->", [panel, {"type": "rule"}]) == doc({"type": "rule"})


def test_blank_text_gives_none():
    assert jb.from_markdown("", []) is None
    assert jb.from_markdown("\n\n  \n", []) is None


def all_text(node):
    """The text of every text node under an ADF node, joined."""
    if isinstance(node, list):
        return "".join(all_text(child) for child in node)
    if not isinstance(node, dict):
        return ""
    return node.get("text", "") + all_text(node.get("content", []))


def test_a_tab_before_a_list_marker_counts_as_four_spaces_and_other_whitespace_is_text():
    bullet = lambda *blocks: {"type": "bulletList", "content": [item(*blocks)]}  # noqa: E731
    ordered = lambda order, *blocks: {"type": "orderedList", "attrs": {"order": order}, "content": [item(*blocks)]}  # noqa: E731
    assert jb.from_markdown("- a\n\t- b", []) == doc(bullet(para(text("a")), bullet(para(text("b")))))
    assert jb.from_markdown("1. a\n\t2. b", []) == doc(ordered(1, para(text("a")), ordered(2, para(text("b")))))
    assert jb.from_markdown("- a\n\t- b\n\t\t- c", []) == doc(bullet(para(text("a")), bullet(para(text("b")), bullet(para(text("c"))))))
    assert jb.from_markdown("\t- a", []) == doc(para(text("- a")))
    assert jb.from_markdown("- a\n\xa0- b", []) == doc(bullet(para(text("a"))), para(text("\xa0- b")))
    assert jb.from_markdown("\xa0- b", []) == doc(para(text("\xa0- b")))
    assert jb.from_markdown("\x0b- a", []) == doc(para(text("\x0b- a")))
    assert jb.from_markdown("a\n\xa0- b", []) == doc(para(text("a\n\xa0- b")))
    assert jb.from_markdown("```\n\tcode `a\tb`\n```", []) == doc({"type": "codeBlock", "content": [text("\tcode `a\tb`")]})
    assert jb.from_markdown("`a\tb`\tc", []) == doc(para(text("a\tb", "code"), text("\tc")))
    nested_code = jb.from_markdown("- a\n\t```\n\tcode\n\t```", [])
    assert nested_code == doc(bullet(para(text("a")), {"type": "codeBlock", "content": [text("code")]}))


def test_deep_nesting_reads_the_rest_as_text_and_never_crashes():
    cases = {
        "links": "[" * 400 + "word" + "](x)" * 400,
        "items": "- " * 500 + "word",
        "emphasis": "*a " * 300 + "word" + " b*" * 300,
    }
    for name, markdown in cases.items():
        result = jb.from_markdown(markdown, [])
        assert result is not None and "word" in all_text(result), name
    try:
        jb.from_markdown("> " * 400 + "word", [])
    except ValueError as error:
        assert str(error) == "a quote cannot be inside a list or a quote"
    else:
        raise AssertionError("a quote in a quote")
    shallow = jb.from_markdown("- - b\n\n[[x](y)](z)", [])
    assert shallow["content"][0] == {"type": "bulletList", "content": [item({"type": "bulletList", "content": [item(para(text("b")))]})]}


def test_a_block_marker_inside_text_raises_value_error_and_a_lone_one_still_works():
    panel = {"type": "panel", "content": [para(text("note"))]}
    message = "marker 0 is a block and cannot be inside text"
    for markdown in ("text <!-- adf:0 -->", "<!-- adf:0 --> x", "    <!-- adf:0 -->", "| a |\n| --- |\n| <!-- adf:0 --> |"):
        try:
            jb.from_markdown(markdown, [panel])
        except ValueError as error:
            assert str(error) == message, markdown
        else:
            raise AssertionError(markdown)
    assert jb.from_markdown("<!-- adf:0 -->", [panel]) == doc(panel)
    assert jb.from_markdown("a\n\n<!-- adf:0 -->  \n\nb", [panel]) == doc(para(text("a")), panel, para(text("b")))
    mention = {"type": "mention", "attrs": {"id": "1"}}
    assert jb.from_markdown("x <!-- adf:0 -->", [mention]) == doc(para(text("x "), mention))


def test_tabs_and_spaces_in_a_code_block_under_a_list_item_read_back_unchanged():
    def code(value):
        return {"type": "codeBlock", "content": [text(value)]}

    def bullet(*blocks):
        return {"type": "bulletList", "content": [item(*blocks)]}

    def ordered(*blocks):
        return {"type": "orderedList", "attrs": {"order": 1}, "content": [item(*blocks)]}

    values = ["x\n\ty", "\tx = 1\n\t\ty", "x\n  \ty", "\t  \tz\n \tw", "a\n\n\tb\n\t"]
    for value in values:
        assert_round_trips(doc(bullet(para(text("a")), code(value))))
        assert_round_trips(doc(ordered(para(text("a")), code(value))))
        assert_round_trips(doc(bullet(para(text("a")), bullet(para(text("b")), code(value)))))
        assert_round_trips(doc(bullet(para(text("a")), ordered(para(text("b")), bullet(para(text("c")), code(value))))))
        assert_round_trips(doc({"type": "blockquote", "content": [para(text("q")), code(value)]}))
        assert_round_trips(doc(bullet(para(text("a")), {"type": "blockquote", "content": [code(value)]})))
        assert_round_trips(doc(code(value)))


def edited(description, old, new):
    """The result of replacing `old` by `new` in the Markdown of a description and reading it back with the description."""
    markdown, originals = jb.to_markdown(description)
    assert old in markdown, (old, markdown)
    return jb.from_markdown(markdown.replace(old, new, 1), originals, description)


def full_document():
    mention = {"type": "mention", "attrs": {"id": "1", "text": "@Jane", "localId": "m1"}}
    table = {
        "type": "table",
        "attrs": {"localId": "t1"},
        "content": [
            row(cell("tableHeader", text("Name")), cell("tableHeader", text("Note", "strong"))),
            row(cell("tableCell", text("a | b")), cell("tableCell")),
        ],
    }
    return doc(
        {"type": "heading", "attrs": {"level": 2, "localId": "h1"}, "content": [text("Title")]},
        {"type": "paragraph", "attrs": {"localId": "p1"}, "content": [text("both", "em", "strong"), text(" "), mention, text(" end")]},
        {"type": "panel", "attrs": {"panelType": "info", "localId": "x"}, "content": [para(text("note"))]},
        {"type": "mediaSingle", "content": [{"type": "media", "attrs": {"id": "x", "type": "file"}}]},
        {"type": "bulletList", "content": [item(para(text("a")), {"type": "bulletList", "content": [item(para(text("b")))]})]},
        {"type": "orderedList", "attrs": {"order": 3}, "content": [item(para(text("x"))), item(para(text("y")))]},
        {"type": "blockquote", "content": [para(text("quote"))]},
        {"type": "rule"},
        {"type": "codeBlock", "attrs": {"language": "python"}, "content": [text("print(1)\n\tprint(2)")]},
        para(text("one"), {"type": "hardBreak"}, text("two")),
        table,
        para(text("under", {"type": "underline"})),
    )


def test_editing_one_paragraph_keeps_every_other_block_exactly():
    first = {"type": "paragraph", "attrs": {"localId": "a"}, "content": [text("first", "em", "strong")]}
    middle = {"type": "paragraph", "attrs": {"localId": "b"}, "content": [text("middle")]}
    last = {"type": "paragraph", "attrs": {"localId": "c"}, "content": [text("last", "code", link("https://e.com"))]}
    description = doc(first, middle, last)
    assert round_trip(description) != description
    result = edited(description, "middle", "changed")
    assert result["content"][0] == first and result["content"][2] == last
    assert result["content"][1] == para(text("changed"))
    assert len(result["content"]) == 3


def test_an_unedited_document_comes_back_equal():
    description = full_document()
    markdown, originals = jb.to_markdown(description)
    result = jb.from_markdown(markdown, originals, description)
    assert result == description and result is not description
    assert round_trip(description) != description
    result["content"][0]["content"].clear()
    assert description["content"][0]["content"]


def test_windows_line_endings_and_trailing_spaces_do_not_count_as_a_change():
    description = doc(
        {"type": "heading", "attrs": {"level": 2, "localId": "h"}, "content": [text("Title")]},
        {"type": "paragraph", "attrs": {"localId": "p"}, "content": [text("a ", "em", "strong"), text("b")]},
        {"type": "bulletList", "content": [item(para(text("a")), {"type": "bulletList", "content": [item(para(text("b")))]})]},
        {"type": "blockquote", "content": [para(text("quote"))]},
        {"type": "table", "content": [row(cell("tableHeader", text("H"))), row(cell("tableCell", text("c")))]},
        {"type": "panel", "attrs": {"localId": "x"}, "content": [para(text("note"))]},
    )
    markdown, originals = jb.to_markdown(description)
    sloppy = "".join(line + " \r\n" for line in markdown.split("\n"))
    assert jb.from_markdown(sloppy, originals, description) == description


def test_empty_top_level_paragraphs_do_not_count_and_an_edit_drops_them():
    empty = {"type": "paragraph"}
    description = doc(empty, para(text("a")), {"type": "paragraph", "content": []}, para(text("b")), empty)
    markdown, originals = jb.to_markdown(description)
    assert markdown == "a\n\nb"
    assert jb.from_markdown(markdown, originals, description) == description
    assert jb.from_markdown(markdown + "\n\n", originals, description) == description
    assert jb.from_markdown("a\n\nc", originals, description) == doc(para(text("a")), para(text("c")))
    assert jb.from_markdown("b\n\na", originals, description) == doc(para(text("b")), para(text("a")))
    assert jb.from_markdown("", originals, doc(empty, empty)) is None
    assert jb.from_markdown("a", originals, doc(empty)) == doc(para(text("a")))


def test_a_block_that_cannot_round_trip_is_shown_as_a_marker_and_survives_a_save():
    underlined = {"type": "paragraph", "attrs": {"localId": "u"}, "content": [text("under", {"type": "underline"})]}
    two_paragraphs = {
        "type": "table",
        "content": [row(cell("tableHeader", text("H"))), row({"type": "tableCell", "content": [para(text("a")), para(text("b"))]})],
    }
    description = doc(underlined, para(text("plain")), two_paragraphs)
    markdown, originals = jb.to_markdown(description)
    assert markdown == "<!-- adf:0 -->\n\nplain\n\n<!-- adf:1 -->" and originals == [underlined, two_paragraphs]
    result = edited(description, "plain", "other")
    assert result == doc(underlined, para(text("other")), two_paragraphs)
    assert result["content"][0] is not underlined


def test_a_paragraph_that_ends_in_a_hard_break_is_a_block_marker():
    broken = para(text("a"), {"type": "hardBreak"})
    description = doc(para(text("plain")), broken)
    markdown, originals = jb.to_markdown(description)
    assert markdown == "plain\n\n<!-- adf:0 -->" and originals == [broken]
    assert edited(description, "plain", "other") == doc(para(text("other")), broken)


def test_a_table_that_does_not_read_back_as_itself_is_a_block_marker():
    piped = {"type": "table", "content": [row(cell("tableHeader", text("H"))), row(cell("tableCell", text("a|b", "code")))]}
    description = doc(piped, para(text("plain")))
    assert jb.to_markdown(description)[0] == "<!-- adf:0 -->\n\nplain"
    assert edited(description, "plain", "other") == doc(piped, para(text("other")))


def test_a_list_whose_code_block_loses_its_tabs_is_a_block_marker():
    code = {"type": "codeBlock", "content": [text("\tx")]}
    bullet = {"type": "bulletList", "content": [item(code)]}
    description = doc(bullet, para(text("plain")))
    assert jb.to_markdown(description) == ("<!-- adf:0 -->\n\nplain", [bullet])
    assert edited(description, "plain", "other") == doc(bullet, para(text("other")))


def test_blocks_that_lose_an_attribute_in_the_round_trip_are_kept_by_an_edit_elsewhere():
    headerless = {"type": "table", "content": [row(cell("tableCell", text("a"))), row(cell("tableCell", text("b")))]}
    titled = para(text("x", {"type": "link", "attrs": {"href": "https://e.com", "title": "tip"}}))
    description = doc(headerless, titled, para(text("plain")))
    result = edited(description, "plain", "other")
    assert result == doc(headerless, titled, para(text("other")))


def formatted_blocks():
    """Blocks with an attribute or a mark that Markdown cannot hold, by name."""
    wide_table = {
        "type": "table",
        "attrs": {"layout": "wide", "isNumberColumnEnabled": True, "localId": "t"},
        "content": [
            row(
                {"type": "tableHeader", "attrs": {"background": "#ffebe6", "colwidth": [120]}, "content": [para(text("H"))]},
                cell("tableHeader", text("I")),
            ),
            row(cell("tableCell", text("a")), cell("tableCell", text("b"))),
        ],
    }
    coloured_cell = {
        "type": "table",
        "content": [
            row(cell("tableHeader", text("H"))),
            row({"type": "tableCell", "attrs": {"background": "#fff"}, "content": [para(text("a"))]}),
        ],
    }
    centred = {
        "type": "heading",
        "attrs": {"level": 2},
        "content": [text("Title")],
        "marks": [{"type": "alignment", "attrs": {"align": "center"}}],
    }
    indented = {"type": "paragraph", "content": [text("indented")], "marks": [{"type": "indentation", "attrs": {"level": 1}}]}
    titled = para(text("x", {"type": "link", "attrs": {"href": "https://e.com", "title": "tip"}}))
    odd_heading = {"type": "heading", "attrs": {"level": 1, "other": "x"}, "content": [text("Title")]}
    odd_paragraph = {"type": "paragraph", "attrs": {"other": 1}, "content": [text("p")]}
    odd_list = {"type": "bulletList", "attrs": {"other": 1}, "content": [item(para(text("a")))]}
    odd_rule = {"type": "rule", "attrs": {"other": 1}}
    odd_code = {"type": "codeBlock", "attrs": {"language": "go", "other": 1}, "content": [text("x")]}
    marked_item = {
        "type": "bulletList",
        "content": [item({"type": "paragraph", "content": [text("a")], "marks": [{"type": "indentation"}]})],
    }
    marked_quote = {"type": "blockquote", "content": [para(text("a"))], "marks": [{"type": "breakout"}]}
    marked_cell = {
        "type": "table",
        "content": [row({"type": "tableHeader", "attrs": {}, "content": [{**para(text("H")), "marks": [{"type": "alignment"}]}]})],
    }
    titled_in_cell = {
        "type": "table",
        "content": [row(cell("tableHeader", text("H", {"type": "link", "attrs": {"href": "https://e.com", "title": "t"}})))],
    }
    return {
        "wide table": wide_table,
        "coloured cell": coloured_cell,
        "centred heading": centred,
        "indented paragraph": indented,
        "link title": titled,
        "heading attribute": odd_heading,
        "paragraph attribute": odd_paragraph,
        "list attribute": odd_list,
        "rule attribute": odd_rule,
        "code attribute": odd_code,
        "marked list item": marked_item,
        "marked quote": marked_quote,
        "marked cell paragraph": marked_cell,
        "link title in a cell": titled_in_cell,
    }


def test_a_block_with_formatting_that_markdown_cannot_hold_is_one_marker_that_an_edit_elsewhere_keeps():
    for name, block in formatted_blocks().items():
        description = doc(block, para(text("plain")))
        markdown, originals = jb.to_markdown(description)
        assert markdown == "<!-- adf:0 -->\n\nplain" and originals == [block], name
        assert edited(description, "plain", "other") == doc(block, para(text("other"))), name
        assert jb.from_markdown(markdown, originals, description) == description, name


def test_a_block_that_has_only_what_markdown_holds_stays_editable():
    heading_with_id = {"type": "heading", "attrs": {"level": 2, "localId": "h"}, "content": [text("Title")]}
    paragraph_with_id = {"type": "paragraph", "attrs": {"localId": "p"}, "content": [text("p")]}
    plain_table = {
        "type": "table",
        "attrs": {"localId": "t"},
        "content": [
            row(
                {"type": "tableHeader", "attrs": {"colspan": 1, "rowspan": 1, "localId": "c"}, "content": [para(text("H"))]},
                cell("tableHeader", text("I")),
            ),
            row(cell("tableCell", text("a")), cell("tableCell", text("b"))),
        ],
    }
    code = {"type": "codeBlock", "attrs": {"language": "go", "localId": "c"}, "content": [text("x")]}
    ordered = {"type": "orderedList", "attrs": {"order": 3, "localId": "o"}, "content": [item(para(text("a")))]}
    titled_ok = para(text("x", {"type": "link", "attrs": {"href": "https://e.com"}}))
    for block in (heading_with_id, paragraph_with_id, plain_table, code, ordered, titled_ok, heading(1, text("h")), {"type": "rule"}):
        description = doc(block, para(text("plain")))
        markdown, originals = jb.to_markdown(description)
        assert "adf:" not in markdown and originals == [], block
        assert jb.from_markdown(markdown, originals, description) == description, block
    description = doc(plain_table, para(text("plain")))
    result = edited(description, "| a | b |", "| a | c |")
    assert result["content"][0]["content"][1]["content"][1]["content"][0]["content"][0]["text"] == "c"


def default_table(**attrs):
    return {
        "type": "table",
        "attrs": attrs,
        "content": [
            row(cell("tableHeader", text("H")), cell("tableHeader", text("I"))),
            row(cell("tableCell", text("a")), cell("tableCell", text("b"))),
        ],
    }


def test_attributes_that_hold_their_default_value_do_not_make_a_block_a_marker():
    defaults = default_table(layout="default", isNumberColumnEnabled=False, localId="t")
    description = doc(defaults, para(text("plain")))
    markdown, originals = jb.to_markdown(description)
    assert markdown == "| H | I |\n| --- | --- |\n| a | b |\n\nplain" and originals == []
    assert jb.from_markdown(markdown, originals, description) == description
    result = edited(description, "| a | b |", "| a | c |")
    assert result["content"][0]["content"][1]["content"][1]["content"][0]["content"][0]["text"] == "c"
    unwrapped = {"type": "codeBlock", "attrs": {"language": "go", "wrap": False}, "content": [text("x")]}
    description = doc(unwrapped, para(text("plain")))
    assert jb.to_markdown(description) == ("```go\nx\n```\n\nplain", [])
    assert edited(description, "x", "y")["content"][0] == {"type": "codeBlock", "attrs": {"language": "go"}, "content": [text("y")]}
    spans_one = {"type": "tableHeader", "attrs": {"colspan": 1, "rowspan": 1}, "content": [para(text("a"))]}
    assert "adf:" not in jb.to_markdown(doc({"type": "table", "content": [row(spans_one)]}))[0]


def test_an_attribute_with_another_value_than_its_default_makes_the_block_a_marker():
    wrapped = {"type": "codeBlock", "attrs": {"wrap": True}, "content": [text("x")]}
    spanning = {"type": "table", "content": [row({"type": "tableCell", "attrs": {"colspan": 2}, "content": [para(text("a"))]})]}
    blocks = [
        default_table(layout="wide"),
        default_table(layout="full-width"),
        default_table(isNumberColumnEnabled=True),
        default_table(isNumberColumnEnabled=1),
        default_table(layout="default", displayMode="fixed"),
        wrapped,
        spanning,
    ]
    for block in blocks:
        description = doc(block, para(text("plain")))
        assert jb.to_markdown(description) == ("<!-- adf:0 -->\n\nplain", [block]), block
        assert edited(description, "plain", "other") == doc(block, para(text("other"))), block


def test_only_a_table_with_a_header_row_and_body_rows_is_editable():
    headerless = {
        "type": "table",
        "content": [
            row(cell("tableCell", text("a")), cell("tableCell", text("b"))),
            row(cell("tableCell", text("c")), cell("tableCell", text("d"))),
        ],
    }
    header_column = {
        "type": "table",
        "content": [
            row(cell("tableHeader", text("H")), cell("tableCell", text("I"))),
            row(cell("tableHeader", text("a")), cell("tableCell", text("b"))),
        ],
    }
    header_in_body = {"type": "table", "content": [row(cell("tableHeader", text("H"))), row(cell("tableHeader", text("a")))]}
    for block in (headerless, header_column, header_in_body):
        description = doc(block, para(text("plain")))
        assert jb.to_markdown(description) == ("<!-- adf:0 -->\n\nplain", [block]), block
        assert edited(description, "plain", "other") == doc(block, para(text("other"))), block
    normal = default_table()
    header_only = {"type": "table", "content": [row(cell("tableHeader", text("H")))]}
    for block in ({"type": "table", "content": normal["content"]}, header_only):
        assert "adf:" not in jb.to_markdown(doc(block))[0]
        assert_round_trips(doc(block))
    description = doc(normal)
    result = edited(description, "| a | b |", "| a | c |")
    assert [kind["type"] for kind in result["content"][0]["content"][0]["content"]] == ["tableHeader", "tableHeader"]
    assert [kind["type"] for kind in result["content"][0]["content"][1]["content"]] == ["tableCell", "tableCell"]


def test_a_hard_break_with_the_text_constant_of_the_schema_keeps_a_paragraph_editable():
    broken = para(text("one"), {"type": "hardBreak", "attrs": {"text": "\n"}}, text("two"))
    description = doc(broken, para(text("plain")))
    markdown, originals = jb.to_markdown(description)
    assert markdown == "one\\\ntwo\n\nplain" and originals == []
    assert jb.from_markdown(markdown, originals, description) == description
    assert edited(description, "one", "uno")["content"][0] == para(text("uno"), {"type": "hardBreak"}, text("two"))
    other = para(text("one"), {"type": "hardBreak", "attrs": {"text": "x"}}, text("two"))
    assert jb.to_markdown(doc(other))[0] == "<!-- adf:0 -->"


def test_a_list_item_that_holds_only_a_marked_empty_paragraph_is_a_marker_and_a_plain_empty_item_is_not():
    marked = {
        "type": "bulletList",
        "content": [item({"type": "paragraph", "marks": [{"type": "alignment", "attrs": {"align": "center"}}]})],
    }
    description = doc(marked, para(text("plain")))
    assert jb.to_markdown(description) == ("<!-- adf:0 -->\n\nplain", [marked])
    assert edited(description, "plain", "other") == doc(marked, para(text("other")))
    empty = {"type": "bulletList", "content": [item({"type": "paragraph"})]}
    assert jb.to_markdown(doc(empty, para(text("plain"))))[0] == "-\n\nplain"


def test_a_marker_for_a_formatted_block_survives_an_edit_of_the_block_next_to_it():
    formatted = formatted_blocks()
    description = doc(para(text("first")), formatted["centred heading"], formatted["wide table"], para(text("last")))
    result = edited(description, "first", "changed")
    assert result == doc(para(text("changed")), formatted["centred heading"], formatted["wide table"], para(text("last")))


def test_blocks_are_aligned_by_their_text_when_a_block_is_added_removed_or_moved():
    first = {"type": "paragraph", "attrs": {"localId": "a"}, "content": [text("first")]}
    second = {"type": "paragraph", "attrs": {"localId": "b"}, "content": [text("second")]}
    panel = {"type": "panel", "attrs": {"localId": "p"}, "content": [para(text("note"))]}
    description = doc(first, panel, second)
    assert edited(description, "first", "first\n\nnew") == doc(first, para(text("new")), panel, second)
    assert edited(description, "first\n\n", "") == doc(panel, second)


def empty_item_lists():
    """Lists with an empty item at the start, in the middle, at the end, nested and alone."""
    blank = lambda: item({"type": "paragraph"})  # noqa: E731
    bullets = lambda *items: {"type": "bulletList", "content": list(items)}  # noqa: E731
    ordered = lambda order, *items: {"type": "orderedList", "attrs": {"order": order}, "content": list(items)}  # noqa: E731
    return {
        "bullet, first": bullets(blank(), item(para(text("a")))),
        "bullet, middle": bullets(item(para(text("a"))), blank(), item(para(text("b")))),
        "bullet, last": bullets(item(para(text("a"))), blank()),
        "bullet, alone": bullets(blank()),
        "bullet, two empty": bullets(blank(), blank()),
        "bullet, nested empty": bullets(item(para(text("a")), bullets(blank()))),
        "bullet, nested empty first": bullets(item(para(text("a")), bullets(blank(), item(para(text("b")))))),
        "bullet, empty with nested list": bullets(item(bullets(item(para(text("b"))))), blank()),
        "ordered, first": ordered(1, blank(), item(para(text("a")))),
        "ordered, middle": ordered(3, item(para(text("a"))), blank(), item(para(text("b")))),
        "ordered, last": ordered(1, item(para(text("a"))), blank()),
        "ordered, nested empty": ordered(1, item(para(text("a")), ordered(1, blank()))),
        "ordered in bullet": bullets(item(para(text("a")), ordered(1, blank(), item(para(text("b")))))),
    }


def test_a_list_with_an_empty_item_is_shown_as_text_and_reads_back_as_itself():
    for name, node in empty_item_lists().items():
        description = doc(node)
        markdown, originals = jb.to_markdown(description)
        assert originals == [] and markdown, name
        assert jb.from_markdown(markdown, originals, description) == description, name
        assert jb.from_markdown(markdown, originals) == description, name
    assert jb.to_markdown(doc(empty_item_lists()["bullet, middle"]))[0] == "- a\n-\n- b"
    assert jb.to_markdown(doc(empty_item_lists()["ordered, last"]))[0] == "1. a\n2."


def test_a_list_with_an_empty_item_survives_an_edit_elsewhere_and_keeps_its_empty_items_when_edited():
    for name, node in empty_item_lists().items():
        assert edited(doc(node, para(text("plain"))), "plain", "other") == doc(node, para(text("other"))), name
    middle = doc(empty_item_lists()["bullet, middle"])
    blank = item({"type": "paragraph"})
    assert edited(middle, "a", "c") == doc({"type": "bulletList", "content": [item(para(text("c"))), blank, item(para(text("b")))]})
    last = doc(empty_item_lists()["ordered, last"])
    assert edited(last, "a", "c") == doc({"type": "orderedList", "attrs": {"order": 1}, "content": [item(para(text("c"))), blank]})


def test_an_empty_paragraph_in_a_quote_or_a_table_cell_or_next_to_other_blocks_stays_a_marker():
    empty = {"type": "paragraph"}
    quote = {"type": "blockquote", "content": [empty]}
    emptied = {"type": "table", "content": [row({"type": "tableHeader", "attrs": {}, "content": [empty]})]}
    mixed = {"type": "bulletList", "content": [item(empty, {"type": "bulletList", "content": [item(para(text("b")))]})]}
    for node in (quote, mixed):
        assert jb.to_markdown(doc(node)) == ("<!-- adf:0 -->", [node])
    assert jb.to_markdown(doc(emptied))[0] == "|  |\n| --- |"


def lists_in_a_row():
    def bullets(identity, value):
        return {"type": "bulletList", "attrs": {"localId": identity}, "content": [item(para(text(value)))]}

    def ordered(identity, order, value):
        return {"type": "orderedList", "attrs": {"localId": identity, "order": order}, "content": [item(para(text(value)))]}

    return bullets, ordered


def test_two_lists_of_one_kind_with_an_empty_paragraph_between_them_stay_two_lists():
    bullets, ordered = lists_in_a_row()
    empty = {"type": "paragraph"}
    tail = para(text("tail"))
    for first, second in ((bullets("A", "a"), bullets("B", "b")), (ordered("A", 1, "a"), ordered("B", 3, "b"))):
        for between in ([empty], [], [empty, {"type": "paragraph", "content": []}]):
            description = doc(first, *between, second, tail)
            markdown, originals = jb.to_markdown(description)
            assert markdown.endswith("<!-- adf:0 -->\n\ntail") and originals == [second]
            assert jb.from_markdown(markdown, originals, description) == description
            assert edited(description, "tail", "other") == doc(first, second, para(text("other")))
            result = jb.from_markdown(markdown.replace("a", "z", 1), originals, description)
            assert result["content"][1:] == [second, tail], between
            assert result["content"][0]["content"] == [item(para(text("z")))]


def test_three_lists_in_a_row_and_lists_of_different_kinds():
    bullets, ordered = lists_in_a_row()
    empty = {"type": "paragraph"}
    first, second, third = bullets("A", "a"), bullets("B", "b"), bullets("C", "c")
    description = doc(first, empty, second, empty, third, para(text("tail")))
    markdown, originals = jb.to_markdown(description)
    assert markdown == "- a\n\n<!-- adf:0 -->\n\n- c\n\ntail" and originals == [second]
    assert jb.from_markdown(markdown, originals, description) == description
    assert edited(description, "tail", "other")["content"][:3] == [first, second, third]
    mixed = doc(bullets("A", "a"), empty, ordered("B", 1, "b"), empty, bullets("C", "c"))
    markdown, originals = jb.to_markdown(mixed)
    assert markdown == "- a\n\n1. b\n\n- c" and originals == []
    assert jb.from_markdown(markdown, originals, mixed) == mixed
    assert edited(mixed, "1. b", "1. x")["content"][0] == mixed["content"][0]


def padded_blocks():
    """Blocks whose text starts or ends with whitespace that Markdown does not keep."""
    card = {"type": "inlineCard", "attrs": {"url": "https://example.atlassian.net/browse/FLEX-1"}}
    return {
        "trailing space": para(text("text ")),
        "two trailing spaces": para(text("text  ")),
        "trailing no-break space": para(text("text\xa0")),
        "trailing tab": para(text("text\t")),
        "leading space": para(text(" text")),
        "leading tab": para(text("\ttext")),
        "list item": {"type": "bulletList", "content": [item(para(text("x "))), item(para(text("y "), {"type": "hardBreak"}, text("z ")))]},
        "after a card": para(text("text"), card, text(" ")),
        "in bold": para(text("x ", "strong")),
        "in bold, then text": para(text("x ", "strong"), text("y ")),
        "heading": {"type": "heading", "attrs": {"level": 2}, "content": [text("h ")]},
        "table cell": {"type": "table", "content": [row(cell("tableHeader", text("h "))), row(cell("tableCell", text(" c")))]},
    }


def test_whitespace_at_the_ends_of_a_text_does_not_make_the_block_a_marker():
    for name, node in padded_blocks().items():
        description = doc(node)
        markdown, originals = jb.to_markdown(description)
        assert originals == [], name
        assert markdown == markdown.strip(" ") and markdown, name
        assert jb.from_markdown(markdown, originals, description) == description, name


def test_blocks_with_whitespace_at_the_ends_survive_an_edit_elsewhere_and_lose_it_when_edited():
    for name, node in padded_blocks().items():
        description = doc(node, para(text("plain")))
        assert edited(description, "plain", "other") == doc(node, para(text("other"))), name
    assert edited(doc(para(text("text "))), "text", "new") == doc(para(text("new")))
    assert edited(doc(para(text(" x", "strong"), text("y "))), "y", "z") == doc(para(text("x", "strong"), text("z")))


def two_panels():
    panel_a = {"type": "panel", "attrs": {"panelType": "info", "localId": "a"}, "content": [para(text("A"))]}
    panel_b = {"type": "panel", "attrs": {"panelType": "note", "localId": "b"}, "content": [para(text("B"))]}
    return panel_a, panel_b


def two_mentions():
    mention_a = {"type": "mention", "attrs": {"id": "1", "text": "@Ann"}}
    mention_b = {"type": "mention", "attrs": {"id": "2", "text": "@Bob"}}
    return para(text("hi "), mention_a), para(text("hi "), mention_b)


def test_deleting_the_first_of_two_markers_removes_that_block_and_keeps_the_other():
    for first, second in (two_panels(), two_mentions()):
        description = doc(first, second)
        markdown, originals = jb.to_markdown(description)
        assert markdown.count("<!-- adf:") == 2
        kept = markdown.split("\n\n")[1]
        assert jb.from_markdown(kept, originals, description) == doc(second)
        kept = markdown.split("\n\n")[0]
        assert jb.from_markdown(kept, originals, description) == doc(first)


def test_swapping_two_markers_swaps_the_blocks():
    for first, second in (two_panels(), two_mentions()):
        description = doc(first, second)
        markdown, originals = jb.to_markdown(description)
        top, bottom = markdown.split("\n\n")
        assert jb.from_markdown(f"{bottom}\n\n{top}", originals, description) == doc(second, first)
        assert jb.from_markdown(f"{top}\n\n{bottom}", originals, description) == description


def test_plain_text_typed_where_a_block_marker_was_is_a_new_paragraph():
    underlined = {"type": "paragraph", "attrs": {"localId": "u"}, "content": [text("under", {"type": "underline"})]}
    description = doc(underlined, para(text("after")))
    assert jb.to_markdown(description)[0] == "<!-- adf:0 -->\n\nafter"
    assert jb.from_markdown("under\n\nafter", [underlined], description) == doc(para(text("under")), para(text("after")))
    broken = {"type": "paragraph", "attrs": {"localId": "s"}, "content": [text("a"), {"type": "hardBreak"}]}
    description = doc(broken, para(text("after")))
    assert jb.to_markdown(description)[0] == "<!-- adf:0 -->\n\nafter"
    assert jb.from_markdown("a\n\nafter", [broken], description) == doc(para(text("a")), para(text("after")))


def test_an_unedited_document_with_several_different_markers_comes_back_equal():
    panel_a, panel_b = two_panels()
    with_a, with_b = two_mentions()
    underlined = para(text("under", {"type": "underline"}))
    description = doc(panel_a, with_a, panel_b, para(text("x")), with_b, underlined, panel_a)
    markdown, originals = jb.to_markdown(description)
    assert jb.from_markdown(markdown, originals, description) == description


def test_removing_one_marker_and_editing_another_block_in_one_save():
    panel_a, panel_b = two_panels()
    keep = {"type": "paragraph", "attrs": {"localId": "k"}, "content": [text("x")]}
    description = doc(panel_a, keep, panel_b, para(text("y")))
    markdown, originals = jb.to_markdown(description)
    assert markdown == "<!-- adf:0 -->\n\nx\n\n<!-- adf:1 -->\n\ny"
    assert jb.from_markdown("x\n\n<!-- adf:1 -->\n\nz", originals, description) == doc(keep, panel_b, para(text("z")))


def test_attributes_and_text_that_are_missing_or_not_numbers_do_not_raise():
    broken = [
        {"type": "heading", "attrs": {"level": None}, "content": [text("h")]},
        {"type": "heading", "attrs": {"level": "x"}, "content": [text("h")]},
        {"type": "heading", "attrs": {"level": 99}, "content": [text("h")]},
        {"type": "heading", "content": [text("h")]},
        {"type": "orderedList", "attrs": {"order": None}, "content": [item(para(text("a")))]},
        {"type": "orderedList", "attrs": {"order": "x"}, "content": [item(para(text("a")))]},
        para(text("a"), {"type": "text"}, text("b")),
        para({"type": "text", "text": None}, text("b")),
        {"type": "codeBlock", "content": [{"type": "text"}, text("x")]},
    ]
    for node in broken:
        description = doc(node, para(text("plain")))
        markdown, originals = jb.to_markdown(description)
        assert jb.from_markdown(markdown, originals, description) == description, node
        assert edited(description, "plain", "other") == doc(node, para(text("other"))), node
    assert jb.to_markdown(doc({"type": "heading", "attrs": {"level": None}, "content": [text("h")]}))[0] == "# h"
    assert jb.to_markdown(doc({"type": "orderedList", "attrs": {"order": None}, "content": [item(para(text("a")))]}))[0] == "1. a"


def test_a_block_that_a_list_item_or_a_quote_cannot_hold_cannot_be_put_in_one():
    panel = {"type": "panel", "content": [para(text("note"))]}
    image = {"type": "mediaSingle", "content": [{"type": "media", "attrs": {"id": "x", "type": "file"}}]}
    mention = {"type": "mention", "attrs": {"id": "1"}}
    for markdown in ("- <!-- adf:0 -->", "> <!-- adf:0 -->", "- - <!-- adf:0 -->", "1. a\n\n   <!-- adf:0 -->", "> - <!-- adf:0 -->"):
        for original in (panel, {"type": "rule"}, {"type": "heading", "attrs": {"level": 1}}):
            try:
                jb.from_markdown(markdown, [original])
            except ValueError as error:
                assert str(error) == "marker 0 cannot be inside a list or a quote", markdown
            else:
                raise AssertionError(markdown)
    assert jb.from_markdown("- <!-- adf:0 -->", [image]) == doc({"type": "bulletList", "content": [item(image)]})
    assert jb.from_markdown("> <!-- adf:0 -->", [image]) == doc({"type": "blockquote", "content": [image]})
    underlined = para(text("u", {"type": "underline"}))
    assert jb.from_markdown("- <!-- adf:0 -->", [underlined]) == doc({"type": "bulletList", "content": [item(underlined)]})
    assert jb.from_markdown("- x <!-- adf:0 -->", [mention]) == doc({"type": "bulletList", "content": [item(para(text("x "), mention))]})
    assert jb.from_markdown("<!-- adf:0 -->", [panel]) == doc(panel)


def test_a_heading_a_rule_a_table_or_a_quote_typed_inside_a_list_item_or_a_quote_raises_value_error():
    table = "| a | b |\n| - | - |\n| 1 | 2 |"
    inside_item = "\n".join(("- " if number == 0 else "  ") + line for number, line in enumerate(table.split("\n")))
    inside_quote = "\n".join("> " + line for line in table.split("\n"))
    cases = {
        "> # Note": "a heading cannot be inside a list or a quote",
        "- # Head": "a heading cannot be inside a list or a quote",
        "1. # Head": "a heading cannot be inside a list or a quote",
        "- a\n  # Head": "a heading cannot be inside a list or a quote",
        "> a\n> # Note": "a heading cannot be inside a list or a quote",
        "> ---": "a rule cannot be inside a list or a quote",
        "1. ***": "a rule cannot be inside a list or a quote",
        "- a\n\n  ---": "a rule cannot be inside a list or a quote",
        inside_item: "a table cannot be inside a list or a quote",
        inside_quote: "a table cannot be inside a list or a quote",
        "> > a": "a quote cannot be inside a list or a quote",
        "- > a": "a quote cannot be inside a list or a quote",
        "> - > a": "a quote cannot be inside a list or a quote",
    }
    for markdown, message in cases.items():
        try:
            jb.from_markdown(markdown, [])
        except ValueError as error:
            assert str(error) == message, (markdown, str(error))
        else:
            raise AssertionError(markdown)


def test_what_a_list_item_or_a_quote_can_hold_is_still_read_and_the_top_level_is_unchanged():
    bullet = lambda *blocks: {"type": "bulletList", "content": [item(*blocks)]}  # noqa: E731
    code = {"type": "codeBlock", "content": [text("x")]}
    assert jb.from_markdown("- a\n  - b\n\n  ```\n  x\n  ```", []) == doc(bullet(para(text("a")), bullet(para(text("b"))), code))
    assert jb.from_markdown("- ```\n  x\n  ```", []) == doc(bullet(code))
    assert jb.from_markdown("- - a", []) == doc(bullet(bullet(para(text("a")))))
    assert jb.from_markdown("> a\n>\n> - b\n>\n> ```\n> x\n> ```", []) == doc(
        {"type": "blockquote", "content": [para(text("a")), bullet(para(text("b"))), code]}
    )
    assert jb.from_markdown("# H\n\n---\n\n| a |\n| - |\n| 1 |\n\n> q", [])["content"][0:2] == [heading(1, text("H")), {"type": "rule"}]
    assert jb.from_markdown("- a\n\n# H", []) == doc(bullet(para(text("a"))), heading(1, text("H")))
    assert jb.from_markdown("> a\n\n---", []) == doc({"type": "blockquote", "content": [para(text("a"))]}, {"type": "rule"})


def test_a_quote_in_a_quote_or_an_item_and_a_heading_in_a_quote_are_markers_that_survive_an_edit():
    quote_in_quote = {"type": "blockquote", "content": [{"type": "blockquote", "content": [para(text("deep"))]}]}
    quote_in_item = {"type": "bulletList", "content": [item(para(text("a")), {"type": "blockquote", "content": [para(text("q"))]})]}
    heading_in_quote = {"type": "blockquote", "content": [heading(1, text("h"))]}
    rule_in_item = {"type": "bulletList", "content": [item(para(text("a")), {"type": "rule"})]}
    for block in (quote_in_quote, quote_in_item, heading_in_quote, rule_in_item):
        description = doc(block, para(text("plain")))
        assert jb.to_markdown(description) == ("<!-- adf:0 -->\n\nplain", [block]), block
        assert edited(description, "plain", "other") == doc(block, para(text("other"))), block


def test_the_markdown_of_random_documents_never_has_a_block_in_an_item_or_a_quote_that_the_parser_refuses():
    import random

    generator = random.Random(7)
    leaves = [
        lambda: para(text("t")),
        lambda: heading(2, text("h")),
        lambda: {"type": "rule"},
        lambda: {"type": "codeBlock", "content": [text("c")]},
        lambda: {"type": "table", "content": [row(cell("tableHeader", text("a"))), row(cell("tableCell", text("b")))]},
        lambda: {"type": "panel", "content": [para(text("p"))]},
    ]

    def branch(depth):
        kind = generator.choice(("leaf", "leaf", "bullet", "ordered", "quote"))
        if kind == "leaf" or depth > 3:
            return generator.choice(leaves)()
        children = [branch(depth + 1) for _ in range(generator.randint(1, 3))]
        if kind == "quote":
            return {"type": "blockquote", "content": children}
        listing = "bulletList" if kind == "bullet" else "orderedList"
        node = {"type": listing, "content": [item(*children)]}
        if kind == "ordered":
            node["attrs"] = {"order": 1}
        return node

    for _ in range(400):
        description = doc(*[branch(0) for _ in range(generator.randint(1, 3))])
        markdown, originals = jb.to_markdown(description)
        assert jb.from_markdown(markdown, originals, description) == description
        jb.from_markdown(markdown, originals)


def test_at_the_top_level_only_one_and_the_bullets_end_a_paragraph_but_inside_an_item_any_marker_does():
    assert jb.from_markdown("shipped in\n2019.", []) == doc(para(text("shipped in\n2019.")))
    assert jb.from_markdown("shipped in\n2019) done", []) == doc(para(text("shipped in\n2019) done")))
    assert jb.from_markdown("shipped in\n2.", []) == doc(para(text("shipped in\n2.")))
    assert jb.from_markdown("intro\n1. a", []) == doc(
        para(text("intro")), {"type": "orderedList", "attrs": {"order": 1}, "content": [item(para(text("a")))]}
    )
    assert jb.from_markdown("intro\n1.", []) == doc(
        para(text("intro")), {"type": "orderedList", "attrs": {"order": 1}, "content": [item({"type": "paragraph"})]}
    )
    bullet = lambda *items: {"type": "bulletList", "content": list(items)}  # noqa: E731
    assert jb.from_markdown("intro\n-", []) == doc(para(text("intro")), bullet(item({"type": "paragraph"})))
    assert jb.from_markdown("intro\n- a", []) == doc(para(text("intro")), bullet(item(para(text("a")))))
    assert jb.from_markdown("intro\n*", []) == doc(para(text("intro")), bullet(item({"type": "paragraph"})))
    nested = jb.from_markdown("- a\n  2019.", [])
    assert nested == doc(
        bullet(item(para(text("a")), {"type": "orderedList", "attrs": {"order": 2019}, "content": [item({"type": "paragraph"})]}))
    )


def test_deleting_all_text_gives_none():
    description = doc(para(text("a")), {"type": "panel", "content": []})
    assert jb.from_markdown("", [], description) is None
    assert jb.from_markdown("  \n\n", [], description) is None
    assert jb.from_markdown("a", [], None) == doc(para(text("a")))


if __name__ == "__main__":
    run(globals())
