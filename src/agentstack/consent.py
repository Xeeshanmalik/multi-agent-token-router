"""Consent gate for anything that costs money, bandwidth or disk (§3 principle 7).

Every model download, image pull, package install and paid agent call must go through
`confirm`, which states what will happen and its size or estimated cost.
"""

import sys
from collections.abc import Callable

from rich.console import Console
from rich.prompt import Confirm


def _rich_ask(question: str) -> bool:
    return Confirm.ask(question, default=False)


def confirm(
    action: str,
    cost: str,
    *,
    yes: bool,
    interactive: bool | None = None,
    ask: Callable[[str], bool] = _rich_ask,
    console: Console | None = None,
) -> bool:
    """Return True only if the user consents to `action`, which costs `cost`.

    `yes=True` (from `--yes`) consents without prompting. Otherwise the user is asked when
    stdin is a terminal; when it is not, consent is refused, since nobody can answer.
    """
    out = console or Console(stderr=True)
    description = f"{action} ({cost})"
    if yes:
        out.print(f"[dim]--yes given: {description}[/dim]")
        return True
    if interactive is None:
        interactive = sys.stdin.isatty()
    if not interactive:
        out.print(f"[yellow]Refused without a terminal: {description}. Re-run with --yes.[/yellow]")
        return False
    return ask(f"{description}. Proceed?")
