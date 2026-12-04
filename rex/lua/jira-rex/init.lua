-- jira-rex: Jira in a Rex floating window: a board, a backlog, ticket details with previews, and coding agents per ticket.
--
-- In init.lua, with Amber:
--
--   { "snurre/jira-rex", main = "jira-rex", opts = { project = "ABC" } }
--
-- or without a plugin manager:
--
--   dofile("/path/to/jira-rex/rex/lua/jira-rex/init.lua").setup({ project = "ABC" })
--
-- The action "jira_toggle" toggles the window. It needs macOS and Homebrew: the window offers to install uv, and the
-- board offers to install acli and to log in.

---@class JiraRexProject One project of `projects`. `done`, `done_days`, `repo` and `default_type` fall back to the top-level option.
---@field name? string Name in the header and the project list. Default: the project key.
---@field project? string Project key. Set it or `jql`.
---@field jql? string Query for the cards. Default: the project's open issues.
---@field backlog_jql? string Query for the backlog view (`b`). Default: the project's open issues that `jql` leaves out.
---@field columns? (string|{ [1]: string, [2]: string[] })[] Columns in order: a status name, or { title, { status, ... } }.
---@field board? number Board id whose columns to use when `columns` is unset. Needs an API token.
---@field done? string[] Finished statuses.
---@field done_days? number Also load issues resolved in the last N days.
---@field repo? string Directory of the agent session that `i` starts.
---@field default_type? string Ticket type offered first when `N` creates a ticket.

---@class JiraRexOptions
---@field projects? JiraRexProject[] Several projects to switch between with Tab. When set, the top-level `project`, `jql`, `columns` and `board` are not used.
---@field key? string|false Key that toggles the board. Default "cmd+shift+j"; false binds nothing (the action stays in the palette).
---@field bounds? number[] Window as { x, y, width, height }, each a share of the screen. Default { 0.03, 0.05, 0.94, 0.9 }.
---@field label? string Title of the window. Default "Jira".
---@field project? string Project key; `N` creates tickets here. Without `project` and `jql`, the board asks which board to show.
---@field picker? "auto"|"tui"|"rex" Where `A` asks who to assign to. "tui" is the board's own list with avatars, "rex" the command palette (no avatars). Default "auto": "tui" when the terminal shows images, else "rex".
---@field default_type? string Ticket type offered first when `N` creates a ticket. Default "Task".
---@field jql? string Query for the cards. Default: the project's open issues. ORDER BY Rank ASC is added when missing.
---@field site? string Jira URL such as https://acme.atlassian.net. Default: the site that the token login stored, else the site of the acli login.
---@field email? string Atlassian account email, where the API token is stored. Default: the email that the token login stored, else the email of the acli login.
---@field auth? "auto"|"token" "token" never runs acli, for machines where acli is not allowed; the API token is then the only login. Default "auto".
---@field backlog_jql? string Query for the backlog view (`b`). Default: the project's open issues that `jql` leaves out. ORDER BY Rank ASC is added when missing.
---@field columns? (string|{ [1]: string, [2]: string[] })[] Columns in order: a status name, or { title, { status, ... } }.
---@field board? number Board id whose columns to use when `columns` is unset. Needs an API token (the board's Store a Jira API token step).
---@field done_days? number With the default query, also load issues resolved in the last N days, for a Done column. Default none.
---@field refresh? number Seconds between automatic refreshes while the board is open. Default 1800 (30 minutes); 0 turns them off. A board that was hidden also refreshes when it is shown and its data is more than 5 minutes old.
---@field visible? number Columns shown at once; the rest scroll sideways. Default 5. 0 shows as many as fit.
---@field done? string[] Finished statuses. Their cards are hidden unless a column holds them. Default { "Done" }.
---@field repo? string Directory of the agent session that `i` starts. Default: the working directory of the terminal that was focused when the board was shown, else "~".
---@field agent? string The coding agent that `i` starts: "auto" (default; the installed one, or a choice when there are several), "claude", "codex", "gemini", "opencode", "cursor-agent", or a command, where {prompt} marks the prompt.
---@field repos? string Folder that holds your clones. `c` runs the code review of a pull request in the clone named after its repository. Default: `repo`.
---@field agent_layout? "session"|"tab" Where `i` opens the agent: its own Rex session (default) or a tab in the current session.
---@field editor? string The editor that `D` opens, with its arguments, such as "nvim" or "zed --wait". A window editor needs its wait flag, or the board reads the file before you save. Default: $VISUAL, then $EDITOR, then vi.
---@field prompt? string Prompt for that session, with {key}, {summary}, {branch} (such as abc-12-fix-the-login) and {url} (the ticket on the Jira site).
---@field icons? "nerd"|"ascii" Ticket type icons: Nerd Font glyphs (default) or type initials.
---@field labels? boolean Show each ticket's labels on its card and in the backlog list. Default false.
---@field hide_unassigned? boolean Leave out the "unassigned" line on cards, in the backlog list and in previews. Default false.
---@field script? string Path to jira_rex/__main__.py when it cannot be found next to this module.
---@field uv? string The uv executable, a name or a path. Default "uv", found on a PATH that includes Homebrew and ~/.local/bin.

local M = { version = "0.1.0" }

local DEFAULT_BOUNDS = { 0.03, 0.05, 0.94, 0.9 }

local function plugin_script()
    local info = debug and debug.getinfo and debug.getinfo(1, "S")
    local source = info and info.source or ""
    local root = source:gsub("^@", ""):match("^(.*)/rex/lua/jira%-rex/init%.lua$")
    return root and (root .. "/jira_rex/__main__.py")
end

local function encode_columns(columns)
    local parts = {}
    for _, column in ipairs(columns) do
        parts[#parts + 1] = type(column) == "string" and column or (column[1] .. ":" .. table.concat(column[2], ","))
    end
    return table.concat(parts, "|")
end

-- The settings that belong to one project, by the board's names for them. In a `projects` entry, `done`, `done_days`,
-- `repo` and `default_type` fall back to the top-level option; the others never do, so a project does not pick up
-- another's query or columns.
local function project_settings(source, opts)
    local function inherit(key)
        if source[key] ~= nil then
            return source[key]
        end
        return opts[key]
    end
    local done, done_days = inherit("done"), inherit("done_days")
    return {
        NAME = source.name,
        PROJECT = source.project,
        JQL = source.jql,
        BACKLOG_JQL = source.backlog_jql,
        BOARD = source.board and tostring(source.board),
        COLUMNS = source.columns and encode_columns(source.columns),
        DONE = done and table.concat(done, ","),
        DONE_DAYS = done_days and tostring(done_days),
        REPO = inherit("repo"),
        DEFAULT_TYPE = inherit("default_type"),
    }
end

local function environment(opts)
    local values = {
        SITE = opts.site,
        EMAIL = opts.email,
        AUTH = opts.auth,
        PICKER = opts.picker,
        VISIBLE = opts.visible and tostring(opts.visible),
        REFRESH = opts.refresh and tostring(opts.refresh),
        AGENT = opts.agent,
        AGENT_LAYOUT = opts.agent_layout,
        REPOS = opts.repos,
        PROMPT = opts.prompt,
        EDITOR = opts.editor,
        ICONS = opts.icons,
        LABELS = opts.labels ~= nil and tostring(opts.labels) or nil,
        HIDE_UNASSIGNED = opts.hide_unassigned ~= nil and tostring(opts.hide_unassigned) or nil,
    }
    if opts.projects then
        local entries = {}
        for _, entry in ipairs(opts.projects) do
            entries[#entries + 1] = project_settings(entry, opts)
        end
        values.PROJECTS = rex.json.encode(entries)
    else
        for name, value in pairs(project_settings(opts, opts)) do
            values[name] = value
        end
    end
    local args = {}
    for name, value in pairs(values) do
        args[#args + 1] = "JIRA_BOARD_" .. name .. "=" .. value
    end
    table.sort(args)
    return args
end

-- The board's floating window in the session that `view` shows, or nil.
local function board_in(view, label)
    for _, window in ipairs(view and view.windows or {}) do
        for _, layer in ipairs(window.layers or {}) do
            for _, block in ipairs(layer.blocks or {}) do
                if block.label == label then
                    return { session_id = view.session_id, window = window, layer = layer, block = block }
                end
            end
        end
    end
    return nil
end

-- A file in the board's cache folder, which the board and the plugin both use.
local function cache_path(name)
    local base = os.getenv("XDG_CACHE_HOME")
    if not base or base == "" then
        base = (os.getenv("HOME") or "") .. "/.cache"
    end
    return base .. "/jira-rex/" .. name
end

-- The running board's board.lock as a table with its `pid` and the path of the `rex` command, or {}.
local function board_lock()
    local file = io.open(cache_path("board.lock"), "r")
    if not file then
        return {}
    end
    local ok, decoded = pcall(rex.json.decode, file:read("*a"))
    file:close()
    return ok and type(decoded) == "table" and decoded or {}
end

-- The rex command. The plugin's own environment has no REX_BIN_DIR and no rex on PATH, so it takes the path from the
-- running board, which Rex does give both, and else from REX_BIN_DIR, and else from PATH.
local function rex_cli()
    local dir = os.getenv("REX_BIN_DIR") or ""
    for _, path in ipairs { board_lock().rex or "", dir ~= "" and dir .. "/rex" or "" } do
        local file = path ~= "" and path ~= "rex" and io.open(path, "r")
        if file then
            file:close()
            return path
        end
    end
    return "rex"
end

-- The output of a `rex ... --json` command, decoded, or nil.
local function rex_json(args)
    local command = { rex_cli() }
    for _, word in ipairs(args) do
        command[#command + 1] = word
    end
    local result = rex.exec(command, { timeout = 5 })
    local ok, value = pcall(rex.json.decode, result and result.ok and result.stdout or "")
    return ok and value or nil
end

-- The board's floating window: its session, window, layer and block, or nil when the board is not open. Only one board
-- runs, so it looks in the current session first and then in every other one; `elsewhere` says it is in another one.
-- A plugin can only view the session it is attached to, so other sessions are read with `rex session inspect`.
local function find_board(label)
    local here = rex.session.view {}
    local board = board_in(here, label)
    if board then
        board.view = here
        return board
    end
    local listed = rex.call("session.list", {})
    for _, session in ipairs(listed and listed.sessions or {}) do
        if not here or session.session_id ~= here.session_id then
            board = board_in(rex_json({ "session", "inspect", session.session_id, "--json" }), label)
            if board then
                board.elsewhere = true
                return board
            end
        end
    end
    return nil
end

-- Shows Rex session `session_id` in the Rex app, as the board does in select_session(): through `rex -C APP do
-- session.select`, because the action runs in the server, not in the app.
local function select_session(session_id)
    local rex_bin = rex_cli()
    local listed = rex.exec({ rex_bin, "client", "ls", "--json" }, { timeout = 5 })
    local ok, clients = pcall(rex.json.decode, listed and listed.ok and listed.stdout or "")
    for _, client in ipairs(ok and clients and clients.clients or {}) do
        if client.info and client.info.kind == "app" then
            rex.exec({ rex_bin, "-C", client.client_id, "do", "session.select", "session_id=" .. session_id }, { timeout = 5 })
            return
        end
    end
end

local function log_error(label, err)
    if err then
        rex.log("error", label .. ": " .. tostring(err))
    end
end

-- Calls a server method on the board's session. A board in another session is reached through `rex api call`, which
-- attaches to that session, because the plugin can only call methods on its own. Returns an error or nil.
local function call(board, method, args)
    if not board.elsewhere then
        local _, err = rex.call(method, args)
        return err
    end
    local result = rex.exec({ rex_cli(), "api", "call", method, rex.json.encode(args) }, { timeout = 5 })
    return not (result and result.ok) and (result and result.stderr or "rex api call failed") or nil
end

local function set_state(board, state, focus)
    return call(board, "session.set_layer_state", {
        session_id = board.session_id,
        layer_id = board.layer.layer_id,
        state = state,
        focus = focus or nil,
    })
end

-- Waits until process `pid` has ended, up to 5 seconds (not on Windows, which has no kill and sleep), because a new board cannot start while the old one holds board.lock.
local function wait_for_exit(pid)
    for _ = 1, 50 do
        if not pid or not rex.exec({ "kill", "-0", tostring(pid) }).ok then
            return
        end
        rex.exec({ "sleep", "0.1" })
    end
end

-- Adds `request` to the one the board has not read yet, so that a palette action's request and the "shown" one that
-- show() sends are both there when the board reads them. `drop` names a key to remove, for "hidden" and "shown", which
-- undo each other.
local function send_request(request, drop)
    local path = cache_path("request.json")
    rex.exec({ "mkdir", "-m", "700", "-p", (path:gsub("/[^/]*$", "")) })
    local pending = {}
    local old = io.open(path, "r")
    if old then
        local ok, decoded = pcall(rex.json.decode, old:read("*a"))
        old:close()
        if ok and type(decoded) == "table" then
            pending = decoded
        end
    end
    if drop then
        pending[drop] = nil
    end
    for name, value in pairs(request) do
        pending[name] = value
    end
    -- The board takes the file by renaming it, so a write through a temporary file and a rename leaves it either whole or
    -- not there. Without a lock, a request that the board takes between the read above and this rename comes back, which
    -- the short time between them makes rare.
    local temporary = path .. ".lua.tmp"
    local file = io.open(temporary, "w")
    if not file then
        return false
    end
    file:write(rex.json.encode(pending))
    file:close()
    if not os.rename(temporary, path) then
        return rex.exec({ "mv", "-f", temporary, path }).ok
    end
    return true
end

-- The working directory of the focused terminal, or nil when it has none. A shell without directory reports (OSC 7) gives
-- no `pwd`, so the folder of the terminal's foreground program is the fallback.
local function focused_pwd()
    local ok, where = pcall(rex.block.call, "com.superlogical.terminal", "pwd", {})
    local dir = ok and where and where.pwd
    if dir and dir ~= "" then
        return dir
    end
    local seen, process = pcall(rex.block.call, "com.superlogical.terminal", "process", {})
    dir = seen and process and process.foreground and process.foreground.cwd
    return dir and dir ~= "" and dir or nil
end

-- Moves the board's block into the window that is on show, in a floating layer, and updates `board` to match. A board
-- in another tab of this session would otherwise open out of sight. The block keeps running. Returns an error or nil.
local function bring_here(board, bounds)
    local active
    for _, window in ipairs(board.view.windows or {}) do
        if window.window_id == board.view.active_window_id then
            active = window
        end
    end
    local anchor = active and active.focused_block_id
    if not anchor then
        return "no block to place the board beside"
    end
    local session_id, block_id = board.session_id, board.block.block_id
    local _, err = rex.call("session.detach_block", { session_id = session_id, block_id = block_id })
    if err then
        return err
    end
    _, err = rex.call("session.move_block", { session_id = session_id, block_id = block_id, anchor_block_id = anchor })
    if err then
        return err
    end
    local floated
    floated, err = rex.call("session.float_block", { session_id = session_id, block_id = block_id, bounds = bounds })
    if err then
        return err
    end
    board.window = active
    board.layer = { layer_id = floated.layer_id, state = "minimized" }
    return nil
end

-- Shows the board in `mode`:
--   "toggle"  hides the board when it has focus, else shows and focuses it, starting it when it is not running
--   "open"    shows and focuses it, starting it when it is not running
--   "hide"    minimizes it; the board keeps running, so it opens again at once, as it was
--   "close"   ends it
-- The key hides the board instead of closing it, so a second press brings it back in a moment, with its popups, marks
-- and moves in flight. A board in another tab of the session moves to the tab on show. A board that is hidden in another
-- session ends and starts again here.
-- `on_show(board)` runs when the board is being shown, not when it hides: before the board starts (with nil, so that what
-- it sets is there when the board reads it), and after an open board is on screen (`board` is how it was before, so
-- `board.layer.state` says whether it was hidden). Hiding does nothing else, so the key hides at once.
local function show(label, command, bounds, mode, on_show)
    local workdir = mode ~= "hide" and mode ~= "close" and focused_pwd() or nil -- read before the board takes the focus
    local board = find_board(label)
    if board and board.elsewhere and board.layer.state == "minimized" and (mode == "open" or mode == "toggle") then
        -- A block cannot move to another session, so the hidden board ends and a new one starts here from the cache.
        local pid = board_lock().pid
        log_error(label, call(board, "block.close", { session_id = board.session_id, block_id = board.block.block_id }))
        wait_for_exit(pid)
        board = nil
    end
    if board and not board.elsewhere and board.window.window_id ~= board.view.active_window_id and (mode == "open" or mode == "toggle") then
        log_error(label, bring_here(board, bounds))
    end
    if not board then
        if mode == "hide" or mode == "close" then
            return
        end
        if on_show then
            on_show(nil)
        end
        if workdir then
            send_request({ workdir = workdir })
        end
        local _, err = rex.session.new_layer {
            bounds = bounds,
            focus = true,
            layout = rex.layout.block {
                flavor = "com.superlogical.terminal.shell",
                label = label,
                options = { command = command },
            },
        }
        log_error(label, err)
        return
    end
    local hidden = board.layer.state == "minimized"
    local focused = board.window.focused_block_id == board.block.block_id and not board.elsewhere
    if board.elsewhere and (mode == "open" or mode == "toggle") then
        select_session(board.session_id) -- go to the board, rather than start a second one that can only say "running"
    end
    if mode == "close" then
        log_error(label, call(board, "block.close", { session_id = board.session_id, block_id = board.block.block_id }))
    elseif mode == "hide" or (mode == "toggle" and focused and not hidden) then
        log_error(label, set_state(board, "minimized"))
        send_request({ hidden = true }, "shown") -- the board stops its timed work while hidden
    else
        log_error(label, set_state(board, "normal", true))
        if workdir and not focused then -- a board that has the focus would report its own folder
            send_request({ workdir = workdir })
        end
        if hidden then
            send_request({ shown = true }, "hidden") -- the board refreshes when its data is old
        end
        if on_show then
            on_show(board)
        end
    end
end

-- The ticket key in the branch of the focused terminal's repository, such as ABC-123 in feat/x/ABC-123/y or
-- abc-123-fix-login. Nil when the terminal is not in a git repository or its branch names no ticket.
local function current_ticket()
    local dir = focused_pwd()
    if not dir then
        return nil
    end
    local result = rex.exec({ "git", "-C", dir, "rev-parse", "--abbrev-ref", "HEAD" }, { timeout = 1 }) -- a key press waits for this
    if not (result and result.ok) then
        return nil
    end
    return (result.stdout:upper():match("(%a[%w_]+%-%d+)"))
end

-- A desktop notification: osascript on macOS, notify-send on Linux (untested there). Nothing when neither works.
local function notify(message)
    local shown = rex.exec({ "osascript", "-e", 'display notification "' .. message:gsub('[\\"]', "'") .. '" with title "Jira"' })
    if not (shown and shown.ok) then
        rex.exec({ "notify-send", "Jira", message })
    end
end

-- Runs the board script ($2) with uv ($1), with the rest of the arguments, such as a subcommand. Without uv, it offers to
-- install it with Homebrew on macOS, and says where the install steps are elsewhere, but only in a terminal: a palette action runs this with no terminal and must not wait.
-- When the board cannot start, it says so and waits for Enter, so the window does not close at once. Exit code 3 means
-- the board has already reported its error and waited.
local START_SCRIPT = [[
uv="$1"
script="$2"
shift 2
if ! command -v "$uv" >/dev/null 2>&1 && ! command -v uv >/dev/null 2>&1; then
    if [ ! -t 0 ]; then
        echo "The Jira board needs uv. Open the board to install it." >&2
        exit 1
    fi
    echo "The Jira board needs uv, which runs its Python script."
    if [ "$(uname)" != "Darwin" ]; then
        echo "Install uv with the steps on https://docs.astral.sh/uv/getting-started/installation/, then open the board again."
        printf "Press Enter to close. "
        read -r _
        exit 1
    elif command -v brew >/dev/null 2>&1; then
        printf "Press Enter to install it with Homebrew (brew install uv), or close this window. "
        read -r _
        if ! brew install uv; then
            printf "The install did not finish. Press Enter to close. "
            read -r _
            exit 1
        fi
    else
        echo "uv installs with Homebrew. Install Homebrew from https://brew.sh (it opens in your browser), then open the board again."
        open https://brew.sh
        printf "Press Enter to close. "
        read -r _
        exit 1
    fi
fi
command -v "$uv" >/dev/null 2>&1 || uv=uv
"$uv" run --quiet --script "$script" "$@"
status=$?
if [ "$status" -ne 0 ] && [ "$status" -ne 3 ] && [ -t 0 ]; then
    printf "\nThe Jira board could not start (exit code %s). Press Enter to close. " "$status"
    read -r _
fi
exit "$status"
]]

-- The PATH of the user's login shell, which has the folders of tools such as nvm, Volta or bun. Rex runs as an app, so its
-- own PATH is usually the short system one. Asked once, the first time the board starts; nil when the shell does not
-- answer within 3 seconds.
local function shell_path()
    local shell = os.getenv("SHELL") or "/bin/zsh"
    local result = rex.exec({ shell, "-ilc", 'printf "\n%s" "$PATH"' }, { timeout = 3 })
    local found = result and result.ok and result.stdout:match("([^\n]*)$")
    return found ~= "" and found or nil
end

---@param opts? JiraRexOptions
function M.setup(opts)
    opts = opts or {}
    local script = opts.script or plugin_script()
    if not script then
        error("jira-rex: cannot locate jira_rex/__main__.py, set the `script` option", 0)
    end
    local home = os.getenv("HOME") or ""
    -- Rex installs its `rex` command in REX_BIN_DIR, which is not on PATH; the board needs it for `i` and the palette picker.
    local rex_bin = os.getenv("REX_BIN_DIR")
    local extra = "/opt/homebrew/bin:/usr/local/bin:" .. home .. "/.local/bin:" .. home .. "/.cargo/bin"
    if rex_bin and rex_bin ~= "" then
        extra = extra .. ":" .. rex_bin
    end
    -- command[2] is filled with the full PATH when the board first starts: the folders above first, then the user's own.
    local command = { "/usr/bin/env", "PATH=" .. extra .. ":/usr/bin:/bin" }
    local path_found = false
    local function board_command()
        if not path_found then
            path_found = true
            local own = shell_path() or os.getenv("PATH") or "/usr/bin:/bin"
            command[2] = "PATH=" .. extra .. ":" .. own
        end
        return command
    end
    for _, assignment in ipairs(environment(opts)) do
        command[#command + 1] = assignment
    end
    -- The board is a uv script, so a missing uv is the one step the board itself cannot offer: this shell step offers
    -- to install it with Homebrew first, in the board's window.
    for _, word in ipairs({ "/bin/sh", "-c", START_SCRIPT, "jira-rex", opts.uv or "uv", script }) do
        command[#command + 1] = word
    end

    -- The board runs in a terminal, where rex.ui.pick is not available, so it asks through this action:
    -- `rex do jira_pick --args '{"title": ..., "items": [...]}'`. The result is JSON.
    rex.action {
        name = "jira_pick",
        title = "Jira: Pick",
        category = "Jira",
        description = "Asks a question for the Jira board in the command palette. Used by the board, not by hand.",
        args = { title = "string", items = "array", allow_other = "boolean?", placeholder = "string?" },
        run = function(_, args)
            local picked, why = rex.ui.pick {
                title = args.title,
                items = args.items,
                allow_other = args.allow_other,
                placeholder = args.placeholder,
            }
            if picked == nil then
                return { cancelled = true, reason = why }
            end
            if type(picked) == "table" then
                return { text = picked.text }
            end
            return { id = picked }
        end,
    }

    local label = opts.label or "Jira"
    local bounds = opts.bounds or DEFAULT_BOUNDS
    -- Opening the board from a terminal whose git branch names a ticket selects that ticket's card.
    -- It looks for the ticket only when it shows the board, after it is on screen, so hiding costs no git call.
    local function open_board(mode)
        show(label, board_command(), bounds, mode, function(board)
            if not board or board.layer.state == "minimized" then
                local key = current_ticket()
                if key then
                    send_request({ select = key })
                end
            end
        end)
    end
    rex.action {
        name = "jira_toggle",
        title = "Jira: Toggle",
        category = "Jira",
        description = "Shows the board, or hides it when it has focus. Hidden, it keeps running, so it opens again at once.",
        run = function()
            open_board("toggle")
        end,
    }
    rex.action {
        name = "jira_open",
        title = "Jira: Open",
        category = "Jira",
        description = "Shows and focuses the board, and starts it when it is not running.",
        run = function()
            open_board("open")
        end,
    }
    rex.action {
        name = "jira_hide",
        title = "Jira: Hide",
        category = "Jira",
        description = "Hides the board. It keeps running, so it opens again at once, as it was.",
        run = function()
            show(label, board_command(), bounds, "hide")
        end,
    }
    rex.action {
        name = "jira_close",
        title = "Jira: Close",
        category = "Jira",
        description = "Ends the board. The next open starts it again from its cache.",
        run = function()
            show(label, board_command(), bounds, "close")
        end,
    }
    rex.action {
        name = "jira_open_ticket",
        title = "Jira: Open Ticket…",
        category = "Jira",
        description = "Opens a ticket by its key in the board's details view.",
        run = function()
            local key = rex.ui.input { title = "Open a Jira ticket", placeholder = "ABC-123", value = current_ticket() or "" }
            if not key or key == "" then
                return
            end
            key = key:upper():match("^%s*(%a[%w_]+%-%d+)%s*$")
            if not key then
                notify("That is not a ticket key, such as ABC-123")
                return
            end
            send_request({ open = key })
            show(label, board_command(), bounds, "open")
        end,
    }
    rex.action {
        name = "jira_current_ticket",
        title = "Jira: Current Ticket",
        category = "Jira",
        description = "Opens the ticket named in the git branch of the focused terminal, such as ABC-123 in abc-123-fix-login.",
        run = function()
            local key = current_ticket()
            if not key then
                notify("The focused terminal is not on a git branch that names a ticket")
                return
            end
            send_request({ open = key })
            show(label, board_command(), bounds, "open")
        end,
    }
    rex.action {
        name = "jira_my_tickets",
        title = "Jira: My Tickets",
        category = "Jira",
        description = "Lists your open tickets in every project. Choose one to open it in the board.",
        run = function()
            local list = {}
            for _, word in ipairs(board_command()) do
                list[#list + 1] = word
            end
            list[#list + 1] = "my-tickets"
            local result, err = rex.exec(list, { timeout = 300 }) -- a first start may download Python
            if not (result and result.ok) then
                notify("Could not list your tickets: " .. tostring(err or (result and result.stderr) or "unknown error"))
                return
            end
            local items = {}
            for _, t in ipairs(rex.json.decode(result.stdout) or {}) do
                items[#items + 1] = { id = t.key, title = t.key .. "  " .. t.summary, subtitle = t.status }
            end
            if #items == 0 then
                notify("You have no open tickets")
                return
            end
            local key = rex.ui.pick { title = "My open tickets", items = items, placeholder = "Filter tickets" }
            if type(key) == "string" then
                send_request({ open = key })
                show(label, board_command(), bounds, "open")
            end
        end,
    }
    rex.action {
        name = "jira_clear_cache",
        title = "Jira: Clear Cache",
        category = "Jira",
        description = "Removes everything the board saved: cards, tickets, views, board list and settings, people, avatars and the last project. A board that is open drops the boards added with p and reloads from nothing.",
        run = function()
            local clear = {}
            for _, word in ipairs(board_command()) do
                clear[#clear + 1] = word
            end
            clear[#clear + 1] = "clear-cache"
            local result, err = rex.exec(clear, { timeout = 300 })
            local message
            if result and result.ok then
                message = (result.stdout:gsub("%s+$", ""))
            else
                message = "Could not clear the cache: " .. (err or (result and result.stderr:gsub("%s+$", "")) or "unknown error")
            end
            notify(message)
            return message
        end,
    }
    rex.action {
        name = "jira_new_ticket",
        title = "Jira: New Ticket",
        category = "Jira",
        description = "Opens the board and starts a new ticket in the project on show.",
        run = function()
            send_request({ new = true })
            show(label, board_command(), bounds, "open")
        end,
    }
    rex.action {
        name = "jira_toggle_unassigned",
        title = "Jira: Toggle Unassigned",
        category = "Jira",
        description = "Opens the board and hides or shows the \"unassigned\" line of cards, the backlog list and previews, until the board ends.",
        run = function()
            send_request({ toggle_unassigned = true })
            show(label, board_command(), bounds, "open")
        end,
    }
    if opts.key ~= false then
        rex.bind(opts.key or "cmd+shift+j", "jira_toggle")
    end
end

return M
