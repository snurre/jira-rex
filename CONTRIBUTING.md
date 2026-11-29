# Contributing

Thank you for helping. Open an issue first for a large change, so we can agree on the approach before you write it.

## Set up

You need [Rex](https://www.superlogical.com/rex/docs/installation), [uv](https://docs.astral.sh/uv/) and Lua (`brew install lua`, for the syntax check of the plugin). The board is tested on macOS. If you use Linux or Windows, your reports and fixes are especially welcome, because that support is untested.

Clone the repository, and point Rex at your clone with Amber's `path`:

```lua
{ "local/jira-rex", path = os.getenv("HOME") .. "/src/jira-rex", main = "jira-rex", opts = { project = "ABC" } }
```

After a change to the Lua plugin, run `rex config reload`. To restart the board itself, run **Jira: Close**, then press the key.

To try a change without Jira, run the board on made-up tickets:

```sh
uv run --no-project python scripts/demo.py
```

## Check your change

Install the git hooks once. They run the quick checks on commit, and the tests and types on push:

```sh
uvx pre-commit install --install-hooks
```

Run all checks before you open a pull request:

```sh
uv run --no-project python tests/test_jira_rex.py   # tests; they need no Jira, network or terminal
uvx ruff@0.17.2 check . && uvx ruff@0.17.2 format --check .  # lint and format
uv run ty check                                    # types
luac -p rex/lua/jira-rex/init.lua                  # the plugin's syntax
```

## Rules

[AGENTS.md](AGENTS.md) describes how the code is organised and the rules it follows: the modules, the key rule, threads, the cache and the tests. Please read it before you change the code. Coding agents read it too, so if you use one, it already knows the rules.

- Use the Python standard library only.
- Add a test for every bug fix and new behaviour. A test for a bug fix must fail without the fix.
- Update the README in the same change as the behaviour it describes. Write in plain language, in short sentences.
- Never put real ticket text, names, links or screenshots in the repository. Use made-up data, and `scripts/demo.py` for screenshots (`scripts/screenshot.py` turns a Rex pane into a PNG).
- Write commit messages as [Conventional Commits](https://www.conventionalcommits.org), for example `fix(details): keep the title on top`. A hook checks the format.

## Claude Code

`.claude/settings.json` adds a hook for [Claude Code](https://claude.com/claude-code), which needs `jq` (`brew install jq`): after each edit of a Python file, `scripts/agent-postedit-check.sh` formats the file and runs ruff and ty. To turn it off, add `"disableAllHooks": true` to `.claude/settings.local.json`.
