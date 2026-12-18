"""Coding agents that `i` starts on a ticket: the questions it asks and the marks it draws. The starting is in `launch`."""

import curses

from . import conf, launch, popups, rexio, term, ticket, workboard

AGENT_MARKS = {"working": ("", 6), "blocked": ("?", 1), "error": ("!", 2), "done": ("✓", 4), "idle": ("◆", 5), "open": ("◆", 5)}


AGENT_ICONS = {"claude": "✻", "opencode": "▣"}  # by a word in the program's name


AGENT_FRAMES = {"claude": "·✢✳∗✻✽", "opencode": "⬝▫▪■"}  # the frames that the agent's own spinner turns through


def agent_frame(app: str, now: float) -> str:
    """The frame of the spinner of the agent program `app` at time `now`: its own frames, played forward and back, or the
    board's throbber for a program with none."""
    frames = next((f for word, f in AGENT_FRAMES.items() if word in app.lower()), "")
    if not frames:
        return term.spinner(now)
    cycle = frames + frames[-2:0:-1]
    return cycle[int(now * 7) % len(cycle)]


def agent_icon(app: str) -> str:
    """The icon of the agent program `app` (the name it reports to Rex, such as "claude-code"), or "" when it has none."""
    return next((icon for word, icon in AGENT_ICONS.items() if word in app.lower()), "")


def agent_mark(state: str, now: float, app: str = "") -> tuple[str, int]:
    """The mark of a card whose ticket has an agent session, as (glyph, colour pair): the agent's own spinner while it
    works (see agent_frame), ? when it waits for you, ! after an error, ✓ when it is done, and when it is open or idle the agent's icon (see
    agent_icon), or ◆ for an agent with none. ("", 0) without a session."""
    if state not in AGENT_MARKS:
        return "", 0
    glyph, color = AGENT_MARKS[state]
    if glyph == "◆":
        glyph = agent_icon(app) or glyph
    return (glyph or agent_frame(app, now)), color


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
    """Asks which agent to start on the ticket when that is not settled, then its model and effort when it has such choices,
    then for optional extra instructions, in a dialog that shows the prompt and lets Tab edit it for every ticket (see
    launch.save_prompt). Returns (agent, command), or None when cancelled."""
    agent = choose_agent(screen, board)
    if agent is None:
        return None
    chosen = {}
    for kind in ("model", "effort"):
        rows = launch.flag_choices(agent, kind)
        if rows:
            value = popups.pick(screen, f"{launch.agent_label(agent)} {kind}?", rows)
            if value is None:
                return None
            launch.remember_flag(agent, kind, value)
            chosen[kind] = value

    def edit_prompt() -> str:
        edited = popups.edit_text(screen, board, "prompt", launch.prompt_template(), ".md")
        if edited is not None:
            launch.save_prompt(edited)
        return launch.agent_prompt(card)

    title = f"{card['key']}: extra instructions for {launch.agent_label(agent)} (optional)"
    extra = popups.ask(screen, title, context=launch.agent_prompt(card), edit=edit_prompt)
    if extra is None:
        return None
    return agent, launch.agent_argv(agent, launch.agent_prompt(card, extra), **chosen)


def start_review(screen: curses.window, board: "workboard.Board", card: conf.Card, pull: "ticket.PullRequest") -> None:
    """Starts a Claude Code session, named after the ticket and "-review", that runs `/code-review` on the pull request `pull`
    in the local clone of its repository (see launch.pull_repo_dir), or switches to it when it exists. Claude Code only,
    because the command is its own. Where the session runs is the same as for start_agent."""
    if "claude" not in launch.installed_agents():
        board.msg = "Claude Code is not installed, and /code-review is its command"
        return
    ask = lambda: ("claude", launch.agent_argv("claude", f"/code-review {pull.url}"))  # noqa: E731
    repo = launch.pull_repo_dir(pull.url, board.settings.repo)
    if rexio.in_rex():
        rexio.launch_agent(board, card, ask, "-review", repo)
    else:
        launch.run_here(board, ask, lambda: term.outside_curses(screen), repo)


def start_agent(screen: curses.window, board: "workboard.Board", card: conf.Card) -> None:
    """`i`: switches to the agent session of the ticket, or starts one after asking which agent to use (see
    rexio.launch_agent). Outside Rex, the agent runs in this terminal, and the board shows again when it ends."""
    ask = lambda: ask_agent(screen, board, card)  # noqa: E731
    if rexio.in_rex():
        rexio.launch_agent(board, card, ask)
    else:
        launch.run_here(board, ask, lambda: term.outside_curses(screen))
