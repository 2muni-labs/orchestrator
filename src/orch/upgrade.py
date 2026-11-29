"""Install a released orch tag when idle, check it and roll back (ADR 0033)."""

import sqlite3
import subprocess
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Final

from orch import github
from orch.models import TaskState

TAG_PATTERN: Final = r"v[0-9]+\.[0-9]+\.[0-9]+"
PAUSE_REASON: Final = "upgrade"
RELEASE_AUTHOR: Final = "github-actions[bot]"
INSTALL_TIMEOUT_SEC: Final = 300
CHECK_TIMEOUT_SEC: Final = 60
BUSY_TIMEOUT: Final = timedelta(hours=2)
BUSY_RETRY: Final = timedelta(minutes=30)
BACKUP_KEEP: Final = 10
ACTIVE_STATES: Final = (
    TaskState.RESERVED,
    TaskState.RUNNING,
    TaskState.GATING,
    TaskState.REVIEWING,
)


class UpgradeOutcome(StrEnum):
    """Outcome of one orch upgrade run."""

    NONE = "none"
    DISABLED = "disabled"
    BUSY = "busy"
    READY = "ready"
    INSTALLED = "installed"
    REFUSED = "refused"
    ROLLED_BACK = "rolled_back"
    FAILED = "failed"


EXIT_CODES: Final[Mapping[UpgradeOutcome, int]] = {
    UpgradeOutcome.NONE: 0,
    UpgradeOutcome.DISABLED: 0,
    UpgradeOutcome.BUSY: 0,
    UpgradeOutcome.READY: 0,
    UpgradeOutcome.INSTALLED: 0,
    UpgradeOutcome.REFUSED: 20,
    UpgradeOutcome.ROLLED_BACK: 20,
    UpgradeOutcome.FAILED: 70,
}


@dataclass(frozen=True, slots=True, kw_only=True)
class UpgradeReport:
    """What one orch upgrade run did."""

    outcome: UpgradeOutcome
    previous: str
    started_at: str
    reason: str | None = None
    tag: str | None = None
    skipped_tag: str | None = None
    backup: str | None = None
    restored_db: bool = False
    hub_updated: bool = False


Runner = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True, slots=True, kw_only=True)
class UpgradeEnv:
    """Everything run_upgrade touches outside state.db, the hub clone and orch_home."""

    orch_home: Path
    hub: Path
    uv: Path | None
    orch: Path | None
    installed_version: str
    run: Runner
    release: Callable[[str], github.Release | None]
    notify: Callable[[str, str], None]
    now: Callable[[], datetime]


def parse_tag(tag: str) -> tuple[int, int, int]:
    """Return the version numbers of a vX.Y.Z tag."""
    raise NotImplementedError


def candidate(tags: Iterable[str], installed: str) -> str | None:
    """Return the largest vX.Y.Z tag above the installed X.Y.Z version."""
    raise NotImplementedError


def backup_state(
    conn: sqlite3.Connection, directory: Path, *, version: str, now: datetime
) -> Path:
    """Copy state.db with the sqlite backup API and keep the newest backups."""
    raise NotImplementedError


def run_upgrade(
    conn: sqlite3.Connection,
    env: UpgradeEnv,
    *,
    auto: bool,
    enabled: bool,
    tag: str | None,
    dry_run: bool,
) -> UpgradeReport:
    """Check, install and verify a new tag, rolling back on a failed check."""
    raise NotImplementedError
