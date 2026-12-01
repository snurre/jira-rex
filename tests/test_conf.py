"""Settings: projects and the config file."""

import json
import os
import tempfile
from pathlib import Path
from unittest import mock

from support import jb, run


def test_parse_projects_reads_json_settings_by_upper_case_name():
    assert jb.parse_projects("") == [{}]
    assert jb.parse_projects("not json") == [{}]
    assert jb.parse_projects("[]") == [{}]
    assert jb.parse_projects('[{"project": "WEB", "done_days": 7}, {"name": "Sales", "jql": "project = SAL"}]') == [
        {"PROJECT": "WEB", "DONE_DAYS": "7"},
        {"NAME": "Sales", "JQL": "project = SAL"},
    ]
    assert jb.project_name({"NAME": "Sales", "PROJECT": "SAL"}) == "Sales"
    assert jb.project_name({"PROJECT": "SAL"}) == "SAL"


def test_use_project_swaps_the_settings_that_the_variables_do_not_set():
    os.environ.pop("JIRA_BOARD_PROJECT", None)
    os.environ.pop("JIRA_BOARD_JQL", None)
    try:
        jb.use_project({"PROJECT": "WEB", "DONE_DAYS": "7", "REPO": "/code/web", "DEFAULT_TYPE": "Bug"})
        shown = jb.ProjectSettings(jb.ACTIVE)
        assert (shown.project, shown.done_days, shown.repo, shown.default_type) == ("WEB", "7", "/code/web", "Bug")
        assert jb.jql() == "project = WEB AND (statusCategory != Done OR resolved >= -7d) ORDER BY Rank ASC"
        jb.use_project({"PROJECT": "SAL", "JQL": "project = SAL AND sprint in openSprints()"})
        shown = jb.ProjectSettings(jb.ACTIVE)
        assert (shown.project, shown.done_days, shown.default_type) == ("SAL", "", "Task")
        assert jb.jql() == "project = SAL AND sprint in openSprints() ORDER BY Rank ASC"
        assert jb.env("COLUMNS") == ""
        os.environ["JIRA_BOARD_COLUMNS"] = "A|B"
        assert jb.env("COLUMNS") == "A|B"
        jb.use_project({"COLUMNS": "C"})
        assert jb.env("COLUMNS") == "C"
    finally:
        os.environ.pop("JIRA_BOARD_COLUMNS", None)
        jb.use_project({})


def test_the_config_file_sets_the_options_as_the_rex_plugin_does():
    path = os.path.join(tempfile.mkdtemp(prefix="jira-rex-tests-"), "config.toml")
    Path(path).write_text(
        'site = "https://acme.atlassian.net"\nlabels = true\nrefresh = 60\ndone = ["Done", "Closed"]\nrepo = "~/code"\n'
        'key = "cmd+j"  # for the Rex plugin only\n\n'
        '[[projects]]\nproject = "FLEX"\nboard = 67\ncolumns = [["Backlog", ["Backlog", "Triage"]], "To Do"]\n\n'
        '[[projects]]\nproject = "SF"\ndone = ["Shipped"]\n'
    )
    clean = {k: v for k, v in os.environ.items() if not k.startswith("JIRA_BOARD_")}
    with mock.patch.dict(os.environ, clean, clear=True):
        assert jb.read_config(path) == ""
        assert os.environ["JIRA_BOARD_SITE"] == "https://acme.atlassian.net" and os.environ["JIRA_BOARD_LABELS"] == "true"
        assert os.environ["JIRA_BOARD_REFRESH"] == "60" and "JIRA_BOARD_KEY" not in os.environ
        assert json.loads(os.environ["JIRA_BOARD_PROJECTS"]) == [
            {"PROJECT": "FLEX", "BOARD": "67", "COLUMNS": "Backlog:Backlog,Triage|To Do", "DONE": "Done,Closed", "REPO": "~/code"},
            {"PROJECT": "SF", "DONE": "Shipped", "REPO": "~/code"},
        ]
    with mock.patch.dict(os.environ, {**clean, "JIRA_BOARD_PROJECT": "X"}, clear=True):
        assert jb.read_config(path) == "" and "JIRA_BOARD_SITE" not in os.environ  # the Rex plugin's options win
    with mock.patch.dict(os.environ, clean, clear=True):
        assert jb.read_config(path + ".missing") == ""
        for text, error in [
            ('projet = "FLEX"\n', "unknown option projet"),
            ("project = [1]\n", "is not a text"),
            ('columns = [["A"]]\n', "not a status name"),
            ("project = \n", "has an error"),
        ]:
            Path(path).write_text(text)
            assert error in jb.read_config(path), text
        assert "JIRA_BOARD_PROJECT" not in os.environ  # a file with an error sets nothing


def test_project_settings_hold_one_projects_values_whatever_project_is_on_show():
    with mock.patch.dict(os.environ, {}, clear=False):
        for name in ("JIRA_BOARD_PROJECT", "JIRA_BOARD_JQL", "JIRA_BOARD_DONE", "JIRA_BOARD_REPO", "JIRA_BOARD_DONE_DAYS"):
            os.environ.pop(name, None)
        web = jb.ProjectSettings({"PROJECT": "WEB", "DONE": "Closed, Done", "REPO": "/code/web", "DONE_DAYS": "7", "DEFAULT_TYPE": "Bug"})
        sales = jb.ProjectSettings({"NAME": "Sales", "JQL": "project = SAL"})
        jb.use_project({"PROJECT": "OTHER"})  # another project on show changes neither
        assert (web.project, web.done, web.repo, web.default_type, web.done_days) == ("WEB", ["Closed", "Done"], "/code/web", "Bug", "7")
        assert web.jql() == "project = WEB AND (statusCategory != Done OR resolved >= -7d) ORDER BY Rank ASC"
        assert sales.jql() == "project = SAL ORDER BY Rank ASC" and sales.name == "Sales" and sales.project == ""
        assert web.backlog_jql().startswith("project = WEB AND statusCategory != Done AND NOT (")
        assert jb.ProjectSettings({}).jql() == "" and jb.ProjectSettings().done == ["Done"]


def test_boards_of_two_projects_keep_their_own_settings():
    web = jb.Board(settings=jb.ProjectSettings({"PROJECT": "WEB", "DONE": "Closed"}))
    sales = jb.Board(settings=jb.ProjectSettings({"PROJECT": "SAL"}))
    jb.use_project({"PROJECT": "OTHER"})
    assert (web.project, sales.project) == ("WEB", "SAL") and web.query != sales.query and "WEB" in web.query
    assert web.order()[-1] == "Closed" and sales.order()[-1] == "Done"
    assert jb.Board().project == "OTHER"  # a board made without settings takes the project on show


if __name__ == "__main__":
    run(globals())
