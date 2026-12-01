"""A board's saved state: its cards in the cache, and the view that makes it look the same when it opens again."""

import json
import os
from typing import TYPE_CHECKING, Any

from . import boardcolumns, cache, conf

if TYPE_CHECKING:
    from . import workboard


def save_board(board: "workboard.Board") -> None:
    board.saved = json.dumps(board.cards)
    state = {
        "v": conf.CACHE_VERSION,
        "fetched": board.fetched,
        "me": board.me,
        "account": board.account_id,
        "layout": board.layout,
        "limits": board.limits,
        "sprints": board.sprints,
        "kind": board.kind,
        "cards": board.cards,
        "assignable": board.assignable,
    }
    path = board.cache_file
    try:
        cache.private_dir(os.path.dirname(path))
        with open(path + ".tmp", "w") as f:
            json.dump(state, f)
        os.replace(path + ".tmp", path)
    except OSError:
        pass


def load_board(board: "workboard.Board") -> bool:
    """Fills the board from the last refresh. Returns False when there is no usable cache."""
    try:
        with open(board.cache_file) as f:
            state = json.load(f)
        if state["v"] != conf.CACHE_VERSION:
            return False
        board.cards, board.me, board.fetched = state["cards"], state["me"], state["fetched"]
        board.account_id = state.get("account") or ""
        board.layout = board.layout or state["layout"] or boardcolumns.derived_columns(board.cards)
    except (OSError, ValueError, KeyError, TypeError):
        return False
    board.assignable = state.get("assignable")
    board.limits, board.sprints = state.get("limits") or {}, state.get("sprints") or []
    board.kind = state.get("kind") or ""
    board.saved = json.dumps(board.cards)
    return True


def board_view_state(board: "workboard.Board") -> dict[str, Any]:
    """What makes the board look the same when it opens again: the selected card, the first column in view, the
    filters, the search and the swimlanes."""
    current = board.current()
    return {
        "key": current["key"] if current else "",
        "h0": board.h0,
        "facets": board.facets,
        "search": board.search,
        "lanes": board.lanes,
    }


def apply_board_view(board: "workboard.Board", state: object) -> None:
    """Restores a view saved by `view_state`. A selected card that the cards loaded so far do not have is selected
    after the first refresh, if it has it then."""
    if not isinstance(state, dict):
        return
    board.facets = boardcolumns.facets_from(state)
    board.search = state.get("search") or ""
    board.lanes = state.get("lanes", "") if state.get("lanes") in boardcolumns.LANES and not board.flat else ""
    board.h0 = state.get("h0") or 0
    key = state.get("key") or ""
    if key and not board.select(key):
        board.wanted = key
    board.saved_view = board.view_state()
