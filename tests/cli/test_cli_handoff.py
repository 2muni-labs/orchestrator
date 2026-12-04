"""rota handoff done: the bundle end signal (ADR 0034)."""
# ruff: noqa: F811 - fixtures imported from test_cli are used as parameters

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from rota import config, launcher
from test_cli import USAGE, Call, Env, env, rota  # noqa: F401

TARGET = "sample"


def write_targets(env: Env) -> None:
    (env.hub / "targets.toml").write_text(
        f"""
[targets.{TARGET}]
path = "/srv/sample"
github = "owner/sample"
default_branch = "main"
setup_command = "true"
test_command = "true"
lint_command = "true"
""",
        encoding="utf-8",
    )


def handoff_path(env: Env, target: str = TARGET) -> Path:
    return config.target_paths(env.rota_home, target).root / launcher.HANDOFF_NAME


def write_handoff(env: Env, data: bytes = "# 인계\n다음 단계\n".encode()) -> Path:
    path = handoff_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def rows(env: Env) -> list[tuple[object, ...]]:
    db = config.state_db_path(env.rota_home)
    if not db.exists():
        return []
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(
            """SELECT kind, target, actor, at, task_id, from_state, to_state,
            session_id, note FROM events WHERE kind = 'bundle_end' ORDER BY id"""
        ).fetchall()


@pytest.fixture
def ready(env: Env, monkeypatch: pytest.MonkeyPatch) -> Env:
    write_targets(env)
    monkeypatch.setenv("ROTA_TARGET", TARGET)
    return env


def refused(result: tuple[int, dict[str, object]], error: str) -> None:
    code, data = result
    assert code == USAGE, result
    assert data["ok"] is False
    assert data["error"] == error


def test_a_valid_handoff_records_bundle_end(rota: Call, ready: Env) -> None:
    write_handoff(ready)
    before = datetime.now(UTC)
    code, data = rota("handoff", "done")
    after = datetime.now(UTC)
    assert code == 0, data
    assert set(data) == {"ok", "target", "at"}
    assert data["ok"] is True
    assert data["target"] == TARGET
    at = datetime.fromisoformat(str(data["at"]))
    assert at.utcoffset() == timedelta(0)
    assert before - timedelta(seconds=1) <= at <= after + timedelta(seconds=1)
    assert rows(ready) == [
        ("bundle_end", TARGET, "main", data["at"], None, None, None, None, None)
    ]


def test_each_call_adds_one_row(rota: Call, ready: Env) -> None:
    write_handoff(ready)
    assert rota("handoff", "done")[0] == 0
    assert rota("handoff", "done")[0] == 0
    assert len(rows(ready)) == 2


def test_the_content_is_not_read(rota: Call, ready: Env) -> None:
    write_handoff(ready, b"\xff\xfe not utf-8 \x00")
    assert rota("handoff", "done")[0] == 0
    assert len(rows(ready)) == 1


def test_a_handoff_of_exactly_the_limit_is_accepted(rota: Call, ready: Env) -> None:
    write_handoff(ready, b"a" * launcher.HANDOFF_MAX_BYTES)
    assert rota("handoff", "done")[0] == 0


def test_a_missing_handoff_is_refused(rota: Call, ready: Env) -> None:
    refused(rota("handoff", "done", unchecked=True), "bad_handoff")
    assert rows(ready) == []


def test_an_empty_handoff_is_refused(rota: Call, ready: Env) -> None:
    write_handoff(ready, b"")
    refused(rota("handoff", "done", unchecked=True), "bad_handoff")
    assert rows(ready) == []


def test_a_handoff_over_the_limit_is_refused(rota: Call, ready: Env) -> None:
    write_handoff(ready, b"a" * (launcher.HANDOFF_MAX_BYTES + 1))
    refused(rota("handoff", "done", unchecked=True), "bad_handoff")
    assert rows(ready) == []


def test_a_symlinked_handoff_is_refused(rota: Call, ready: Env, tmp_path: Path) -> None:
    real = tmp_path / "real.md"
    real.write_text("# 인계\n", encoding="utf-8")
    path = handoff_path(ready)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(real)
    refused(rota("handoff", "done", unchecked=True), "bad_handoff")
    assert rows(ready) == []


def test_a_handoff_directory_is_refused(rota: Call, ready: Env) -> None:
    handoff_path(ready).mkdir(parents=True)
    refused(rota("handoff", "done", unchecked=True), "bad_handoff")
    assert rows(ready) == []


def test_another_targets_handoff_does_not_count(
    rota: Call, ready: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = handoff_path(ready, "other")
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text("# 인계\n", encoding="utf-8")
    refused(rota("handoff", "done", unchecked=True), "bad_handoff")
    assert rows(ready) == []


def test_no_target_is_refused(
    rota: Call, env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_targets(env)
    write_handoff(env)
    monkeypatch.delenv("ROTA_TARGET", raising=False)
    refused(rota("handoff", "done", unchecked=True), "no_target")
    assert rows(env) == []


def test_an_empty_target_is_refused(
    rota: Call, env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_targets(env)
    monkeypatch.setenv("ROTA_TARGET", "")
    refused(rota("handoff", "done", unchecked=True), "no_target")


def test_an_unregistered_target_is_refused(
    rota: Call, ready: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ROTA_TARGET", "other")
    other = handoff_path(ready, "other")
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text("# 인계\n", encoding="utf-8")
    refused(rota("handoff", "done", unchecked=True), "unknown_target")
    assert rows(ready) == []


def test_a_missing_hub_is_a_usage_error(
    rota: Call, ready: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_handoff(ready)
    monkeypatch.delenv("ROTA_HUB")
    refused(rota("handoff", "done", unchecked=True), "usage")
    assert rows(ready) == []


@pytest.mark.parametrize(
    "args", [("handoff",), ("handoff", "other"), ("handoff", "done", "extra")]
)
def test_other_forms_are_a_usage_error(
    rota: Call, ready: Env, args: tuple[str, ...]
) -> None:
    write_handoff(ready)
    refused(rota(*args, unchecked=True), "usage")
    assert rows(ready) == []
