"""The keys of the curses frontend: which key runs which command, and the key lists of the `?` popups."""

import curses

from . import commands, conf

SHIFT_LEFT, SHIFT_RIGHT = curses.KEY_SLEFT, curses.KEY_SRIGHT
SHIFT_UP, SHIFT_DOWN = curses.KEY_SR, curses.KEY_SF


def codes(letters: str, *extra: int) -> tuple[int, ...]:
    """The key codes of each character of `letters`, then `extra`."""
    return (*(ord(ch) for ch in letters), *extra)


# command name: (key codes, the key label in the actions list of the help). Only a command with a help text needs a label.
BINDINGS: dict[str, tuple[tuple[int, ...], str]] = {
    "quit": (codes("Q"), ""),
    "hide": (codes("q"), ""),
    "escape": (codes("", 27), ""),
    "search": (codes("/"), ""),
    "left": (codes("h", curses.KEY_LEFT), ""),
    "right": (codes("l", curses.KEY_RIGHT), ""),
    "up": (codes("k", curses.KEY_UP), ""),
    "down": (codes("j", curses.KEY_DOWN), ""),
    "first": (codes("", curses.KEY_HOME), ""),
    "last": (codes("", curses.KEY_END), ""),
    "filter": (codes("f"), ""),
    "lanes": (codes("s"), ""),
    "backlog": (codes("b"), ""),
    "projects": (codes("p"), ""),
    "next_project": (codes("", 9), ""),
    "previous_project": (codes("", curses.KEY_BTAB), ""),
    "help": (codes("?"), ""),
    "refresh": (codes("r"), ""),
    "toggle_unassigned": (codes("z"), ""),
    "go_to_ticket": (codes("g"), ""),
    "mark": (codes("x"), ""),
    "open_details": (codes(" ", 10, 13), ""),
    "copy_menu": (codes("y"), ""),
    "copy_url": (codes("u"), ""),
    "open_in_browser": (codes("o"), ""),
    "open_in_pane": (codes("v"), ""),
    "start_agent": (codes("i"), ""),
    "review_pr": (codes("c"), ""),
    "reload_models": (codes("$"), ""),
    "step_status": (codes("HL", SHIFT_LEFT, SHIFT_RIGHT), "H L  S-← →"),
    "rank": (codes("JK", SHIFT_DOWN, SHIFT_UP), "J K  S-↓ ↑"),
    "move_status": (codes("M"), "M"),
    "assign": (codes("A"), "A"),
    "priority": (codes("P"), "P"),
    "flag": (codes("!"), "!"),
    "comment": (codes("C"), "C"),
    "summary": (codes("E"), "E"),
    "description": (codes("D"), "D"),
    "labels": (codes("T"), "T"),
    "sprint": (codes("S"), "S"),
    "watch": (codes("W"), "W"),
    "link": (codes("X"), "X"),
    "unlink": (codes("Z"), "Z"),
    "new_ticket": (codes("N"), "N"),
    "undo": (codes("U"), "U"),
}

COMMAND_OF_KEY = {code: commands.BY_NAME[name] for name, (key_codes, _) in BINDINGS.items() for code in key_codes}

# The keys of `mainloop.ticket_action`, which work on the board and in the details view, and the ones of them that change Jira,
# that change every marked card, and that work while the board has no columns.
TICKET_KEYS = {code for code, command in COMMAND_OF_KEY.items() if command.ticket}
CHANGING_KEYS = {code for code in TICKET_KEYS if COMMAND_OF_KEY[code].changes_jira}
MANY_KEYS = {code for code in TICKET_KEYS if COMMAND_OF_KEY[code].many}
EMPTY_BOARD_KEYS = {code for code, command in COMMAND_OF_KEY.items() if not command.needs_card}


def menu_rows() -> list[tuple[str, str, str]]:
    """The rows of the context menu of a card, as (label, key, command name). The key is "" for a key that is not a letter or
    a sign."""
    rows = []
    for command in commands.COMMANDS:
        if command.menu:
            key = chr(BINDINGS[command.name][0][0])
            rows.append((command.menu, key if key.isprintable() and key != " " else "", command.name))
    return rows


def action_rows(in_details: bool) -> list[tuple[str, str]]:
    """The rows of the actions list of the help, as (key label, what it does), for the board or the details view. A row
    ("", group) heads the rows of each group."""
    rows: list[tuple[str, str]] = []
    group = ""
    for command in commands.COMMANDS:
        text = (command.details_help if in_details else "") or command.help
        if text and (not in_details or command.ticket or command.in_details):
            if command.group != group:
                group = command.group
                rows.append(("", group))
            rows.append((BINDINGS[command.name][1], text))
    return rows


KEYS = [
    ("", "Move"),
    ("arrows h j k l", "select a column / card"),
    ("Home End", "select the first / last card of the column"),
    ("g", "go to a ticket by its key, such as ABC-123"),
    ("Tab / S-Tab", "next / previous project"),
    ("", "Find and show"),
    ("/", "search the key, summary and assignee; Esc clears"),
    ("f", "filter: assignee, type, priority, label, epic"),
    ("s", "swimlanes: none / by epic / by assignee"),
    ("z", 'hide / show the "unassigned" line'),
    ("b", "switch between the board and its backlog"),
    ("p", "projects: a board, my work or a saved filter"),
    ("rest on a card", "preview the ticket"),
    ("", "Select"),
    ("x", "mark a card; M A P T S ! H L then change all"),
    ("Esc", "clear the marks, then the search, then hide the board"),
    ("", "Ticket"),
    ("enter space", "ticket details (also a double-click)"),
    ("v", "show the ticket in a pane to the right and hide the board (Rex)"),
    ("o", "open in the browser"),
    ("y", "copy: key, URL, branch name, Markdown link"),
    ("u", "copy the URL"),
    ("i", "start a coding agent on the ticket"),
    ("c", "start a code review agent when the ticket has an open pull request"),
    ("", "Board"),
    ("r", f"refresh (also every {conf.REFRESH} s by itself)" if conf.REFRESH else "refresh"),
    ("$", "load the opencode models again, for the model question of i"),
    ("q", "hide the board, which keeps running (without Rex: quit)"),
    ("Q", "quit the board"),
    ("", ""),
    ("", "Actions"),
    *action_rows(False),
]

DETAIL_KEYS = [
    ("", "Move"),
    ("j k  ↑ ↓", "scroll a line"),
    ("space  PgDn PgUp", "scroll a page"),
    ("Home End", "scroll to the top / bottom"),
    ("[ / ]", "back / forward through the tickets opened"),
    ("", "Links and text"),
    ("Tab / S-Tab", "select the next / previous link"),
    ("enter", "open the selected link, else the browser"),
    ("click", "open a link: a ticket here, others in the browser"),
    ("click a file", "view an image or Markdown attachment here"),
    ("rest on a link", "preview a ticket, Confluence page or pull request"),
    ("/  n b", "find text in the ticket; next / previous match; Esc ends the search"),
    ("drag", "copy the text you drag over"),
    ("", "Ticket"),
    ("v", "show the ticket in a pane to the right and hide the board (Rex)"),
    ("o", "open in the browser"),
    ("y / u", "copy menu / copy the URL"),
    ("i", "start a coding agent on the ticket"),
    ("c", "start a code review agent when the ticket has an open pull request"),
    ("", "Board"),
    ("q Esc", "close"),
    ("", ""),
    ("", "Actions on this ticket"),
    *action_rows(True),
]


CARD_ROWS = {"enter space", "x", "y", "u", "o", "v", "i", "c", "rest on a card"}  # the rows of KEYS that need a selected ticket


def board_help(
    has_card: bool, marked: int, searching: bool, flat: bool, has_agent: bool, off: frozenset[str] = frozenset()
) -> list[tuple[str, str]]:
    """The keys of the `?` popup on the board, for what is active: the ticket selected (or none), the marked tickets, a search,
    the backlog, and whether the ticket has an agent session. The rows of the commands in `off` (see available.unavailable) are left
    out, and so are the group headings left with no rows. Same shape as KEYS: navigation, one blank row, actions."""
    split = KEYS.index(("", ""))
    navigation, actions = list(KEYS[:split]), list(KEYS[split + 1 :])
    if not has_card:
        navigation = [row for row in navigation if row[0] not in CARD_ROWS]
        actions = [("", "Actions"), ("", "none: no ticket is selected")]
    if flat:
        navigation = [row for row in navigation if row[0] != "s"]
        navigation = [(key, "switch back to the board" if key == "b" else text) for key, text in navigation]
    if has_agent:
        navigation = [(key, "go to the coding agent session of the ticket" if key == "i" else text) for key, text in navigation]
    if marked:
        context = [
            ("", f"{marked} marked"),
            ("M A P T S ! H L", "change all of them"),
            ("x", "mark or unmark the selected ticket"),
            ("Esc", "clear the marks"),
        ]
    elif searching:
        context = [("", "Search"), ("/", "edit the search"), ("Esc", "clear the search")]
    else:
        context = []
    navigation, actions = without(navigation, off), without(actions, off) if has_card else actions
    return [*context, *navigation, ("", ""), *actions]


def without(rows: list[tuple[str, str]], off: frozenset[str] | set[str]) -> list[tuple[str, str]]:
    """`rows` of a key list without the rows of the commands in `off`. A row is the command's when its key label is the
    command's label in BINDINGS, or one of the navigation labels in NAVIGATION_ROWS."""
    labels = {label: name for name, (_, label) in BINDINGS.items() if label} | NAVIGATION_ROWS
    kept = [(key, text) for key, text in rows if labels.get(key) not in off]

    def empty_group(n: int) -> bool:
        """Whether row n is a group heading with no row under it. The heading that starts a column stays."""
        heading = not kept[n][0] and bool(kept[n][1])
        starts_column = n == 0 or not kept[n - 1][1]
        return heading and not starts_column and (n + 1 == len(kept) or not kept[n + 1][0])

    return [row for n, row in enumerate(kept) if not empty_group(n)]


NAVIGATION_ROWS = {"v": "open_in_pane", "b": "backlog", "s": "lanes", "$": "reload_models"}  # rows of the lists above that name a command


def detail_help(link: str, has_links: bool, finding: bool, off: frozenset[str] = frozenset()) -> list[tuple[str, str]]:
    """The keys of the `?` popup in the ticket details, for what is active: the kind of the selected link ("ticket", "url",
    "file" or ""), whether the ticket has links, and whether a search is on. Same shape as DETAIL_KEYS."""
    opens = {"ticket": "open the ticket", "url": "open the link in the browser", "file": "view the file here"}
    rows = []
    for key, text in DETAIL_KEYS:
        if key == "Tab / S-Tab" and not has_links:
            continue
        if key == "enter":
            rows.append((key, opens[link] if link else "open this ticket in the browser"))
        elif key == "/  n b" and finding:
            rows += [("/", "change the text to find"), ("n b", "next / previous match"), ("Esc", "end the search, then close the ticket")]
        else:
            rows.append((key, text))
    return without(rows, off)
