"""What a board shows: its columns, swimlanes, search and filters, worked out from its cards."""

import datetime
from collections.abc import Collection
from typing import TYPE_CHECKING, Any, NamedTuple

from . import conf

if TYPE_CHECKING:
    from . import workboard


class Column(NamedTuple):
    """A column of the board: its title, the statuses it holds and the cards it shows."""

    title: str
    statuses: list[str]
    cards: list[conf.Card]


LANES = ["", "epic", "assignee"]  # what `s` cycles through: no swimlanes, by epic, by assignee


def derived_columns(cards: list[conf.Card]) -> list[tuple[str, list[str]]]:
    """One column per status found, to do before in progress, then by name. A fallback for when no columns are configured."""
    seen = {c["status"]: c["category"] for c in cards}
    return [(s, [s]) for s in sorted(seen, key=lambda status: (conf.CATEGORY_ORDER.get(seen[status], 1), status))]


def wip_state(count: int, limit: list[int | None] | None) -> str:
    """ "over" when `count` is above the column's maximum, "under" when below its minimum, else ""."""
    low, high = (limit or [None, None])[:2]
    if high is not None and count > high:
        return "over"
    return "under" if low is not None and count < low else ""


def days_left(end: str, today: datetime.date | None = None) -> int | None:
    """Whole days from `today` (a date, default now) to `end` (YYYY-MM-DD), or None when `end` is not a date."""
    try:
        return (datetime.date.fromisoformat(end) - (today or datetime.date.today())).days
    except ValueError:
        return None


def targets(board: "workboard.Board", card: conf.Card) -> list[conf.Card]:
    """The cards an action changes: every marked card (`x`) when some are marked, else `card`."""
    marked = [card for card in board.cards if card["key"] in board.marked]
    return marked or [card]


NONE = ""  # a filter value: a card without a label or an epic


FACETS = {"assignee": "Assignee", "type": "Type", "priority": "Priority", "label": "Label", "epic": "Epic"}


def facets_from(state: dict[str, Any]) -> dict[str, list[str]]:
    """The filters of a saved view as {kind: [values]}. Reads views saved before filters took several values too: a
    single value per kind, and the assignee filter on its own under "filt"."""
    facets = {}
    for kind, value in (state.get("facets") or {}).items():
        values = value if isinstance(value, list) else [value]
        if kind in FACETS and values:
            facets[kind] = list(values)
    old = state.get("filt")
    if isinstance(old, str) and old and old != "all" and "assignee" not in facets:
        facets["assignee"] = [old]
    return facets


def facet_values(card: conf.Card, kind: str, me: Collection[str] = ()) -> list[str]:
    """The values `card` has for a filter kind: "me" or "unassigned" and its assignee's account ID, its type, its
    priority, its labels or its epic's key. `me` holds what identifies the user (`Board.identity`), for "me"."""
    if kind == "assignee":
        a = card["assignee"]
        if not a:
            return ["unassigned"]
        mine = bool(set(me) & {a.get("accountId"), a.get("emailAddress")} - {None, ""})
        return [a.get("accountId", ""), *(["me"] if mine else [])]
    if kind == "type":
        return [card["type"]]
    if kind == "priority":
        priority = card.get("priority")
        return [priority] if priority else []
    if kind == "label":
        return list(card.get("labels") or [])
    parent = card.get("parent")
    return [parent["key"]] if parent else []


def facet_label(board: "workboard.Board", kind: str, value: str) -> str:
    """How a filter value reads: Mine, Unassigned or a person's name; an epic as its key and summary; a missing label or
    epic as "no label" or "no epic"."""
    if kind == "assignee":
        if value in ("me", "unassigned"):
            return {"me": "Mine", "unassigned": "Unassigned"}[value]
        return next((person["displayName"] for c in board.cards if (person := c["assignee"]) and person.get("accountId") == value), value)
    if value == NONE:
        return f"no {FACETS[kind].lower()}"
    if kind == "epic":
        summary = next((parent["summary"] for c in board.cards if (parent := c.get("parent")) and parent.get("key") == value), "")
        return f"{value}  {summary}".strip()
    return value


def facet_people(board: "workboard.Board", kind: str) -> dict[str, str]:
    """The account ID behind each value of an assignee filter, for the avatars in its checklist: a person's own value, and
    "me" for the user. Empty for the other filters."""
    if kind != "assignee":
        return {}
    return {
        value: card["assignee"]["accountId"]
        for card in board.cards
        if card["assignee"] and card["assignee"].get("accountId")
        for value in facet_values(card, kind, board.identity())
    }


def facet_options(board: "workboard.Board", kind: str) -> list[tuple[str, str]]:
    """The rows of one filter's checklist as (label, value), each with its card count. For the assignee: Mine,
    Unassigned, then everyone on the board by name. For the others: each value, most cards first, then "none" when some
    cards have no value."""
    counts, missing = {}, 0
    for card in board.cards:
        values = facet_values(card, kind, board.identity())
        missing += not values
        for v in values:
            counts[v] = counts.get(v, 0) + 1
    if kind == "assignee":
        mine = {(c["assignee"] or {}).get("accountId") for c in board.cards if "me" in facet_values(c, "assignee", board.identity())}
        # "Mine" already stands for the user, so their own name is left out of the people.
        others = (v for v in counts if v not in ("me", "unassigned") and v not in mine)
        people = sorted(others, key=lambda v: facet_label(board, kind, v).lower())
        order = [v for v in ("me", "unassigned") if v in counts or v == "me"] + people
        return [(f"{facet_label(board, kind, v)}  ({counts.get(v, 0)})", v) for v in order]
    rows = [(f"{facet_label(board, kind, v)}  ({n})", v) for v, n in sorted(counts.items(), key=lambda t: (-t[1], t[0]))]
    return rows + ([(f"{facet_label(board, kind, NONE)}  ({missing})", NONE)] if missing else [])


def filter_menu(board: "workboard.Board") -> list[tuple[str, str]]:
    """The rows of the filter menu as (label, kind): each filter with its values, then "Clear all filters" when one is on."""
    rows = []
    for kind, title in FACETS.items():
        values = board.facets.get(kind) or []
        shown = board.who() if kind == "assignee" else ", ".join(facet_label(board, kind, v) for v in values) or "any"
        rows.append((f"{title}: {shown}", kind))
    return rows + ([("Clear all filters", "clear")] if any(board.facets.values()) else [])


def set_facet(board: "workboard.Board", kind: str, values: list[str]) -> None:
    """Shows the cards that have any of `values` for the filter `kind`, or stops filtering by `kind` when `values` is empty."""
    if values:
        board.facets[kind] = values
    else:
        board.facets.pop(kind, None)


def set_lanes(board: "workboard.Board", lanes: str) -> None:
    """Shows the swimlanes `lanes` (one of LANES, "" for none) from the top, and says so on the status line."""
    board.lanes, board.view.lane_top = lanes, 0
    board.msg = f"Swimlanes by {lanes}" if lanes else "No swimlanes"


def card_matches(board: "workboard.Board", card: conf.Card) -> bool:
    """Whether `card` passes the search (every word in its key, summary or assignee, ignoring case) and the filters
    (`facets`: assignee, type, priority, label, epic). A filter with several values lets a card through when it has
    any of them, such as Mine or Unassigned; different filters must all let it through."""
    a = card["assignee"]
    if board.search:
        text = f"{card['key']} {card['summary']} {(a or {}).get('displayName', '')}".lower()
        if not all(word in text for word in board.search.lower().split()):
            return False
    for kind, values in board.facets.items():
        if values and not set(values) & set(facet_values(card, kind, board.identity()) or [NONE]):
            return False
    return True


def card_lane(board: "workboard.Board", card: conf.Card) -> str:
    """The swimlane of `card` when swimlanes are on: its epic (parent) or its assignee."""
    if board.lanes == "epic":
        p = card.get("parent")
        return f"{p['key']}  {p['summary']}" if p else "No epic"
    return (card["assignee"] or {}).get("displayName") or "Unassigned"


def lane_names(board: "workboard.Board") -> list[str]:
    """The swimlanes in board order. Epics come in the rank order of their first card, people by name. The lane of cards
    without an epic or an assignee comes last."""
    names = list(dict.fromkeys(board.lane(c) for c in board.cards if board.matches(c)))
    rest = "No epic" if board.lanes == "epic" else "Unassigned"
    names = sorted(names, key=str.lower) if board.lanes == "assignee" else names
    return [n for n in names if n != rest] + ([rest] if rest in names else [])


def column_wip(board: "workboard.Board", title: str, statuses: list[str]) -> tuple[str, str]:
    """The WIP limit text of a column, such as "max 3", and its state: "over", "under" or ""."""
    limit = (board.limits.get("columns") or {}).get(title)
    if not limit:
        return "", ""
    count = sum(1 for c in board.cards if c["status"] in statuses and (board.limits.get("subtasks") or not c.get("subtask")))
    low, high = limit[:2]
    text = " ".join(x for x in (f"min {low}" if low is not None else "", f"max {high}" if high is not None else "") if x)
    return text, wip_state(count, limit)


def user_identity(board: "workboard.Board") -> set[str]:
    """What identifies the user on a card: their account ID, and their email for when the ID is not known yet."""
    return {x for x in (board.account_id, board.me) if x}


def who_shown(board: "workboard.Board") -> str:
    """Whose cards the board shows, for the header: Everyone, or the chosen people joined with +, such as Mine + Unassigned."""
    return " + ".join(facet_label(board, "assignee", v) for v in board.facets.get("assignee") or []) or "Everyone"


def status_order(board: "workboard.Board") -> list[str]:
    """Every status in board order, finished ones last. The backlog uses the order of the board it belongs to."""
    layout = [*((board.sibling.layout if board.sibling else None) or []), *(board.layout or [])]
    return list(dict.fromkeys([s for _, statuses in layout for s in statuses] + board.settings.done))


def columns_of(board: "workboard.Board") -> list[Column]:
    if board.flat:
        shown = [c for c in board.cards if board.matches(c)]
        seen = list(dict.fromkeys(c["status"] for c in shown))
        rank = {status: i for i, status in enumerate(board.order())}
        return [Column("Backlog", sorted(seen, key=lambda status: rank.get(status, len(rank))), shown)] if shown or board.fetched else []
    cols = [Column(title, statuses, []) for title, statuses in board.layout or []]
    by_status = {s: col for col in cols for s in col.statuses}
    for card in (c for c in board.cards if board.matches(c)):
        col = by_status.get(card["status"])
        if col is None:
            if card["status"] in board.settings.done:
                continue
            col = Column(card["status"], [card["status"]], [])
            cols.append(col)
            by_status[card["status"]] = col
        col.cards.append(card)
    if board.lanes:
        rank = {name: i for i, name in enumerate(board.lane_order())}
        for col in cols:
            col.cards.sort(key=lambda card: rank.get(board.lane(card), len(rank)))
    return cols
