"""A failure to remove the gate's temporary directory never replaces the result."""

import os
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from orch import gate
from orch.sandbox import SandboxError

PREFIX = "임시 디렉터리 삭제 실패: "

REAL_RMTREE = shutil.rmtree


class Removal:
    """Stands in for shutil.rmtree on the gate's temporary directory only."""

    def __init__(self) -> None:
        self.error: BaseException = PermissionError("secret detail")
        self.before: Callable[[], None] = lambda: None
        self.calls: list[Path] = []

    def __call__(self, path: object, *args: object, **kwargs: object) -> None:
        if not Path(str(path)).name.startswith("orch-gate-"):
            REAL_RMTREE(path, *args, **kwargs)
            return
        self.calls.append(Path(str(path)))
        self.before()
        raise self.error


@pytest.fixture
def removal(monkeypatch: pytest.MonkeyPatch) -> Iterator[Removal]:
    fake = Removal()
    monkeypatch.setattr(shutil, "rmtree", fake)
    yield fake
    for path in fake.calls:
        REAL_RMTREE(path, ignore_errors=True)


@pytest.fixture
def worktree(tmp_path: Path) -> Path:
    path = tmp_path / "wt"
    path.mkdir()
    return path


@pytest.fixture
def log_path(tmp_path: Path) -> Path:
    return tmp_path / "logs" / "gate.log"


def lines(log_path: Path) -> list[str]:
    return log_path.read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("code", [0, 3])
def test_the_exit_code_is_kept_and_the_failure_is_logged(
    worktree: Path, log_path: Path, removal: Removal, code: int
) -> None:
    assert gate.run_command(f"echo hi; exit {code}", worktree, log_path) == code
    assert lines(log_path) == [
        f"$ echo hi; exit {code}",
        "hi",
        PREFIX + "PermissionError",
    ]
    assert len(removal.calls) == 1


def test_a_timeout_is_kept(worktree: Path, log_path: Path, removal: Removal) -> None:
    assert gate.run_command("sleep 30", worktree, log_path, timeout_sec=1) is None
    assert lines(log_path)[-1] == PREFIX + "PermissionError"
    assert len(removal.calls) == 1


@pytest.mark.parametrize(
    "original", [SandboxError("original"), OSError("original"), KeyboardInterrupt()]
)
def test_the_original_exception_is_kept(
    worktree: Path,
    log_path: Path,
    removal: Removal,
    monkeypatch: pytest.MonkeyPatch,
    original: BaseException,
) -> None:
    def fail(**kwargs: object) -> None:
        raise original

    monkeypatch.setattr(gate.gate_sandbox, "check", fail)
    with pytest.raises(type(original)) as caught:
        gate.run_command("true", worktree, log_path)
    assert caught.value is original
    assert lines(log_path)[-1] == PREFIX + "PermissionError"
    assert len(removal.calls) == 1


def test_a_log_that_cannot_be_written_does_not_replace_the_result(
    worktree: Path, log_path: Path, removal: Removal
) -> None:
    def block_log() -> None:
        log_path.unlink()
        log_path.mkdir()

    removal.before = block_log
    assert gate.run_command("exit 3", worktree, log_path) == 3
    assert log_path.is_dir()
    assert len(removal.calls) == 1


def test_another_exception_from_the_removal_still_propagates(
    worktree: Path, log_path: Path, removal: Removal
) -> None:
    removal.error = RuntimeError("bug")
    with pytest.raises(RuntimeError, match="bug"):
        gate.run_command("true", worktree, log_path)


def test_a_successful_removal_logs_nothing(worktree: Path, log_path: Path) -> None:
    assert gate.run_command("echo hi", worktree, log_path) == 0
    assert lines(log_path) == ["$ echo hi", "hi"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_a_directory_the_command_locked_does_not_replace_the_result(
    worktree: Path, log_path: Path
) -> None:
    command = (
        'printf %s "$TMPDIR" > tmpdir.txt; '
        'mkdir -p "$TMPDIR/locked/inner"; chmod 0 "$TMPDIR/locked"; exit 3'
    )
    try:
        assert gate.run_command(command, worktree, log_path) == 3
        assert lines(log_path)[-1] == PREFIX + "PermissionError"
    finally:
        tmpdir = Path((worktree / "tmpdir.txt").read_text(encoding="utf-8"))
        if (tmpdir / "locked").exists():
            (tmpdir / "locked").chmod(0o700)
        shutil.rmtree(tmpdir, ignore_errors=True)
