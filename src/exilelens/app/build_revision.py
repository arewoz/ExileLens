"""Lightweight on-disk PoB build file revision tracking."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BuildFileRevision:
    path: str
    mtime_ns: int
    size: int
    sha256: str = ""

    def changed_from(self, other: BuildFileRevision | None) -> bool:
        if other is None:
            return True
        if self.path != other.path:
            return True
        return self.mtime_ns != other.mtime_ns or self.size != other.size

    def token(self) -> str:
        """Compact identity handed to the PoB worker for the loaded generation."""
        return f"{self.mtime_ns}:{self.size}:{self.sha256[:16]}"


def read_build_revision(path: str | Path) -> BuildFileRevision | None:
    resolved = str(Path(path).resolve())
    try:
        stat = os.stat(resolved)
    except OSError:
        return None
    return BuildFileRevision(path=resolved, mtime_ns=int(stat.st_mtime_ns), size=int(stat.st_size))
