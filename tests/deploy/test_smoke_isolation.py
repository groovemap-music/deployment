"""A smoke owns only what it creates: nothing it touches may carry a name that a real install also uses.

`down --volumes` removes every volume the merged Compose config declares, by name. The base file gives
the similar-artists spool the fixed name `groovemap_similar_artists_spool` (a scheduler outside the
project mounts it by that name), so a smoke that kept that name removed a real install's spool. Every
smoke overlay therefore drops the fixed volume name and every fixed container name, so each smoke's
containers, volumes and network are named after its own project.

The static checks render the merged config (skipped without docker). The runtime check never uses the
real fixed name: it swaps it for a name made for the test in a copy of the base file, pre-creates that
volume with a file in it, runs the smoke's cleanup (`down --volumes --remove-orphans`) and removes only
that volume afterwards. It is skipped when docker or a local alpine image is missing.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from tests.deploy.test_compose_one_shots_and_collector import _render


ROOT = Path(__file__).resolve().parents[2]
FIXED_SPOOL = "groovemap_similar_artists_spool"
DOCKER = shutil.which("docker")
SMOKE_STACKS = {
    "infra-and-released-stack": ["docker-compose.smoke.yml"],
    "pg-upgrade": ["docker-compose.smoke.yml", "docker-compose.pg-upgrade-smoke.yml"],
    "media": ["docker-compose.media-smoke.yml"],
    "released-fixture": ["docker-compose.released-fixture-smoke.yml"],
    "erasure": ["docker-compose.erasure-smoke.yml"],
}


@pytest.mark.parametrize("overlays", SMOKE_STACKS.values(), ids=SMOKE_STACKS.keys())
def test_smoke_stack_has_no_fixed_names(overlays: list[str]) -> None:
    rendered = _render(["docker-compose.yml", *overlays])
    project = rendered["name"]
    fixed_containers = sorted(n for n, s in rendered["services"].items() if s.get("container_name"))
    assert not fixed_containers, f"fixed container names a real install also uses: {fixed_containers}"
    for kind in ("volumes", "networks"):
        foreign = {k: v["name"] for k, v in rendered.get(kind, {}).items() if v.get("name") and not v["name"].startswith(f"{project}_")}
        assert not foreign, f"{kind} named outside the project {project!r}: {foreign}"


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    assert DOCKER is not None
    return subprocess.run([DOCKER, *args], capture_output=True, text=True, check=check, timeout=120)


def _alpine_present() -> bool:
    return DOCKER is not None and bool(_docker("image", "ls", "-q", "alpine:latest", check=False).stdout.strip())


def _cleanup(overlays: list[str], tmp_path: Path, project: str, volume: str) -> str:
    """The smoke's cleanup against a base whose fixed spool name is `volume`; returns the file's content."""
    base = tmp_path / "docker-compose.yml"
    base.write_text((ROOT / "docker-compose.yml").read_text().replace(f"name: {FIXED_SPOOL}", f"name: {volume}"))
    assert f"name: {volume}" in base.read_text()
    files = [base, *(ROOT / name for name in overlays)]
    command = ["compose", "--project-directory", str(ROOT), "--project-name", project, "--env-file", str(ROOT / "config/validation.env")]
    for path in files:
        command += ["-f", str(path)]
    # The worst case: labelled as this very project's volume, which is the one Compose's `down --volumes`
    # removes by name (it skips a volume labelled for another project, or for none).
    _docker(
        "volume", "create", "--label", f"com.docker.compose.project={project}", "--label", "com.docker.compose.volume=similar_artists_spool", volume
    )
    _docker("run", "--rm", "--network", "none", "-v", f"{volume}:/v", "alpine:latest", "sh", "-c", "echo keep > /v/marker")
    _docker(*command, "--profile", "*", "down", "--volumes", "--remove-orphans")
    survivor = _docker("volume", "ls", "-q", "--filter", f"name=^{volume}$").stdout.strip()
    if not survivor:
        return ""
    return _docker("run", "--rm", "--network", "none", "-v", f"{volume}:/v:ro", "alpine:latest", "cat", "/v/marker").stdout.strip()


@pytest.mark.skipif(DOCKER is None, reason="docker is required")
@pytest.mark.parametrize("overlays", SMOKE_STACKS.values(), ids=SMOKE_STACKS.keys())
def test_smoke_cleanup_keeps_a_volume_it_did_not_create(overlays: list[str], tmp_path: Path) -> None:
    if not _alpine_present():
        pytest.skip("no local alpine:latest image to write the marker file with")
    token = uuid.uuid4().hex[:10]
    volume = f"ac19-test-spool-{token}"
    try:
        assert _cleanup(overlays, tmp_path, f"ac19test{token}", volume) == "keep"
    finally:
        _docker("volume", "rm", "--force", volume, check=False)


@pytest.mark.skipif(DOCKER is None, reason="docker is required")
def test_the_check_would_catch_the_old_behaviour(tmp_path: Path) -> None:
    """Without an overlay the same cleanup removes the pre-existing fixed-name volume: the test above has teeth."""
    if not _alpine_present():
        pytest.skip("no local alpine:latest image to write the marker file with")
    token = uuid.uuid4().hex[:10]
    volume = f"ac19-test-spool-{token}"
    try:
        assert _cleanup([], tmp_path, f"ac19test{token}", volume) == ""
    finally:
        _docker("volume", "rm", "--force", volume, check=False)


@pytest.mark.parametrize("script", ["scripts/pg_upgrade.py", "scripts/rehearse_pg_upgrade.py"])
def test_every_container_removal_takes_its_anonymous_volumes(script: str) -> None:
    """The postgres image declares a VOLUME, so each throwaway container leaves an anonymous one unless `--volumes` is given."""
    removals = [line for line in (ROOT / script).read_text().splitlines() if '"rm", "--force"' in line and "volume" not in line.split('"rm"')[0]]
    assert removals
    assert all('"--volumes"' in line for line in removals), removals


@pytest.mark.skipif(DOCKER is None, reason="docker is required")
def test_container_removal_with_volumes_never_takes_a_named_volume() -> None:
    """`docker rm --force --volumes` (what pg_upgrade.py runs) removes the anonymous volume and keeps the named data volume."""
    if not _alpine_present():
        pytest.skip("no local alpine:latest image to run the throwaway container")
    token = uuid.uuid4().hex[:10]
    named, container = f"ac19-test-data-{token}", f"ac19-test-server-{token}"
    try:
        _docker("volume", "create", named)
        _docker(
            "run",
            "-d",
            "--name",
            container,
            "-v",
            f"{named}:/named",
            "-v",
            "/anonymous",
            "alpine:latest",
            "sh",
            "-c",
            "echo keep > /named/marker; sleep 60",
        )
        anonymous = [m["Name"] for m in _mounts(container) if m["Destination"] == "/anonymous"]
        assert len(anonymous) == 1
        _docker("rm", "--force", "--volumes", container)
        assert _docker("volume", "ls", "-q", "--filter", f"name=^{named}$").stdout.split() == [named]
        assert _docker("volume", "ls", "-q", "--filter", f"name=^{anonymous[0]}$").stdout.strip() == ""
        assert _docker("run", "--rm", "--network", "none", "-v", f"{named}:/v:ro", "alpine:latest", "cat", "/v/marker").stdout.strip() == "keep"
    finally:
        _docker("rm", "--force", container, check=False)
        _docker("volume", "rm", "--force", named, check=False)


def _mounts(container: str) -> list[dict[str, str]]:
    mounts: list[dict[str, str]] = json.loads(_docker("inspect", "--format", "{{json .Mounts}}", container).stdout)
    return mounts
