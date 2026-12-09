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
    group: str = ""  # the heading of its rows in the menu and the help: commands of one group sit together, in this order


STATUS, PEOPLE = "Status and place", "People and state"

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
    Command("open_details", menu="Open details", group="View"),
    Command("open_in_pane", ticket=True, leaves=True, menu="Show in a pane", group="View"),
    Command("open_in_browser", ticket=True, leaves=True, menu="Open in the browser", group="View"),
    Command("copy_menu", ticket=True, menu="Copy…", group="Copy"),
    Command("copy_url", ticket=True, menu="Copy the URL", group="Copy"),
    Command("start_agent", ticket=True, leaves=True, menu="Start a coding agent", group="Work"),
    Command("review_pr", ticket=True, leaves=True, menu="Review the pull request", group="Work"),
    Command("reload_models", needs_card=False),
    Command("move_status", "move to any status", ticket=True, changes_jira=True, many=True, menu="Move to a status", group=STATUS),
    Command(
        "step_status",
        "move to the previous / next status (or drag)",
        ticket=True,
        changes_jira=True,
        many=True,
        details_help="move to the previous / next status",
        group=STATUS,
    ),
    Command("rank", "move down / up in the column (or drag)", changes_jira=True, group=STATUS),
    Command("sprint", "move to a sprint or the backlog", ticket=True, changes_jira=True, many=True, menu="Move to a sprint", group=STATUS),
    Command("assign", "assign, or unassign", ticket=True, changes_jira=True, many=True, menu="Assign", group=PEOPLE),
    Command("priority", "set the priority", ticket=True, changes_jira=True, many=True, menu="Set the priority", group=PEOPLE),
    Command(
        "flag",
        "flag as an impediment / remove the flag",
        ticket=True,
        changes_jira=True,
        many=True,
        menu="Flag / remove the flag",
        group=PEOPLE,
    ),
    Command("labels", "add or remove a label", ticket=True, changes_jira=True, many=True, menu="Add or remove a label", group=PEOPLE),
    Command("watch", "watch / stop watching", ticket=True, changes_jira=True, menu="Watch / stop watching", group=PEOPLE),
    Command("comment", "comment", ticket=True, changes_jira=True, menu="Comment", group="Content"),
    Command("summary", "edit the summary", ticket=True, changes_jira=True, menu="Edit the summary", group="Content"),
    Command(
        "description",
        "edit the description in $EDITOR as Markdown",
        ticket=True,
        changes_jira=True,
        menu="Edit the description",
        group="Content",
    ),
    Command("link", "link to another ticket", ticket=True, changes_jira=True, menu="Link to another ticket", group="Links"),
    Command("unlink", "remove a link", ticket=True, changes_jira=True, menu="Remove a link", group="Links"),
    Command(
        "new_ticket", "new ticket, with its fields", in_details=True, needs_card=False, details_help="new subtask", group="New and undo"
    ),
    Command("undo", "undo the last move or assignment", in_details=True, needs_card=False, group="New and undo"),
]

BY_NAME = {command.name: command for command in COMMANDS}
