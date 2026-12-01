"""Previews of tickets, Confluence pages and GitHub pull requests."""

import curses
from typing import TYPE_CHECKING, Any

from . import adf, conf, details, jira, measure, onboarding, paint, popups, webpreviews

if TYPE_CHECKING:
    from . import workboard


def page_preview_lines(page: dict[str, Any] | None, width: int, note: str = "") -> list["adf.Span | adf.Line"]:
    """The lines of a Confluence page's hover preview: the title, the space and the last update, and the start of the
    page. With no page, `note` alone, such as the throbber."""
    if not page:
        return [(note, "dim")]
    facts = " · ".join(x for x in (page.get("space"), f"updated {page['updated']}" if page.get("updated") else "") if x)
    title = measure.wrap_text(page.get("title") or "", width)[:2]
    text = [adf.plain(line) for line in adf.adf_lines(page.get("body") or {}, width) if adf.plain(line).strip()]
    rows = [(facts, "dim"), *[(line, "bold") for line in title]]
    if text:
        rows += [("", ""), *[(line, "") for line in text[:5]]] + ([("…", "dim")] if len(text) > 5 else [])
    return rows


PULL_STATES = {"OPEN": ("open", "green"), "DRAFT": ("draft", "dim"), "MERGED": ("merged", "magenta"), "CLOSED": ("closed", "red")}


OFFERED: set[str] = set()  # the setup steps a preview has offered in this run, so a "Not now" is not asked again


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


def wrap_text_lines(text: str, width: int) -> list[str]:
    """Text with line breaks wrapped into lines no wider than `width`, without the Markdown heading marks."""
    return [line for part in text.replace("\r", "").split("\n") for line in measure.wrap_text(part.lstrip("# "), width) or [""]]


def pull_preview_lines(pull: dict[str, Any] | None, width: int, note: str = "") -> list["adf.Span | adf.Line"]:
    """The lines of a GitHub pull request's hover preview: its name, state, review and checks, the title, who opened it,
    when it changed and how big it is, its branches, and the start of its description. With no pull request, `note`
    alone, such as the throbber."""
    if not pull:
        return [(note, "dim")]
    draft = pull.get("isDraft") and pull.get("state") == "OPEN"
    state, color = PULL_STATES.get("DRAFT" if draft else pull.get("state", ""), ("", ""))
    review = (pull.get("reviewDecision") or "").replace("_", " ").lower()
    checks = checks_text(pull.get("statusCheckRollup"))
    facts = [(pull.get("name", ""), "dim")] + ([(" ", ""), adf.lozenge(state, color)] if state else [])
    health = []  # the review and the checks: red when something is wrong, green when all is well
    for part in (review, checks):
        if not part:
            continue
        bad, good = "failed" in part or part == "changes requested", part == "approved" or part.endswith("passed")
        health += ([("  ·  ", "dim")] if health else []) + [(part, "red" if bad else "green" if good else "dim")]
    who = (pull.get("author") or {}).get("login", "")
    size = f"+{pull.get('additions', 0)} −{pull.get('deletions', 0)}"
    about = " · ".join(x for x in (who, f"updated {(pull.get('updatedAt') or '')[:10]}", size) if x)
    rows = [
        facts,
        *([health] if health else []),
        *[(line, "bold") for line in measure.wrap_text(pull.get("title") or "", width)[:2]],
        (about, "dim"),
    ]
    if pull.get("headRefName"):
        rows.append((measure.clip(f"{pull['headRefName']} → {pull.get('baseRefName', '')}", width), "code"))
    text = [line for line in wrap_text_lines(pull.get("body") or "", width) if line.strip()]
    if text:
        rows += [("", ""), *[(line, "") for line in text[:4]]] + ([("…", "dim")] if len(text) > 4 else [])
    return rows


def fix_for(error: str) -> str | None:
    """The setup step (see LOGINS) that fixes a preview that failed with `error`, or None."""
    if error in (webpreviews.GH_MISSING, webpreviews.GH_LOGGED_OUT):
        return "gh"
    return "token" if jira.auth_kind(error) == "token" else None


def offer_fix(screen: curses.window, board: "workboard.Board", tickets: "details.Tickets") -> bool:
    """Asks once per run to run the setup step that fixes a failed web preview, such as installing gh for pull
    requests, and runs it on a yes. After it works, the failed previews load again. Returns whether it ran a step."""
    for error in list(tickets.preview_errors.values()):
        kind = fix_for(error)
        if not kind or kind in OFFERED:
            continue
        OFFERED.add(kind)
        if kind == "gh":
            what, action = "Pull request previews need gh", onboarding.login_entry("gh")["name"][2:]
            question = f"{what}. {'Log in now?' if error == webpreviews.GH_LOGGED_OUT else 'Install it now?'}"
        else:
            question, action = "Confluence previews need a Jira API token. Store one now?", onboarding.LOGINS["token"][0]
        paint.draw(screen, board, flush=False)
        if popups.pick(screen, question, [(action, "yes"), ("Not now", "no")]) != "yes":
            return False
        ok = onboarding.run_login(screen, kind)
        board.msg = "Done" if ok else "The step did not finish"
        if ok:
            tickets.preview_errors.clear()  # load the failed previews again, now that the step worked
        return ok
    return False


def preview_lines(card: conf.Card | None, width: int, note: str = "") -> list["adf.Span | adf.Line"]:
    """The lines of a ticket's hover preview as (text, style): the key, type, status and priority, up to three lines of
    the summary and the assignee. With no card, the key's line is `note` alone, such as the throbber."""
    if not card or "summary" not in card:
        return [(note, "dim")]
    facts = " · ".join(x for x in (card.get("type"), card.get("status"), card.get("priority")) if x)
    summary = measure.wrap_text(card["summary"], width)
    if len(summary) > 3:
        summary = [*summary[:2], measure.clip(summary[2], width - 1) + "…"]
    who = (card.get("assignee") or {}).get("displayName", "unassigned")
    return [(facts, "dim"), *[(line, "bold") for line in summary], (who, "dim")]


def board_preview_lines(card: conf.Card, issue: dict[str, Any] | None, width: int) -> list["adf.Span | adf.Line"]:
    """The lines of a card's hover preview on the board: the preview_lines, the labels and parent, and the start of the
    description when the ticket is saved (`issue`)."""
    rows = preview_lines(card, width)
    if card.get("labels"):
        rows.append([("Labels  ", "dim"), *paint.label_spans(card["labels"], width - 8)])
    parent = card.get("parent")
    if parent:
        rows.append((measure.clip(f"Parent  {parent['key']}  {parent.get('summary', '')}", width), "dim"))
    description = ((issue or {}).get("fields") or {}).get("description")
    text = [adf.plain(line) for line in adf.adf_lines(description, width) if adf.plain(line).strip()] if description else []
    if text:
        rows += [("", ""), *[(line, "") for line in text[:4]]]
        if len(text) > 4:
            rows.append(("…", "dim"))
    return rows


def preview_card(board: "workboard.Board", tickets: "details.Tickets", key: str) -> conf.Card | None:
    """The card a hover preview shows for `key`: the board's own, else one made from the ticket loaded or saved."""
    issue = tickets.issues.get(key)
    try:
        return details.card_for(board, key, issue) if issue or any(c["key"] == key for c in board.cards) else None
    except (KeyError, TypeError):
        return None
