"""Rex integration: status reports, the rex command and the agent sessions on cards."""

import base64
import contextlib
import json
import os
import re
import shutil
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from . import adf, boardsync, cache, conf, jira, launch

if TYPE_CHECKING:
    from . import workboard

STATUS: bool = False  # set when the board runs in a Rex terminal; it then reports its state with OSC 7501
_status = [None]  # the last state reported, so a report goes out only when it changes


def status_report(state: str, msg: str = "", kind: str = "") -> bytes:
    """The OSC 7501 escape sequence that tells Rex what the board is doing: idle, working, blocked (waiting on the user,
    `kind` such as auth) or error, with a one-line `msg`. See Rex's Program Status Protocol."""
    text = " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", msg).split())[:200]
    pairs = [f"state={state}", "app=jira-rex"]
    if kind:
        pairs.append(f"kind={kind}")
    if text:
        pairs.append("msg=" + base64.b64encode(text.encode()).decode())
    return b"\x1b]7501;" + ":".join(pairs).encode() + b"\x1b\\"


def report_status(state: str, msg: str = "", kind: str = "") -> None:
    """Tells Rex the board's state, when it changed since the last report. Does nothing outside a Rex terminal."""
    if not STATUS or _status[0] == (state, msg, kind):
        return
    _status[0] = (state, msg, kind)
    with contextlib.suppress(OSError):
        os.write(1, status_report(state, msg, kind))


def board_status(board: "workboard.Board") -> tuple[str, str, str]:
    """The state the board reports to Rex, as (state, msg, kind): working while it loads or Jira works on a card, blocked
    when a login is needed, error when the last refresh failed, else idle."""
    if board.busy:
        keys = ", ".join(sorted(board.busy)[:3])
        return "working", f"Updating {keys} in Jira", ""
    if board.worker and board.worker.is_alive():  # a refresh that ended behind a popup waits there, but is not working
        return "working", f"Refreshing {board.name}", ""
    if board.error:
        needed = jira.auth_kind(board.error)
        if needed:
            return (
                "blocked",
                f"Log in to Jira: {'acli is logged out' if needed == 'acli' else 'the API token is missing or rejected'}",
                "auth",
            )
        return "error", board.error, ""
    return "idle", "", ""


def rex_binary() -> str:
    """The rex command: from PATH, else from REX_BIN_DIR, which Rex sets in its terminals but does not put on PATH."""
    found = shutil.which("rex")
    if found:
        return found
    candidate = os.path.join(os.environ.get("REX_BIN_DIR", ""), "rex")
    return candidate if os.environ.get("REX_BIN_DIR") and os.access(candidate, os.X_OK) else "rex"


def rex(*args: str) -> str:
    return jira.run_tool(rex_binary(), *args)


def hide_board() -> None:
    """Hides the board's floating window through the plugin's jira_hide action. The board keeps running, so it opens again
    at once, as it was. Raises RuntimeError when Rex cannot."""
    rex("do", "jira_hide")


def select_session(session_id: str) -> None:
    """Shows Rex session `session_id` in the Rex app. Raises RuntimeError, KeyError or ValueError when Rex cannot."""
    scope = ["-s", os.environ["REX_BLOCK"]] if "REX_BLOCK" in os.environ else []
    clients = json.loads(rex("client", "ls", "--json", *scope))["clients"]
    app = next((x["client_id"] for x in clients if x["info"].get("kind") == "app"), None)
    if app:
        rex("-C", app, "do", "session.select", f"session_id={session_id}")


def palette_items(entries: list[dict[str, Any]]) -> list[dict[str, str]]:
    """The entries as rex.ui.pick items."""
    items = []
    for e in entries:
        item = {"id": e["value"], "title": e["name"]}
        if e.get("email"):
            item["subtitle"] = e["email"]
        if e.get("detail"):
            item["detail"] = e["detail"]
        if e.get("person") or e["value"] == "@me":
            item["icon"] = "person"
        items.append(item)
    return items


def rex_pick(title: str, items: list[dict[str, str]], allow_other: bool = False) -> str | dict[str, str] | None:
    """Asks in the Rex command palette, through the plugin's jira_pick action.

    Returns the chosen id, {"text": ...} for typed text, or None when cancelled. Raises RuntimeError when Rex cannot ask.
    """
    args = {"title": title, "items": items, "allow_other": allow_other, "placeholder": "Filter people"}
    out = rex("--timeout", "300s", "do", "jira_pick", "--args", json.dumps(args))
    try:
        result = json.loads(out)
    except ValueError as e:
        raise RuntimeError(f"unexpected answer from rex: {out[:80]!r}") from e
    if result.get("cancelled"):
        if result.get("reason") in (None, "cancelled", "timeout"):
            return None
        raise RuntimeError(f"Rex cannot ask: {result['reason']}")
    return {"text": result["text"]} if "text" in result else result["id"]


AGENTS_EVERY = 8  # seconds between looks at the agent sessions of the tickets on show
STATE_RANK = {"blocked": 4, "error": 3, "working": 2, "done": 1, "idle": 0}  # the state that matters most wins


def agent_state(records: list[dict[str, Any]]) -> str:
    """The state of an agent session, from the program_status records of its terminals: the one that matters most
    (blocked, error, working, done, idle), or "open" when no program reported one."""
    states = [r["state"] for r in records if r.get("state") in STATE_RANK]
    return max(states, key=STATE_RANK.__getitem__) if states else "open"


def own_blocks() -> list[dict[str, Any]]:
    """The blocks (panes and tabs) of the Rex session the board runs in. `rex block ls --json` needs a session, and the
    board's own block (REX_BLOCK) stands for the session that holds it."""
    block = os.environ.get("REX_BLOCK")
    if not block:
        raise RuntimeError("the board does not run in a Rex terminal")
    return json.loads(rex("block", "ls", "-s", block, "--json"))["blocks"]


def look_at_agents(keys: Iterable[str]) -> dict[str, str]:
    """The agent sessions of the tickets `keys`, as {key: state}: Rex sessions and tabs labelled with the ticket key in
    lower case, and the state their programs report to Rex (Program Status Protocol)."""
    wanted = {k.lower(): k for k in keys}
    found = {}
    sessions, blocks = conf.side_by_side(lambda load: load(), [lambda: json.loads(rex("ls", "--json"))["sessions"], own_blocks])
    places = [(x["session_id"], x["label"], None) for x in sessions if x.get("label") in wanted]
    places += [(None, x["label"], x["block_id"]) for x in blocks if x.get("label") in wanted]

    def place_state(place: tuple[str | None, str, str | None]) -> str:
        session, _, block = place
        scope = session or os.environ.get("REX_BLOCK", "")
        inside = [block] if block else [x["block_id"] for x in json.loads(rex("block", "ls", "-s", session or "", "--json"))["blocks"]]

        def status(one: str) -> list[dict[str, Any]]:
            args = json.dumps({"block_id": one, "method": "program_status", "args": {}})
            with contextlib.suppress(RuntimeError, ValueError):  # a block that is not a terminal has no program status
                return json.loads(rex("api", "call", "-s", scope, "block.method", args)).get("records") or []
            return []

        return agent_state([record for records in conf.side_by_side(status, inside) for record in records])

    for (_, label, _), state in zip(places, conf.side_by_side(place_state, places), strict=True):
        key = wanted[label]
        found[key] = max(found.get(key, state), state, key=lambda state: STATE_RANK.get(state, -1))
    return found


def start_agent_look(board: "workboard.Board", now: float) -> None:
    """Looks at the agent sessions of the cards in the background, every AGENTS_EVERY seconds, inside Rex only."""
    if not os.environ.get("REX_BLOCK") or now - board.agents_at < AGENTS_EVERY or not board.cards:
        return
    board.agents_at = now
    keys = [c["key"] for c in board.cards]

    def work() -> None:
        with contextlib.suppress(RuntimeError, ValueError, KeyError):  # no rex, or Rex did not answer: keep the marks from the last look
            board.agents_pending = look_at_agents(keys)

    conf.background(work)


def launch_agent(board: "workboard.Board", card: conf.Card, ask: launch.Asker) -> None:
    """Switches to the agent session of the ticket, a Rex session (or, with agent_layout "tab", a tab) named after it.
    Starts it first when there is none, with what `ask` returns (see launch.Asker).

    The board hides as soon as it is settled what to start, before the session or tab loads, so it does not stay on
    screen while the agent starts. When starting fails, the board shows again with the reason."""
    label = card["key"].lower()
    in_tab = conf.env("AGENT_LAYOUT", "session") == "tab"
    hidden = False
    try:
        if in_tab:
            existing = next((x["block_id"] for x in own_blocks() if x.get("label") == label), None)
        else:
            existing = next((x["session_id"] for x in json.loads(rex("ls", "--json"))["sessions"] if x.get("label") == label), None)
        if existing is None:
            chosen = ask()
            if chosen is None:
                return
            hide_board()
            hidden = True
            agent, argv = chosen
            if in_tab:
                rex("run", "--label", label, "-c", board.settings.repo, "--", *argv)
                board.notify(f"Started {launch.agent_label(agent)} in a tab, {label}")
                return
            target = json.loads(rex("new", label, "-c", board.settings.repo, "--window", launch.agent_label(agent), "--json", "--", *argv))[
                "session_id"
            ]
            board.notify(f"Started {launch.agent_label(agent)} in session {label}")
        else:
            hide_board()
            hidden = True
            target = existing
            board.notify(f"{'Tab' if in_tab else 'Session'} {label} already exists")
        if in_tab:
            rex("focus", target)
            return
        select_session(target)
    except (RuntimeError, KeyError, ValueError) as e:
        board.notify(f"Agent session for {card['key']} failed: {e}")
        if hidden:
            with contextlib.suppress(RuntimeError):
                rex("do", "jira_open")


def in_rex() -> bool:
    """Whether the board runs in a Rex terminal."""
    return bool(os.environ.get("REX_BLOCK"))


def own_session() -> str:
    """The id of the Rex session this board runs in, or "" outside Rex or when Rex does not say."""
    if not in_rex():
        return ""
    with contextlib.suppress(RuntimeError, ValueError):
        return str(json.loads(rex("whoami", "--json")).get("session_id", ""))
    return ""


def on_tick(board: "workboard.Board", now: float) -> None:
    """What the board does for Rex on each tick (see workboard.TICK_HOOKS): looks at the agent sessions of its cards and
    reports its state."""
    start_agent_look(board, now)
    report_status(*board_status(board))


def request_file() -> str:
    return os.path.join(cache.cache_dir(), "request.json")


def take_request() -> dict[str, Any] | None:
    """A request from a palette action of the Rex plugin, such as {"open": "ABC-1"}, or None. Reading it removes it."""
    try:
        with open(request_file()) as f:
            request = json.load(f)
        os.remove(request_file())
    except (OSError, ValueError):
        return None
    return request if isinstance(request, dict) else None


def apply_request(board: "workboard.Board", request: dict[str, Any], now: float) -> tuple[str, bool]:
    """Acts on a request of the Rex plugin, as far as the board itself goes: "shown" says the board was hidden and is shown
    again, so it refreshes when its data is older than OPEN_REFRESH seconds, "toggle_unassigned" hides or shows the "unassigned"
    line, and "select" or "open" selects a card (after
    the first refresh, when it is not loaded yet). Returns what the frontend does next: (the ticket key to open, also one
    that is not on the board, or "", and whether to start a new ticket)."""
    if request.get("shown") and boardsync.due_for_refresh(board, now, conf.OPEN_REFRESH):
        board.start_fetch(board.msg, keep=True)
    if request.get("toggle_unassigned"):
        board.toggle_unassigned()
    key = str(request.get("open") or request.get("select") or "").upper()
    if key and not adf.TICKET_KEY.fullmatch(key):
        board.notify(f"Not a ticket key: {key[:30]}")
        return "", False
    if key and not board.select(key):
        board.wanted = key
    if request.get("open"):
        return key, False
    return "", bool(request.get("new"))
