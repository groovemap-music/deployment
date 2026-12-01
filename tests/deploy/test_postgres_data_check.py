"""`just deploy` refuses a PostgreSQL image whose major differs from the data volume's (docs/postgres-upgrade.md).

The decision (deploy_helpers.postgres_data_finding) runs in-process against a fake Docker; the probe
script it hands the container runs under the host's sh; and scripts/deploy.sh runs with
test_deploy.py's fake docker. Nothing here starts a container.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from tests.deploy.test_deploy import ROOT, Deploy, helpers, real_render  # noqa: F401 - real_render is a fixture


if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


IMAGE = "ghcr.io/groovemap-music/postgres@sha256:" + "5" * 64
MOUNT = "/var/lib/postgresql/data"


def render(volume: str = "postgres_data", *, mount: dict[str, Any] | None = None, definition: dict[str, Any] | None = None) -> dict[str, Any]:
    """The parts of `docker compose config --format json` the check reads."""
    return {
        "services": {
            "postgres": {
                "image": IMAGE,
                "environment": {"PGDATA": f"{MOUNT}/pgdata"},
                "volumes": [mount or {"type": "volume", "source": volume, "target": MOUNT, "volume": {}}],
            }
        },
        "volumes": {volume: {"name": f"groovemap_{volume}", **(definition or {})}},
    }


class FakeDocker:
    """Answers `volume inspect` and the probe container; records every docker call."""

    def __init__(self, *, exists: bool = True, image: str = "19", data: str = "19", probe_error: str = "", inspect_error: str = "") -> None:
        self.exists, self.image, self.data = exists, image, data
        self.probe_error, self.inspect_error = probe_error, inspect_error
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        args = list(argv[1:])
        self.calls.append(args)
        if args[:2] == ["volume", "inspect"]:
            if self.inspect_error:
                return subprocess.CompletedProcess(argv, 1, "[]\n", self.inspect_error)
            if self.exists:
                return subprocess.CompletedProcess(argv, 0, "[{}]\n", "")
            return subprocess.CompletedProcess(argv, 1, "[]\n", f"Error response from daemon: get {args[2]}: no such volume\n")
        assert args[0] == "run", args
        if self.probe_error:
            return subprocess.CompletedProcess(argv, 125, "", self.probe_error)
        return subprocess.CompletedProcess(argv, 0, f"image {self.image}\ndata {self.data}\n", "")

    @property
    def runs(self) -> list[list[str]]:
        return [call for call in self.calls if call[0] == "run"]


def check(config: dict[str, Any] | None, fake: FakeDocker, mode: str = "prod") -> Any:
    return helpers.postgres_data_finding(config, helpers.Docker(fake), mode)


# --- the four cases ----------------------------------------------------------------------


def test_a_postgresql_18_volume_with_the_19_image_is_refused() -> None:
    finding = check(render(), FakeDocker(data="18", image="19"))
    assert finding.level == "stop"
    assert "groovemap_postgres_data holds PostgreSQL 18 data, but POSTGRES_IMAGE is PostgreSQL 19" in finding.message
    assert "docs/postgres-upgrade.md" in finding.hint and "just pg-upgrade rollback`" in finding.hint


def test_a_postgresql_19_volume_with_the_18_image_is_refused() -> None:
    finding = check(render("postgres19_data"), FakeDocker(data="19", image="18"))
    assert finding.level == "stop"
    assert "groovemap_postgres19_data holds PostgreSQL 19 data, but POSTGRES_IMAGE is PostgreSQL 18" in finding.message
    assert "docs/postgres-upgrade.md" in finding.hint
    assert "just pg-upgrade cutover`" in finding.hint and "just pg-upgrade rollback`" in finding.hint


def test_a_fresh_install_proceeds_without_creating_or_reading_anything() -> None:
    fake = FakeDocker(exists=False)
    assert check(render(), fake).level == "ok"
    assert fake.calls == [["volume", "inspect", "groovemap_postgres_data"]]


@pytest.mark.parametrize("major", ["18", "19"])
def test_a_matching_major_proceeds(major: str) -> None:
    assert check(render(), FakeDocker(data=major, image=major)).level == "ok"


# --- how the volume is read --------------------------------------------------------------


def test_the_selected_volume_is_read_read_only_by_the_image_compose_would_start() -> None:
    fake = FakeDocker()
    check(render("postgres19_data"), fake)
    [run] = fake.runs
    assert run[run.index("--mount") + 1] == "type=volume,source=groovemap_postgres19_data,target=/data,readonly,volume-nocopy"
    assert run[run.index("--network") + 1] == "none" and "--rm" in run
    assert run[run.index("--entrypoint") + 1 : run.index("--entrypoint") + 3] == ["sh", IMAGE]
    assert run[-1] == "/data/pgdata"


def test_an_empty_volume_proceeds() -> None:
    assert check(render(), FakeDocker(data="none")).level == "ok"


def test_the_dev_stack_hint_names_the_dev_recipe() -> None:
    assert "just pg-upgrade rollback --dev`" in check(render(), FakeDocker(data="18"), mode="dev").hint


def test_a_data_directory_bound_over_the_service_mount_is_read_from_the_host_path() -> None:
    fake = FakeDocker(data="18")
    finding = check(render(mount={"type": "bind", "source": "/srv/pg", "target": MOUNT}), fake)
    assert finding.level == "stop" and "the directory /srv/pg holds PostgreSQL 18 data" in finding.message
    [run] = fake.calls  # no volume to inspect
    assert run[run.index("--mount") + 1] == "type=bind,source=/srv/pg,target=/data,readonly"


RELOCATED = {"driver": "local", "driver_opts": {"type": "none", "o": "bind", "device": "/srv/pg"}}


def test_a_relocated_volume_not_created_yet_is_judged_by_its_directory() -> None:
    """A removed volume or a restored disk: no Docker volume, but PostgreSQL 18 data in the directory it would bind."""
    fake = FakeDocker(exists=False, data="18")
    finding = check(render(definition=RELOCATED), fake)
    assert finding.level == "stop" and "/srv/pg (the volume groovemap_postgres_data) holds PostgreSQL 18 data" in finding.message
    [run] = fake.runs
    assert run[run.index("--mount") + 1] == "type=bind,source=/srv/pg,target=/data,readonly"


def test_a_relocated_install_whose_directory_does_not_exist_yet_proceeds() -> None:
    fake = FakeDocker(exists=False, probe_error="docker: invalid mount config: bind source path does not exist: /srv/pg")
    assert check(render(definition=RELOCATED), fake).level == "ok"


def test_the_mount_that_holds_pgdata_wins_and_a_subpath_is_followed() -> None:
    config = render(mount={"type": "volume", "source": "postgres_data", "target": f"{MOUNT}/pgdata", "volume": {"subpath": "main"}})
    config["services"]["postgres"]["volumes"].append({"type": "volume", "source": "other", "target": "/var/lib/postgresql"})
    fake = FakeDocker()
    check(config, fake)
    [run] = fake.runs
    assert "source=groovemap_postgres_data," in run[run.index("--mount") + 1]
    assert run[-1] == "/data/main"


# --- when it cannot tell, it stops -------------------------------------------------------


@pytest.mark.parametrize(
    ("config", "fake"),
    [
        (None, FakeDocker()),
        (render(mount={"type": "volume", "source": "postgres_data", "target": "/elsewhere"}), FakeDocker()),
        (render(), FakeDocker(inspect_error="Cannot connect to the Docker daemon")),
        (render(), FakeDocker(probe_error="docker: failed to pull the image")),
        (render(), FakeDocker(probe_error="docker: bind source path does not exist")),  # an existing volume
        (render(), FakeDocker(image="")),
        (render(), FakeDocker(data="")),
    ],
    ids=["no-render", "no-pgdata-mount", "inspect-fails", "probe-fails", "volume-probe-fails", "no-image-major", "no-data-answer"],
)
def test_an_unreadable_answer_stops(config: dict[str, Any] | None, fake: FakeDocker) -> None:
    finding = check(config, fake)
    assert finding.level == "stop" and "cannot tell" in finding.message
    assert "docs/postgres-upgrade.md" in finding.hint


def test_a_stack_without_its_own_postgres_has_nothing_to_check() -> None:
    fake = FakeDocker()
    assert check({"services": {}}, fake).level == "ok"
    assert fake.calls == []


def test_an_external_postgres_is_not_probed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rendered = tmp_path / "stack.json"
    rendered.write_text(json.dumps(render()))
    fake = FakeDocker(data="18")
    environ = {"GROOVEMAP_POSTGRES": "external"}
    assert helpers.main(["postgres-data-check", str(rendered)], docker=helpers.Docker(fake), environ=environ) == 0
    assert fake.calls == [] and "external" in capsys.readouterr().out


def test_the_command_exits_3_on_a_mismatch_and_0_on_a_match(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rendered = tmp_path / "stack.json"
    rendered.write_text(json.dumps(render()))
    argv = ["postgres-data-check", str(rendered)]
    assert helpers.main(argv, docker=helpers.Docker(FakeDocker(data="18")), environ={}) == 3
    assert "no container was started" in capsys.readouterr().out
    assert helpers.main(argv, docker=helpers.Docker(FakeDocker()), environ={}) == 0
    assert helpers.main(["postgres-data-check"], docker=helpers.Docker(FakeDocker()), environ={}) == 3


def test_the_real_render_resolves_to_the_postgres_data_directory(real_render: Path) -> None:  # noqa: F811
    location = helpers.postgres_data_location(json.loads(real_render.read_text()))
    assert location.kind == "volume" and location.source.endswith("_postgres_data") and location.directory == "pgdata"


# --- the script the probe container runs -------------------------------------------------


def probe(directory: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [shutil.which("sh") or "/bin/sh", "-euc", helpers.PG_VERSION_SCRIPT, "sh", str(directory)],
        capture_output=True,
        text=True,
        env={**os.environ, "PG_MAJOR": "19"},
    )


def test_the_probe_reports_the_image_major_and_pg_version(tmp_path: Path) -> None:
    assert probe(tmp_path / "pgdata").stdout == "image 19\ndata none\n"
    (tmp_path / "pgdata").mkdir()
    assert probe(tmp_path / "pgdata").stdout == "image 19\ndata none\n"
    (tmp_path / "pgdata" / "PG_VERSION").write_text("18\n")
    assert probe(tmp_path / "pgdata").stdout == "image 19\ndata 18\n"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every directory")
def test_the_probe_fails_on_a_directory_it_cannot_read(tmp_path: Path) -> None:
    directory = tmp_path / "pgdata"
    directory.mkdir()
    (directory / "PG_VERSION").write_text("18\n")
    directory.chmod(0o000)
    try:
        assert probe(directory).returncode != 0
    finally:
        directory.chmod(0o700)


# --- scripts/deploy.sh -------------------------------------------------------------------


@pytest.fixture
def deploy(tmp_path: Path) -> Deploy:
    return Deploy(tmp_path)


@pytest.mark.parametrize(("data", "image"), [("18", "19"), ("19", "18")])
def test_deploy_refuses_a_mismatch_before_starting_anything(deploy: Deploy, real_render: Path, data: str, image: str) -> None:  # noqa: F811
    result = deploy.run(FAKE_RENDER_FILE=str(real_render), FAKE_PG_PROBE=f"image {image}\ndata {data}\n")
    assert result.returncode == 3, result.stdout + result.stderr
    assert f"holds PostgreSQL {data} data, but POSTGRES_IMAGE is PostgreSQL {image}" in result.stdout
    assert "docs/postgres-upgrade.md" in result.stdout
    log = deploy.log.read_text()
    assert " up " not in log and " start " not in log and " exec " not in log
    assert "COMPOSE_PROFILES" not in deploy.env_values


@pytest.mark.parametrize("probe_answer", ["", "image 19\ndata 19\n"], ids=["fresh-install", "matching-major"])
def test_deploy_proceeds_on_a_fresh_install_and_a_matching_major(deploy: Deploy, real_render: Path, probe_answer: str) -> None:  # noqa: F811
    result = deploy.run("--no-wait", FAKE_RENDER_FILE=str(real_render), FAKE_PG_PROBE=probe_answer)
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(deploy.ups) == 1


def test_the_check_runs_before_the_stack_starts() -> None:
    script = (ROOT / "scripts" / "deploy.sh").read_text()
    assert script.index("helper postgres-data-check") < script.index("\nstart_stack() {")
