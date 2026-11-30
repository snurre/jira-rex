# Changelog

All notable changes are listed here. The project uses [semantic versioning](https://semver.org).

## 0.2.0

- `g` opens a ticket by its key, such as `ABC-123`. A bare number uses the project on show.
- With the API token, `M`, `H`, `L` and a drag offer only the statuses that the workflow allows from the ticket's status.
- The ticket details show the web links of a ticket, and previews cover more Confluence links and web link cards.
- Flagged tickets show a red `⚑` on the board, in the backlog and in the ticket details. `!` flags a ticket as an impediment, or removes the flag, also for all marked cards.
- With the API token, the board loads the cards and the ticket details through the Jira REST API, and moves, assigns, comments and edits summaries and labels through it too. These take about a second, where `acli` takes 4 to 72 s. Without the token, the board still uses `acli`.
- A refresh reads the account, the board's columns and sprints, and the cards side by side.
- The board draws a frame in about 1 ms instead of 9 ms for 300 cards, and the ticket details no longer render the ticket again on every mouse move.
- A refresh reads the flags with the cards, without a search of its own.
- Changes to marked cards, and the moves they allow, load four at a time: the allowed moves of 8 tickets take 0.7 s instead of 2.9 s.
- The backlog, the board settings and the saved filters load their parts side by side.
- The ticket details load the development panel and the web links while the ticket loads.
- The board looks at its agent sessions side by side.
- Agent tabs work again: cards show the state of an agent in a tab, and `i` finds a tab that is open already. Rex needs a session to list tabs, and the board now names its own.

## 0.1.0

The first release.

- A board and a backlog for Jira projects, boards and saved filters, with search, filters, swimlanes, WIP limits and sprints.
- Changes from the keyboard and the mouse, made in the background, with undo for moves and assignments.
- Ticket details with links, and previews of tickets, Confluence pages and GitHub pull requests.
- A viewer for image and Markdown attachments.
- Coding agents per ticket, with their state on the card.
- Rex palette actions, one board across Rex sessions, and a guided first run that installs `uv`, `acli` and `gh`.
- Linux and Windows support, untested.
