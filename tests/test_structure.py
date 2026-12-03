"""The module boundaries: the core imports no view module."""

import ast
import re
from pathlib import Path

from support import run

import jira_rex

# Modules that tie the core to a program such as Rex. They use the core, and no view module, and the core does not use them.
INTEGRATION_MODULES = {"rexio"}
CORE_MODULES = {
    "conf",
    "system",
    "humanize",
    "jira",
    "cache",
    "adf",
    "adfmarkdown",
    "workboard",
    "boardcolumns",
    "inflight",
    "boardsync",
    "boardstore",
    "changes",
    "commands",
    "reads",
    "writes",
    "webpreviews",
    "ticket",
    "previewdata",
    "ticketfiles",
    "markdown",
    "projects",
    "launch",
    "logins",
}


def test_the_core_imports_no_view_module_and_the_view_reaches_jira_only_through_named_operations():
    for path in Path(jira_rex.__file__).parent.glob("*.py"):
        if path.stem.startswith("__"):
            continue
        source = path.read_text()
        # Imports under TYPE_CHECKING are for annotations only, so only the module's top-level imports count.
        imported = {a.name for node in ast.parse(source).body if isinstance(node, ast.ImportFrom) and node.level == 1 for a in node.names}
        if path.stem in CORE_MODULES:
            assert imported <= CORE_MODULES, f"{path.stem} imports modules that are not core: {imported - CORE_MODULES}"
        elif path.stem in INTEGRATION_MODULES:
            assert imported <= CORE_MODULES | INTEGRATION_MODULES, f"{path.stem} imports the view modules"
        else:
            assert not re.search(r"jira\.(rest|acli|get_all|run_tool)\(", source), f"{path.stem} calls Jira directly"


def test_no_module_imports_another_in_a_circle():
    package = Path(jira_rex.__file__).parent
    imports = {}
    for path in package.glob("*.py"):
        if not path.stem.startswith("__"):
            tree = ast.parse(path.read_text())
            imports[path.stem] = {a.name for n in tree.body if isinstance(n, ast.ImportFrom) and n.level == 1 for a in n.names}
    graph = {module: imported & imports.keys() for module, imported in imports.items()}
    done, stack = set(), []

    def visit(module):
        assert module not in stack, "import cycle: " + " -> ".join([*stack[stack.index(module) :], module])
        if module not in done:
            stack.append(module)
            for imported in sorted(graph[module]):
                visit(imported)
            stack.pop()
            done.add(module)

    for module in sorted(graph):
        visit(module)


if __name__ == "__main__":
    run(globals())
