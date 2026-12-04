"""One-shot runtime migration for the Rota rename (ADR 0043)."""

from dataclasses import dataclass
from pathlib import Path

EXIT_CODES: dict[str, int] = {"migrated": 0, "refused": 20, "failed": 70}


@dataclass(frozen=True)
class MigrationReport:
    """Outcome of one migrate_runtime call."""

    outcome: str
    source: str
    destination: str
    old_target: str
    new_target: str
    old_repository: str
    new_repository: str
    backup: str | None
    rows: dict[str, int]
    files: list[str]
    links: int
    worktrees_left: list[str]
    error: str | None


def migrate_runtime(
    *,
    source: Path,
    destination: Path,
    old_target: str,
    new_target: str,
    old_repository: str,
    new_repository: str,
) -> MigrationReport:
    """Move the runtime home and rename a target and its repository."""
    raise NotImplementedError
