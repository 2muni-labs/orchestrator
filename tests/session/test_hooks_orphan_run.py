"""Recovery closes the open run of a task it orphans (technical design 4.9)."""

# ruff: noqa: F811 - imported fixtures are arguments

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from rota import hooks, runner, store
from rota.hooks import recover
from rota.models import FailureReason, Outcome, Run, TaskState
from rota.results import TaskResult, substitute_result
from test_hooks import (  # noqa: F401 - fixtures used by name
    NOW,
    add_run,
    add_task,
    conn,
    dead,
    live,
    rota_home,
    state,
)

EARLIER = (NOW - timedelta(minutes=5)).isoformat()


def only_run(conn: sqlite3.Connection, task_id: str) -> Run:
    (run,) = store.list_runs(conn, task_id)
    return run


def ending(run: Run) -> tuple[object, ...]:
    return (run.ended_at, run.exit_code, run.outcome, run.failure_reason)


ABORTED = (NOW.isoformat(), None, Outcome.FAILED, FailureReason.ABORTED)
OPEN = (None, None, None, None)


def test_recover_closes_the_open_run(conn: sqlite3.Connection) -> None:
    add_task(conn, "a", TaskState.RUNNING)
    add_run(conn, "a")
    assert recover(conn, now=NOW, alive=dead) == ("a",)
    assert state(conn, "a") is TaskState.ORPHANED
    assert ending(only_run(conn, "a")) == ABORTED


def test_recover_closes_an_old_run_without_a_pid(conn: sqlite3.Connection) -> None:
    add_task(conn, "a", TaskState.RUNNING)
    add_run(conn, "a", pid=None, started_at=NOW - timedelta(seconds=90))
    assert recover(conn, now=NOW, alive=live) == ("a",)
    assert ending(only_run(conn, "a")) == ABORTED


def test_recover_closes_only_the_latest_run(conn: sqlite3.Connection) -> None:
    add_task(conn, "a", TaskState.RUNNING)
    add_run(conn, "a", started_at=NOW - timedelta(hours=2))
    add_run(conn, "a")
    assert recover(conn, now=NOW, alive=dead) == ("a",)
    first, second = store.list_runs(conn, "a")
    assert ending(first) == OPEN
    assert ending(second) == ABORTED


def test_recover_leaves_a_live_run_open(conn: sqlite3.Connection) -> None:
    add_task(conn, "a", TaskState.RUNNING)
    add_run(conn, "a")
    assert recover(conn, now=NOW, alive=live) == ()
    assert ending(only_run(conn, "a")) == OPEN


def test_recover_keeps_the_record_of_a_run_that_already_ended(
    conn: sqlite3.Connection,
) -> None:
    add_task(conn, "a", TaskState.RUNNING)
    add_run(conn, "a")
    run_id = only_run(conn, "a").run_id
    assert run_id is not None

    def ended_meanwhile(pid: int, started_at: str) -> bool:
        store.finish_run(
            conn, run_id, ended_at=EARLIER, exit_code=0, outcome=Outcome.DONE
        )
        return False

    assert recover(conn, now=NOW, alive=ended_meanwhile) == ("a",)
    assert state(conn, "a") is TaskState.ORPHANED
    assert ending(only_run(conn, "a")) == (EARLIER, 0, Outcome.DONE, None)


def test_recover_leaves_the_run_of_a_task_that_moved_meanwhile(
    conn: sqlite3.Connection,
) -> None:
    add_task(conn, "a", TaskState.RUNNING)
    add_run(conn, "a")

    def moved(pid: int, started_at: str) -> bool:
        store.transition(conn, "a", TaskState.RUNNING, TaskState.JUDGING, actor="rota")
        return False

    assert recover(conn, now=NOW, alive=moved) == ()
    assert ending(only_run(conn, "a")) == OPEN
    assert not conn.in_transaction


def test_a_failure_to_close_the_run_undoes_the_transition(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_task(conn, "a", TaskState.RUNNING)
    add_run(conn, "a")
    add_task(conn, "bb", TaskState.RUNNING)
    add_run(conn, "bb")
    broken = only_run(conn, "a").run_id
    real = store.finish_run

    def finish_run(conn: sqlite3.Connection, run_id: int, **kwargs: object) -> None:
        if run_id == broken:
            raise sqlite3.OperationalError("disk I/O error")
        real(conn, run_id, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(hooks.store, "finish_run", finish_run)
    seen: list[tuple[str, type[Exception]]] = []
    orphaned = recover(
        conn,
        now=NOW,
        alive=dead,
        on_error=lambda key, exc: seen.append((key, type(exc))),
    )
    assert orphaned == ("bb",)
    assert seen == [("a", sqlite3.OperationalError)]
    assert state(conn, "a") is TaskState.RUNNING
    assert ending(only_run(conn, "a")) == OPEN
    assert ending(only_run(conn, "bb")) == ABORTED
    assert not conn.in_transaction


def test_the_liveness_check_runs_outside_a_transaction(
    conn: sqlite3.Connection,
) -> None:
    add_task(conn, "a", TaskState.RUNNING)
    add_run(conn, "a")
    inside: list[bool] = []

    def alive(pid: int, started_at: str) -> bool:
        inside.append(conn.in_transaction)
        return False

    recover(conn, now=NOW, alive=alive)
    assert inside == [False]


def test_a_late_runner_cannot_move_a_resumed_task(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    """The old rota run ends after the task was orphaned and started again."""
    add_task(conn, "a", TaskState.RUNNING)
    add_run(conn, "a")
    old = only_run(conn, "a").run_id
    assert old is not None
    recover(conn, now=NOW, alive=dead)
    store.transition(conn, "a", TaskState.ORPHANED, TaskState.RESERVED, actor="rota")
    store.transition(conn, "a", TaskState.RESERVED, TaskState.RUNNING, actor="rota")
    add_run(conn, "a")

    def substitute(reason: FailureReason | None, summary: str) -> TaskResult:
        return substitute_result(
            task_id="a",
            status=Outcome.FAILED,
            failure_reason=reason,
            summary=summary,
            verification_command="true",
            log_path="log",
        )

    destination = tmp_path / "a.json"
    late = substitute(FailureReason.REPORT_MISSING, "late")
    runner._finish_run(conn, old, "a", destination, late, 0, substitute)
    assert state(conn, "a") is TaskState.RUNNING
    assert not destination.exists()
    first, second = store.list_runs(conn, "a")
    assert ending(first) == ABORTED
    assert ending(second) == OPEN
