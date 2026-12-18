"""Which commands can run now, and why one cannot. The bottom row of keys, the `?` lists and the right-click menu all ask
here, so a key that would only say "no" is left out of the first two and shown dim, with the reason, in the third."""

from typing import TYPE_CHECKING

from . import changes, commands, conf, jira, launch, rexio

if TYPE_CHECKING:
    from . import workboard

NEEDS_TOKEN = {"flag", "priority", "watch", "sprint", "rank"}  # commands that only the REST API can do


def sprint_problem(board: "workboard.Board") -> str:
    """A short reason why the board cannot move tickets to a sprint, or "" when it can, or when that is not known yet."""
    if not board.settings.env("BOARD"):
        return "no board set"
    return "no sprints" if board.kind and board.kind != "scrum" else ""


def unavailable(board: "workboard.Board", card: conf.Card | None = None) -> dict[str, str]:
    """The commands that cannot run now, as {command name: a short reason}. `card` is the ticket they would act on: while
    Jira works on it, a command that changes it waits."""
    off: dict[str, str] = {}
    if not rexio.in_rex():
        off["open_in_pane"] = "needs Rex"
    if "opencode" not in launch.installed_agents():
        off["reload_models"] = "opencode is not installed"
    if not jira.has_token(board.me):
        off.update(dict.fromkeys(NEEDS_TOKEN, "needs the API token"))
    if problem := sprint_problem(board):
        off["sprint"] = problem
    if problem := changes.new_ticket_problem(board):
        off["new_ticket"] = problem
    if not (board.settings.project or board.settings.env("BACKLOG_JQL")):
        off["backlog"] = "not one project"
    if board.flat:
        off["lanes"] = "the backlog has no swimlanes"
    if card and card["key"] in board.busy:
        off.update({command.name: "Jira is working on it" for command in commands.COMMANDS if command.changes_jira})
    return off
