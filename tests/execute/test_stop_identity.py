"""Stopping an agent: SIGKILL goes only to descendants that are still the same."""

import os
import random
import signal
import subprocess
import sys
from collections.abc import Callable

import pytest

from rota import runner
from test_runner import real_ps, wait_until_dead

ROOT = 900001
Table = dict[int, tuple[int, str]]


class World:
    """Records signals and table reads, and answers process_table from a list."""

    def __init__(self, *tables: Table) -> None:
        self.tables = list(tables)
        self.events: list[tuple[object, ...]] = []

    def table(self) -> Table:
        self.events.append(("table",))
        return self.tables.pop(0)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(runner, "process_table", self.table)
        monkeypatch.setattr(
            os, "killpg", lambda pid, sig: self.events.append(("group", pid, sig))
        )
        monkeypatch.setattr(
            os, "kill", lambda pid, sig: self.events.append(("pid", pid, sig))
        )

    def sent(self, kind: str, sig: signal.Signals) -> set[object]:
        return {e[1] for e in self.events if e[0] == kind and e[2] == sig}


class FakeProcess:
    """A leader that ignores SIGTERM, or one that exits on it."""

    pid = ROOT

    def __init__(self, world: World, *, ignores_term: bool) -> None:
        self.world = world
        self.ignores_term = ignores_term

    def wait(self, timeout: float | None = None) -> int:
        self.world.events.append(("wait", timeout))
        if timeout is not None and self.ignores_term:
            raise subprocess.TimeoutExpired("agent", timeout)
        return 0


def stop_by_process(world: World) -> None:
    runner.stop_process(FakeProcess(world, ignores_term=True))  # type: ignore[arg-type]


def stop_by_process_that_exits(world: World) -> None:
    runner.stop_process(FakeProcess(world, ignores_term=False))  # type: ignore[arg-type]


def stop_by_pid(world: World) -> None:
    assert runner.stop_pid(ROOT, "L", alive=lambda pid, started: True, grace_sec=0)


STOPS = [stop_by_process, stop_by_process_that_exits, stop_by_pid]

BEFORE: Table = {
    1: (0, "boot"),
    ROOT: (1, "L"),
    900002: (ROOT, "A"),
    900003: (900002, "B"),
    900004: (ROOT, "C"),
    900009: (1, "other"),
}


@pytest.mark.parametrize("stop", STOPS)
def test_only_descendants_with_the_same_start_time_are_killed(
    monkeypatch: pytest.MonkeyPatch, stop: Callable[[World], None]
) -> None:
    after: Table = {
        1: (0, "boot"),
        # reparented, still the same process
        900002: (1, "A"),
        # the pid now belongs to another process
        900003: (1, "later"),
        # 900004 is gone
        900009: (1, "other"),
    }
    world = World(BEFORE, after)
    world.install(monkeypatch)
    stop(world)
    assert world.sent("pid", signal.SIGTERM) == {900002, 900003, 900004}
    assert world.sent("group", signal.SIGTERM) == {ROOT}
    assert world.sent("pid", signal.SIGKILL) == {900002}
    assert world.sent("group", signal.SIGKILL) == {ROOT}


@pytest.mark.parametrize("stop", STOPS)
def test_the_second_table_is_read_after_the_grace_period(
    monkeypatch: pytest.MonkeyPatch, stop: Callable[[World], None]
) -> None:
    world = World(BEFORE, BEFORE)
    world.install(monkeypatch)
    stop(world)
    kinds = [event[0] for event in world.events]
    assert kinds[0] == "table"
    second = kinds.index("table", 1)
    assert all(
        event[2] == signal.SIGTERM
        for event in world.events[:second]
        if event[0] in ("group", "pid")
    )
    if stop is not stop_by_pid:
        assert kinds.index("wait") < second
    assert kinds.count("table") == 2


@pytest.mark.parametrize("stop", STOPS)
def test_descendants_are_not_killed_without_a_second_table(
    monkeypatch: pytest.MonkeyPatch, stop: Callable[[World], None]
) -> None:
    world = World(BEFORE, {})
    world.install(monkeypatch)
    stop(world)
    assert world.sent("pid", signal.SIGTERM) == {900002, 900003, 900004}
    assert world.sent("pid", signal.SIGKILL) == set()
    assert world.sent("group", signal.SIGKILL) == {ROOT}


@pytest.mark.parametrize("stop", STOPS)
def test_an_empty_start_time_is_no_identity(
    monkeypatch: pytest.MonkeyPatch, stop: Callable[[World], None]
) -> None:
    table: Table = {ROOT: (1, "L"), 900002: (ROOT, "")}
    world = World(table, table)
    world.install(monkeypatch)
    stop(world)
    assert world.sent("pid", signal.SIGKILL) == set()


def test_stop_pid_reads_one_table_when_the_leader_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World(BEFORE)
    world.install(monkeypatch)
    answers = [True, False]
    assert runner.stop_pid(ROOT, "L", alive=lambda pid, started: answers.pop(0))
    assert world.sent("pid", signal.SIGKILL) == set()
    assert world.sent("group", signal.SIGKILL) == set()


@pytest.mark.parametrize("stop", STOPS)
def test_no_process_is_killed_unless_it_was_a_descendant_with_that_start_time(
    monkeypatch: pytest.MonkeyPatch, stop: Callable[[World], None]
) -> None:
    """The invariant, over random process tables."""
    for seed in range(200):
        rng = random.Random(seed)
        pids = list(range(900002, 900014))
        before: Table = {ROOT: (1, "L")}
        for pid in pids:
            before[pid] = (rng.choice([1, *before]), rng.choice("ABC"))
        after: Table = {
            pid: (1, rng.choice([before[pid][1], "Z"]))
            for pid in pids
            if rng.random() < 0.7
        }
        family = {ROOT}
        for pid in pids:
            if before[pid][0] in family:
                family.add(pid)
        family.discard(ROOT)
        world = World(before, after)
        with monkeypatch.context() as patch:
            world.install(patch)
            stop(world)
        assert world.sent("pid", signal.SIGTERM) == family, seed
        assert world.sent("pid", signal.SIGKILL) == {
            pid for pid in family if pid in after and after[pid][1] == before[pid][1]
        }, seed


# The real ps


def test_the_table_agrees_with_process_started_at() -> None:
    real_ps()
    table = runner.process_table()
    started = runner.process_started_at(os.getpid())
    assert started
    assert table[os.getpid()] == (os.getppid(), started)


def test_the_start_time_does_not_follow_the_locale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_ps()
    monkeypatch.setenv("LC_ALL", "C")
    expected = runner.process_started_at(os.getpid())
    assert expected
    monkeypatch.setenv("LC_ALL", "ko_KR.UTF-8")
    assert runner.process_started_at(os.getpid()) == expected
    assert runner.process_table()[os.getpid()][1] == expected


def test_ps_that_cannot_answer_gives_an_empty_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def denied(*args: object, **options: object) -> object:
        raise PermissionError("denied")

    def failed(*args: object, **options: object) -> object:
        return subprocess.CompletedProcess([], 1, "1 0 Thu Dec  3 23:14:25 2026\n", "")

    for answer in (denied, failed):
        monkeypatch.setattr(subprocess, "run", answer)
        assert runner.process_table() == {}
        assert runner.descendants(os.getpid()) == set()


def test_a_descendant_in_its_own_session_that_ignores_sigterm_is_killed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_ps()
    monkeypatch.setattr(runner, "TERM_GRACE_SEC", 1)
    script = (
        "import subprocess,sys,time;"
        "c=subprocess.Popen([sys.executable,'-c','import signal,time;"
        "signal.signal(signal.SIGTERM,signal.SIG_IGN);print(1,flush=True);"
        "time.sleep(60)'],start_new_session=True,stdout=subprocess.PIPE);"
        "c.stdout.readline();print(c.pid,flush=True);time.sleep(60)"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", script],
        start_new_session=True,
        stdout=subprocess.PIPE,
    )
    assert process.stdout is not None
    child = int(process.stdout.readline())
    try:
        runner.stop_process(process)
        assert wait_until_dead(child)
    finally:
        process.stdout.close()
