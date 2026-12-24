"""Terminal output uses the desktop's default foreground for readable contrast."""

import sys

from rich.console import Console


# Disable ANSI styles, including dim text and automatic JSON highlighting.
console = Console(color_system=None, highlight=False)


def interactive_terminal() -> bool:
    return all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))
