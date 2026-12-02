"""Changes to tickets, made in the background. A change shows on the cards at once, a spinner runs until Jira confirms,
and a change that Jira refuses goes back. Nothing here draws or asks the user, so any frontend can call it."""

import re
from collections.abc import Callable
from typing import Any

from . import adf, cache, conf, inflight, jira, reads, workboard, writes


def change_in_background(
    board: "workboard.Board",
    cards: list[conf.Card],
    changes: dict[str, dict[str, Any]],
    work: Callable[[], object],
    message: str | None,
    failure: str,
    refresh: str = "never",
) -> None:
    """Changes tickets in Jira without making the user wait. `changes` ({key: {field: value}}) shows on the cards at once,
    and each card in `cards` shows a spinner until `work` has run in the background. When `work` raises RuntimeError, the
    cards get their old values back and the bottom line says `failure` failed and why; else it says `message`, or, when
    `message` is None, the text that `work` returns. `refresh` is "never", "always" or "on error"."""
    waiting = [c for c in cards if c["key"] in board.busy]
    cards = [c for c in cards if c["key"] not in board.busy]
    if not cards:
        board.notify(f"Jira is still working on {inflight.busy_names(waiting)}. Try again in a moment.")
        return
    keys = [c["key"] for c in cards]
    by_key = {c["key"]: c for c in cards}
    before = {key: {field: by_key[key].get(field) for field in fields} for key, fields in changes.items() if key in by_key}
    for key, fields in changes.items():
        if key in by_key:
            conf.set_fields(by_key[key], fields)
            board.overlay[key] = {**fields, "until": 0}
    for key in keys:
        board.busy[key] = "update"
    board.notify(f"{failure}…")

    def run() -> None:
        try:
            said = work()
            error = None
        except RuntimeError as e:
            said, error = None, str(e)
        board.finished.append(("change", keys, before, changes, error, said if message is None else message, failure, refresh))

    conf.background(run)
    board.apply_finished()


def transition(board: "workboard.Board", moves: list[tuple[conf.Card, str]], record: bool = True, prefix: str = "") -> None:
    """Moves each card to its status, for `moves` as [(card, status)], in the background. The cards move on the board at
    once and show a spinner until Jira confirms; a move that Jira refuses goes back. With `record`, `undo()` can undo the
    moves that worked. `prefix` starts the message, such as "Undone: "."""
    waiting = [c for c, status in moves if c["key"] in board.busy]
    moves = [(c, status) for c, status in moves if c["status"] != status and c["key"] not in board.busy]
    if not moves:
        if waiting:
            board.notify(f"Jira is still working on {inflight.busy_names(waiting)}. Try again in a moment.")
        return
    planned = [(c["key"], c["status"], status) for c, status in moves]
    for card, status in moves:
        card["status"] = status
        board.busy[card["key"]] = "move"
        board.overlay[card["key"]] = {"status": status, "until": 0}
    if len(moves) == 1:
        board.select(moves[0][0]["key"])
    board.notify(f"Moving {planned[0][0]} → {planned[0][2]}…" if len(planned) == 1 else f"Moving {len(planned)} tickets…")
    email = board.me or jira.my_email()

    def move(step: tuple[str, str, str]) -> tuple[str, str, str, str | None]:
        key, old, status = step
        try:
            writes.transition_ticket(email, key, status)
            return key, old, status, None
        except RuntimeError as e:
            return key, old, status, str(e)

    def work() -> None:
        board.finished.append(("transition", conf.side_by_side(move, planned), record, prefix))

    conf.background(work)
    board.apply_finished()


def transition_group(card: conf.Card) -> cache.TransitionGroup:
    """What decides the moves of a ticket: its project and issue type (which pick its workflow) and its status. Tickets of
    one group allow the same moves, whoever holds them."""
    return card["key"].rsplit("-", 1)[0], card["type"], card["status"]


def transitions_to_load(board: "workboard.Board", cards: list[conf.Card]) -> list[tuple[cache.TransitionGroup, str]]:
    """One (group, key of a card in it) pair for each group of `cards` whose allowed moves `board.transitions` does not hold
    yet. Empty without the API token, because then Jira decides every move."""
    email = board.me or jira.my_email()
    if not jira.has_token(email):
        return []
    # A busy card shows the status it moves to, so Jira's answer would be for another status. transition() skips it anyway.
    missing = {transition_group(c): c["key"] for c in cards if c["key"] not in board.busy and transition_group(c) not in board.transitions}
    return list(missing.items())


def load_transitions(board: "workboard.Board", missing: list[tuple[cache.TransitionGroup, str]]) -> dict[cache.TransitionGroup, set[str]]:
    """Asks Jira for the statuses that a ticket of each group of `missing` may move to, using the key that goes with it.
    Waits for Jira."""
    email = board.me or jira.my_email()
    moves = conf.side_by_side(lambda pair: reads.allowed_statuses(email, pair[1]), missing)
    return {group: allowed for (group, _), allowed in zip(missing, moves, strict=True)}


def remember_transitions(board: "workboard.Board", loaded: dict[cache.TransitionGroup, set[str]]) -> None:
    """Keeps the moves that Jira just allowed, on the board and in the cache, so they need no wait next time."""
    board.transitions.update(loaded)
    cache.write_transitions(loaded)


def permitted_moves(board: "workboard.Board", cards: list[conf.Card]) -> dict[str, set[str]]:
    """The statuses each card may move to, as {key: {status names}}: its own and those its workflow allows now. Without the
    API token, or for a card whose moves are not loaded, every status of the board, and Jira decides."""
    allowed = {c["key"]: set(board.order()) for c in cards}
    if not jira.has_token(board.me or jira.my_email()):
        return allowed
    known = [c for c in cards if c["key"] not in board.busy and transition_group(c) in board.transitions]
    allowed.update({c["key"]: board.transitions[transition_group(c)] | {c["status"]} for c in known})
    return allowed


def undo(board: "workboard.Board") -> None:
    """Reverts the last move or assignment, also of several cards. There is one step of undo."""
    if not board.undo:
        board.notify("Nothing to undo")
        return
    kind, items = board.undo
    board.undo = None
    cards = {c["key"]: c for c in board.cards}
    present = [(cards[key], old) for key, old in items if key in cards]
    if kind == "transition":
        transition(board, present, record=False, prefix="Undone: ")
    else:
        for card, old in present:
            assign(board, [card], old["accountId"] if old else None, old, record=False, prefix="Undone: ")


def assign(
    board: "workboard.Board",
    cards: list[conf.Card],
    who: str | None,
    person: dict[str, Any] | None,
    record: bool = True,
    prefix: str = "",
) -> None:
    """Assigns `cards`, a few side by side (see writes.assign_ticket), in the background. The cards show a spinner in place of their
    assignee until Jira confirms. `who` is an assignee (an account ID, @me, default or an email), or None to unassign;
    `person` is the record shown on the cards. With `record`, `undo()` can undo it. `prefix` starts the message, such as
    "Undone: "."""
    cards = [c for c in cards if c["key"] not in board.busy]
    if not cards:
        return
    keys = [c["key"] for c in cards]
    before = [(c["key"], c["assignee"]) for c in cards]
    for key in keys:
        board.busy[key] = "assign"
    label = ",".join(keys) if len(keys) < 4 else f"{len(keys)} tickets"
    board.notify(f"Assigning {label}…")
    email = board.me or jira.my_email()

    def work() -> None:
        try:
            writes.each_key(keys, lambda key: writes.assign_ticket(email, key, who))
            error = None
        except RuntimeError as e:
            error = str(e)
        board.finished.append(("assign", keys, who, person, before, error, record, prefix))

    conf.background(work)
    board.apply_finished()


def assignee_entries(me_email: str, people: dict[str, Any], counts: dict[str, int], me_account: str = "") -> list[dict[str, Any]]:
    """The rows of the assignee pickers, in Jira's order: Unassigned, Automatic, Assign to me, then everyone else by name.

    `people` maps an account ID to a person; `counts` maps an account ID to the tickets that person holds on the board.
    The user is found by `me_account` when it is known, else by `me_email`, which Jira hides for some people.
    """
    mine = people.get(me_account) or next((p for p in people.values() if me_email and p.get("emailAddress") == me_email), None)
    entries = [
        {"value": "unassigned", "name": "Unassigned", "detail": "Remove the assignee"},
        {"value": "default", "name": "Automatic", "detail": "The project's default assignee"},
    ]
    if me_email:
        entries.append({"value": "@me", "name": "Assign to me", "email": me_email, "person": mine})
    for account, p in sorted(people.items(), key=lambda item: item[1]["displayName"].lower()):
        if p is mine:
            continue
        entries.append(
            {
                "value": account,
                "name": p["displayName"],
                "email": p.get("emailAddress", ""),
                "detail": f"{counts[account]} on board" if counts.get(account) else "",
                "person": p,
            }
        )
    return entries


def assignee_choices(board: "workboard.Board") -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The rows of an assignee picker for `board`, and the people they stand for, as ({row}, {account ID: person}). The
    people are those Jira lists as assignable, then those who hold a ticket on the board."""
    on_board = [c["assignee"] for c in board.cards if c["assignee"]]
    people = {p["accountId"]: p for p in [*(board.assignable or []), *on_board]}
    if board.people_error and not board.assignable:
        board.notify(f"Listing only people on the board ({board.people_error})")
    counts = {}
    for p in on_board:
        counts[p["accountId"]] = counts.get(p["accountId"], 0) + 1
    return assignee_entries(board.me, people, counts, board.account_id), people


def resolve_assignee(
    board: "workboard.Board", value: str | None, people: dict[str, Any]
) -> tuple[str | None, dict[str, Any] | None] | None:
    """Turns a picker's answer into (assignee, person record or None), where the assignee is as in assign(). None when nothing
    was chosen."""
    if value is None:
        return None
    if value == "unassigned":
        return (None, None)
    if value == "@me":
        return ("@me", person_with(board, emailAddress=board.me))
    if value == "default":
        return ("default", None)
    if value.startswith("text:"):
        text = value[5:].strip()
        return (text, None) if text else None
    return (value, people.get(value))


def person_with(board: "workboard.Board", **match: object) -> dict[str, Any] | None:
    """The first assignee on the board whose record has every value of `match`, or None."""
    return next(
        (c["assignee"] for c in board.cards if c["assignee"] and all(c["assignee"].get(k) == v for k, v in match.items())),
        None,
    )


def post_comment(board: "workboard.Board", card: conf.Card, text: str) -> None:
    """Adds a comment to the ticket, in the background."""
    email = board.me or jira.my_email()
    work = lambda: writes.comment_ticket(email, card["key"], text)  # noqa: E731
    change_in_background(board, [card], {}, work, f"Comment added to {card['key']}", f"Commenting on {card['key']}")


def change_summary(board: "workboard.Board", card: conf.Card, text: str) -> None:
    """Changes the summary, at once on the card and in the background in Jira."""
    if not text or text == card["summary"]:
        return
    email = board.me or jira.my_email()
    work = lambda: writes.edit_ticket(email, card["key"], {"fields": {"summary": text}}, "--summary", text)  # noqa: E731
    change_in_background(board, [card], {card["key"]: {"summary": text}}, work, f"{card['key']} summary updated", f"Editing {card['key']}")


def change_description(board: "workboard.Board", card: conf.Card, text: str) -> None:
    """Saves `text` as the plain-text description of the ticket, in the background."""
    key = card["key"]
    change_in_background(board, [card], {}, lambda: writes.save_description(key, text), f"{key} description updated", f"Saving {key}")


def label_entries(board: "workboard.Board", cards: list[conf.Card]) -> list[dict[str, str]]:
    """The rows of the label picker: the labels the cards have first (choosing one removes it from them), then the other
    labels on the board, most used first (choosing one adds it to every card)."""
    counts = {}
    for card in board.cards:
        for label in card.get("labels") or []:
            counts[label] = counts.get(label, 0) + 1
    mine = list(dict.fromkeys(label for c in cards for label in c.get("labels") or []))
    where = "on this ticket" if len(cards) == 1 else "on some of these tickets"
    rows = [{"value": f"-{label}", "name": f"✓ {label}", "detail": f"{where} · Return removes it"} for label in mine]
    others = sorted((label for label in counts if label not in mine), key=lambda label: (-counts[label], label))
    rows += [{"value": f"+{label}", "name": label, "detail": f"{counts[label]} on the board · Return adds it"} for label in others]
    return rows


def label_of(chosen: str) -> str:
    """The label that a row of label_entries() or a typed "text:label" stands for."""
    return chosen[5:].strip() if chosen.startswith("text:") else chosen[1:]


def change_labels(board: "workboard.Board", cards: list[conf.Card], chosen: str) -> None:
    """Adds or removes one label on `cards`, in the background. `chosen` is a row of label_entries(): "-label" removes it,
    "+label" adds it, and "text:label" adds a label that was typed."""
    label = label_of(chosen)
    remove = chosen.startswith("-")
    if not label or " " in label:
        board.notify("A label cannot be empty or contain spaces")
        return
    changed = [c for c in cards if (label in (c.get("labels") or [])) == remove]
    if not changed:
        return
    keys = [c["key"] for c in changed]
    changes = {}
    for card in changed:
        labels = [x for x in card.get("labels") or [] if x != label]
        changes[card["key"]] = {"labels": labels if remove else [*labels, label]}
    email = board.me or jira.my_email()
    work = lambda: writes.each_key(keys, lambda key: writes.label_ticket(email, key, label, remove))  # noqa: E731
    who = ",".join(keys) if len(changed) < 4 else f"{len(changed)} tickets"
    change_in_background(board, changed, changes, work, f"{who}: {'removed' if remove else 'added'} the label {label}", f"Labelling {who}")


def sprint_groups(sprints: list[dict[str, Any]]) -> dict[str, str]:
    """The sprints as {id: heading}. A heading matches the group headings of the backlog view, so a moved card shows under
    the right one."""
    return {str(sp["id"]): f"{sp['name']} ({sp['state']})" for sp in sprints}


def send_to_sprint(board: "workboard.Board", cards: list[conf.Card], groups: dict[str, str], chosen: str) -> None:
    """Moves the tickets into the sprint with the id `chosen` (a key of `groups`), or back to the backlog when `chosen` is
    "backlog", in one call. Needs the API token."""
    target = groups.get(chosen, "Backlog")
    email, sprint = board.me or jira.my_email(), None if chosen == "backlog" else chosen
    keys = ",".join(c["key"] for c in cards)
    work = lambda: writes.sprint_tickets(email, [c["key"] for c in cards], sprint)  # noqa: E731
    changes = {c["key"]: {"group": target} for c in cards if "group" in c}
    who = keys if len(cards) < 4 else f"{len(cards)} tickets"
    change_in_background(board, cards, changes, work, f"{who} moved to {target}", f"Moving {who} to {target}", refresh="always")


def toggle_watch(board: "workboard.Board", card: conf.Card) -> None:
    """Starts or stops watching the ticket. Needs the API token, because acli cannot add a watcher."""
    me, key, known = board.me or jira.my_email(), card["key"], board.account_id

    def work() -> str:
        return f"Watching {key}" if writes.watch_ticket(me, key, known) else f"Stopped watching {key}"

    change_in_background(board, [card], {}, work, None, f"Watching {key}")


def is_ticket_key(text: str) -> bool:
    """Whether `text`, in any case and with blanks around it, is a ticket key such as ABC-123."""
    return bool(re.fullmatch(adf.KEY_PATTERN, text.strip().upper()))


def link_entries(types: list[dict[str, str]], key: str, other: str = "other") -> list[dict[str, str]]:
    """The rows of the link type picker: each link type in both directions between `key` and `other`, as "out|Type" (`key`
    first) or "in|Type". A row says it as Jira does, such as "A-1 blocks B-2" or "A-1 is blocked by B-2". A type whose two
    phrases are the same has one row, and a type with no phrases (see reads.load_link_types) reads "Blocks: A-1 → B-2"."""
    rows = []
    for kind in types:
        name, outward, inward = kind["name"], kind.get("outward", ""), kind.get("inward", "")
        rows.append({"value": f"out|{name}", "name": f"{key} {outward} {other}" if outward else f"{name}: {key} → {other}"})
        if inward != outward or not inward:
            rows.append({"value": f"in|{name}", "name": f"{key} {inward} {other}" if inward else f"{name}: {other} → {key}"})
    return rows


def add_link(board: "workboard.Board", card: conf.Card, chosen: str, other: str) -> None:
    """Links the ticket to the ticket with the key `other`, in the background. `chosen` is a row of link_entries(): "out|Type"
    when the ticket takes the type's outward phrase ("clones") and "in|Type" when it takes the inward one ("is cloned by").
    Jira calls the ticket that takes the outward phrase the inward ticket of the link, and the other one the outward ticket."""
    direction, name = chosen.split("|", 1)
    other = other.strip().upper()
    if not is_ticket_key(other):
        board.notify(f"“{other}” is not a ticket key" if other else "")
        return
    out_key, in_key = (other, card["key"]) if direction == "out" else (card["key"], other)
    work = lambda: writes.link_tickets(out_key, in_key, name)  # noqa: E731
    change_in_background(board, [card], {}, work, f"Linked {card['key']} and {other} ({name})", f"Linking {card['key']} and {other}")


def remove_link(board: "workboard.Board", card: conf.Card, link: dict[str, Any]) -> None:
    """Removes a link of the ticket in the background. `link` is a row of reads.link_rows()."""
    work = lambda: writes.delete_link(link["id"])  # noqa: E731
    what = f"{card['key']} {link['verb']} {link['key']}"
    change_in_background(board, [card], {}, work, f"Removed the link: {what}", f"Removing the link: {what}")


def toggle_flag(board: "workboard.Board", cards: list[conf.Card]) -> None:
    """Flags the tickets as an impediment, or removes the flag when all of them have it. Needs the API token."""
    flag = not all(c.get("flagged") for c in cards)
    todo = [c for c in cards if bool(c.get("flagged")) != flag]
    email, keys = board.me or jira.my_email(), [c["key"] for c in todo]
    work = lambda: writes.each_key(keys, lambda key: writes.set_flagged(email, key, flag))  # noqa: E731
    who = keys[0] if len(keys) == 1 else f"{len(keys)} tickets"
    # When some tickets fail, the refresh shows which ones Jira did change.
    change_in_background(
        board,
        todo,
        {k: {"flagged": flag} for k in keys},
        work,
        f"{who} {'flagged' if flag else 'unflagged'}",
        f"{who} flag",
        refresh="on error",
    )


def change_priority(board: "workboard.Board", cards: list[conf.Card], chosen: str) -> None:
    """Sets the priority `chosen` on the `cards` that do not have it, through the Jira API, which acli cannot do."""
    todo = [c for c in cards if c["priority"] != chosen]
    if not todo:
        return
    email, keys = board.me or jira.my_email(), [c["key"] for c in todo]

    def work() -> None:
        writes.each_key(keys, lambda key: writes.set_ticket_priority(email, key, chosen))

    who = keys[0] if len(keys) == 1 else f"{len(keys)} tickets"
    done = f"{who} priority is {chosen}" if len(keys) == 1 else f"Priority {chosen} on {who}"
    # When some tickets fail, the refresh shows which ones Jira did change.
    change_in_background(board, todo, {k: {"priority": chosen} for k in keys}, work, done, f"{who} priority", refresh="on error")


def rank(board: "workboard.Board", card: conf.Card, neighbour: conf.Card, before: bool) -> None:
    """Moves the card above or below `neighbour` at once, and ranks it in Jira in the background. When Jira refuses, a
    refresh brings back the order Jira has."""
    if card["key"] in board.busy:
        board.notify(f"Jira is still working on {card['key']}. Try again in a moment.")
        return
    if card.get("group") != neighbour.get("group"):  # the backlog's sprints: a rank cannot move a ticket to another one
        board.notify(f"{neighbour['key']} is in {neighbour.get('group') or 'another group'}. Press S to move {card['key']} to that sprint.")
        return
    board.cards.remove(card)
    board.cards.insert(board.cards.index(neighbour) + (0 if before else 1), card)
    board.select(card["key"])
    email, side = board.me or jira.my_email(), "above" if before else "below"
    work = lambda: writes.rank_api(email, card["key"], neighbour["key"], before)  # noqa: E731
    change_in_background(
        board, [card], {}, work, f"{card['key']} ranked {side} {neighbour['key']}", f"Rank {card['key']}", refresh="on error"
    )


def reorder(board: "workboard.Board", card: conf.Card, ci: int, target_row: int) -> None:
    """Ranks the card at row `target_row` of column `ci`, for a card dragged there."""
    items = board.columns()[ci].cards
    if card in items and target_row < len(items) and items[target_row] is not card:
        rank(board, card, items[target_row], target_row < items.index(card))


def draft_rows(draft: dict[str, Any], board_id: str) -> list[tuple[str, str]]:
    """The rows of the new-ticket menu as (label, field): create, each field with its value, cancel."""
    rows = [("Create the ticket", "create")]
    rows.append((f"Description: {draft['description'][:40] or 'none'}", "description"))
    rows.append((f"Assignee: {draft['assignee'][1] if draft['assignee'] else 'automatic'}", "assignee"))
    rows.append((f"Priority: {draft['priority'] or 'default'}", "priority"))
    rows.append((f"Labels: {' '.join(draft['labels']) or 'none'}", "labels"))
    rows.append((f"Parent: {draft['parent'] or 'none'}", "parent"))
    if board_id:
        rows.append((f"Sprint: {draft['sprint'][1] if draft['sprint'] else 'backlog'}", "sprint"))
    rows.append((f"Status: {draft['status'] or 'as Jira creates it'}", "status"))
    return [*rows, ("Cancel", "cancel")]


def refuse_while_busy(board: "workboard.Board", cards: list[conf.Card]) -> bool:
    """Whether Jira still works on every one of `cards`. Then the bottom line says so and the caller does nothing, so that
    it asks for no text that would be thrown away."""
    if cards and all(c["key"] in board.busy for c in cards):
        board.notify(f"Jira is still working on {inflight.busy_names(cards)}. Try again in a moment.")
        return True
    return False


def neighbour_steps(board: "workboard.Board", cards: list[conf.Card], step: int) -> list[tuple[conf.Card, str]]:
    """For each card of `cards` that has a status `step` places along the board's statuses (1 is the next, -1 the previous),
    the pair (card, that status)."""
    order = board.order()
    return [
        (c, order[order.index(c["status"]) + step])
        for c in cards
        if c["status"] in order and 0 <= order.index(c["status"]) + step < len(order)
    ]


def move_by_step(board: "workboard.Board", steps: list[tuple[conf.Card, str]], allowed: dict[str, set[str]]) -> bool:
    """Makes the moves of `steps` (see neighbour_steps) that the workflow allows (see permitted_moves). Returns whether any
    card moved; when `steps` is not empty and none did, the bottom line says why."""
    moves = [(card, status) for card, status in steps if status in allowed[card["key"]]]
    if moves:
        transition(board, moves)
        return True
    if steps:
        board.notify(f"The workflow does not allow {steps[0][0]['key']} → {steps[0][1]}. M shows the statuses it allows.")
    return False


def common_statuses(cards: list[conf.Card], allowed: dict[str, set[str]], statuses: list[str]) -> list[str]:
    """The members of `statuses` that every one of `cards` may move to, in the order of `statuses`."""
    return [s for s in statuses if all(s in allowed[c["key"]] for c in cards)]


def new_draft(parent: str | None = None) -> dict[str, Any]:
    """An empty draft of a new ticket: the fields that the new-ticket menu fills in. `parent` is the key of its parent."""
    return {"description": "", "assignee": None, "priority": None, "labels": [], "parent": parent, "sprint": None, "status": None}


def finish_created(board: "workboard.Board", key: str, draft: dict[str, Any]) -> list[str]:
    """Sets the fields of the new ticket `key` that its creation cannot set (priority, sprint, status). Returns the fields
    that Jira did not set, each as a reason. Waits for Jira."""
    if not any(draft[f] for f in ("priority", "sprint", "status")):
        return []
    return writes.finish_new_ticket(board.me or jira.my_email(), key, draft)


def note_created(board: "workboard.Board", key: str | None, problems: list[str]) -> None:
    """Says on the bottom line that a ticket was created, and asks for a refresh. `key` is None when Jira did not say it."""
    if key is None:
        board.notify("Created a ticket, but Jira did not say its key")
    else:
        board.notify(f"Created {key}" + (f" · not set: {'; '.join(problems)}" if problems else ""))
    board.refresh_soon(None, keep=True)


def description_text(description: dict[str, Any] | None) -> tuple[bool, str]:
    """A ticket description (ADF) as (whether plain text keeps all of it, that plain text)."""
    return adf.plain_adf(description), "\n".join(adf.plain_lines(adf.parse(description)))


def new_ticket_problem(board: "workboard.Board") -> str:
    """Why a new ticket cannot be made on this board, or "" when it can."""
    return "" if board.settings.project else "Set the project option to create tickets"


def ticket_kinds(board: "workboard.Board", parent: str | None = None) -> list[str]:
    """The ticket types a new ticket can have on this board's project, the default first: the subtask types when `parent`
    is set. `board.project_info` must be loaded (see reads.load_project)."""
    return reads.ticket_types(board.project_info, board.settings.default_type, subtasks=bool(parent))


def set_draft_assignee(draft: dict[str, Any], chosen: tuple[str | None, dict[str, Any] | None] | None) -> None:
    """Puts the assignee of a picker's answer (see actions.choose_assignee) in the draft. Nothing changes without one."""
    if chosen and chosen[0]:
        draft["assignee"] = (chosen[0], (chosen[1] or {}).get("displayName") or chosen[0])


def set_draft_labels(draft: dict[str, Any], text: str | None) -> None:
    """Puts the labels in `text`, separated by spaces, in the draft. Nothing changes when `text` is None."""
    if text is not None:
        draft["labels"] = text.split()


def set_draft_parent(draft: dict[str, Any], text: str | None) -> None:
    """Puts the ticket key in `text` as the draft's parent, or none when it is not a ticket key."""
    key = (text or "").strip().upper()
    draft["parent"] = key if adf.TICKET_KEY.fullmatch(key) else None


def sprint_rows(sprints: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """The rows of the sprint picker as (label, id): the backlog (id "") first, then each sprint."""
    return [("Backlog (no sprint)", ""), *((f"{sp['name']} ({sp['state']})", str(sp["id"])) for sp in sprints)]


def set_draft_sprint(draft: dict[str, Any], sprints: list[dict[str, Any]], chosen: str | None) -> None:
    """Puts the sprint with the id `chosen` in the draft, or none for the backlog. Nothing changes when `chosen` is None."""
    if chosen is not None:
        draft["sprint"] = next(((str(sp["id"]), sp["name"]) for sp in sprints if str(sp["id"]) == chosen), None)


def create_new_ticket(board: "workboard.Board", kind: str, summary: str, draft: dict[str, Any]) -> str | None:
    """Creates a ticket in the board's project and returns its key, or None when Jira did not say it. Waits for Jira. The
    fields that creation cannot set follow with finish_created()."""
    return writes.create_ticket(board.settings.project, kind, summary, draft)


def submit_draft(
    board: "workboard.Board", kind: str, summary: str, draft: dict[str, Any], say: Callable[[str], None] = lambda text: None
) -> tuple[str | None, list[str]]:
    """Creates the ticket and sets the rest of its fields. Returns (key or None, the fields that were not set). `say`
    hears what it is doing. Waits for Jira; raises RuntimeError when the creation fails."""
    say("Creating ticket…")
    key = create_new_ticket(board, kind, summary, draft)
    if key is None:
        return None, []
    say(f"Setting the fields of {key}…")
    return key, finish_created(board, key, draft)


def load_sprints(board: "workboard.Board") -> list[dict[str, Any]]:
    """The active and future sprints of the board's Jira board, for moving tickets into one. Waits for Jira. Raises
    LookupError, with the text to show, when the settings name no board, and RuntimeError with the reason when Jira
    refuses. Needs the API token."""
    board_id = board.settings.env("BOARD")
    if not board_id:
        raise LookupError("Set the board option to move tickets between sprints")
    try:
        return reads.board_sprints(board.me or jira.my_email(), board_id)
    except (ValueError, KeyError) as e:
        raise RuntimeError(str(e)) from e


def load_priority_names(board: "workboard.Board") -> list[str]:
    """The priority names of the site: `board.priorities` when it holds them, else loaded. The caller keeps them in
    `board.priorities`. Waits for Jira. Raises RuntimeError with the reason."""
    if board.priorities:
        return board.priorities
    try:
        return reads.load_priorities(board.me or jira.my_email())
    except (ValueError, KeyError) as e:
        raise RuntimeError(str(e)) from e


def load_link_kinds(board: "workboard.Board") -> list[dict[str, str]]:
    """The link types of the site: `board.link_types` when it holds them, else loaded. The caller keeps them in
    `board.link_types`. Waits for Jira. Raises RuntimeError."""
    return board.link_types or reads.load_link_types()


def load_project_info(board: "workboard.Board") -> dict[str, Any]:
    """The project's record with its ticket types: `board.project_info` when it holds it, else loaded. The caller keeps it
    in `board.project_info`. Waits for Jira. Raises RuntimeError."""
    return board.project_info or reads.load_project(board.settings.project)
