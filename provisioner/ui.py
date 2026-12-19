"""Console output and prompts. Uses rich when installed, plain text otherwise."""
from __future__ import annotations

import getpass
import sys
from typing import Callable, Iterable, Optional

try:  # rich is optional at runtime; requirements.txt installs it
    from rich.console import Console
    from rich.panel import Panel
    from rich.syntax import Syntax
    _console: Optional[Console] = Console(highlight=False)
except ImportError:  # pragma: no cover
    _console = None

ASSUME_YES = False   # set by --yes: accept every default


def set_no_color() -> None:
    global _console
    if _console is not None:
        _console = Console(highlight=False, no_color=True)


def _print(msg: str, style: str = "") -> None:
    if _console is not None:
        _console.print(msg, style=style or None, markup=False, soft_wrap=True)
    else:
        print(msg)


def header(title: str) -> None:
    if _console is not None:
        _console.print()
        _console.print(Panel(title, style="bold cyan", expand=False))
    else:
        print(f"\n=== {title} ===")


def info(msg: str) -> None:
    _print(msg)


def ok(msg: str) -> None:
    _print(f"[ OK ] {msg}", "green")


def skip(msg: str) -> None:
    _print(f"[SKIP] {msg}", "yellow")


def warn(msg: str) -> None:
    _print(f"[WARN] {msg}", "yellow")


def err(msg: str) -> None:
    if _console is not None:
        _console.print(f"[FAIL] {msg}", style="bold red", markup=False)
    else:
        print(f"[FAIL] {msg}", file=sys.stderr)


def dim(msg: str) -> None:
    _print(msg, "dim")


def diff(text: str) -> None:
    if not text:
        return
    if _console is not None:
        _console.print(Syntax(text, "diff", theme="ansi_dark", word_wrap=True))
    else:
        print(text)


def raw(text: str) -> None:
    """Stream text from the Pi, coloured by its status tag."""
    for line in text.splitlines():
        if " FAIL " in line or line.startswith("FAIL"):
            _print(line, "red")
        elif " OK " in line:
            _print(line, "green")
        elif " SKIP " in line or " WARN " in line:
            _print(line, "yellow")
        elif line.startswith(("+", "-")) and not line.startswith(("+++", "---")):
            _print(line, "green" if line.startswith("+") else "red")
        else:
            _print(line)


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

def _input(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        return ""


def ask(question: str, default: str = "", validate: Optional[Callable[[str], Optional[str]]] = None,
        allow_empty: bool = False) -> str:
    """Free-text prompt. validate(value) returns an error string or None."""
    while True:
        if ASSUME_YES:
            value = default
        else:
            suffix = f" [{default}]" if default else ""
            value = _input(f"  {question}{suffix}: ").strip() or default
        if not value and not allow_empty:
            if ASSUME_YES:
                raise SystemExit(f"--yes: '{question}' has no default; set it in the profile")
            warn("A value is required.")
            continue
        problem = validate(value) if (validate and value) else None
        if problem:
            if ASSUME_YES:
                raise SystemExit(f"--yes: invalid default for '{question}': {problem}")
            warn(problem)
            continue
        return value


def ask_bool(question: str, default: bool) -> bool:
    if ASSUME_YES:
        return default
    hint = "Y/n" if default else "y/N"
    while True:
        value = _input(f"  {question} [{hint}]: ").strip().lower()
        if not value:
            return default
        if value in ("y", "yes"):
            return True
        if value in ("n", "no"):
            return False
        warn("Please answer y or n.")


def ask_choice(question: str, options: list[tuple[str, str]], default: str) -> str:
    """options: [(value, label)]. Returns the chosen value."""
    if ASSUME_YES:
        return default
    info(f"  {question}")
    for i, (value, label) in enumerate(options, 1):
        mark = "  (default)" if value == default else ""
        info(f"    {i}. {label}{mark}")
    default_index = next((i for i, (v, _) in enumerate(options, 1) if v == default), 1)
    while True:
        raw_value = _input(f"  Choose 1-{len(options)} [{default_index}]: ").strip()
        if not raw_value:
            return options[default_index - 1][0]
        if raw_value.isdigit() and 1 <= int(raw_value) <= len(options):
            return options[int(raw_value) - 1][0]
        warn("Type the number of an option.")


def ask_multi(question: str, options: list[tuple[str, str]], selected: Iterable[str],
              locked: Iterable[str] = ()) -> list[str]:
    """Checkbox-style list. Type numbers to toggle, Enter to accept."""
    chosen = set(selected)
    locked = set(locked)
    chosen |= locked
    if ASSUME_YES:
        return [v for v, _ in options if v in chosen]
    while True:
        info(f"  {question}")
        for i, (value, label) in enumerate(options, 1):
            box = "[x]" if value in chosen else "[ ]"
            tag = "  (required)" if value in locked else ""
            info(f"    {i:>2}. {box} {label}{tag}")
        raw_value = _input("  Numbers to toggle (e.g. 3 5), Enter to accept: ").strip()
        if not raw_value:
            return [v for v, _ in options if v in chosen]
        for token in raw_value.replace(",", " ").split():
            if not token.isdigit() or not 1 <= int(token) <= len(options):
                warn(f"Ignoring '{token}'.")
                continue
            value = options[int(token) - 1][0]
            if value in locked:
                warn(f"{options[int(token) - 1][1]} is required and stays on.")
            elif value in chosen:
                chosen.discard(value)
            else:
                chosen.add(value)


def ask_secret(question: str, required: bool = True, confirm: bool = False) -> str:
    """Hidden input. Never echoed, never saved."""
    if ASSUME_YES:
        if required:
            raise SystemExit(f"--yes cannot answer the secret prompt '{question}'")
        return ""
    while True:
        value = getpass.getpass(f"  {question}: ")
        if not value and required:
            warn("A value is required.")
            continue
        if value and confirm and getpass.getpass("  Type it again: ") != value:
            warn("The two entries differ, try again.")
            continue
        return value
