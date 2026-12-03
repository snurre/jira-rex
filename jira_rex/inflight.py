"""The changes that Jira has not confirmed yet: what a refresh keeps of them, and what happens when Jira answers."""

import time
from typing import TYPE_CHECKING, Any

from . import conf

if TYPE_CHECKING:
    from . import workboard


def card_signature(card: conf.Card) -> tuple[Any, ...]:
    """What a refresh compares to tell that a card changed: its status, assignee, summary, priority, labels, flag and epic."""
    return (
        card["status"],
        (card["assignee"] or {}).get("accountId"),
        card["summary"],
        card["priority"],
        tuple(card.get("labels") or []),
        bool(card.get("flagged")),
        str(card.get("parent")),
    )


def changed_keys(before: list[conf.Card], after: list[conf.Card]) -> set[str]:
    """The keys of the cards in `after` that are new or changed since `before`."""
    old = {c["key"]: card_signature(c) for c in before}
    return {c["key"] for c in after if old.get(c["key"]) != card_signature(c)}


OVERLAY_SECONDS = 30  # how long a confirmed move or assignment wins over what a refresh says


def with_overlay(cards: list[conf.Card], overlay: dict[str, dict[str, Any]], busy: dict[str, str], now: float) -> list[conf.Card]:
    """`cards` from a refresh, with the fields of `overlay` laid over them: for cards Jira is still moving or assigning
    (`busy`), and for OVERLAY_SECONDS after Jira confirmed. Removes the entries that expired from `overlay`."""
    for key in [k for k, o in overlay.items() if k not in busy and o.get("until", 0) < now]:
        del overlay[key]
    for card in cards:
        conf.set_fields(card, {field: value for field, value in (overlay.get(card["key"]) or {}).items() if field != "until"})
    return cards


def busy_names(cards: list[conf.Card]) -> str:
    """The keys of `cards` for a message: one key, a few, or a count."""
    keys = [c["key"] for c in cards]
    return ", ".join(keys) if len(keys) < 4 else f"{len(keys)} tickets"


def announce_created(board: "workboard.Board", key: str | None, problems: list[str]) -> None:
    """Says on the bottom line that a ticket was created, and asks for a refresh. `key` is None when Jira did not say it.
    `problems` are the fields that were not set."""
    if key is None:
        board.notify("Created a ticket, but Jira did not say its key")
    else:
        board.notify(f"Created {key}" + (f" · not set: {'; '.join(problems)}" if problems else ""))
    board.refresh_soon(None, keep=True)


def apply_finished(board: "workboard.Board") -> bool:
    """Applies the moves and assignments that Jira finished: sets the outcome on the cards on show (a refresh may have
    replaced them meanwhile), puts back what failed, records the undo and says what happened. Returns whether any
    finished."""
    if not board.finished:
        return False
    while board.finished:
        kind, *rest = board.finished.pop(0)
        cards = {c["key"]: c for c in board.cards}
        if kind == "change":
            keys, before, changes, error, message, failure, refresh = rest
            for key in keys:
                board.busy.pop(key, None)
            if error:
                for key, fields in before.items():
                    if key in cards:
                        cards[key].update(fields)
                    board.overlay.pop(key, None)
                board.notify(f"{failure} failed: {error}")
            else:
                for key, fields in changes.items():
                    if fields:
                        board.overlay[key] = {**fields, "until": time.time() + OVERLAY_SECONDS}
                board.notify(message)
            partly_done = error and len(keys) > 1  # Jira may hold some of the changes, so the cards cannot be trusted
            if board.query and (refresh == "always" or (refresh == "on error" and error) or partly_done):
                board.refresh_soon(None, keep=True)
            continue
        if kind == "created":
            key, unset, error = rest
            if error:
                board.notify(f"Creating ticket failed: {error}")
            else:
                announce_created(board, key, unset)
            continue
        if kind == "transition":
            results, record, prefix = rest
            done, failed = [], []
            for key, old, status, error in results:
                board.busy.pop(key, None)
                if key in cards:
                    cards[key]["status"] = old if error else status
                if error:
                    board.overlay.pop(key, None)
                else:
                    board.overlay[key] = {"status": status, "until": time.time() + OVERLAY_SECONDS}
                if error:
                    failed.append(f"{key}: {error}")
                else:
                    done.append((key, old))
            if record and done:
                board.undo = ("transition", done)
            moved = f"{results[0][0]} → {results[0][2]}" if len(results) == 1 and done else f"Moved {len(done)} of {len(results)} tickets"
            board.notify(prefix + (f"{moved} · failed: {'; '.join(failed)}" if failed else moved))
        else:
            keys, who, person, before, error, record, prefix = rest
            for key in keys:
                board.busy.pop(key, None)
            label = ",".join(keys) if len(keys) < 4 else f"{len(keys)} tickets"
            if error:
                board.notify(f"{prefix}Assigning {label} failed: {error}")
                if len(keys) > 1:  # Jira assigned some of them
                    board.refresh_soon(None, keep=True)
                continue
            if record:
                board.undo = ("assign", before)
            if who is not None and person is None:
                board.refresh_soon()  # an email or account ID typed in: the refresh brings the person's name
            else:
                for key in keys:
                    if key in cards:
                        cards[key]["assignee"] = person
                    board.overlay[key] = {**board.overlay.get(key, {}), "assignee": person, "until": time.time() + OVERLAY_SECONDS}
            target = person["displayName"] if person else {None: "nobody", "@me": "you"}.get(who, who)
            board.notify(f"{prefix}{label} assigned to {target}")
    return True
