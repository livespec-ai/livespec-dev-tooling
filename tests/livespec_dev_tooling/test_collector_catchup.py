"""The collector catch-up converges a booted host once, and skips one that is off.

The otel_collector role copies the merged configuration at apply time, so a host
powered off at merge time boots onto the old one. `collector-catchup.sh` runs for
real against local origin repositories with ssh and the apply faked.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import yaml

__all__: list[str] = []

_REPO = Path(__file__).resolve().parents[2]
_ROLE = _REPO / "ansible" / "roles" / "collector_catchup"
_SCRIPT = _ROLE / "files" / "collector-catchup.sh"
_RECAP = "host-a : ok=3 changed=1 unreachable=0 failed=0 skipped=0"


def _git(cwd: Path, *args: str) -> None:
    _ = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def _origin(path: Path, branch: str) -> Path:
    path.mkdir()
    _git(path, "init", "-q", "-b", branch)
    target = path / "ansible" / "roles" / "otel_collector"
    target.mkdir(parents=True)
    _ = (target / "file").write_text("v0\n")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "base")
    return path


class _World:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.repo = _origin(tmp / "repo", "master")
        self.collector = _origin(tmp / "collector", "main")
        self.apply_log = tmp / "apply.log"
        self.recap = tmp / "recap"
        _ = self.recap.write_text(f"{_RECAP}\n")
        self.boot = tmp / "boot"
        _ = self.boot.write_text("boot-1\n")
        _ = (tmp / "ssh.sh").write_text(f"#!/bin/sh\ncat {self.boot}\n")
        _ = (tmp / "apply.sh").write_text(
            f'#!/bin/sh\necho "$@" >>{self.apply_log}\ncat {self.recap}\n'
        )
        for name in ("ssh.sh", "apply.sh"):
            (tmp / name).chmod(0o755)

    def run(self) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(self.tmp),
            "COLLECTOR_CATCHUP_STATE_DIR": str(self.tmp / "state"),
            "COLLECTOR_CATCHUP_REPO_URL": str(self.repo),
            "COLLECTOR_CATCHUP_COLLECTOR_URL": str(self.collector),
            "COLLECTOR_CATCHUP_SSH_CMD": str(self.tmp / "ssh.sh"),
            "COLLECTOR_CATCHUP_APPLY_CMD": str(self.tmp / "apply.sh"),
        }
        (self.tmp / "state").mkdir(exist_ok=True)
        return subprocess.run(
            ["bash", str(_SCRIPT), "host-a=someone"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def applies(self) -> list[str]:
        return self.apply_log.read_text().splitlines() if self.apply_log.exists() else []


def test_an_unreachable_host_is_skipped_without_an_apply(tmp_path: Path) -> None:
    world = _World(tmp_path)
    world.boot.unlink()
    assert world.run().returncode == 0
    assert world.applies() == []


def test_a_booted_host_is_applied_once_per_boot_and_collector_commit(tmp_path: Path) -> None:
    world = _World(tmp_path)
    assert world.run().returncode == 0
    assert world.run().returncode == 0
    assert world.applies() == ["--tags otel_collector --limit host-a"]
    _ = world.boot.write_text("boot-2\n")
    assert world.run().returncode == 0
    assert len(world.applies()) == 2
    _git(world.collector, "commit", "-q", "--allow-empty", "-m", "new config")
    assert world.run().returncode == 0
    assert len(world.applies()) == 3


def test_a_recap_that_does_not_name_the_host_is_a_failure_and_is_retried(tmp_path: Path) -> None:
    world = _World(tmp_path)
    _ = world.recap.write_text("PLAY RECAP\n")
    assert world.run().returncode == 1
    assert world.run().returncode == 1
    assert len(world.applies()) == 2


def test_the_stop_file_prevents_any_apply(tmp_path: Path) -> None:
    world = _World(tmp_path)
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "apply.disabled").touch()
    assert world.run().returncode == 0
    assert world.applies() == []


def test_the_control_node_play_installs_the_catch_up_over_a_group_of_pool_hosts() -> None:
    play = yaml.safe_load((_REPO / "ansible" / "control-node.yml").read_text())[0]
    assert any(
        task.get("ansible.builtin.import_role", {}).get("name") == "collector_catchup"
        for task in play["tasks"]
    )
    inventory = yaml.safe_load((_REPO / "ansible" / "inventory" / "legacy.yml").read_text())
    groups = inventory["all"]["children"]["legacy"]["children"]
    assert set(groups["collector_catchup_hosts"]["hosts"]) <= set(groups["ci_pool"]["hosts"])
