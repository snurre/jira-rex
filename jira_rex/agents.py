"""Coding agents that `i` starts on a ticket: the questions it asks and the marks it draws. The starting is in `launch`."""

import curses

from . import conf, launch, popups, rexio, term, workboard

AGENT_MARKS = {"working": ("", 6), "blocked": ("?", 1), "error": ("!", 2), "done": ("✓", 4), "idle": ("◆", 5), "open": ("◆", 5)}


def agent_mark(state: str, now: float) -> tuple[str, int]:
    """The mark of a card whose ticket has an agent session, as (glyph, colour pair): a spinner while the agent works,
    ? when it waits for you, ! after an error, ✓ when it is done, ◆ when it is open and says nothing. ("", 0) without
    a session."""
    if state not in AGENT_MARKS:
        return "", 0
    glyph, color = AGENT_MARKS[state]
    return (glyph or term.spinner(now)), color


def choose_agent(screen: curses.window, board: "workboard.Board") -> str | None:
    """The agent `i` starts. The `agent` option when it names one; with "auto", the one installed agent, or, with several,
    the one chosen from a list that starts with the agent used last. Returns None when there is none or it is cancelled."""
    try:
        found = launch.agent_or_choices()
    except RuntimeError as e:
        board.msg = str(e)
        return None
    if isinstance(found, str):
        return found
    chosen = popups.pick(screen, "Start which agent?", found)
    if chosen:
        launch.remember_agent(chosen)
    return chosen


def ask_agent(screen: curses.window, board: "workboard.Board", card: conf.Card) -> tuple[str, list[str]] | None:
    """Asks which agent to start on the ticket when that is not settled, then for optional extra instructions. Returns
    (agent, command), or None when cancelled."""
    agent = choose_agent(screen, board)
    if agent is None:
        return None
    extra = popups.ask(screen, f"{card['key']}: extra instructions for {launch.agent_label(agent)} (optional)")
    if extra is None:
        return None
    return agent, launch.agent_argv(agent, launch.agent_prompt(card, extra))


def start_agent(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """`i`: switches to the agent session of the ticket, or starts one after asking which agent to use (see
    rexio.launch_agent). Outside Rex, the agent runs in this terminal, and the board shows again when it ends."""
    ask = lambda: ask_agent(screen, board, card)  # noqa: E731
    if rexio.in_rex():
        rexio.launch_agent(board, card, ask)
    else:
        launch.run_here(board, ask, lambda: term.outside_curses(screen))
