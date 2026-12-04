"""orch migrate-runtime on the command line (ADR 0043, #782)."""
# ruff: noqa: F811 - fixtures imported from test_cli are used as parameters

from pathlib import Path

from test_cli import Call, Env, assert_error, env, orch  # noqa: F401
from test_runtime_migration import NEW, NEW_REPO, OLD, OLD_REPO, build_source, snapshot

ARGS = ("--target", f"{OLD}={NEW}", "--repository", f"{OLD_REPO}={NEW_REPO}")


def setup(env: Env, tmp_path: Path) -> Path:
    build_source(env.orch_home, tmp_path / "outside")
    return tmp_path / "new-home"


def test_migrates_the_configured_home(orch: Call, env: Env, tmp_path: Path) -> None:
    destination = setup(env, tmp_path)
    code, data = orch("migrate-runtime", "--to", str(destination), *ARGS)

    assert code == 0, data
    assert data["ok"] is True
    assert data["outcome"] == "migrated"
    assert data["source"] == str(env.orch_home)
    assert data["destination"] == str(destination)
    assert data["old_target"] == OLD
    assert data["new_target"] == NEW
    assert data["old_repository"] == OLD_REPO
    assert data["new_repository"] == NEW_REPO
    assert data["error"] is None
    assert isinstance(data["backup"], str)
    assert isinstance(data["rows"], dict)
    assert isinstance(data["files"], list)
    assert isinstance(data["links"], int)
    assert isinstance(data["worktrees_left"], list)
    assert not env.orch_home.exists()
    assert (destination / NEW).is_dir()
    assert not (destination / NEW / "TODO.md").exists()


def test_a_refusal_exits_20_and_keeps_the_home(
    orch: Call, env: Env, tmp_path: Path
) -> None:
    destination = setup(env, tmp_path)
    destination.mkdir()
    before = snapshot(env.orch_home)
    code, data = orch("migrate-runtime", "--to", str(destination), *ARGS)

    assert code == 20, data
    assert data["ok"] is False
    assert data["outcome"] == "refused"
    assert data["error"]
    assert snapshot(env.orch_home) == before
    assert list(destination.iterdir()) == []


def test_a_malformed_pair_is_a_usage_error(
    orch: Call, env: Env, tmp_path: Path
) -> None:
    destination = setup(env, tmp_path)
    before = snapshot(env.orch_home)
    result = orch(
        "migrate-runtime",
        "--to",
        str(destination),
        "--target",
        OLD,
        "--repository",
        f"{OLD_REPO}={NEW_REPO}",
    )
    assert_error(result, 64, "usage")
    assert snapshot(env.orch_home) == before
    assert not destination.exists()


def test_all_three_options_are_required(orch: Call, env: Env, tmp_path: Path) -> None:
    destination = setup(env, tmp_path)
    result = orch(
        "migrate-runtime", "--to", str(destination), "--target", f"{OLD}={NEW}"
    )
    assert_error(result, 64, "usage")
