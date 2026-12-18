# jira-rex

Jira in a floating [Rex](https://www.superlogical.com/rex/docs/installation) window. Press one key to show it over your work, and press it again to hide it. Hidden, it keeps running, so it comes back at once, the way you left it. It also runs in any terminal [without Rex](#without-rex).

- **A board and a backlog** for your projects, Jira boards and saved filters, with search, filters and swimlanes.
- **Change tickets from the keyboard or the mouse:** move, rank, assign, comment, edit and create. Changes show at once and run in the background.
- **Ticket details** with links between tickets, the web links of the ticket (they load after the ticket shows), and previews of tickets, Confluence pages, GitHub pull requests and image, Markdown and text attachments when you rest the mouse on a link. A preview you saw before shows at once and updates a moment later. Images in the description and the comments show in the text, and image and Markdown attachments open in the board.
- **Coding agents:** press `i` to start Claude Code, Codex, Gemini CLI, OpenCode or your own agent on a ticket, and see on the card when it works or waits for you.
- **Rex palette actions:** open a ticket by key, the ticket of your current git branch, or one of your open tickets.

<details open>
<summary><b>Dark mode</b></summary>

![The board in dark mode, with a flagged ticket and a preview of a card](docs/board-dark.png)

![Ticket details in dark mode, with a preview of a pull request](docs/details-dark.png)

</details>

<details>
<summary><b>Light mode</b></summary>

![The board in light mode, with a flagged ticket and a preview of a card](docs/board-light.png)

![Ticket details in light mode, with a preview of a pull request](docs/details-light.png)

</details>

The board is made for macOS. Linux and Windows support is new and **untested**: see [Linux and Windows](#linux-and-windows). To try the board without Jira, on made-up tickets, run `uv run --no-project python scripts/demo.py` in a clone of this repository.

## Install

You need [Rex](https://www.superlogical.com/rex/docs/installation) and [Homebrew](https://brew.sh), or only uv [without Rex](#without-rex). The board installs everything else the first time you open it (see [First run](#first-run)).

### With Amber

[Amber](https://github.com/rawnly/amber) installs Rex plugins from GitHub. Add the plugin to your Rex `init.lua`:

```lua
local amber = dofile("/opt/homebrew/opt/amber-rex/libexec/amber.lua")
amber.setup({
  plugins = {
    { "snurre/jira-rex", main = "jira-rex", opts = { project = "ABC" } },
  },
})
```

Replace `ABC` with your Jira project key, or leave `opts` empty (`opts = {}`) to choose a board when the board starts. Then install the plugin and reload the config:

```sh
rex do amber_install plugin=snurre/jira-rex
rex config reload
```

### Without Amber

Clone the repository, and load the plugin from your Rex `init.lua`:

```sh
git clone https://github.com/snurre/jira-rex ~/src/jira-rex
```

```lua
dofile(os.getenv("HOME") .. "/src/jira-rex/rex/lua/jira-rex/init.lua").setup({ project = "ABC" })
```

Then run `rex config reload`. To update, run `git pull` in the clone and reload the config again.

### Without Rex

You need [uv](https://docs.astral.sh/uv/). Clone the repository, put the script on your PATH, and run `jira-board`:

```sh
git clone https://github.com/snurre/jira-rex ~/src/jira-rex
ln -s ~/src/jira-rex/jira_rex/__main__.py ~/.local/bin/jira-board
```

Set the options in `~/.config/jira-rex/config.toml` (on Windows, `%APPDATA%\jira-rex\config.toml`, or any file named by `JIRA_BOARD_CONFIG`). It takes the options of [Configure](#configure), in TOML:

```toml
project = "ABC"
columns = [["Backlog", ["Backlog", "Triage"]], "To Do", "In Dev", "Done"]

# Several projects: one table each.
# [[projects]]
# project = "WEB"
# repo = "~/code/web-service"
```

The board reads the file only when no `JIRA_BOARD_*` variable is set, so in Rex the plugin's `opts` win. An error in the file stops the board with a message. Without Rex, there are no palette actions, `q` and `Q` quit the board, and `i` runs the agent in the board's terminal.

## First run

Press `cmd+shift+j`. The first time, the board gets ready in a few steps. Each step is one Enter:

1. **`uv`**, which runs the board's Python script. If it is missing, the window offers to install it with Homebrew.
2. **`acli`**, Atlassian's command-line tool, which reads and changes tickets. You can skip it and use an API token instead (see below). If it is missing, the board offers **Install acli and log in**: it installs `acli` with Homebrew and logs you in to Jira in your browser.
3. **The Jira login.** If `acli` is logged out, the board offers **Log in to Jira**.

If your company does not allow `acli`, use the API token alone: set `auth = "token"` and choose **Store a Jira API token**. Without `acli`, the step also asks for your Atlassian email and your Jira site, and keeps them in `~/.config/jira-rex/login.json`. You can set `email` and `site` yourself instead. Cards, ticket details, moves, assignments, comments, ranking and the other REST features work with the token alone. The list of Jira boards, your saved filters, "My Tickets", ticket types and link types, and reading a description also use the token. Creating tickets and links and saving a description use it as well, so nothing needs `acli`. Without `acli`, assign a new ticket to someone chosen from the list: the REST API does not take an email address.

Then the board lists your projects, the Jira boards you can see and your saved filters. Type to search, and press Enter to open one. Press `?` at any time to see the keys of the view you are in.

Two more steps are optional. The board offers them at the end of its board list (`p`), and asks at once when a feature needs one:

- **Store a Jira API token.** Some features call the Jira REST API, which needs a token: loading the board and the ticket details, and moving, assigning, commenting and editing tickets, each several times faster, ranking cards, moves that offer only the statuses the workflow allows, priorities, flags, sprints, watching, the columns and WIP limits of a Jira board, epics, the development panel, web links and Confluence previews. Without the token, the board uses `acli` for loading and changing tickets, which can take many seconds for one call. The step opens the token page in your browser. Click **Create API token** (not the one "with scopes"), and paste the token in the board. It is stored in the macOS Keychain (on Linux, the Secret Service; on Windows, the Credential Manager).
- **Install gh**, GitHub's command-line tool, for previews of pull requests.

For the ticket type icons, use a [Nerd Font](https://www.nerdfonts.com), for example `brew install --cask font-jetbrains-mono-nerd-font`, or set `icons = "ascii"`.

## Use it

There is one rule for the keys: **lowercase keys never change Jira, and uppercase keys do.** So you can look around, search and filter without any risk. The keys come in groups. The right-click menu of a card and the `?` list use the same groups, in the same order.

**Move**

| Key | Action |
| --- | --- |
| Arrow keys or `h` `j` `k` `l` | Select a card. `Home` and `End` select the first and the last card of the column. |
| `g` | Go to a ticket by its key, such as `ABC-123`. A bare number uses the project on show. |
| `Tab` `Shift-Tab` | Go to the next or the previous project |

**Find and show**

| Key | Action |
| --- | --- |
| `/` and `f` | Search and filter. While you type a search, click a ticket to select it and keep the search. Hiding the board keeps the search. It is forgotten when the board ends, and when a key takes you away from the board (`o`, `v`, `i`, `c`). |
| `s` | Group the cards in swimlanes: none, by epic or by assignee |
| `z` | Hide or show the "unassigned" line of tickets that nobody holds. It lasts until the board ends; the `hide_unassigned` option sets the start. |
| `b` | Switch between the board and its backlog |
| `p` | Go to another project, board or saved filter |

**Select**

| Key | Action |
| --- | --- |
| `x` | Mark a card. `M` `A` `P` `T` `S` `!` `H` `L` then change every marked card. |
| `Esc` | Clear the marks, then the search, then hide the board |

**Ticket**

| Key | Action |
| --- | --- |
| `Enter` | Open the ticket details |
| `v` | Hide the board and show the ticket details in a new pane to the right of the pane you were in. The focus stays on the pane you were in. `q` closes the pane. Needs Rex. |
| `o` | Open the ticket in the browser |
| `y` and `u` | Copy the key, the URL, the branch name or a Markdown link, or only the URL |
| `i` | Start a coding agent on the ticket. In Rex, a new session also shows the ticket details in a pane to the right of the agent, as `v` does. The focus stays on the agent. |
| `c` | Start a Claude Code session that runs `/code-review <pull request link>` in the local clone of the pull request's repository (see `repos`), when the ticket has an open pull request. The session is named after the ticket and `-review`. Needs the API token. |

**Change a ticket** (uppercase keys)

| Key | Action |
| --- | --- |
| `M` | Move to any status |
| `H` `L` | Move to the previous or next status |
| `J` `K` | Move down or up in the column, which changes the rank |
| `S` | Move to a sprint, or to the backlog |
| `A` | Assign, or unassign |
| `P` | Set the priority |
| `!` | Flag a ticket as an impediment, or remove the flag. A red `⚑` shows on flagged tickets. Needs the API token. |
| `T` | Add or remove a label |
| `W` | Watch, or stop watching |
| `C` | Comment |
| `E` | Edit the summary |
| `D` | Edit the description in your editor as Markdown |
| `X` `Z` | Link to another ticket, or remove a link |
| `N` | Create a ticket (a subtask in the ticket details) |
| `U` | Undo the last move or assignment |

**Board**

| Key | Action |
| --- | --- |
| `r` | Refresh |
| `$` | Load the opencode models again with `opencode models`. Needs opencode. |
| `q` or `Esc` | Hide the board. It keeps running, so it opens again at once, as it was. `Esc` first clears the marks and then the search. Without Rex, `q` quits like `Q`, and `Esc` does nothing more. |
| `Q` | Quit the board. While Jira still works on a change you made, it waits and shows a spinner. `Esc` quits at once, and the wait ends after 90 seconds. |
| `?` | All keys of this view |

In the ticket details and the attachment viewer, `Home` and `End` scroll to the top and the bottom. In the ticket details, `/` finds text in the ticket (ignoring case) and highlights every match, `n` and `b` go to the next and the previous match, and `Esc` ends the search before it closes the view. In a list, `Ctrl-Home` and `Ctrl-End` jump to the first and the last entry.

In a text box, such as the search, a comment or the filter of a list, the arrow keys move the cursor and `Home` and `End` jump to the ends of the line. Alt or Ctrl with `←` or `→`, and Alt-`b` and Alt-`f`, move by a word. `Backspace` and `Delete` remove a character, `Ctrl-W` or Alt-`Backspace` the word before the cursor, Alt-`d` the word after it, `Ctrl-U` everything before it and `Ctrl-K` everything after it. A click in the text places the cursor, and pasted text goes in on one line, with each line break turned into a space.

With the API token, `M`, `H`, `L` and a drag offer only the statuses that the ticket's workflow allows from its status now. Tickets of one project, issue type and status share a workflow step, so the board asks Jira once for each such group, and keeps the answer in its cache for 24 hours. Without the token, they offer every status, and Jira refuses a move that its workflow does not allow.

The mouse works too. The menu bar on the top row lists every command, with its key at the right of each row: click a title to open its menu, then move the pointer along the bar to open the next one. A command with choices, such as the status, the priority, the filters or the swimlanes, opens a menu of them beside its row. A filter opens a menu of its values, and a click adds a value to the filter or takes it out, and the menu stays open so that you can pick several. A command that cannot run now is dim. Click to select, double-click to open, right-click for a menu of the commands that act on the ticket (a command with choices, such as the status or the priority, opens a menu of them beside it), drag a card to move it, and rest on a card or a link to see a preview. In the ticket details, drag over text to copy it.

In terminals that can show images, such as Rex, a round avatar shows before the name of the assignee on each card and in the backlog. The ticket details show one before the assignee, the reporter and each comment author, and the hover previews show one before the assignee. The assignee list and the assignee filter show an avatar for each person. The board keeps its avatars around the ticket details and around any list or input box that opens over it. Only the avatars under the window go.

Click an attachment in the ticket details, or select it with `Tab` and press `Enter`, to view it in the board. Images show in terminals that can show them, such as Rex. Markdown and text files show as formatted text that you can scroll. Other files, and very large ones, open in the browser, and so does `o` in the viewer. Rest the mouse on an attachment to see a preview of it: an image scaled to fit (in terminals that can show images), or the first lines of a Markdown or text file. The preview loads the file in the background. Previews and viewing an attachment need the API token. The board keeps the last 50 attachments you viewed in its cache, for 30 days.

Images that the description or a comment shows (a screenshot, for example) show in the text of the ticket details, up to 16 lines high. The file name shows in its place until the image has loaded, and when the image cannot show, for example when only some of its lines are on the screen. The board loads the images in the background and keeps them in the same cache as the attachments, so a ticket you saw before shows its images at once. This needs the API token, and a terminal that can show images.

The editor of `D` (the `editor` option) shows the description as Markdown. Headings, lists, bold, inline code, links, quotes, code blocks and tables stay as they are. An image, a mention, an emoji or a panel shows as a marker such as `<!-- adf:2 -->`. Delete the marker to delete that item, and do not change its number. A block that you do not change keeps its exact formatting. A block that Markdown cannot show exactly, for example text with an underline or a table cell with two paragraphs, also shows as one marker, and you cannot edit its text. A block with formatting that Markdown cannot show, for example a cell colour, a centred heading or a link title, shows as one marker too. Empty lines between blocks that Jira uses as spacing are dropped when you change the description. An empty file clears the description. If a marker number is wrong, or you put a heading, a rule, a table or a quote inside a list item or a quote, the board says so and offers to edit again.

The plugin adds these actions to the Rex command palette. Bind any of them to a key with `rex.bind`.

| Action | What it does |
| --- | --- |
| **Jira: Toggle** (`cmd+shift+j`) | Shows the board, or hides it when it has focus. It finds the board in any Rex session. A board in another tab moves to the tab you are in. A board that is hidden in another session ends, and a new one starts in the current session. |
| **Jira: Open Ticket…** | Opens a ticket by its key, such as `ABC-123`. |
| **Jira: Current Ticket** | Opens the ticket named in the git branch of the focused terminal. |
| **Jira: My Tickets** | Lists your open tickets in every project. |
| **Jira: New Ticket** | Starts a new ticket. |
| **Jira: Toggle Unassigned** | Hides or shows the "unassigned" line, as `z` does. It lasts until the board ends. |
| **Jira: Open**, **Hide**, **Close** | Show, hide or end the board. |
| **Jira: Clear Cache** | Removes everything the board saved. |

### Coding agents

`i` starts a coding agent on the selected ticket, in a Rex session named after the ticket. A session or tab whose name contains the ticket key, such as `abc-123-fix-login`, counts as the ticket's session. So does a terminal whose title contains the key, or that runs a Claude Code agent whose name does. Coding agents such as Claude Code and OpenCode set the title to their session title, for example "ABC-123 fix login". Its card shows a mark: the agent's own spinner while it works (Claude Code, OpenCode and Codex have theirs; other agents get the board's spinner), `?` when it waits for you, `!` after an error, `✓` when it is done, and the agent's icon (`✻` Claude Code, `▣` OpenCode, `⌬` Codex, `✦` Gemini CLI, `⬢` Cursor Agent, `◆` for any other) when it is idle. `i` switches to the session. The preview of the card (rest the mouse on it) shows the program and its state, the Rex session, the terminal's title and what the program says it is doing. Without Rex, it runs in the board's terminal until it ends. By default the agent implements the ticket in a new git worktree, in the folder you set with `repo`. In Rex, the board hides as soon as it knows what to start, so it is out of the way while the session or tab loads. If the agent does not start, the board shows again with the reason. The `agent` option chooses the agent, and `prompt` changes what it is asked to do. The last question of `i` asks for optional extra instructions, and shows the prompt above the line. Press Tab to edit the prompt in your editor (the `editor` option, else `$VISUAL`, else `$EDITOR`). The board saves your version for every ticket, with `{key}`, `{summary}`, `{branch}` and `{url}` as in the `prompt` option. Save it empty to go back to the `prompt` option or the default. For Claude Code, `i` also asks for the model (`opus`, `sonnet` or `haiku`) and the effort, for Codex it asks for the effort, and for OpenCode it asks for the model. The board saves the OpenCode models from `opencode models` when it starts and opencode is installed. Press `$` to load them again, for example after you add a provider. "Default" leaves the choice to the agent, and the last choice comes first in the list. A custom command in the `agent` option gets no such questions, so put the flags in the command.

The agent reads the ticket, and anyone who can edit the ticket can write in it. So treat a ticket from someone you do not trust like any other untrusted input to an agent with access to your code. Do not give the agent flags that skip its permission checks for such tickets.

## Configure

You set all options in `opts`, and all of them are optional. Some common setups:

```lua
-- The columns, WIP limits and sprints of a Jira board (needs the API token)
opts = { project = "ABC", board = 42 }

-- Your own columns, and the tickets that were finished in the last week
opts = {
  project = "ABC",
  columns = { { "Backlog", { "Backlog", "Triage" } }, "To Do", "In Dev", "In Review", "Done" },
  done_days = 7,
}

-- Several projects: Tab goes to the next one. Coding agents start in each project's repository.
opts = {
  projects = {
    { project = "WEB", repo = "~/code/web-service" },
    { name = "Sales", project = "SAL", board = 17 },
  },
}
```

<details>
<summary>All options</summary>

| Option | Default | Description |
| --- | --- | --- |
| `project` | none | Project key. `N` creates tickets in this project. Without it, `jql` or `projects`, the board asks which board to show. |
| `projects` | none | A list of projects to switch between with `Tab`. An entry can set `name`, `project`, `jql`, `backlog_jql`, `columns`, `board`, `done`, `done_days`, `repo` and `default_type`. It takes `done`, `done_days`, `repo` and `default_type` from the top level when it does not set them. |
| `jql` | the open issues of `project` | Query for the cards. The board adds `ORDER BY Rank ASC` when the query has no `ORDER BY`. |
| `columns` | one per status | Columns in order. Each column is a status name, or `{ "Title", { "Status", ... } }`. |
| `board` | none | A Jira board id. The board uses its columns when you do not set `columns`, and shows its WIP limits and active sprint. Needs the API token. |
| `done` | `{ "Done" }` | Statuses that mean finished. Their cards are hidden unless a column contains them. |
| `done_days` | none | Also load the tickets finished in the last N days, so a Done column has cards. Works only with the default `jql`. |
| `backlog_jql` | open issues that `jql` does not show | Query for the backlog (`b`). |
| `site` | the site that the token login stored, else the site of your `acli` login, else the site that the cache remembers | Jira URL, for example `https://acme.atlassian.net`. When `acli` is logged out and no site is known, `o`, `u` and `y` say so on the bottom line. |
| `email` | the email that the token login stored, else the email of your `acli` login | The Atlassian account email that the API token belongs to. |
| `auth` | `"auto"` | `"token"` never runs `acli`, for machines where `acli` is not allowed. The API token is then the only login. |
| `refresh` | `1800` | Seconds between automatic refreshes (30 minutes). `0` turns them off. In Rex, a hidden board does not refresh by itself, and it does not look at the agent sessions. When you show it again, it refreshes if its data is more than 5 minutes old. The board also refreshes about a second and a half after a change you make, once for several changes in a row. |
| `visible` | `5` | Number of columns shown at once. `0` shows as many as fit. |
| `icons` | `"nerd"` | `"nerd"` for Nerd Font icons, `"ascii"` for the first letter of the ticket type. |
| `labels` | `false` | `true` shows each ticket's labels on its card. |
| `hide_unassigned` | `false` | `true` leaves out the "unassigned" line on cards, in the backlog list and in the hover previews, so only assigned tickets show a name. |
| `picker` | `"auto"` | The list that `A` uses: `"tui"` (the board's own, with avatars), `"rex"` (the command palette) or `"auto"` (the palette in Rex when the terminal shows no images, else the board's own). |
| `bounds` | `{ 0.03, 0.05, 0.94, 0.9 }` | Window position and size as `{ x, y, width, height }`, each a fraction of the screen. |
| `label` | `"Jira"` | Window title. |
| `key` | `"cmd+shift+j"` | Key that shows and hides the board. `false` sets no key. |
| `default_type` | `"Task"` | The ticket type that `N` offers first. |
| `agent` | `"auto"` | The agent that `i` starts: `"auto"` (the installed one, or a choice), `"claude"`, `"codex"`, `"gemini"`, `"opencode"`, `"cursor-agent"`, or a command such as `"claude --model opus"`. `{prompt}` in a command marks where the prompt goes. |
| `repos` | none | Folder that holds your clones. `c` runs the code review of a pull request in the clone named after its repository, and in `repo` when there is none. |
| `agent_layout` | `"session"` | Where `i` opens the agent: `"session"` (its own Rex session) or `"tab"`. |
| `repo` | the terminal's folder | Working directory of the agent. Without this option, it is the working directory of the terminal that was focused when you showed the board in Rex, and `~` outside Rex. |
| `prompt` | implement the ticket | Prompt for the agent, with `{key}`, `{summary}`, `{branch}` and `{url}` (the ticket on the Jira site). The default tells the agent to read the ticket with `acli`, or, without `acli`, at its address. |
| `editor` | `$VISUAL`, then `$EDITOR`, then `vi` | The editor that `D` opens, with its arguments, for example `"nvim"` or `"zed --wait"`. Rex does not pass your shell's `$EDITOR` to the board, so set this option. A window editor needs its wait flag. Without it, the board reads the file before you save. |
| `uv`, `script` | `"uv"`, next to the module | Change how the board starts. You do not usually need these. |

</details>

## Troubleshooting

| Problem | Solution |
| --- | --- |
| A message says a tool or a login is missing | Press `p`. The board list starts with the step that fixes it. |
| "The board stopped because of an error" | The details are in `~/.cache/jira-rex/error.log`. Please [open an issue](https://github.com/snurre/jira-rex/issues) with them. |
| `HTTP 401` errors | The API token is wrong or expired. Press `p` and choose **Store a Jira API token**. |
| You need another account or Jira site with the token login | Run `jira_rex/__main__.py logout`, then `login`. `logout` removes the stored token, email and site, and the saved Jira data. It does not log `acli` out. |
| Loading the board or a ticket, or a change, takes many seconds | The board has no API token, so it uses `acli`, which is slow (it works without `acli` when `auth` is `"token"`). Press `p` and choose **Store a Jira API token**. |
| `!` fails for a project | The project does not show the **Flagged** field on its edit screen, so Jira refuses the change. Ask a Jira admin to add it. |
| A `?` or a box instead of type icons | Install a Nerd Font, or set `icons = "ascii"`. |
| The board shows old data | Press `r`, or run **Jira: Clear Cache**. |

The board keeps its data in `~/.cache/jira-rex/`, readable only by you. It removes what it did not use for 30 days. The API token is only in the macOS Keychain, the Secret Service on Linux or the Credential Manager on Windows (service `rex-jira`).

## Linux and Windows

The board can run on Linux and Windows, but **this is untested**. Please [open an issue](https://github.com/snurre/jira-rex/issues) for anything that does not work. What differs from macOS:

- **Installs.** The board installs `uv`, `acli` and `gh` with Homebrew on macOS only. On Linux and Windows, the first-run steps open each tool's install page instead: [uv](https://docs.astral.sh/uv/getting-started/installation/), [acli](https://developer.atlassian.com/cloud/acli/guides/introduction/) and [gh](https://cli.github.com).
- **The API token** is stored with `secret-tool` on Linux (install `libsecret-tools` or `libsecret`), and in the Credential Manager on Windows.
- **Copying** uses `wl-copy`, `xclip` or `xsel` on Linux, or else the terminal's clipboard (OSC 52), and PowerShell on Windows.
- **Avatars** are square, because rounding them uses `sips`, which only macOS has. For the same reason, only PNG images show in the attachment viewer; other images open in the browser.
- **Windows** Python has no `curses`, so `uv` installs `windows-curses` there. The Rex plugin starts the board through a POSIX shell (`/bin/sh`), which Windows does not have. Without the plugin, run the board in a terminal with `uv run --script jira_rex/__main__.py`. Coding agents (`i`) need Rex.

## Contributing

Contributions are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) says how to set up, check a change and open a pull request, and [AGENTS.md](AGENTS.md) describes how the code is organised. To report a security problem, see [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
