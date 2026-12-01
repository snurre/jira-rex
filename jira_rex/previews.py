"""The lines of the hover previews of tickets, Confluence pages and pull requests, wrapped to a width. The data is in
`previewdata`."""

from typing import Any

from . import adf, conf, images, measure, previewdata, term, textlayout

Rows = list["adf.Span | adf.Line"]


def loading_rows(note: str, width: int) -> Rows:
    """The rows of a preview that has nothing to show yet: `note`, such as the throbber, in the middle of three rows."""
    return [[], [(" " * max((width - measure.text_width(note)) // 2, 0), ""), (note, "dim")], []]


def text_rows(blocks: list["adf.Block"], width: int) -> list[str]:
    """The non-blank lines of `blocks` wrapped to `width`."""
    return [adf.plain(line) for line in textlayout.layout(blocks, width) if adf.plain(line).strip()]


def with_excerpt(rows: Rows, text: list[str], most: int) -> Rows:
    """`rows`, then a blank line and the first `most` lines of `text`, then "…" when there are more."""
    if text:
        rows += [("", ""), *[(line, "") for line in text[:most]]]
        if len(text) > most:
            rows.append(("…", "dim"))
    return rows


def page_preview_lines(page: dict[str, Any] | None, width: int, note: str = "") -> Rows:
    """The lines of a Confluence page's hover preview: the title, the space and the last update, and the start of the
    page. With no page, `note` alone, such as the throbber."""
    preview = previewdata.page_preview(page)
    if not preview:
        return loading_rows(note, width)
    rows: Rows = [(preview.facts, "dim"), *[(line, "bold") for line in measure.wrap_text(preview.title, width)[:2]]]
    return with_excerpt(rows, text_rows(preview.body, width), 5)


def wrap_text_lines(text: str, width: int) -> list[str]:
    """Text with line breaks wrapped into lines no wider than `width`, without the Markdown heading marks."""
    return [line for part in text.replace("\r", "").split("\n") for line in measure.wrap_text(part.lstrip("# "), width) or [""]]


def pull_preview_lines(pull: dict[str, Any] | None, width: int, note: str = "") -> Rows:
    """The lines of a GitHub pull request's hover preview: its name, state, review and checks, the title, who opened it,
    when it changed and how big it is, its branches, and the start of its description. With no pull request, `note`
    alone, such as the throbber."""
    preview = previewdata.pull_preview(pull)
    if not preview:
        return loading_rows(note, width)
    state, color = preview.state
    facts = [(preview.name, "dim")] + ([(" ", ""), adf.lozenge(state, color)] if state else [])
    health: adf.Line = []  # red when something is wrong, green when all is well
    for part, part_color in preview.health:
        health += ([("  ·  ", "dim")] if health else []) + [(part, part_color)]
    rows: Rows = [facts, *([health] if health else []), *[(line, "bold") for line in measure.wrap_text(preview.title, width)[:2]]]
    rows.append((preview.about, "dim"))
    if preview.branches:
        rows.append((measure.clip(preview.branches, width), "code"))
    return with_excerpt(rows, [line for line in wrap_text_lines(preview.body, width) if line.strip()], 4)


def agent_rows(agent: conf.AgentInfo, width: int) -> Rows:
    """The lines about a ticket's agent session: the program and its state, the Rex session, the terminal's title and
    what the program says it is doing (at most two lines)."""
    rows: Rows = [(measure.clip(f"Agent    {' · '.join(x for x in (agent['app'], agent['state']) if x)}", width), "dim")]
    for name, text in (("Session", agent["session"]), ("Title", agent["title"])):
        if text:
            rows.append((measure.clip(f"{name:<9}{text}", width), "dim"))
    return [*rows, *[(line, "") for line in measure.wrap_text(agent["msg"], width)[:2]]]


def preview_lines(card: conf.Card | None, width: int, note: str = "", agent: conf.AgentInfo | None = None) -> Rows:
    """The lines of a ticket's hover preview as (text, style): the key, type, status and priority, up to three lines of
    the summary and the assignee, then the agent session when the ticket has one (`agent`). With no card, the key's line
    is `note` alone, such as the throbber."""
    preview = previewdata.card_preview(card)
    if not preview:
        return loading_rows(note, width)
    gap = images.avatar_gap(preview.assignee_id) if preview.assignee_id else []
    who: Rows = [[*gap, (preview.assignee, "dim")]] if gap else [(preview.assignee, "dim")]
    if conf.HIDE_UNASSIGNED and not (card or {}).get("assignee"):
        who = []
    facts = term.key_line(preview.key, preview.type, preview.status, preview.priority, preview.flagged, brief=True)
    return [
        facts,
        *[(line, "bold") for line in summary_rows(preview.summary, width)],
        *who,
        *([("", ""), *agent_rows(agent, width)] if agent else []),
    ]


def summary_rows(summary: str, width: int) -> list[str]:
    """The summary wrapped to `width`, cut to three lines with "…" at the end of the third."""
    rows = measure.wrap_text(summary, width)
    return [*rows[:2], measure.clip(rows[2], width - 1) + "…"] if len(rows) > 3 else rows


def board_preview_lines(card: conf.Card, issue: dict[str, Any] | None, width: int, agent: conf.AgentInfo | None = None) -> Rows:
    """The lines of a card's hover preview on the board: the preview_lines, the labels and parent, and the start of the
    description when the ticket is saved (`issue`)."""
    preview = previewdata.card_preview(card, issue)
    rows = preview_lines(card, width, agent=agent)
    if not preview:
        return rows
    if preview.labels:
        rows.append(term.label_spans(preview.labels, width))
    if preview.parent:
        rows.append((measure.clip(f"Parent  {preview.parent['key']}  {preview.parent.get('summary', '')}", width), "dim"))
    return with_excerpt(rows, text_rows(preview.description, width), 4)
