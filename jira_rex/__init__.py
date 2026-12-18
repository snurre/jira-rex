"""jira-rex: Jira in the terminal, for a Rex floating window: a board and a backlog, ticket details with previews, and
coding agents per ticket. It logs in with acli or with an API token alone (JIRA_BOARD_AUTH=token, for machines where
acli is not allowed). When there is no login, the board list offers to install acli (with Homebrew on macOS), to log
in with it, and to store an API token (needed_logins, setup_step). macOS is tested; Linux and Windows are not (see
system.py).

Keys: lowercase keys leave Jira unchanged, uppercase keys change it.
  The keys come in groups, the same in the menu of a card and in the ? list.
  Move: arrows or h/j/k/l select, g go to a ticket by key, Tab/Shift-Tab project.
  Find and show: / search, f filter, s swimlanes, z hide or show the "unassigned" line, b backlog, p go to a project, board or view.
  Select: x mark a card, Esc clears marks, then the search, then hides the board in Rex.
  Ticket: enter/space details, v the ticket in a pane to the right with the board hidden (Rex), o open in the browser,
  y copy menu, u copy URL, i agent session (with the ticket in a pane beside it in Rex), c code review agent on an open pull request.
  Board: r refresh, $ load the opencode models again, ? list keys, q hide the board in Rex (quit without it), Q quit.
  Change a ticket: M move to any status, H/L or Shift-Left/Right move to the previous/next status, J/K or Shift-Down/Up re-rank,
  S sprint, A assign, P priority, ! flag or unflag as an impediment (a red ⚑ shows on flagged cards), T labels, W watch,
  C comment, E edit summary, D edit description, X link, Z remove a link, N new ticket,
  U undo the last move or assignment. M, A, P, T, S, !, H and L change every marked card. Every change runs in the
  background: the card changes at once and shows a spinner (after its key, or in place of its assignee) until Jira
  confirms. If Jira refuses, the card goes back.
Every key means the same in every view: in the details view the ticket keys act on the ticket on show, and ? lists the
keys of the view it opens from. Every list searches as you type; the arrow keys move and Enter chooses.
With a board id, column titles show the board's WIP limits and the header shows the active sprint. The board refreshes
by itself every JIRA_BOARD_REFRESH seconds and marks the cards a refresh changed with ● until you select them.
i starts a coding agent for the ticket (Claude Code, Codex, ... see JIRA_BOARD_AGENT) in a Rex session or tab named after
it, in JIRA_BOARD_REPO, after asking for optional extra instructions. The question shows the prompt, and Tab edits it for
every ticket. When that session exists, i switches to it.
Outside Rex, i runs the agent in the board's own terminal and shows the board again when it ends.
Mouse: the menu bar on the top row lists every command with its key. Click selects, double-click opens the details,
       right-click opens a menu of the ticket's commands, resting on a card previews it,
       wheel scrolls a column, drag a card onto another column to move it, or onto another card in the same column to
       re-rank it. In the details view, drag over text to copy it, click an attachment to view it, and rest on a ticket key to preview it.
Cache: the last refresh is shown at once on start (~/.cache/jira-rex, or $XDG_CACHE_HOME) while a new one runs in the background.
The board opens the way it was left: the same project, backlog or not, selected card, columns in view, filters, search and
swimlanes (views.json and last-project in the cache). The details view saves each ticket it loads (tickets/KEY.json), shows
it from there at once the next time, and refreshes it in the background. Saved tickets, avatars and board files that
were not used for 30 days are removed at start, and at most 500 tickets and 500 avatars are kept.

Configuration comes from environment variables, which the Rex plugin sets from its options. When none is set, the board
sets them from the config file, ~/.config/jira-rex/config.toml (or $XDG_CONFIG_HOME, or JIRA_BOARD_CONFIG), which takes
the plugin's options in TOML.
JIRA_BOARD_PROJECTS holds a JSON list of per-project settings (by the names below, in capitals, plus NAME) and makes
Tab switch between them; the settings of the project on show win over the plain variables:
  JIRA_BOARD_PROJECT  project key (also used by `N`); without it and JIRA_BOARD_JQL, the board asks which board to show
  JIRA_BOARD_DEFAULT_TYPE  ticket type offered first by `N`; default Task
  JIRA_BOARD_EDITOR   the editor that `D` opens, with its arguments (a window editor needs its wait flag, as in `zed --wait`);
                      default is $VISUAL, then $EDITOR, then vi
  JIRA_BOARD_PICKER   where `A` asks: tui (board list with avatars), rex (command palette) or auto (default)
  JIRA_BOARD_JQL      query; default is the project's open issues. ORDER BY Rank ASC is added when missing
  JIRA_BOARD_DONE_DAYS  with the default query, also load issues resolved in the last N days (for a Done column);
                        boards opened with p show the last N days of finished work too (default 7)
  JIRA_BOARD_SITE     https://<site>.atlassian.net; default is the site that `login` stored, else the site of the acli login
  JIRA_BOARD_EMAIL    account email of the API token; default is the email that `login` stored, else the acli login's
  JIRA_BOARD_AUTH     auto (default) or token: token never runs acli, so the API token is the only login
  JIRA_BOARD_BACKLOG_JQL  query of the backlog view (`b`); default is the project's open issues that JQL leaves out
  JIRA_BOARD_COLUMNS  "Title:Status,Status|Title|..." (a bare title is a column with the status of that name)
  JIRA_BOARD_BOARD    board id: its columns when COLUMNS is unset, its WIP limits, active sprint and sprints for S
                      (needs the API token below)
  JIRA_BOARD_VISIBLE  columns shown at once, the rest scroll sideways; default 5, 0 means as many as fit
  JIRA_BOARD_DONE     comma-separated finished statuses; their cards are hidden unless a column holds them; default Done
  JIRA_BOARD_REPO     working directory of the agent session started by `i`; default: the folder of the terminal that was
                      focused when Rex showed the board, else ~
  JIRA_BOARD_AGENT    the coding agent `i` starts: auto (default), claude, codex, gemini, opencode, cursor-agent, or a
                      command with {prompt}
  JIRA_BOARD_AGENT_LAYOUT  where `i` opens it: session (default) or tab
  JIRA_BOARD_REPOS    folder that holds your clones, where `c` runs the code review of a pull request; default: JIRA_BOARD_REPO
  JIRA_BOARD_PROMPT   prompt template with {key}, {summary}, {branch} and {url}
  JIRA_BOARD_REFRESH  seconds between automatic refreshes; default 1800, 0 turns them off. A board that is shown again
                      refreshes when its data is more than 5 minutes old (also not with 0)
  JIRA_BOARD_ICONS    nerd (Nerd Font glyphs, default) or ascii (type initials)
  JIRA_BOARD_LABELS   true shows the labels on the cards and in the backlog list; default false
  JIRA_BOARD_HIDE_UNASSIGNED
                      true leaves out the "unassigned" line on cards, in the backlog list and in previews; default false

Rex: the plugin's key hides the board instead of closing it, so it keeps running. Palette actions (open a ticket, the
ticket of the current git branch, my tickets, new ticket) reach it through request.json in the cache. The board reports
its state to Rex with OSC 7501, and shows on each card the state of the ticket's agent session. Only one board runs
at a time (board.lock in the cache): a second one offers to go to the session of the first and ends.

`jira_rex/__main__.py logout` removes the API token, the email and site that `login` stored, and the saved Jira data
(it does not log acli out), so that `login` can store another account or site.
`jira_rex/__main__.py clear-cache` removes everything the board saved (the Rex action jira_clear_cache runs it).
`jira_rex/__main__.py my-tickets` prints the user's open tickets as JSON (the action jira_my_tickets uses it).

Some features call the Jira REST API, because acli cannot do them or is slow: loading the cards, re-ranking, priority,
flags, sprints, watchers, the board settings, epics, the development panel, web links and Confluence previews. Where acli
is not allowed or not installed, the board list, the saved filters and my-tickets use it too. Store an
API token once with `jira_rex/__main__.py login`
(https://id.atlassian.com/manage-profile/security/api-tokens); it lives in the system's secret store as service rex-jira.
Previews of GitHub pull requests use `gh`.
"""
