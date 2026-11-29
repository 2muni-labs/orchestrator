"""Install a released orch tag when idle, check it and roll back (ADR 0033)."""

import fcntl
import json
import os
import re
import sqlite3
import subprocess
import tempfile
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Final

from orch import github, store
from orch.models import TaskState

TAG_PATTERN: Final = r"v[0-9]+\.[0-9]+\.[0-9]+"
PAUSE_REASON: Final = "upgrade"
RELEASE_AUTHOR: Final = "github-actions[bot]"
INSTALL_TIMEOUT_SEC: Final = 300
CHECK_TIMEOUT_SEC: Final = 60
BUSY_TIMEOUT: Final = timedelta(hours=2)
BUSY_RETRY: Final = timedelta(minutes=30)
BACKUP_KEEP: Final = 10
RESUME_IDLE: Final = timedelta(minutes=10)
TMUX_TIMEOUT_SEC: Final = 10
OPEN_TIMEOUT_SEC: Final = 120
PS: Final = "/bin/ps"
RULE_PATHS: Final = ("CLAUDE.md", "AGENTS.md", ".claude/", "config/")
_BACKUP_PATTERN: Final = rf"state\.pre-{TAG_PATTERN}\.([0-9]{{8}}T[0-9]{{6}}Z)\.db"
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
    resumed: tuple[str, ...] = ()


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
    targets: tuple[str, ...] = ()
    tmux: Path | None = None


def parse_etime(text: str) -> timedelta:
    """Parse the elapsed time that ps -o etime= prints."""
    raise NotImplementedError


def rules_changed_at(hub: Path) -> datetime | None:
    """Return when origin/main last changed the hub rule files, first-parent."""
    raise NotImplementedError


def resume_due(
    conn: sqlite3.Connection,
    env: UpgradeEnv,
    target: str,
    *,
    installed_at: datetime | None,
    rules_at: datetime | None,
    now: datetime,
) -> bool:
    """Return whether the main session of target should be resumed now."""
    raise NotImplementedError


def resume_sessions(
    conn: sqlite3.Connection, env: UpgradeEnv, *, installed_at: datetime | None
) -> tuple[str, ...]:
    """Resume every due main session and return the targets resumed."""
    raise NotImplementedError


def parse_tag(tag: str) -> tuple[int, int, int]:
    """Return the version numbers of a vX.Y.Z tag."""
    if re.fullmatch(TAG_PATTERN, tag) is None:
        raise ValueError("Expected a vX.Y.Z tag")
    major, minor, patch = tag[1:].split(".")
    return int(major), int(minor), int(patch)


def candidate(tags: Iterable[str], installed: str) -> str | None:
    """Return the largest vX.Y.Z tag above the installed X.Y.Z version."""
    latest_version = parse_tag(f"v{installed}")
    latest_tag = None
    for tag in tags:
        try:
            version = parse_tag(tag)
        except ValueError:
            continue
        if version > latest_version:
            latest_version, latest_tag = version, tag
    return latest_tag


def backup_state(
    conn: sqlite3.Connection, directory: Path, *, version: str, now: datetime
) -> Path:
    """Copy state.db with the sqlite backup API and keep the newest backups."""
    parse_tag(f"v{version}")
    directory = directory.absolute()
    directory.mkdir(parents=True, exist_ok=True)
    stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = directory / f"state.pre-v{version}.{stamp}.db"
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
            temporary = Path(stream.name)
        temporary.chmod(0o600)
        with closing(sqlite3.connect(temporary)) as backup:
            conn.backup(backup)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

    backups = []
    for entry in directory.iterdir():
        match = re.fullmatch(_BACKUP_PATTERN, entry.name)
        if match and entry.is_file(follow_symlinks=False):
            backups.append((match[1], entry))
    for _, old in sorted(backups, reverse=True)[BACKUP_KEEP:]:
        old.unlink()
    return path


def _git(hub: Path, *args: str) -> subprocess.CompletedProcess[str]:
    command = ["git", "-C", str(hub), *args]
    try:
        return subprocess.run(command, capture_output=True, text=True)
    except OSError:
        return subprocess.CompletedProcess(command, 1, "", "")


def _fast_forward(hub: Path) -> bool:
    branch = _git(hub, "branch", "--show-current")
    if branch.returncode != 0 or branch.stdout.strip() != "main":
        return False
    status = _git(hub, "status", "--porcelain")
    if status.returncode != 0 or status.stdout:
        return False
    return _git(hub, "merge", "--ff-only", "origin/main").returncode == 0


def _read_record(path: Path) -> tuple[str | None, dict[str, object]]:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError, RecursionError:
        return None, {}
    if not isinstance(record, dict) or not isinstance(record.get("tags"), dict):
        return None, {}
    installed_at = record.get("installed_at")
    if installed_at is not None and not isinstance(installed_at, str):
        return None, {}
    return installed_at, record["tags"]


def _write_record(
    path: Path, report: UpgradeReport, installed_at: str | None, tags: dict[str, object]
) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            json.dump(
                {"last": asdict(report), "installed_at": installed_at, "tags": tags},
                stream,
            )
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _skip_tag(entry: object, now: Callable[[], datetime]) -> bool:
    if not isinstance(entry, dict):
        return False
    outcome = entry.get("outcome")
    if outcome in (UpgradeOutcome.REFUSED, UpgradeOutcome.ROLLED_BACK):
        return True
    at = entry.get("at")
    if outcome != "busy_timeout" or not isinstance(at, str):
        return False
    try:
        retry_at = datetime.fromisoformat(at) + BUSY_RETRY
    except ValueError, OverflowError:
        return False
    return retry_at.utcoffset() is not None and now() < retry_at


def _refusal_reason(env: UpgradeEnv, tag: str) -> str | None:
    commit = _git(env.hub, "rev-parse", f"{tag}^{{commit}}")
    if commit.returncode != 0:
        return "not_on_main"
    main = _git(env.hub, "rev-list", "--first-parent", "origin/main")
    if main.returncode != 0 or commit.stdout.strip() not in main.stdout.splitlines():
        return "not_on_main"
    release = env.release(tag)
    if release is None:
        return "no_release"
    if release.draft or release.prerelease:
        return "draft"
    if release.author != RELEASE_AUTHOR:
        return "release_author"
    return None


def _busy_reason(conn: sqlite3.Connection, orch_home: Path) -> str | None:
    if store.list_tasks(conn, states=ACTIVE_STATES):
        return "tasks"
    locks = (
        orch_home / "agents.json.lock",
        *orch_home.glob("*/fulltest/lock"),
        *orch_home.glob("*/explore/*.lock"),
    )
    for path in locks:
        try:
            with path.open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except FileNotFoundError:
            continue
        except OSError:
            return "locks"
    return None


def _command_output(
    run: Runner, args: list[str], *, timeout: float, input: str | None = None
) -> str | None:
    try:
        result = run(args, timeout=timeout, input=input)
    except subprocess.TimeoutExpired, OSError:
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _json_field(output: str | None, *path: str) -> object:
    if output is None:
        return None
    try:
        value = json.loads(output)
    except ValueError, RecursionError:
        return None
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _install(env: UpgradeEnv, tag: str) -> bool:
    return (
        _command_output(
            env.run,
            [
                str(env.uv),
                "tool",
                "install",
                "--reinstall",
                f"orch @ git+file://{env.hub}@{tag}",
            ],
            timeout=INSTALL_TIMEOUT_SEC,
        )
        is not None
    )


def _version_matches(env: UpgradeEnv, version: str) -> bool:
    return (
        _command_output(
            env.run, [str(env.orch), "--version"], timeout=CHECK_TIMEOUT_SEC
        )
        == f"orch {version}"
    )


def _post_install_check(env: UpgradeEnv, version: str) -> str | None:
    if not _version_matches(env, version):
        return "check_version"
    versions = _command_output(
        env.run, [str(env.orch), "versions"], timeout=CHECK_TIMEOUT_SEC
    )
    if _json_field(versions, "orch", "installed") != version:
        return "check_versions"

    def guard(command: str) -> str | None:
        return _command_output(
            env.run,
            [str(env.orch), "hook", "pre-bash"],
            timeout=CHECK_TIMEOUT_SEC,
            input=json.dumps(
                {
                    "session_id": "x",
                    "hook_event_name": "PreToolUse",
                    "tool_name": "Bash",
                    "tool_input": {"command": command},
                    "cwd": "/tmp",
                }
            ),
        )

    if guard("git status") != "":
        return "check_guard"
    denied = guard("git push --force origin main")
    if _json_field(denied, "hookSpecificOutput", "permissionDecision") != "deny":
        return "check_guard"
    return None


def _user_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _install_and_check(
    conn: sqlite3.Connection, env: UpgradeEnv, report: UpgradeReport, tag: str
) -> UpgradeReport:
    version = tag[1:]
    backup = backup_state(
        conn, env.orch_home / "backups", version=version, now=env.now()
    )
    previous_schema = _user_version(conn)
    report = replace(report, backup=str(backup))
    reason = (
        _post_install_check(env, version) if _install(env, tag) else "install_failed"
    )
    if reason is None:
        store.remove_pause(conn, PAUSE_REASON)
        return replace(report, outcome=UpgradeOutcome.INSTALLED)

    if not _install(env, f"v{report.previous}") or not _version_matches(
        env, report.previous
    ):
        return replace(report, outcome=UpgradeOutcome.FAILED, reason=reason)
    restored_db = _user_version(conn) > previous_schema
    if restored_db:
        try:
            with closing(
                sqlite3.connect(f"{backup.as_uri()}?mode=ro", uri=True)
            ) as source:
                source.backup(conn)
        except sqlite3.Error:
            return replace(report, outcome=UpgradeOutcome.FAILED, reason=reason)
    store.remove_pause(conn, PAUSE_REASON)
    return replace(
        report,
        outcome=UpgradeOutcome.ROLLED_BACK,
        reason=reason,
        restored_db=restored_db,
    )


def _run_locked(
    conn: sqlite3.Connection,
    env: UpgradeEnv,
    report: UpgradeReport,
    recorded_tags: dict[str, object],
    *,
    auto: bool,
    tag: str | None,
    dry_run: bool,
) -> UpgradeReport:
    fetch = _git(env.hub, "fetch", "origin", "main", "refs/tags/v*:refs/tags/v*")
    if fetch.returncode != 0:
        if "would clobber existing tag" in fetch.stderr:
            return replace(
                report, outcome=UpgradeOutcome.REFUSED, reason="tag_mismatch"
            )
        return replace(report, outcome=UpgradeOutcome.BUSY, reason="fetch_failed")
    listed = _git(env.hub, "tag", "--list", "v*")
    if listed.returncode != 0:
        return replace(report, outcome=UpgradeOutcome.BUSY, reason="fetch_failed")
    tags = listed.stdout.splitlines()
    if tag is None:
        tag = candidate(tags, report.previous)
        if tag is None:
            return report
        if auto and _skip_tag(recorded_tags.get(tag), env.now):
            return replace(report, skipped_tag=tag)
    else:
        if tag not in tags:
            return replace(
                report, outcome=UpgradeOutcome.REFUSED, reason="no_tag", tag=tag
            )
        if parse_tag(tag) <= parse_tag(f"v{report.previous}"):
            return replace(
                report, outcome=UpgradeOutcome.REFUSED, reason="not_newer", tag=tag
            )

    report = replace(report, tag=tag)
    try:
        refusal = _refusal_reason(env, tag)
    except github.GitHubError:
        return replace(report, outcome=UpgradeOutcome.BUSY, reason="release_lookup")
    if refusal is not None:
        return replace(report, outcome=UpgradeOutcome.REFUSED, reason=refusal)

    if not dry_run:
        store.add_pause(conn, PAUSE_REASON, since=env.now().isoformat())
    busy = _busy_reason(conn, env.orch_home)
    if busy is not None:
        if not dry_run:
            pause = next(p for p in store.list_pauses(conn) if p.reason == PAUSE_REASON)
            if env.now() - datetime.fromisoformat(pause.since) >= BUSY_TIMEOUT:
                store.remove_pause(conn, PAUSE_REASON)
                busy = "busy_timeout"
        return replace(report, outcome=UpgradeOutcome.BUSY, reason=busy)
    if dry_run:
        return replace(report, outcome=UpgradeOutcome.READY)
    return _install_and_check(conn, env, report, tag)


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
    if tag is not None:
        parse_tag(tag)
    report = UpgradeReport(
        outcome=UpgradeOutcome.NONE,
        previous=env.installed_version,
        started_at=env.now().isoformat(),
    )
    if auto and not enabled:
        return replace(report, outcome=UpgradeOutcome.DISABLED)
    if env.uv is None:
        return replace(report, outcome=UpgradeOutcome.FAILED, reason="uv_missing")
    if env.orch is None:
        return replace(report, outcome=UpgradeOutcome.FAILED, reason="orch_missing")

    with (env.orch_home / "upgrade.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return replace(report, outcome=UpgradeOutcome.BUSY, reason="locked")

        path = env.orch_home / "upgrade.json"
        installed_at, tags = _read_record(path)
        report = _run_locked(
            conn, env, report, tags, auto=auto, tag=tag, dry_run=dry_run
        )
        outcome, reason = report.outcome, report.reason
        if outcome == UpgradeOutcome.INSTALLED:
            installed_at = env.now().isoformat()
            env.notify("upgrade_done", report.tag or "")
        elif (
            outcome
            in (
                UpgradeOutcome.REFUSED,
                UpgradeOutcome.ROLLED_BACK,
                UpgradeOutcome.FAILED,
            )
            or reason == "busy_timeout"
        ):
            if (
                not dry_run
                and report.tag is not None
                and reason not in ("no_tag", "not_newer")
            ):
                tags[report.tag] = {
                    "outcome": "busy_timeout"
                    if reason == "busy_timeout"
                    else outcome.value,
                    "reason": reason,
                    "at": env.now().isoformat(),
                }
            env.notify("upgrade_failed", report.tag or "")

        if not dry_run:
            if outcome in (UpgradeOutcome.NONE, UpgradeOutcome.INSTALLED) or (
                outcome == UpgradeOutcome.BUSY
                and reason in ("tasks", "locks", "busy_timeout")
            ):
                report = replace(report, hub_updated=_fast_forward(env.hub))
            _write_record(path, report, installed_at, tags)
        return report
