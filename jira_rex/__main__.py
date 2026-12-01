#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["windows-curses>=2.4.2; sys_platform == 'win32'"]  # Windows Python has no curses
# ///
"""Starts jira-rex: `uv run --script jira_rex/__main__.py [login | my-tickets | clear-cache | view KEY]`, or `python -m jira_rex`."""

import os
import sys

if not __package__:  # run as a script: import the package from the folder above, not this one
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))  # realpath: a symlink on PATH works too

from jira_rex.mainloop import main

main()
