"""Settings from the environment (set by the Rex plugin from its options) or the config file, projects, and constants."""

import concurrent.futures
import json
import os
import re
import threading
import tomllib
from collections.abc import Callable, Iterable
from typing import Any, NotRequired, TypedDict, TypeVar, cast

from . import system

os.environ["PATH"] = os.pathsep.join([*system.tool_folders(), os.environ.get("PATH", "")])
os.environ.setdefault("ESCDELAY", "25")


class AgentInfo(TypedDict):
    """What the board knows of the agent session of a ticket, from Rex: its state (see rexio.agent_state), the program that
    reports it (`app`), the label of the Rex session, the terminal's title and the line the program says it is busy with.
    Each text is empty when Rex does not say."""

    state: str
    app: str
    session: str
    title: str
    msg: str


class Card(TypedDict):
    """A ticket as the board holds it. `group` is the sprint or backlog it was loaded from."""

    key: str
    summary: str
    status: str
    category: str
    assignee: dict[str, Any] | None
    type: str
    subtask: bool
    priority: str | None
    labels: list[str]
    flagged: bool
    parent: dict[str, str] | None
    group: NotRequired[str]


def set_fields(card: Card, fields: dict[str, Any]) -> None:
    """Sets `fields` (values by card field name) on `card`. For changes that name their fields at run time."""
    cast("dict[str, Any]", card).update(fields)


Settings = dict[str, Any]  # one project's settings by upper-case name

ACTIVE: Settings = {}  # settings of the project on show, by upper-case name. They win over the JIRA_BOARD_* variables.


def env(name: str, default: str = "") -> str:
    return str(ACTIVE.get(name) or "").strip() or os.environ.get(f"JIRA_BOARD_{name}", "").strip() or default


# The options of the config file, by the names of the Rex plugin's `opts`. A project's own options never fall back to the
# top level; the inherited ones do, as in the plugin.
PROJECT_OPTIONS = ("name", "project", "jql", "backlog_jql", "board", "columns")
INHERITED_OPTIONS = ("done", "done_days", "repo", "default_type")
GLOBAL_OPTIONS = (
    "site",
    "email",
    "auth",
    "picker",
    "visible",
    "refresh",
    "agent",
    "agent_layout",
    "repos",
    "prompt",
    "editor",
    "icons",
    "labels",
    "hide_unassigned",
)
PLUGIN_OPTIONS = ("key", "bounds", "label", "script", "uv")  # for the Rex plugin only; the board ignores them


def config_file() -> str:
    """The board's config file: JIRA_BOARD_CONFIG, else jira-rex/config.toml in the system's config folder."""
    return os.environ.get("JIRA_BOARD_CONFIG") or os.path.join(system.config_base(), "jira-rex", "config.toml")


def option_text(name: str, value: object) -> str:
    """An option as the text of its JIRA_BOARD_* variable. Raises ValueError for a value of the wrong kind."""
    if name == "columns" and isinstance(value, list):
        parts = []
        for column in value:
            if isinstance(column, str):
                parts.append(column)
            elif isinstance(column, list) and len(column) == 2 and isinstance(column[1], list):
                parts.append(f"{column[0]}:{','.join(map(str, column[1]))}")
            else:
                raise ValueError(f"columns: {column!r} is not a status name or [title, [status, ...]]")
        return "|".join(parts)
    if name == "done" and isinstance(value, list):
        return ",".join(map(str, value))
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str | int):
        return str(value)
    raise ValueError(f"{name}: {value!r} is not a text, a number or true/false")


def project_variables(source: dict[str, Any], options: dict[str, Any]) -> dict[str, str]:
    """One project's settings, by upper-case name, from a project's options and the top-level ones."""
    unknown = set(source) - {*PROJECT_OPTIONS, *INHERITED_OPTIONS, *(GLOBAL_OPTIONS if source is options else ())}
    unknown -= {"projects", *PLUGIN_OPTIONS} if source is options else set()
    if unknown:
        raise ValueError(f"unknown option {', '.join(sorted(unknown))}")
    values = {name: source.get(name) for name in PROJECT_OPTIONS}
    values.update({name: source.get(name, options.get(name)) for name in INHERITED_OPTIONS})
    return {name.upper(): option_text(name, value) for name, value in values.items() if value is not None}


def config_variables(options: dict[str, Any]) -> dict[str, str]:
    """The JIRA_BOARD_* variables of the config file's options, as the Rex plugin sets them from the same `opts`."""
    values: dict[str, str] = {name.upper(): option_text(name, options[name]) for name in GLOBAL_OPTIONS if name in options}
    projects = options.get("projects")
    if projects is not None:
        if not isinstance(projects, list) or not all(isinstance(p, dict) for p in projects):
            raise ValueError("projects: a list of tables, one per project ([[projects]])")
        project_variables(options, options)  # checks the top-level option names
        values["PROJECTS"] = json.dumps([project_variables(entry, options) for entry in projects])
    else:
        values.update(project_variables(options, options))
    return {f"JIRA_BOARD_{name}": text for name, text in values.items()}


def read_config(path: str) -> str:
    """Sets the JIRA_BOARD_* variables from the config file at `path`, when the environment sets none of them, as when
    the board runs without the Rex plugin. Returns what is wrong with the file, or "" when it is fine or missing."""
    if any(name.startswith("JIRA_BOARD_") and name != "JIRA_BOARD_CONFIG" for name in os.environ):
        return ""
    try:
        with open(path, "rb") as f:
            variables = config_variables(tomllib.load(f))
    except FileNotFoundError:
        return ""
    except (OSError, tomllib.TOMLDecodeError, ValueError) as e:
        return f"The config file {path} has an error: {e}"
    os.environ.update(variables)
    return ""


CONFIG_ERROR = read_config(config_file())


PROJECTS = [{}]  # one settings dict per project the board can switch between
CURRENT: int = 0  # index into PROJECTS of the project on show


def use_project(cfg: Settings) -> None:
    """Makes `cfg` (settings by upper-case name) the settings of the project on show. A board made without settings of its
    own takes these."""
    ACTIVE.clear()
    ACTIVE.update(cfg)


def parse_projects(text: str) -> list[Settings]:
    """JIRA_BOARD_PROJECTS: a JSON list of per-project settings. One empty entry, meaning the plain variables, when unset."""
    try:
        entries = [{str(k).upper(): str(v) for k, v in e.items()} for e in json.loads(text)] if text else []
    except (ValueError, AttributeError, TypeError):
        entries = []
    return entries or [{}]


def project_name(cfg: Settings) -> str:
    return cfg.get("NAME") or cfg.get("PROJECT") or os.environ.get("JIRA_BOARD_PROJECT", "").strip() or "board"


class ProjectSettings:
    """The settings of one project, by upper-case name, and what follows from them: its key, finished statuses, working
    folder, default ticket type and query. A board keeps its own, so boards of different projects can be open together and
    a thread can read them while the user switches projects."""

    def __init__(self, cfg: Settings | None = None) -> None:
        self.cfg: Settings = dict(cfg or {})

    def env(self, name: str, default: str = "") -> str:
        """An option of this project, else the JIRA_BOARD_* variable of that name, else `default`."""
        return str(self.cfg.get(name) or "").strip() or os.environ.get(f"JIRA_BOARD_{name}", "").strip() or default

    @property
    def project(self) -> str:
        return self.env("PROJECT")

    @property
    def done(self) -> list[str]:
        return [s.strip() for s in self.env("DONE", "Done").split(",")]

    @property
    def repo(self) -> str:
        return os.path.expanduser(self.env("REPO") or WORKDIR or "~")

    @property
    def default_type(self) -> str:
        return self.env("DEFAULT_TYPE", "Task")

    @property
    def done_days(self) -> str:
        return self.env("DONE_DAYS") if self.env("DONE_DAYS").isdigit() else ""

    @property
    def name(self) -> str:
        return project_name(self.cfg)

    def jql(self) -> str:
        """The query of the board: JIRA_BOARD_JQL, else the project's open issues, with the ones finished in the last
        `done_days` days. Empty when there is no project and no query."""
        if self.env("JQL"):
            query = self.env("JQL")
        elif self.project and self.done_days:
            query = f"project = {self.project} AND (statusCategory != Done OR resolved >= -{self.done_days}d)"
        elif self.project:
            query = f"project = {self.project} AND statusCategory != Done"
        else:
            return ""
        return query if "order by" in query.lower() else query + " ORDER BY Rank ASC"

    def backlog_jql(self) -> str:
        """The query of the backlog view: JIRA_BOARD_BACKLOG_JQL, else the project's open issues that the board query leaves
        out."""
        if self.env("BACKLOG_JQL"):
            query = self.env("BACKLOG_JQL")
        else:
            board_query = re.split(r"\s+order\s+by\s+", self.jql(), flags=re.IGNORECASE)[0]
            if not board_query:
                return ""
            scope = f"project = {self.project} AND " if self.project else ""
            query = f"{scope}statusCategory != Done AND NOT ({board_query})"
        return query if "order by" in query.lower() else query + " ORDER BY Rank ASC"


use_project({})
PROJECTS = parse_projects(os.environ.get("JIRA_BOARD_PROJECTS", ""))
PROMPT = env("PROMPT")  # empty: launch.agent_prompt() uses its default, which depends on whether the board runs acli
ICONS = env("ICONS", "nerd")
SHOW_LABELS = env("LABELS").lower() in ("1", "true", "yes", "on")  # labels on the cards and in the backlog list
HIDE_UNASSIGNED = env("HIDE_UNASSIGNED").lower() in (
    "1",
    "true",
    "yes",
    "on",
)  # no "unassigned" line on cards, in the backlog or in previews
PICKER = env("PICKER", "auto")


def parse_visible(text: str) -> int:
    """Columns shown at once: a number, where 0 means as many as fit. Default 5."""
    return int(text) if text.isdigit() else 5


VISIBLE = parse_visible(env("VISIBLE"))


def parse_refresh(text: str) -> int:
    """Seconds between automatic refreshes: a number, where 0 turns them off. Default 1800 (30 minutes)."""
    return int(text) if text.isdigit() else 1800


REFRESH = parse_refresh(env("REFRESH"))
OPEN_REFRESH = 300  # a board that is shown again refreshes when its data is older than this many seconds (unless REFRESH is 0)
# Whether the board's window is hidden in Rex: it then does no timed refreshes, agent looks or idle redraws. The plugin
# says so with a "hidden" request, and "shown" or any key clears it.
HIDDEN: bool = False
# The working directory of the terminal that was focused when the board was shown in Rex ("workdir" request). The agent
# starts here when `repo` is not set.
WORKDIR: str = ""


def jql() -> str:
    """The query of the project on show (see ProjectSettings.jql)."""
    return ProjectSettings(ACTIVE).jql()


def backlog_jql() -> str:
    """The backlog query of the project on show (see ProjectSettings.backlog_jql)."""
    return ProjectSettings(ACTIVE).backlog_jql()


def parse_columns(text: str) -> list[tuple[str, list[str]]]:
    """Parses "Title:Status,Status|Title" into [(title, [statuses])]; a bare title is a column holding the status of that name."""
    columns = []
    for part in filter(None, (p.strip() for p in text.split("|"))):
        title, _, statuses = part.partition(":")
        columns.append((title.strip(), [s.strip() for s in statuses.split(",")] if statuses else [title.strip()]))
    return columns


CATEGORY_ORDER = {"new": 0, "indeterminate": 1, "done": 2}


MIN_COL, MIN_WIDTH = 24, 12
DOUBLE_CLICK = 0.4
POLL_MS = 150
REFRESH_DEBOUNCE = 1.5  # seconds without another change before the refresh that a change asked for starts
CACHE_VERSION = 4
HOVER_DELAY = 0.15  # seconds the mouse rests on a ticket link before its preview shows


def background(work: Callable[[], object]) -> threading.Thread:
    """Runs `work` in a daemon thread. The tests replace this to run it at once."""
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread


SIDE_BY_SIDE = 4  # calls at a time: enough to hide the wait for Jira, few enough that Jira does not answer 429


Item = TypeVar("Item")
Result = TypeVar("Result")


def side_by_side(work: Callable[[Item], Result], items: Iterable[Item]) -> list[Result]:
    """`work` for each of `items`, SIDE_BY_SIDE at a time, as a list in the order of `items`. When a call raises, raises
    that error after every call has ended."""
    items = list(items)
    if len(items) < 2:
        return [work(item) for item in items]
    with concurrent.futures.ThreadPoolExecutor(max_workers=SIDE_BY_SIDE) as pool:
        return list(pool.map(work, items))
