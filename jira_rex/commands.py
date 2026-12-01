"""The commands a user can run on the board or on a ticket, with what each one needs and does. A frontend binds its own keys
or menu entries to these names, and uses the flags to decide when a command may run. Nothing here depends on a frontend."""

from typing import NamedTuple


class Command(NamedTuple):
    name: str
    help: str = ""  # the text of its row in the actions list of the help, or "" when it has no row there
    ticket: bool = False  # acts on a ticket (or the marked ones), on the board and in the details view
    in_details: bool = False  # also works in the details view
    changes_jira: bool = False  # changes Jira, so it waits while Jira still works on the tickets it would change
    many: bool = False  # changes every marked ticket
    needs_card: bool = True  # needs a selected ticket; False: works on an empty board too
    details_help: str = ""  # its help text in the details view when that differs


COMMANDS = [
    Command("quit", needs_card=False),
    Command("hide", needs_card=False),
    Command("escape", needs_card=False),
    Command("search", needs_card=False),
    Command("left"),
    Command("right"),
    Command("up"),
    Command("down"),
    Command("filter", needs_card=False),
    Command("lanes"),
    Command("backlog", needs_card=False),
    Command("projects", needs_card=False),
    Command("next_project", needs_card=False),
    Command("previous_project", needs_card=False),
    Command("help", needs_card=False),
    Command("refresh", needs_card=False),
    Command("toggle_unassigned", needs_card=False),
    Command("go_to_ticket", needs_card=False),
    Command("mark"),
    Command("open_details"),
    Command("copy_menu", ticket=True),
    Command("copy_url", ticket=True),
    Command("open_in_browser", ticket=True),
    Command("open_in_pane", ticket=True),
    Command("start_agent", ticket=True),
    Command("review_pr", ticket=True),
    Command(
        "step_status",
        "move to the previous / next status (or drag)",
        ticket=True,
        changes_jira=True,
        many=True,
        details_help="move to the previous / next status",
    ),
    Command("rank", "move down / up in the column (or drag)", changes_jira=True),
    Command("move_status", "move to any status", ticket=True, changes_jira=True, many=True),
    Command("assign", "assign, or unassign", ticket=True, changes_jira=True, many=True),
    Command("priority", "set the priority", ticket=True, changes_jira=True, many=True),
    Command("flag", "flag as an impediment / remove the flag", ticket=True, changes_jira=True, many=True),
    Command("comment", "comment", ticket=True, changes_jira=True),
    Command("summary", "edit the summary", ticket=True, changes_jira=True),
    Command("description", "edit the description in $EDITOR", ticket=True, changes_jira=True),
    Command("labels", "add or remove a label", ticket=True, changes_jira=True, many=True),
    Command("sprint", "move to a sprint or the backlog", ticket=True, changes_jira=True, many=True),
    Command("watch", "watch / stop watching", ticket=True, changes_jira=True),
    Command("link", "link to another ticket", ticket=True, changes_jira=True),
    Command("new_ticket", "new ticket, with its fields", in_details=True, needs_card=False, details_help="new subtask"),
    Command("undo", "undo the last move or assignment", in_details=True, needs_card=False),
]

BY_NAME = {command.name: command for command in COMMANDS}
