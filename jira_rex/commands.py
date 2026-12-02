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
    menu: str = ""  # its row in the context menu of a card, or "" when it has none
    leaves: bool = False  # takes the user away from the board (the browser, a pane, an agent), so the search is forgotten


COMMANDS = [
    Command("quit", needs_card=False),
    Command("hide", needs_card=False),
    Command("escape", needs_card=False),
    Command("search", needs_card=False),
    Command("left"),
    Command("right"),
    Command("up"),
    Command("down"),
    Command("first"),
    Command("last"),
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
    Command("open_details", menu="Open details"),
    Command("copy_menu", ticket=True, menu="Copy…"),
    Command("copy_url", ticket=True, menu="Copy the URL"),
    Command("open_in_browser", ticket=True, leaves=True, menu="Open in the browser"),
    Command("open_in_pane", ticket=True, leaves=True, menu="Show in a pane"),
    Command("start_agent", ticket=True, leaves=True, menu="Start a coding agent"),
    Command("review_pr", ticket=True, leaves=True, menu="Review the pull request"),
    Command(
        "step_status",
        "move to the previous / next status (or drag)",
        ticket=True,
        changes_jira=True,
        many=True,
        details_help="move to the previous / next status",
    ),
    Command("rank", "move down / up in the column (or drag)", changes_jira=True),
    Command("move_status", "move to any status", ticket=True, changes_jira=True, many=True, menu="Move to a status"),
    Command("assign", "assign, or unassign", ticket=True, changes_jira=True, many=True, menu="Assign"),
    Command("priority", "set the priority", ticket=True, changes_jira=True, many=True, menu="Set the priority"),
    Command("flag", "flag as an impediment / remove the flag", ticket=True, changes_jira=True, many=True, menu="Flag / remove the flag"),
    Command("comment", "comment", ticket=True, changes_jira=True, menu="Comment"),
    Command("summary", "edit the summary", ticket=True, changes_jira=True, menu="Edit the summary"),
    Command("description", "edit the description in $EDITOR", ticket=True, changes_jira=True, menu="Edit the description"),
    Command("labels", "add or remove a label", ticket=True, changes_jira=True, many=True, menu="Add or remove a label"),
    Command("sprint", "move to a sprint or the backlog", ticket=True, changes_jira=True, many=True, menu="Move to a sprint"),
    Command("watch", "watch / stop watching", ticket=True, changes_jira=True, menu="Watch / stop watching"),
    Command("link", "link to another ticket", ticket=True, changes_jira=True, menu="Link to another ticket"),
    Command("unlink", "remove a link", ticket=True, changes_jira=True, menu="Remove a link"),
    Command("new_ticket", "new ticket, with its fields", in_details=True, needs_card=False, details_help="new subtask"),
    Command("undo", "undo the last move or assignment", in_details=True, needs_card=False),
]

BY_NAME = {command.name: command for command in COMMANDS}
