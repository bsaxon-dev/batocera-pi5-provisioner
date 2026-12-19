"""A plan is a list of file changes plus commands. Dry-run prints it; apply writes it."""
from __future__ import annotations

import difflib
from dataclasses import dataclass, field

from . import ui

MASK = "********"


@dataclass
class FileChange:
    path: str                 # display path, e.g. E:\config.txt or /boot/config.txt
    before: str | None        # None = file does not exist yet
    after: str
    secret: bool = False
    executable: bool = False
    quiet: bool = False       # long static script: summarise instead of a full diff

    @property
    def changed(self) -> bool:
        return self.before != self.after


@dataclass
class Plan:
    title: str
    changes: list[FileChange] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)
    secrets: list[str] = field(default_factory=list)   # values to mask in output

    def mask(self, text: str) -> str:
        for s in sorted(self.secrets, key=len, reverse=True):
            if s:
                text = text.replace(s, MASK)
        return text

    def show(self) -> int:
        """Print every change as a diff. Returns the number of changed files."""
        ui.header(self.title)
        n = 0
        for c in self.changes:
            if not c.changed:
                ui.skip(f"{c.path} (already up to date)")
                continue
            n += 1
            if c.secret:
                ui.warn(f"{c.path} ({'new' if c.before is None else 'changed'}; holds secrets, content hidden)")
                continue
            if c.quiet:
                ui.info(f"{c.path} ({'new' if c.before is None else 'updated'} script, {len(c.after.splitlines())} lines)")
                continue
            before = (c.before or "").splitlines(keepends=True)
            after = c.after.splitlines(keepends=True)
            label = "new file" if c.before is None else "changed"
            ui.info(f"{c.path} ({label})")
            ui.diff(self.mask("".join(difflib.unified_diff(before, after, f"a/{c.path.lstrip('/')}", f"b/{c.path.lstrip('/')}"))))
        for cmd in self.commands:
            ui.info(f"would run: {self.mask(cmd)}")
        ui.info(f"Summary: {n} file(s) to change, {len(self.commands)} command(s).")
        return n
