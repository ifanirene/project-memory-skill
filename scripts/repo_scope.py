"""Resolve repository-owned paths without descending into sibling checkouts."""
from __future__ import annotations

from fnmatch import fnmatchcase
import os
from pathlib import Path
import stat
from typing import Iterable


def _mode(path: Path) -> int:
    try:
        return path.lstat().st_mode
    except FileNotFoundError:
        return 0


def owned_path(root: Path, path: Path) -> Path | None:
    """Allow missing children. Reject links, Git metadata and nested worktrees."""
    root = root.absolute()
    try:
        parts = (root / path).relative_to(root).parts
    except ValueError:
        return None
    current = root
    if root.is_symlink():
        return None
    for name in parts:
        if name == ".." or name.casefold() == ".git":
            return None
        current /= name
        mode = _mode(current)
        if stat.S_ISLNK(mode) or (stat.S_ISDIR(mode) and _mode(current / ".git")):
            return None
    return current


def safe_files(root: Path, patterns: Iterable[str], skipped: list[Path] | None = None,
               directories: list[Path] | None = None) -> list[Path]:
    """Glob relative patterns. Prune excluded directories *before* scanning them."""
    root = root.absolute()
    globs = set()
    for value in patterns:
        pattern = Path(value)
        if pattern.is_absolute() or ".." in pattern.parts or not pattern.parts:
            raise ValueError(f"Unsafe glob: {value!r}")
        globs.add(pattern.parts)
    result = []

    def visit(directory, active):
        try:
            if directory.is_symlink() or (directory != root and _mode(directory / ".git")):
                if skipped is not None:
                    skipped.append(directory)
                return
            # ** may match no components or an arbitrary number of directories.
            for pattern in list(active):
                while pattern and pattern[0] == "**":
                    pattern = pattern[1:]
                    if pattern:
                        active.add(pattern)
            with os.scandir(directory) as entries:
                if directories is not None:
                    directories.append(directory)
                for entry in entries:
                    if entry.name.casefold() in {".git", ".project-memory-recovery"}:
                        continue
                    matches = {p[1:] for p in active
                               if p[0] != "**" and fnmatchcase(entry.name, p[0])}
                    descend = {p for p in active if p[0] == "**"} | (matches - {()})
                    if entry.is_symlink():
                        if skipped is not None and matches:
                            skipped.append(Path(entry.path))
                    elif descend and entry.is_dir(follow_symlinks=False):
                        visit(Path(entry.path), descend)
                    elif () in matches and entry.is_file(follow_symlinks=False):
                        result.append(Path(entry.path))
        except OSError as exc:
            if skipped is None:
                raise
            skipped.append(Path(exc.filename or directory))

    if globs:
        visit(root, globs)
    return sorted(result)
