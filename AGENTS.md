# AGENTS.md

Instructions for coding agents that work in this repository. For what the board does and how users configure it, read `README.md`.

## What this is

A Jira client in a curses UI: a board, a backlog, ticket details with previews, and coding agents per ticket. Rex opens it in a floating window, and it also runs in any terminal without Rex. The repository holds:

| Path | Role |
| --- | --- |
| `jira_rex/` | The client, a package of topic modules (see [Modules](#modules)). `jira_rex/__main__.py` starts it: the plugin runs it with `uv run --script`, and `python -m jira_rex` works too. |
| `rex/lua/jira-rex/init.lua` | The Rex plugin. It turns `opts` into `JIRA_BOARD_*` environment variables, shows, hides and closes the floating window, and adds the palette actions. |
| `tests/` | Unit tests, one `test_*.py` file per area, with the helpers they share in `support.py`. `run.py` runs them all. They need no Jira, network or terminal. |
| `scripts/agent-postedit-check.sh` | The Claude Code hook that formats and lints after each edit. |
| `scripts/demo.py` | Runs the board on made-up tickets, without Jira. Use it to try a change and for screenshots. |
| `scripts/screenshot.py` | Turns a Rex pane into a PNG, in a dark or a light theme (`docs/*-dark.png`, `docs/*-light.png`). |

The board is made for macOS, where it is tested. Linux and Windows support is untested. Everything that differs between them is in `system` (the browser, the clipboard, the token store, the file lock, the editor and the cache folder), so put any new platform difference there. It also uses `sips` (avatars, macOS only), `curl`, and `gh` when it is installed (pull request previews).

## Commands

```sh
uv run --no-project python tests/run.py   # tests (or one file, such as tests/test_auth.py)
uvx ruff@0.17.6 check . && uvx ruff@0.17.6 format --check .  # lint and format (the version of the pre-commit hook)
uv run ty check                                        # types (version pinned in pyproject.toml)
```

Run all three before you say that a change is done. The pre-push hook runs the tests and `ty`.

## Rules

### Dependencies

- Use the Python standard library only. The script header (PEP 723) has one dependency, `windows-curses`, for Windows only, because Windows Python has no `curses`. Add no other.
- Python 3.11 or later.

### Jira access

- Use `acli` (the `acli()` function) for every operation that it supports. The exceptions are the card search, the ticket view and the writes that the keys use (move, assign, comment, summary, labels), where REST is much faster: `fetch_rest()` takes 2.8 s against 14.6 s for 160 cards, a ticket takes 0.3 to 0.7 s against 1 to 30 s, and a write takes 0.7 to 1.4 s against 4 to 72 s. `load_cards()` and `load_issue()` try REST first and use `acli` when it fails. A write (`transition_ticket()`, `assign_ticket()`, `edit_ticket()`, `comment_ticket()`) uses `acli` only without the API token, never after a REST failure, so a write is not done twice. The board list, the saved filters, `my_tickets()`, the project list, a project's ticket types, the link types and a ticket's description read through `either()`: `acli` when the board runs it, the REST API when it does not (`auth = "token"` or no `acli`), and the REST API when `acli` fails and a token is stored. `either()` is for reads only. Creating a link (`link_tickets()`), saving the description (`save_description()`) and creating a ticket (`create_ticket()`) go through the REST API when `write_via_rest()` says so: the board does not run `acli`, or an API token is stored. Else they use `acli`. The way is chosen first and never changed after a failure, so a write is not done twice. `text_doc()` makes the ADF of a description from plain text. `create_fields()` makes the REST body of a new ticket. With `auth = "token"`, `acli()` raises without running acli, so no fallback runs it either. Run calls that do not depend on each other side by side: `conf.side_by_side()` runs a function over a list with at most `SIDE_BY_SIDE` calls at a time, so Jira does not answer 429, and `get_all()` loads several REST paths. Changes to marked cards (`each_key()`, `transition()`), the backlog and its pages, the board settings, the ticket details and the agent states all do this. Run every other tool, such as `gh`, through `run_tool()`, which turns a failure, and a tool that is not installed, into a `RuntimeError` with a readable message. Find `rex` with `rex_binary()`: Rex puts it in `REX_BIN_DIR`, not on PATH.
- Open a web address only with `system.open_link()` (the view's `open_url()` calls it), which accepts only `http` and `https`. Ticket text can hold any link.
- `acli jira workitem search --fields` accepts only some fields. `labels` works, but `parent` and custom fields fail with "field … is not allowed". Run a new field once against real Jira before you use it. The REST card search (`fetch_rest()`) returns parents and any other field. Flags are a custom field whose id differs between sites, so `flag_field()` finds it by name. The REST card searches (`fetch_rest()`, `agile_issues()`) ask for it with the other fields (`rest_card_fields()`), so the flags need no search of their own. `fetch_flagged()` reads them with a REST search (`Flagged is not EMPTY`) for the `acli` fallback and the details view. `fetch_parents()` serves only the `acli` fallback.
- `run_tool()` gives a tool no input (`stdin` is `/dev/null`) and at most `TOOL_TIMEOUT` seconds, so a tool that hangs or asks a question fails instead of stopping refreshes or reading the board's keys.
- Use the REST API (the `rest()` function) when `acli` cannot do the operation, for example rank, priority, flags, board configuration, assignable users and Confluence pages (`/wiki/api/v2`), and for the operations that are much faster through REST (see the first rule of this section). REST calls need the API token. Write the docstring so that it says "Needs the API token".
- A view module (see [Modules](#modules)) never calls `rest()`, `acli()`, `get_all()` or `run_tool()`. It calls a named operation in `reads`, `writes` or `webpreviews`, such as `label_ticket()`, that takes plain values and raises `RuntimeError` when Jira refuses. An action in `actions` asks the user and waits through `wait_for()`, then calls a function in `changes` that changes the cards and runs the operation through `change_in_background()`.
- The login state is found once per run and kept: the email (`my_email()`, because `acli jira auth status` takes over a second), the site, the account ID and the token. `reset_login()` forgets all of them after a login. The token is stored and read per account (`api_token(email)`), and `rest()` reads it again once when Jira answers 401, so a token stored by another `login` works at once. `needed_logins()` decides which logins the board list offers; `auth_kind()` tells an `acli` logout from a token problem.
- Never write the API token or an auth header to a file or a log. `rest()` adds the header with `add_unredirected_header`, and `send_http()` follows a redirect without it, so a redirect does not send it to another host. `send_http()` reuses open connections (`KEEP_ALIVE`). It sends a read again on a new connection when Jira closed the old one, but never a write. A write uses only a connection used less than `WRITE_REUSE` seconds before. With a proxy set, it uses `urlopen`. The token lives only in the system's secret store (`system.read_secret()`: the Keychain, the Secret Service or the Credential Manager, service `rex-jira`). A pre-commit hook rejects Atlassian tokens.

### First run

A new user on macOS needs only Rex, Amber and Homebrew. Everything else is one Enter away. On Linux and Windows, the install steps open each tool's install page instead (`system.INSTALL_PAGES`):

- `uv`: `START_SCRIPT` in `init.lua` runs before the board and offers `brew install uv` when it is missing. It is the only step in shell, because without `uv` no Python runs. It passes every other argument to the board (`my-tickets`, `clear-cache`), installs nothing without a terminal, and waits for Enter when the board cannot start. The board's crash handler exits with code 3, after it has waited itself. `test_the_start_step_…` runs it with a stub `uv`.
- The plugin's PATH is Homebrew's folders and `~/.local/bin` first, then the login shell's PATH (`shell_path()`, asked once), so the board finds the same tools as the user's terminal.
- Everything else is a setup step in the board list: `LOGINS` names the steps, `needed_logins()` picks the ones to offer (a missing `acli` alone, then the logins, then the optional token and `gh` at the end), and `setup_step()` runs one in the terminal. An install goes on to the login its tool needs, so one choice gets a tool ready. Find a tool with `system.installed()`.
- When a preview fails for a reason a setup step fixes (`fix_for()`), the details view asks at once with `offer_fix()`, once per step per run (`OFFERED`). Never start an install from a hover without asking: the mouse passes over links by accident.
- Never run a script downloaded from the web, such as Homebrew's installer. Open its page instead, as the `brew` step does.

### Configuration

Settings flow in one direction: Lua `opts` → `JIRA_BOARD_*` environment variables → `env(NAME)` in Python. `env()` reads the settings of the project on show (`ACTIVE`) first, then the environment. Code that works for one board reads `board.settings` (a `conf.ProjectSettings`: `project`, `done`, `repo`, `default_type`, `done_days`, `jql()`, `env()`), which the board keeps from the day it was made. Only the options of the whole run (`site`, `agent`, `picker` and the like) come from `env()`. When the environment sets no `JIRA_BOARD_*` variable, `read_config()` sets them from `config_file()`, a TOML file with the names of `opts`.

To add an option, change all of these:

1. `init.lua`: the `---@field` annotation, and `project_settings()` (per project) or `environment()` (global).
2. `conf`: `PROJECT_OPTIONS`, `INHERITED_OPTIONS` or `GLOBAL_OPTIONS`, so the config file accepts it. An option that only the plugin reads goes in `PLUGIN_OPTIONS`.
3. The variable list in the package docstring, `jira_rex/__init__.py`.
4. The options table in `README.md`.

### Scope

One Jira account per run and one list of projects per run (`conf.PROJECTS`) are by design. The email, site, account ID and token are cached in `jira` for the run. A frontend that wants more starts more processes.

### Keys

Keep the key rule: a lowercase key never changes Jira, and an uppercase key (or Shift with an arrow) does. Do not give the upper and lower case of one letter unrelated actions, and do not make `Esc` end the board. In Rex, `q` and `Esc` (after the marks and the search are cleared) hide the window through the plugin's `jira_hide` action (`rexio.hide_board()`), and `Q` ends the board; without Rex, `q` and `Q` end it and `Esc` does nothing more. The exception, chosen by the owner, is `p` (projects) and `P` (priority).

To add or change a key, change all of these:

1. The command, in `commands.COMMANDS`: its name, the text of its row in the help (`help`, and `details_help` when the details view says it differently), and its flags. `ticket` is for a command that acts on a ticket, on the board and in the details view. `changes_jira` and `many` make the board wait while Jira works on the tickets, and let the command change every marked card. `needs_card=False` lets it work on an empty board. `leaves` makes the board forget its search after the command, for a command that takes the user away from the board. `group` heads its rows in the actions list of the help. `COMMANDS` is also the order of the menu and of that list, so put a command next to the others of its group, and give it a row in the matching group of `KEYS` or `DETAIL_KEYS` and of the README.
2. Its keys, in `keymap.BINDINGS`: the key codes and the label in the help. The sets `TICKET_KEYS`, `CHANGING_KEYS`, `MANY_KEYS` and `EMPTY_BOARD_KEYS`, and the action rows of `KEYS` and `DETAIL_KEYS`, follow from the command and its binding.
3. The handler. A `ticket` command goes in `TICKET_HANDLERS` in `mainloop`, which the board and the details view share. Any other board command goes in `handle_key()`, and a details view key in `show_details()`. A handler for several tickets uses `targets(board, card)`, the marked cards or the selected one. Add a test that sends the key through `handle_key()` or `show_details()`.
4. The navigation rows of `KEYS` and `DETAIL_KEYS` in `keymap` (only for a key that has no `help`), and `HELP` (the bottom line) in `paint`.
5. A row in a menu of the menu bar, in `menubar.menus()`. A test fails for a command with a `help`, a `menu` or `ticket` and no row.
6. The key list in the package docstring, `jira_rex/__init__.py`.
7. The keys tables in `README.md`.

A test checks that every command has keys, that no key runs two commands, and that every `ticket` command has a handler.

### Rex integration

- The board also runs without Rex. Check `REX_BLOCK` before any use of Rex, and give it a fallback: outside Rex the status reports and agent states are off, the picker is the board's own list, and `i` runs the agent in the board's terminal (`launch.run_here()`). Hand the terminal to another program with `paint.outside_curses()`.
- The key hides the board (`session.set_layer_state` to `minimized`) instead of closing it, so the board process keeps running. The board hides itself in the same way, with `rexio.hide_board()`, for `q` and `Esc` and when it starts an agent. `show()` in the Lua plugin has the modes toggle, open, hide and close. Code must not assume that the board starts fresh each time it is shown.
- Only one board runs. `find_board()` in the plugin looks in the current session, then in every other one (`rex session inspect`, because a plugin can only view its own session), and the key goes to that session (`select_session()`) instead of starting a second board. A board in another tab of the session moves to the tab on show with `bring_here()` (detach, move, float), and keeps running. A block cannot move between sessions, so a board that is hidden in another session is closed and a new one starts in the current session from the cache. Methods on another session go through `rex api call` (`call()`).
- Palette actions reach a running board through `request.json` in the cache: the Lua plugin writes it, and the board reads and removes it (`take_request()`, `handle_request()`) at start and while it is idle. Add a new request kind there, not a new way to talk to the board. `send_request()` adds to a request that the board has not read yet, so two requests do not replace each other. `show()` adds `hidden` when it hides the board, and `shown` when it brings back a hidden board; each removes the other. While `conf.HIDDEN` is set, the board does no timed refreshes, agent looks or idle redraws. `shown` and any key clear it, and the board then refreshes if its data is older than `OPEN_REFRESH` (5 minutes).
- The board reports its state to Rex with OSC 7501 (`report_status()`, `board_status()`), only when the state changes and only inside Rex. It reads the state of each ticket's agent session the same way (`look_at_agents()`), in the background, every `AGENTS_EVERY` seconds.
- The agents that `i` can start are in `AGENT_TOOLS`. Add a new agent there, with the command that starts it with a prompt.

### Threads and state

- A step that must wait for Jira before it can ask the next question runs through `wait_for()`: the work runs in the background, a spinner turns on the status line, and Esc stops waiting. Never call Jira on the main thread without it.
- Popups wait for keys with `read_key()`, which calls `Board.tick(now, popup_open=True)` through `idle_work()` every `IDLE_MS` (it applies the writes and agent states that finished, starts a refresh when one is due, and reports the Rex status). A refresh that lands behind a popup waits until it closes, because the popup may hold cards that it would replace. Use `read_key()` in every new popup.
- `start_fetch(note, keep=True)` keeps a change's message after the refresh; without `keep`, the refresh clears its own note when it lands. A change asks for its refresh with `refresh_soon()`, which starts it `REFRESH_DEBOUNCE` seconds after the last request (and after a running refresh ends), so changes in a row cause one refresh; `poll()` starts it. The key `r`, the timer (`due_for_refresh()`), a login and a switch of board call `start_fetch()` at once. `board.error` holds the last refresh error apart from `msg`, for `needed_logins()` and the Rex status.
- A key that changes Jira checks `board.busy` in `ticket_action()` before it asks anything, so the user's typing is never thrown away.
- Background work runs in daemon threads started with `background()`. A thread only hands over its result: a refresh in `Board.pending`, a move, assignment or other write in `Board.finished`, a ticket in `Tickets.arrived`, a web preview in `Tickets.previews_arrived`, the agent states in `Board.agents_pending`. The main loop applies them (`Board.poll()`, `Board.apply_finished()`, `Tickets.apply()`). Do not change UI state from a thread.
- Moves and assignments change the card at once and set `Board.busy`, which draws a spinner. Every other write to Jira does the same through `changes.change_in_background()`. Do not make a key wait for Jira. `apply_finished()` sets the outcome on the cards on show, puts back what failed, and records the undo. `Board.overlay` keeps what a move or assignment set, and `with_overlay()` lays it over the cards of a refresh while Jira works and for `OVERLAY_SECONDS` after, so a refresh cannot undo it.
- A thread takes its settings as arguments, for example `fetch_all()`. It must not read `ACTIVE` or another global of the project on show, because the user can switch projects while the thread runs. Pass `board.settings` values in.
- Drawing functions (`draw`, `draw_list` and the popups) must not change cards or other board data. `poll()` compares the cards with a snapshot to find local changes, so a change made while drawing causes an extra refresh.
- After a local change to a ticket, update the card in `board.cards` so that the board shows the change at once. Do not wait for a refresh.

### Cache

- Write files through a `.tmp` file and `os.replace`, as `save_cache()` does.
- Nothing in the cache may grow without limit. `prune_cache()` removes old tickets, avatars, attachments, previews and board files (a big file is old sooner: `lifetime_days()`), those beyond their counts, the oldest of them while they hold more than `MAX_CACHE_BYTES`, and day-old `.tmp`, `.part` and `.bmp` files. `prune_daily()` runs it in the background at start, and again from the main loop once an hour. It prunes at most once a day (the `pruned` file in the cache), and says nothing. A JSON file with an entry per board prunes its own entries when it is written: `save_view()` drops the views of boards whose file is gone, and `cached_board_settings()` drops settings older than `SETTINGS_TTL`. A new kind of file, or a new file with an entry per ticket or board, must be pruned in one of these places.
- `board.lock` keeps a second board from starting (`take_board_lock()`). `clear_cache()` must not remove it. `take_board_lock()` also makes the cache folder private (mode 700), because it holds ticket text.
- The cache holds one Jira site's data. `switch_login()` clears it after a login to another site.
- If you change the format of a cache file, increase `CACHE_VERSION`.
- Code that deletes files must stay inside `cache_dir()`.
- The cache holds one file per board query (cards), `boards.json` (board list, saved filters, board settings), `views.json` (each board's view), `last-project`, `settings.json` (the agent used last, the model and effort used last per agent, the prompt that the user edited, and the opencode models from `opencode models`), `pruned` (when the cache was last pruned), `transitions.json` (the moves a workflow allows, by project, issue type and status, 24 hours: `write_transitions()` drops older entries), `projects.json` (project keys for `PROJECT_KEYS`, a day old at most), `site` (the Jira site whose data the cache holds, so that a login to another site clears it: `remember_site()` writes it at start and `switch_login()` compares it), `request.json` (a palette request), `board.lock` (the running board: its process id, its Rex session and the path of the `rex` command, which the plugin reads because its own environment lacks `rex`), `cleared` (when the cache was last cleared, so a running board reloads), `error.log` (crashes, at most 50 KB), `tickets/KEY.json` (the details view), `previews/HASH.json` (the web previews of the details view, by a hash of the link, at most 200), `attachments/ID.bin` and `ID.png` (attachments viewed, and the images that a description or comment shows, by their numeric id, at most 50) and `avatars/` (round PNGs, 64 pixels: `fetch_avatar()` has `sips` write a BMP, cuts the circle with `round_image()` and writes the PNG with `png_bytes()`, all with the standard library). A ticket file is used only for a valid ticket key (`ticket_file()`), so no other path can be written.

### UI

- Write to the screen only through `term.put()`. It ignores the `curses.error` that curses raises at the edge of the screen.
- Measure text that comes from Jira with `text_width()`, and cut or wrap it with `clip()`, `fit()` and `wrap_text()`, not with `len()` or slices. A wide character, such as CJK or an emoji, takes two cells.
- Colour a label with `label_style()`, which picks one of `LABEL_PALETTE` from its name, so a label has the same colour everywhere.
- Show the `spinner()` while something loads, not a "Loading" text. Text is fine only for a status line during a call that blocks, because the screen cannot animate then.
- The main loop draws only when `should_draw()` says so: after a key or a change, while something animates (`animating()`), and once a second. A new spinner must make `animating()` true.
- Errors from Jira go to `board.msg` (the status line). They must not stop the board. An error that does stop it is written to `error.log` by the handler in `mainloop.main()`, which waits for Enter, so the window does not close with the traceback.
- A popup must handle an empty list and a cancel (Esc), and then return `None`.
- The board turns on mouse drag reports (mode 1002), so `read_mouse()` returns "drag" while the left button is held. The board ignores drags. The details view uses them to select text, and it copies the text on release (`selection_span()`, `selected_text()`). It also turns on move reports (mode 1003): after `HOVER_DELAY` on a card, a ticket link, an attachment that the board can show (`previewable()`: its image, or the start of its text, through `attachment_tip()`), or a web link with a preview kind (a Confluence page or a GitHub pull request), `preview_window()` shows a preview, with the `spinner()` while it loads. Web previews (a Confluence page through the REST API, a GitHub pull request through `gh pr view`) load through `Tickets.open_preview()` and `jira.load_preview()`, and show the copy saved in `previews/` at once while they load again (`cache.read_preview()`, `cache.write_preview()`). To add a kind of web preview, extend `jira.preview_kind()` and `jira.load_preview()`, and write its `*_preview_lines()` in `previews`. A move redraws the board only when it reaches another card (`TerminalView.moved`, `TerminalView.hover`), so moving the mouse does not draw the board many times a second.
- Every list uses `list_popup()` (through `pick()` and `pick_many()`), or `pick_person()` for people and boards. They work the same way: typing searches, the arrow keys move, Enter chooses, Esc clears the search and then cancels. Do not add a list with its own keys.
- A view or popup that opens over the board shows its keys on the bottom row of the screen: it pushes a hint with `keyhints.push()` when it opens and pops it when it closes, and never writes to that row itself. Keep the keys out of the frame of the view.
- Make every popup window with `popup()`, which keeps it on the screen in a tiny pane (curses cannot make a window that starts off the screen), and draw its rule with `rule()`.
- Draw a frame with `noutrefresh` and put it on the screen with `show()`, in one synchronized update, so a popup never flickers over the board.

## Modules

The core modules hold the Jira access, the cache and the board's state, with no UI and no Rex, so another frontend can use them. The view modules hold the curses UI. A core module imports only core modules (`CORE_MODULES` in the tests; imports under `TYPE_CHECKING` do not count). When the core needs something only the view knows, the view passes it in, as a frontend sets `projects.AVATAR_FETCHER`. A test checks the imports and the Jira calls of the view.

The core modules:

| Module | Holds |
| --- | --- |
| `conf` | Settings from `JIRA_BOARD_*` (`env()`), projects, and constants such as `POLL_MS`. `background()` starts threads, and `side_by_side()` runs independent calls a few at a time. `ProjectSettings`, the settings of one project (a board keeps its own, so boards of several projects can be open at once), `Card`, the typed dict of a ticket, and `set_fields()` for a change whose field names are known only at run time. |
| `system` | What differs between macOS, Linux and Windows: `open_page()`, `open_link()`, `copy_text()`, `read_secret()` and `store_secret()`, `lock()`, `installed()`, the editor and the cache folder. |
| `humanize` | Short texts for ages and file sizes (`age()`, `size_text()`). |
| `jira` | The way to Jira: `acli()`, `run_tool()`, `rest()`, the API token, the site and the login state (`auth_kind()`, `check_login()`), `either()` and `get_all()`. Every other Jira module builds on it. |
| `reads` | Every load from Jira: cards (`load_cards()`, `fetch_all()`), a ticket (`load_issue()`), boards, filters, projects, sprints and the lists the pickers show. |
| `writes` | Every change to a ticket in Jira (`transition_ticket()`, `label_ticket()`, `create_ticket()` and the others), through acli or REST. |
| `webpreviews` | The data of web previews (`load_preview()`): Confluence pages through the REST API, and GitHub pull requests through `gh`, and the plain facts of a pull request (`pull_state()`, `pull_health()`, `checks_text()`). |
| `cache` | Files in the cache folder, the board lock, pruning and clearing, downloaded attachments (`download_attachment()`), and the saved list of project keys (`load_project_keys()`). |
| `adf` | Ticket text: ADF to blocks (`parse()`, `Block`), links and ticket keys. A style is a list of names, such as "lozenge green", that the view turns into colours. It does not wrap: the width belongs to the frontend. |
| `adfmarkdown` | A description as Markdown and back: `to_markdown()`, `from_markdown()`, and the markers for nodes Markdown cannot show. |
| `ticket` | A ticket as plain data (`of_issue()`, `Ticket`): the facts, description blocks, subtasks, links, pull requests, attachments and comments of an issue, with no wrapping or colours. `link_pictures()` ties each picture of the ADF text to the image attachment of the same file name (the media ID in ADF matches no attachment record). Also `Tickets`, which loads tickets and web previews in the background, shows the saved copy at once, and hands each result over in `arrived` for `apply()`. |
| `previewdata` | What a hover preview shows, as plain data (`card_preview()`, `page_preview()`, `pull_preview()`), and `preview_card()`. |
| `ticketfiles` | An attachment of a ticket: how it can be shown (`kind_of()`), its address (`content_url()`), `find()`, and `download()`. |
| `markdown` | Markdown text as spans: `inline_spans()`. |
| `projects` | Which board is on show: `show_project()` (a board is made once, from its cache with a refresh behind it), the board list rows and saved filters, `last_project()`, `save_view()` and `open_choice()` / `add_board()` for a chosen row. `AVATAR_FETCHER` is set by a frontend that shows avatars. |
| `launch` | Starting a coding agent on a ticket: `AGENT_TOOLS`, the command and prompt, and running it in the terminal (`run_here()`). The frontend passes in what asks the user and what hands over the terminal. The Rex session or tab is in `rexio`. |
| `logins` | Which setup steps a login needs (`needed_logins()`, `login_entry()`, `LOGINS`), what a step runs (`setup_page()`, `setup_commands()`), and the login itself without questions: `sign_in()`, `store_token()`, `forget_login()`, `switch_login()` and `valid_email()`. |
| `rexio` | The Rex integration, which is not core: the core does not use it. Status reports (OSC 7501), the `rex` command, sessions, `launch_agent()` (the agent in a Rex session or tab), the agent states on cards, `take_request()` and `apply_request()` (the palette requests of the plugin) and `on_tick()`, which a frontend adds to `workboard.TICK_HOOKS`. |
| `workboard` | The `Board` class: the cards of one project, the project settings, the cursor (`ci`, `row`, `select()`), `tick()`, which a frontend calls every few hundred milliseconds, `notify()` for the status line (a frontend may set `on_notify`), and `TICK_HOOKS`. `TerminalView` (`board.view`) holds what only the curses frontend uses. Also `branch_name()`, `copy_choices()` and `card_for()`. The work on the state is in the four modules below; a `Board` method calls the matching function. |
| `boardcolumns` | What a board shows, worked out from its cards: the columns (`columns_of()`), swimlanes, search and filters (`filter_menu()`, `set_facet()`), WIP limits and the marked cards (`targets()`). |
| `inflight` | The changes that Jira has not confirmed: `apply_finished()`, `with_overlay()`, `changed_keys()`. |
| `boardsync` | A board's work with Jira in the background: `start_fetch()`, `refresh_soon()`, `poll()`, the people and avatars, and `due_for_refresh()`. |
| `boardstore` | A board's saved state: its cards in the cache and the view saved with it. |
| `commands` | The commands a user can run, with their flags (`COMMANDS`, `BY_NAME`). A frontend binds its own keys or menu entries to the names. It imports nothing else of the package. |
| `changes` | The changes to tickets, with no screen: `change_in_background()`, `transition()`, `assign()`, `rank()`, `undo()`, the labels, priority, comment and link changes, the rows of the assignee, label and link pickers, the rules of a status move (`neighbour_steps()`, `permitted_moves()`, `common_statuses()`), and the steps of a new ticket (`new_ticket_problem()`, `ticket_kinds()`, `new_draft()`, the `set_draft_*` functions, `create_new_ticket()`, `finish_created()`, `note_created()`, and `submit_draft()` for a frontend that does it in one call). The loaders `load_sprints()`, `load_priority_names()`, `load_link_kinds()` and `load_project_info()` use what the board already holds, else load; the frontend keeps the result on the board and shows the failure. A frontend asks the user, then calls one of these. |

The view modules:

| Module | Holds |
| --- | --- |
| `agents` | The coding agents that `i` starts: the questions it asks (`choose_agent()`, `ask_agent()`), the marks on the cards, and `start_agent()`, which calls `launch`. |
| `images` | The kitty graphics protocol and round avatars. A frame that draws names calls `begin_avatars()`, then `want_avatar()` for each name (`avatar_indent()` cells before it), and `keep_avatars()` after `term.show()` (which calls `show_avatars()`). A window made with `popup()` leaves the avatars around it (`under_popup()`, which also keeps clear the areas of popups that closed since the last frame of the screen, because their text stays until then, except for the menus, which put the board back on every frame and pass `repaint=True`), and one that draws no frame of the screen under it starts from the avatars that the last `keep_avatars()` saved. A hover preview calls `drop_avatars_under()` for its own area. A list takes an `avatars` mapping from option values to account IDs, and `pick_person()` shows its entries' avatars the same way. In text that a frontend lays out as spans, `avatar_gap()` leaves the blank and `avatar_of()` reads it back. `show_avatars()` changes the screen only when the set of avatars changes, so a frame in a loop does not flicker. Pictures in ticket text use the same placements: `picture_lines()` reserves the lines, `picture_of()` reads them back, and `want_picture()` asks for the image. `fit_image()` sizes it. |
| `term` | The terminal: `put()`, `show()`, `style_attr()`, the throbber, `outside_curses()`, the mouse reports, and the labels, icons and glyphs that cards and details share. Every view module builds on it. |
| `measure` | Text in screen cells: `text_width()`, `clip()`, `fit()`, `wrap_text()`. |
| `textlayout` | Text wrapped to a width: `wrap_spans()`, `layout()` (blocks to lines), `adf_lines()`, tables, and the lines that a picture reserves. |
| `paint` | Drawing the board and cards, and the card preview. |
| `popups` | `list_popup()`, `pick_person()`, `menu_popup()` (a context menu with menus beside its rows), `ask()`, help, `read_key()` and `idle_work()` (which calls `Board.tick()`). |
| `previews` | The lines of the hover previews of tickets, Confluence pages and pull requests, wrapped to a width. The data is in `previewdata`. |
| `details` | The ticket details view (`show_details()`), `ticket_lines()`, which draws a `ticket.Ticket` as wrapped lines, and `offer_fix()`, which offers the setup step that a failed preview needs. |
| `available` | Which commands can run now, and why one cannot: `unavailable()` gives {command name: reason} (no Rex, no API token, no project, no sprints, or Jira busy with the ticket). The bottom row and the `?` lists leave those keys out, and the right-click menu shows them dim with the reason. A command that depends on the state of the program goes here, not in the view that shows its key. |
| `keyhints` | The keys on the bottom row of the screen, one row for every view. The board sets its hint (`set_base()`), and each view or popup that opens over it is a mode: it calls `push()` with a hint (a function of the width, so it reads the live state) and `pop()` when it closes. `paint()` writes the row, which shows the innermost mode. Nothing else writes to the bottom row. |
| `menubar` | The menu bar on the top row (`menus()`, `draw_bar()`, `open_bar_menu()`). Each row of a menu is a command with its keys at the right. The row presses the command's key through `handle_key()`, so a command works the same by key and by mouse. A command that cannot run is a dim row (`available.unavailable()`). A command with choices opens a menu beside its row: the menu of the right-click menu, or for `f` and `s` the filters with their values and the swimlanes (`contextmenu.nested_menus()`, which `mainloop` passes in because `contextmenu` is above `menubar`). `paint.TOP` is the first row under the bar. |
| `contextmenu` | The right-click menu of a card (`open_menu()`, `card_rows()`). A command with choices opens a menu of them beside its row. The choices that Jira holds start loading when the menu is built (`preloaded()`), and a menu that is not ready shows a spinner. |
| `attachments` | Viewing an attachment: images through `images`, Markdown and text as wrapped lines (`markdown_lines()`). What the file is and its download are in `ticketfiles`. |
| `actions` | The keys that change a ticket: what they ask (pickers, text boxes, the editor). The change itself is a call to `changes`. `wait_for()`. |
| `onboarding` | The setup steps in a terminal: `login()` (asks for the email, site and token, then calls `logins.sign_in()`), `logout()`, `setup_step()` (runs what `logins` says) and `run_login()`. |
| `navigate` | The board list popup (`browse_boards()`) and `forget()`: the curses side of choosing what the board shows. The choice itself is in `projects`. |
| `keymap` | The curses frontend's keys: `BINDINGS` (command to key codes and help label), the key sets derived from them, and the `?` popups' lists (`KEYS`, `DETAIL_KEYS`). |
| `ticketkeys` | The keys that act on a ticket, the same on the board and in the details view (`ticket_action()`, `TICKET_HANDLERS`). |
| `mainloop` | Key dispatch for the board (`handle_key()`), the mouse, the main loop (`run()`) and `main()`. |

No module imports another in a circle, and a test checks it. The view modules stack as `images`, `keymap`, `keyhints`, `measure` and `rexio`; `term` and `textlayout`; `onboarding`, `popups` and `previews`; `agents` and `menubar`; `paint`; `actions`; `attachments`, `navigate` and `ticketkeys`; `details`; `contextmenu`; and `mainloop` on top. A new import must point down that list. `rexio` is an integration, not a view: it uses the core, and the core does not use it.

A module uses another module's names as `module.name`, never with `from .module import name`. Then a test that replaces a name, and any code that changes a setting, reach every module. A module must not use another module's names while it is imported, except `conf`, `system` and `commands`, which import nothing else of the package.

## Tests

- Tests are plain functions named `test_*` that use `assert`. The `__main__` block of each file calls `support.run(globals())`, and `tests/run.py` runs every file. Do not add pytest or fixtures.
- Put a test in the file of its area: `test_auth`, `test_jira` (reads and writes without a screen), `test_actions` (the keys that change a ticket), `test_contextmenu`, `test_changes` (the changes without a screen), `test_details`, `test_ticket`, `test_workboard`, `test_navigate`, `test_popups`, `test_paint`, `test_cache`, `test_adf`, `test_adfmarkdown` (a description as Markdown and back), `test_rex`, `test_mainloop`, `test_images`, `test_agents`, `test_conf` and `test_structure`. A helper that only one file uses lives in that file. A helper that more than one file uses goes in `support.py`.
- Every test must pass alone, in any order. `run()` gives each test a fresh state (`fresh_state()`: no login found yet, one empty project). A test that needs a login, an account ID or a flag field sets it itself, for example `isolated(_email=["me@example.com"])`.
- `jb` in the tests is a `Package`: `jb.X` reads X from the module that defines it, and replacing `jb.X` (for example with `mock.patch.object(jb, "acli", ...)`) replaces it in every module that has it. It refuses a function that two modules define differently, so give such functions different names (the `N` key is `actions.new_ticket`, the Jira call is `jira.create_ticket`).
- `support.py` replaces `jb.rest`, `jb.acli` and `jb.api_token` with `no_jira`, which raises, and makes `jb.installed` say that every tool is there. A test of a missing tool patches `installed`. A test that needs Jira data patches them with a fake, for example `fake_rest(answers)`. Never let a test reach the real Jira.
- Use `isolated(**patched)` for a test that touches the cache or module globals. It gives the test a temporary cache directory and restores the patched attributes afterwards.
- `support.py` also makes `jb.background` run its work at once, and points `XDG_CACHE_HOME` at a temporary folder, so background work finishes before the next line of a test and no test touches the real cache. To test work that is still running, patch `jb.background` to keep the work, as `test_a_moved_card_moves_at_once_and_goes_back_when_jira_refuses` does.
- To test curses code, patch `jb.curses` with `mock.MagicMock()` and pass a fake screen. See `screen()` and `test_pick_person_returns_none_on_enter_when_nothing_matches`.
- For a bug fix, add a test that fails without the fix.

## Style

- `ruff` with line length 140. The post-edit hook formats each file after you edit it.
- Annotate the parameters and the return type of every function in `jira_rex/` and `scripts/`. The `ANN` rules of `ruff` check this. Tests are exempt. Use `conf.Card` for a card and `curses.window` for a screen. Annotate a board as the string `"workboard.Board"`, with `workboard` under `TYPE_CHECKING` when the module does not import it, because a module must not use another module's names while it is imported. Use `Any` only for JSON from Jira. `ANN401` forbids `Any` on a parameter, so use `object` for data that the function checks itself.
- Docstrings describe what a function does or returns, in full sentences, for example "The columns of a Jira board as [(title, [status names])]."
- Comments explain why, not what. Add a comment only when the code alone is not clear.
- Name things for what they are, also parameters: `screen` (the curses screen), `board` (the `Board` on show), `card` (a `conf.Card`), `keypress` (a key code from `getch()`). Short names are fine only for coordinates and sizes (`x`, `y`, `w`, `h`) and for a loop or comprehension variable that is used on the same line.
- In a long function, such as `show_details()`, give each value its own name. Never assign a name that the function already uses for something else. For example, in `show_details()` `rows` holds the line numbers on show and `page` the rows per page, so a preview's lines or a page id need other names.
- Put new code in the module of its topic (see [Modules](#modules)). Add a module only for a new topic, and add classes only with a clear need.

## Documentation

- Write `README.md` and docstrings in plain language: short sentences, one idea per sentence. Do not use em dashes.
- Update `README.md` in the same change as the behaviour it describes.

## Commits

- Use Conventional Commits: `type(scope): subject`, with a type such as `feat`, `fix`, `docs`, `chore`, `refactor` or `test`. A commit-msg hook checks the format.
- Install the hooks once with `uvx pre-commit install --install-hooks`.
