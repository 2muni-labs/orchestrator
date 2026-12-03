"""orch handoff done says why it refuses (#719)."""
# ruff: noqa: F811 - fixtures imported from test_cli are used as parameters

from collections.abc import Callable

import pytest

from orch import launcher
from test_cli import USAGE, Call, Env, env, orch  # noqa: F401
from test_cli_handoff import handoff_path, ready, rows, write_handoff  # noqa: F401

MISSING = "handoff.md가 없습니다."
UNREADABLE = "handoff.md를 확인할 수 없습니다."
NOT_REGULAR = "handoff.md가 일반 파일이 아닙니다."
EMPTY = "handoff.md가 비어 있습니다."
TOO_LARGE = "handoff.md가 64 KiB를 넘습니다."


def nothing(env: Env) -> None:
    pass


def parent_is_a_file(env: Env) -> None:
    root = handoff_path(env).parent
    root.parent.mkdir(parents=True, exist_ok=True)
    root.write_text("x", encoding="utf-8")


def directory(env: Env) -> None:
    handoff_path(env).mkdir(parents=True)


def link_to(env: Env, data: bytes) -> None:
    real = env.orch_home / "real.md"
    real.parent.mkdir(parents=True, exist_ok=True)
    real.write_bytes(data)
    path = handoff_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(real)


def symlink(env: Env) -> None:
    link_to(env, b"ok\n")


def dangling(env: Env) -> None:
    path = handoff_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(path.parent / "gone.md")


def empty(env: Env) -> None:
    write_handoff(env, b"")


def too_large(env: Env) -> None:
    write_handoff(env, b"a" * (launcher.HANDOFF_MAX_BYTES + 1))


@pytest.mark.parametrize(
    ("arrange", "message"),
    [
        (nothing, MISSING),
        (parent_is_a_file, UNREADABLE),
        (directory, NOT_REGULAR),
        (symlink, NOT_REGULAR),
        (dangling, NOT_REGULAR),
        (empty, EMPTY),
        (too_large, TOO_LARGE),
    ],
)
def test_a_bad_handoff_says_what_is_wrong(
    orch: Call, ready: Env, arrange: Callable[[Env], None], message: str
) -> None:
    arrange(ready)
    code, data = orch("handoff", "done", unchecked=True)
    assert code == USAGE
    assert data == {"ok": False, "error": "bad_handoff", "message": message}


@pytest.mark.parametrize("value", [None, ""])
def test_a_missing_target_says_so(
    orch: Call, ready: Env, monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("ORCH_TARGET")
    else:
        monkeypatch.setenv("ORCH_TARGET", value)
    code, data = orch("handoff", "done", unchecked=True)
    assert code == USAGE
    assert data == {
        "ok": False,
        "error": "no_target",
        "message": "ORCH_TARGET이 설정되지 않았습니다.",
    }


def test_an_unregistered_target_says_so_without_its_name(
    orch: Call, ready: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORCH_TARGET", "other")
    code, data = orch("handoff", "done", unchecked=True)
    assert code == USAGE
    assert data == {
        "ok": False,
        "error": "unknown_target",
        "message": "등록되지 않은 대상입니다.",
    }
    assert rows(ready) == []
