"""Rex integration: status reports, the rex command and the agent sessions on cards."""

import base64
import contextlib
import json
import os
import re
import shutil
import sys
import time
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


def block_beside_board(board_block: str) -> str:
    """The block that has focus in the board's window once the board is hidden: the one that was active before the board came up.
    Waits up to two seconds, because the plugin hides the board a moment after `rex do jira_hide` returns, and until then the
    board itself has focus. Raises RuntimeError when no block takes the focus."""
    for _ in range(20):
        for window in json.loads(rex("session", "inspect", board_block, "--json"))["windows"]:
            if any(block["block_id"] == board_block for layer in window["layers"] for block in layer["blocks"]):
                focused = window.get("focused_block_id")
                if focused and focused != board_block:
                    return str(focused)
        time.sleep(0.1)
    raise RuntimeError("no block to place the pane beside")


def split_view(anchor: str, ticket_key: str) -> None:
    """Splits a pane to the right of block `anchor` that shows the details of `ticket_key` with the board's settings, and
    leaves the focus where it is. Raises RuntimeError when Rex cannot."""
    settings = [f"{name}={value}" for name, value in os.environ.items() if name == "PATH" or name.startswith("JIRA_BOARD_")]
    rex("split", "-b", anchor, "--focus=false", "--", "env", *settings, sys.executable, os.path.dirname(__file__), "view", ticket_key)


def open_in_pane(ticket_key: str) -> None:
    """Hides the board and shows the details of `ticket_key` in a new pane to the right of the block that was active before the
    board came up, and leaves the focus on that block. The pane runs the `view` mode of this program with the board's settings,
    and closes when the view does. Shows the board again when the pane cannot start. Raises RuntimeError, ValueError or KeyError
    when Rex cannot."""
    board_block = os.environ["REX_BLOCK"]
    hide_board()
    try:
        split_view(block_beside_board(board_block), ticket_key)
    except (RuntimeError, ValueError, KeyError):
        with contextlib.suppress(RuntimeError):
            rex("do", "jira_open")
        raise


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


LABEL_KEY = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9_]*-\d+(?!\w)")


def label_keys(label: object) -> list[str]:
    """The lower-case ticket keys that a session or tab label names, so "flex-123-fix-login" stands for flex-123."""
    return [key.lower() for key in LABEL_KEY.findall(str(label or ""))]


def agent_state(records: list[dict[str, Any]]) -> str:
    """The state of an agent session, from the program_status records of its terminals: the one that matters most
    (blocked, error, working, done, idle), or "open" when no program reported one."""
    states = [r["state"] for r in records if r.get("state") in STATE_RANK]
    return max(states, key=STATE_RANK.__getitem__) if states else "open"


_claude_names: dict[str, tuple[int, str]] = {}  # path: (its mtime, the name in it), so an unchanged file is not read again


def claude_name(pid: object) -> str:
    """The name of the Claude Code agent with process id `pid`, from its entry in the Claude folder, or "" when there is none."""
    folder = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    try:
        path = os.path.join(folder, "sessions", f"{int(str(pid))}.json")
        changed = os.stat(path).st_mtime_ns
        known = _claude_names.get(path)
        if known and known[0] == changed:
            return known[1]
        with open(path) as f:
            name = str(json.load(f).get("name") or "")
    except (OSError, ValueError, AttributeError):
        return ""
    if len(_claude_names) > 500:  # process ids of agents that ended
        _claude_names.clear()
    _claude_names[path] = (changed, name)
    return name


def agent_places() -> list[dict[str, Any]]:
    """The terminals of every Rex session, as {"session", "block", "keys", "state", "label", "app", "msg", "title"}.

    `label` is the label of the session. `app` and `msg` come from the program status record that matters most. `keys` holds
    the lower-case ticket keys that the session label, the tab label, the terminal's title (which agents such as OpenCode and
    Claude Code set to their session title) or the name of the Claude Code agent in the terminal names (see label_keys).
    `state` is what the programs of the terminal report to Rex (Program Status Protocol, see agent_state). A session whose
    terminals Rex does not list has one place with an empty "block"."""
    sessions = json.loads(rex("ls", "--json"))["sessions"]

    def blocks_of(session: dict[str, Any]) -> list[dict[str, Any]]:
        with contextlib.suppress(RuntimeError, ValueError, KeyError):  # a session that closes while we look
            return json.loads(rex("block", "ls", "-s", session["session_id"], "--json"))["blocks"]
        return []

    places = [
        {
            "session": session["session_id"],
            "block": block.get("block_id", ""),
            "keys": set(label_keys(session.get("label"))) | set(label_keys(block.get("label"))),
            "state": "open",
            "label": session.get("label") or "",
            "block_label": block.get("label") or "",
            "app": "",
            "msg": "",
            "title": "",
        }
        for session, blocks in zip(sessions, conf.side_by_side(blocks_of, sessions), strict=True)
        for block in blocks or [{}]
    ]

    def look(place: dict[str, Any]) -> None:
        def call(method: str) -> dict[str, Any]:
            args = json.dumps({"block_id": place["block"], "method": method, "args": {}})
            with contextlib.suppress(RuntimeError, ValueError):  # a block that is not a terminal has no such method
                return json.loads(rex("api", "call", "-s", place["session"], "block.method", args))
            return {}

        records = call("program_status").get("records") or []
        place["state"] = agent_state(records)
        top = max((r for r in records if r.get("state") in STATE_RANK), key=lambda r: STATE_RANK[r["state"]], default={})
        place["app"] = str(top.get("app") or top.get("effective_app") or "")
        place["msg"] = str(top.get("msg") or "")
        place["title"] = str(call("title").get("title") or "")
        place["keys"].update(label_keys(place["title"]))
        place["keys"].update(key for record in records for key in label_keys(claude_name((record.get("owner") or {}).get("pid"))))

    conf.side_by_side(look, [place for place in places if place["block"]])
    return places


def look_at_agents(keys: Iterable[str]) -> dict[str, conf.AgentInfo]:
    """The agent sessions of the tickets `keys`, as {key: AgentInfo}: Rex sessions and tabs whose label names the ticket key,
    and terminals whose title or Claude Code agent name does (see agent_places)."""
    wanted = {k.lower(): k for k in keys}
    found: dict[str, conf.AgentInfo] = {}
    for place in agent_places():
        for lower in place["keys"] & wanted.keys():
            key = wanted[lower]
            if key not in found or STATE_RANK.get(place["state"], -1) > STATE_RANK.get(found[key]["state"], -1):
                found[key] = {
                    "state": place["state"],
                    "app": place["app"],
                    "session": place["label"],
                    "title": place["title"],
                    "msg": place["msg"],
                }
    return found


def start_agent_look(board: "workboard.Board", now: float) -> None:
    """Looks at the agent sessions of the cards in the background, every AGENTS_EVERY seconds, inside Rex only. Not while
    the window is hidden (`conf.HIDDEN`), and not while the last look still runs: each look starts a `rex` process for
    every terminal."""
    if not os.environ.get("REX_BLOCK") or conf.HIDDEN or now - board.agents_at < AGENTS_EVERY or not board.cards:
        return
    if board.agents_worker and board.agents_worker.is_alive():
        return
    board.agents_at = now
    keys = [c["key"] for c in board.cards]

    def work() -> None:
        with contextlib.suppress(RuntimeError, ValueError, KeyError):  # no rex, or Rex did not answer: keep the marks from the last look
            board.agents_pending = look_at_agents(keys)

    board.agents_worker = conf.background(work)


def launch_agent(board: "workboard.Board", card: conf.Card, ask: launch.Asker, suffix: str = "", repo: str | None = None) -> None:
    """Switches to the agent session of the ticket: a Rex session or tab named after it, or one that runs an agent named
    after it (see agent_places). A new session also shows the ticket's details in a pane to the right of the agent, as `v`
    does, with the focus on the agent. Starts a session (or, with agent_layout "tab", a tab) named after the ticket first when there
    is none, with what `ask` returns (see launch.Asker).

    With a `suffix`, such as "-review", it is another session of the ticket: it is the one whose label is the key and the
    suffix, so it does not stand in for the ticket's own session.

    The board hides as soon as it is settled what to start, before the session or tab loads, so it does not stay on
    screen while the agent starts. When starting fails, the board shows again with the reason."""
    label = card["key"].lower() + suffix
    in_tab = conf.env("AGENT_LAYOUT", "session") == "tab"
    hidden = False
    try:
        existing = next(
            (place for place in agent_places() if (label in (place["label"], place["block_label"]) if suffix else label in place["keys"])),
            None,
        )
        if existing is None:
            chosen = ask()
            if chosen is None:
                return
            hide_board()
            hidden = True
            agent, argv = chosen
            if in_tab:
                rex("run", "--label", label, "-c", repo or board.settings.repo, "--", *argv)
                board.notify(f"Started {launch.agent_label(agent)} in a tab, {label}")
                return
            created = json.loads(
                rex("new", label, "-c", repo or board.settings.repo, "--window", launch.agent_label(agent), "--json", "--", *argv)
            )
            target = created["session_id"]
            board.notify(f"Started {launch.agent_label(agent)} in session {label}")
            for agent_block in (created.get("initial_windows") or [{}])[0].get("block_ids", [])[:1]:
                try:
                    split_view(agent_block, card["key"])
                except RuntimeError as e:
                    board.notify(f"Started {launch.agent_label(agent)} in session {label}, but could not open the ticket in a pane: {e}")
        else:
            hide_board()
            hidden = True
            target = existing["session"]
            board.notify(f"{'Tab' if in_tab else 'Session'} {label} already exists")
        select_session(target)
        if in_tab and existing and existing["block"]:
            rex("focus", existing["block"])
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
    """A request from a palette action of the Rex plugin, such as {"open": "ABC-1"}, or None. Taking it removes it. The file
    is renamed first, so a request that the plugin writes while the board reads is kept for the next call, and the one read
    cannot come back."""
    taken = cache.temp_path(request_file())
    try:
        os.replace(request_file(), taken)
    except OSError:
        return None
    try:
        with open(taken) as f:
            request = json.load(f)
    except (OSError, ValueError):
        request = None
    with contextlib.suppress(OSError):
        os.remove(taken)
    return request if isinstance(request, dict) else None


def apply_request(board: "workboard.Board", request: dict[str, Any], now: float) -> tuple[str, bool]:
    """Acts on a request of the Rex plugin, as far as the board itself goes: "workdir" sets the folder where agents start
    when `repo` is not set, "hidden" says the window is hidden, "shown" says the board was hidden and is shown again, so it
    refreshes when its data is older than OPEN_REFRESH seconds, "toggle_unassigned" hides or shows the "unassigned" line,
    and "select" or "open" selects a card (after the first refresh, when it is not loaded yet). Returns what the frontend
    does next: (the ticket key to open, also one that is not on the board, or "", and whether to start a new ticket)."""
    if isinstance(request.get("workdir"), str) and os.path.isdir(request["workdir"]):
        conf.WORKDIR = request["workdir"]
    if request.get("hidden"):
        conf.HIDDEN = True
    if request.get("shown"):
        conf.HIDDEN = False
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
