**What this changes and why**

**How you checked it**

- [ ] `uv run --no-project python tests/test_jira_rex.py` passes, with a new test for the change
- [ ] `uvx ruff check . && uvx ruff format --check .` and `uv run ty check` pass
- [ ] The README describes the change, if a user can see it
- [ ] No real ticket text, names or links in the code, tests or screenshots (use `scripts/demo.py`)
