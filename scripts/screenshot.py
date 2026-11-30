"""Turns a Rex pane into a PNG, for the README: `rex capture --format html` gives the screen, and Chrome draws it.

    uv run --no-project python scripts/screenshot.py SESSION docs/board.png

Run it on a pane that shows scripts/demo.py, so the picture has made-up tickets only. Needs Google Chrome and a Nerd Font
(FiraCode Nerd Font by default; set JIRA_REX_FONT to use another). JIRA_REX_THEME=light draws it in light colours.
"""

import os
import re
import subprocess
import sys
import tempfile

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
FONT = os.environ.get("JIRA_REX_FONT", "FiraCode Nerd Font Mono")
THEMES = {  # Catppuccin Mocha and Latte: (background, foreground, the 16 terminal colours)
    "dark": ("#1e1e2e", "#cdd6f4", [
        "#45475a", "#f38ba8", "#a6e3a1", "#f9e2af", "#89b4fa", "#f5c2e7", "#94e2d5", "#bac2de",
        "#585b70", "#f38ba8", "#a6e3a1", "#f9e2af", "#89b4fa", "#f5c2e7", "#94e2d5", "#a6adc8",
    ]),
    "light": ("#eff1f5", "#4c4f69", [
        "#5c5f77", "#d20f39", "#40a02b", "#df8e1d", "#1e66f5", "#ea76cb", "#179299", "#acb0be",
        "#6c6f85", "#d20f39", "#40a02b", "#df8e1d", "#1e66f5", "#ea76cb", "#179299", "#bcc0cc",
    ]),
}  # fmt: skip
BACKGROUND, FOREGROUND, BASE = THEMES[os.environ.get("JIRA_REX_THEME", "dark")]


def palette() -> list[str]:
    """The 256 terminal colours: the 16 of the theme, the 6x6x6 colour cube and the grey ramp."""
    colours = list(BASE)
    steps = [0, 95, 135, 175, 215, 255]
    colours += [f"#{steps[n // 36]:02x}{steps[n // 6 % 6]:02x}{steps[n % 6]:02x}" for n in range(216)]
    colours += [f"#{8 + 10 * n:02x}{8 + 10 * n:02x}{8 + 10 * n:02x}" for n in range(24)]
    return colours


def restyle(html: str) -> str:
    """Reversed text (which the capture draws with a CSS invert filter) as real colours: its own colour behind it."""

    def swap(match: re.Match[str]) -> str:
        style = match.group(1)
        if "invert(100%)" not in style:
            return match.group(0)
        colour = re.search(r"(?<![-\w])color: ([^;]+);", style)
        style = re.sub(r"(?<![-\w])color: [^;]+;", "", style).replace("filter: invert(100%);", "")
        behind = colour.group(1) if colour else FOREGROUND
        return f'style="{style}background: {behind};color: {BACKGROUND};"'

    return re.sub(r'style="([^"]*)"', swap, html)


def page(capture: str) -> str:
    variables = "".join(f"--vt-palette-{n}: {colour};" for n, colour in enumerate(palette()))
    return f"""<!doctype html><meta charset="utf-8"><style>
:root {{ {variables} }}
body {{ margin: 0; padding: 18px 22px; background: {BACKGROUND}; color: {FOREGROUND}; display: inline-block; }}
body > div {{ font-family: "{FONT}", monospace !important; font-size: 15px; line-height: 1.32; }}
</style>{restyle(capture)}"""


def main(session: str, out: str) -> None:
    capture = subprocess.run(["rex", "capture", "-s", session, "--format", "html"], capture_output=True, text=True, check=True).stdout
    text = subprocess.run(["rex", "capture", "-s", session], capture_output=True, text=True, check=True).stdout.rstrip("\n").split("\n")
    rows, columns = len(text), max(len(line.rstrip()) for line in text)
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as f:
        f.write(page(capture))
    width, height = int(columns * 9.05) + 44, int(rows * 19.8) + 36
    subprocess.run(
        [CHROME, "--headless=new", "--hide-scrollbars", "--force-device-scale-factor=2", f"--window-size={width},{height}",
         f"--screenshot={os.path.abspath(out)}", f"file://{f.name}"],
        capture_output=True, check=True,
    )  # fmt: skip
    os.remove(f.name)
    print(f"{out}: {columns} x {rows} cells")


if __name__ == "__main__":
    main(*sys.argv[1:3])
