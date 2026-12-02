"""The keys that act on a ticket, the same on the board and in the details view: copy, open, the agent, and the uppercase
keys that change it in Jira."""

import curses
from collections.abc import Callable

from . import actions, agents, changes, conf, jira, keymap, popups, rexio, ticket, workboard

TicketHandler = Callable[[curses.window, "workboard.Board", conf.Card, list[conf.Card], int], None]


def on_step_status(screen: curses.window, board: "workboard.Board", card: conf.Card, many: list[conf.Card], keypress: int) -> None:
    """`H` and `L`: moves each card to the previous or next status that its workflow allows."""
    steps = changes.neighbour_steps(board, many, 1 if keypress in (ord("L"), keymap.SHIFT_RIGHT) else -1)
    allowed = actions.allowed_moves(screen, board, [c for c, _ in steps]) if steps else {}
    if allowed is not None and changes.move_by_step(board, steps, allowed):
        board.marked.clear()


def on_move_status(screen: curses.window, board: "workboard.Board", card: conf.Card, many: list[conf.Card], keypress: int) -> None:
    """`M`: asks for a status that every card may move to, and moves them."""
    allowed = actions.allowed_moves(screen, board, many)
    if allowed is None:
        return
    options = [(o, o) for o in changes.common_statuses(many, allowed, board.order())]
    if not options:
        board.msg = f"The workflow allows no status that all {len(many)} tickets can move to"
        return
    status = popups.pick(screen, f"{card['key']} →" if len(many) == 1 else f"{len(many)} tickets →", options)
    if status:
        changes.transition(board, [(card, status) for card in many])
        board.marked.clear()


def on_assign(screen: curses.window, board: "workboard.Board", card: conf.Card, many: list[conf.Card], keypress: int) -> None:
    """`A`: asks who to assign to, and assigns the cards."""
    chosen = actions.choose_assignee(screen, board, f"{card['key']} assignee" if len(many) == 1 else f"Assignee of {len(many)} tickets")
    if chosen:
        changes.assign(board, many, *chosen)
        board.marked.clear()


def on_priority(screen: curses.window, board: "workboard.Board", card: conf.Card, many: list[conf.Card], keypress: int) -> None:
    """`P`: asks for a priority and sets it on the cards."""
    actions.set_priority(screen, board, many)
    board.marked.clear()


def on_flag(screen: curses.window, board: "workboard.Board", card: conf.Card, many: list[conf.Card], keypress: int) -> None:
    """`!`: flags the cards, or removes the flag when all of them have it."""
    changes.toggle_flag(board, many)
    board.marked.clear()


def on_labels(screen: curses.window, board: "workboard.Board", card: conf.Card, many: list[conf.Card], keypress: int) -> None:
    """`T`: adds or removes a label on the cards."""
    actions.edit_labels(screen, board, many)
    board.marked.clear()


def on_sprint(screen: curses.window, board: "workboard.Board", card: conf.Card, many: list[conf.Card], keypress: int) -> None:
    """`S`: moves the cards to a sprint or the backlog."""
    actions.move_to_sprint(screen, board, many)
    board.marked.clear()


def on_review(screen: curses.window, board: "workboard.Board", card: conf.Card, many: list[conf.Card], keypress: int) -> None:
    """`c`: starts a code review agent when the ticket has an open pull request, and says so when it has none."""
    pulls = actions.try_wait_for(screen, board, f"Looking for a pull request of {card['key']}…", lambda: ticket.open_pulls(card["key"]))
    if pulls is None:
        return
    if not pulls:
        board.msg = f"{card['key']} has no open pull request"
        return
    agents.start_review(screen, board, card, pulls[0])


def on_pane(screen: curses.window, board: "workboard.Board", card: conf.Card, many: list[conf.Card], keypress: int) -> None:
    """`v`: hides the board and shows the ticket in a pane to the right. It needs Rex."""
    if not rexio.in_rex():
        board.msg = "Showing a ticket in a pane needs Rex"
        return
    try:
        rexio.open_in_pane(card["key"])
    except (RuntimeError, ValueError, KeyError) as e:
        board.msg = f"Could not open {card['key']} in a pane: {e}"


TICKET_HANDLERS: dict[str, TicketHandler] = {
    "review_pr": on_review,
    "copy_menu": lambda screen, board, card, many, keypress: actions.copy_menu(screen, board, card),
    "copy_url": lambda screen, board, card, many, keypress: actions.copy(board, jira.ticket_url(card["key"])),
    "open_in_browser": lambda screen, board, card, many, keypress: actions.open_url(board, jira.ticket_url(card["key"])),
    "open_in_pane": on_pane,
    "start_agent": lambda screen, board, card, many, keypress: agents.start_agent(screen, board, card),
    "step_status": on_step_status,
    "move_status": on_move_status,
    "assign": on_assign,
    "priority": on_priority,
    "flag": on_flag,
    "labels": on_labels,
    "sprint": on_sprint,
    "comment": lambda screen, board, card, many, keypress: actions.comment(screen, board, card),
    "summary": lambda screen, board, card, many, keypress: actions.edit_summary(screen, board, card),
    "description": lambda screen, board, card, many, keypress: actions.edit_description(screen, board, card),
    "watch": lambda screen, board, card, many, keypress: changes.toggle_watch(board, card),
    "link": lambda screen, board, card, many, keypress: actions.link_ticket(screen, board, card),
    "unlink": lambda screen, board, card, many, keypress: actions.unlink_ticket(screen, board, card),
}


def ticket_action(screen: curses.window, board: "workboard.Board", card: conf.Card, many: list[conf.Card], keypress: int) -> bool:
    """The keys that act on a ticket, the same on the board and in the details view: copy (y, u), open in the browser (o),
    start the agent (i), and the uppercase keys that change it in Jira. `many` is what the commands with `many` change: the
    marked cards on the board, or just `card`. Returns whether `keypress` is one of these keys. A key that takes the user
    away from the board (`Command.leaves`) clears the search, so the board is as new when the user comes back.

    A key that changes Jira does nothing while Jira still works on every card it would change, and says so, before it
    asks anything, so that no text the user types is thrown away."""
    command = keymap.COMMAND_OF_KEY.get(keypress)
    if command is None or not command.ticket:
        return False
    if command.changes_jira and changes.refuse_while_busy(board, many if command.many else [card]):
        return True
    TICKET_HANDLERS[command.name](screen, board, card, many, keypress)
    if command.leaves:
        board.forget_search()
    return True
