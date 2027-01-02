"""Regression tests for `just deploy` (scripts/deploy.sh and scripts/deploy_helpers.py).

Nothing here starts a container. The helpers' decisions are pure and tested in-process; the
shell script runs from a scratch copy of the repository layout with a fake `docker` and a fake
import gate on PATH, so every Docker call is recorded instead of made, and the real repository's
.env and secrets/ are never touched.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from tests.deploy.test_docker_compose_prod import _load_compose


if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence


ROOT = Path(__file__).resolve().parents[2]
GIB = 1024**3
_BASH = shutil.which("bash") or "/bin/bash"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("deploy_helpers", ROOT / "scripts" / "deploy_helpers.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


helpers = _load()


# --- .env handling ---------------------------------------------------------------------


def test_parse_env_reads_assignments_like_compose() -> None:
    text = "# COMPOSE_PROFILES=musicbrainz\nA=1\nexport B=two\nC='quoted # kept'\nD=value # comment\nE=\n  # F=no\n"
    assert helpers.parse_env(text) == {"A": "1", "B": "two", "C": "quoted # kept", "D": "value", "E": ""}


def test_set_env_values_replaces_in_place_and_appends_the_rest_under_a_comment() -> None:
    text = "# COMPOSE_PROFILES=musicbrainz\nNEO4J_HEAP_SIZE=2G\nOTHER=x"
    updated = helpers.set_env_values(text, {"NEO4J_HEAP_SIZE": "8g", "COMPOSE_PROFILES": "musicbrainz"}, "# added")
    assert updated == "# COMPOSE_PROFILES=musicbrainz\nNEO4J_HEAP_SIZE=8g\nOTHER=x\n\n# added\nCOMPOSE_PROFILES=musicbrainz\n"


def test_shell_environment_outranks_env_file_and_empty_means_default() -> None:
    assert helpers.effective("K", {"K": "file"}, {"K": "shell"}) == "shell"
    assert helpers.effective("K", {"K": "file"}, {}) == "file"
    assert helpers.effective("K", {"K": ""}, {}, "default") == "default"


def test_profiles_merge_without_duplicates() -> None:
    assert helpers.merge_profiles("") == "musicbrainz"
    assert helpers.merge_profiles("jobs") == "jobs,musicbrainz"
    assert helpers.merge_profiles("musicbrainz, jobs") == "musicbrainz,jobs"
    assert helpers.has_profile("jobs, musicbrainz")
    assert not helpers.has_profile("musicbrainz-extra")


@pytest.mark.parametrize(
    ("explicit", "env_values", "expected"),
    [("Custom.Name", {}, "customname"), (None, {"COMPOSE_PROJECT_NAME": "fromenv"}, "fromenv"), (None, {}, "deployment")],
)
def test_project_name_follows_compose(explicit: str | None, env_values: dict[str, str], expected: str) -> None:
    assert helpers.project_name(explicit, env_values, {}, Path("/srv/Deployment")) == expected


# --- sizing ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("total", "expected"),
    [
        (8, (1, 3, 5, 1)),
        (16, (2, 6, 12, 1)),
        (24, (4, 8, 20, 2)),
        (32, (5, 11, 28, 3)),
        (48, (8, 16, 44, 5)),
        (64, (8, 16, 48, 5)),
        (256, (8, 16, 48, 5)),
    ],
)
def test_neo4j_sizing_formula(total: int, expected: tuple[int, int, int, int]) -> None:
    sizing = helpers.neo4j_sizing(total)
    assert (sizing.heap, sizing.pagecache, sizing.limit, sizing.transaction) == expected
    assert sizing.heap + sizing.pagecache < sizing.limit
    if total >= 16:
        assert sizing.limit <= total - 4
        # The transaction cap lives inside the heap and only bounds anything below it.
        assert sizing.transaction < sizing.heap


def test_large_hosts_get_the_overlay_defaults_with_a_transaction_cap_below_the_heap() -> None:
    overlay = (ROOT / "docker-compose.prod.yml").read_text()
    sizing = helpers.neo4j_sizing(64).env()
    for key in ("NEO4J_HEAP_SIZE", "NEO4J_PAGECACHE_SIZE", "NEO4J_MEMORY_LIMIT"):
        assert f"${{{key}:-{sizing[key]}}}" in overlay
    # The overlay's own 8G default equals its 8g heap, so the formula's 5g replaces it.
    assert "NEO4J_dbms_memory_transaction_total_max: ${NEO4J_TRANSACTION_MEMORY_MAX:-8G}" in overlay
    assert sizing["NEO4J_TRANSACTION_MEMORY_MAX"] == "5g"


@pytest.mark.parametrize(
    ("total", "expected"),
    [
        (8, (1, 1, 128)),
        (16, (2, 3, 256)),
        (24, (3, 7, 384)),
        (32, (4, 11, 512)),
        (48, (6, 18, 768)),
        (64, (6, 18, 1024)),
        (256, (6, 18, 1024)),
    ],
)
def test_postgres_sizing_formula(total: int, expected: tuple[int, int, int]) -> None:
    sizing = helpers.postgres_sizing(total)
    assert (sizing.shared_buffers, sizing.effective_cache, sizing.maintenance_mb) == expected
    assert sizing.shared_buffers <= sizing.effective_cache


def test_postgres_sizing_env_uses_units_postgres_reads() -> None:
    assert helpers.postgres_sizing(16).env() == {
        "POSTGRES_SHARED_BUFFERS": "2GB",
        "POSTGRES_EFFECTIVE_CACHE_SIZE": "3GB",
        "POSTGRES_MAINTENANCE_WORK_MEM": "256MB",
    }
    assert helpers.postgres_sizing(64).env()["POSTGRES_MAINTENANCE_WORK_MEM"] == "1GB"


def test_large_hosts_get_the_overlay_postgres_defaults_and_the_overlay_reads_the_sizing() -> None:
    # gm-deployment-8vtz: the overlay fixed shared_buffers=6GB and effective_cache_size=18GB on every host.
    command = _load_compose(ROOT / "docker-compose.prod.yml")["services"]["postgres"]["command"]
    sizing = helpers.postgres_sizing(64).env()
    for setting, key in (
        ("shared_buffers", "POSTGRES_SHARED_BUFFERS"),
        ("effective_cache_size", "POSTGRES_EFFECTIVE_CACHE_SIZE"),
        ("maintenance_work_mem", "POSTGRES_MAINTENANCE_WORK_MEM"),
    ):
        assert f"{setting}=${{{key}:-{sizing[key]}}}" in command, setting
    assert not [arg for arg in command if re.fullmatch(r"(shared_buffers|effective_cache_size|maintenance_work_mem)=\d+[kMG]B", arg)]


@pytest.mark.parametrize("total", range(helpers.RAM_MINIMUMS["prod"][0], 257))
def test_the_sized_stack_fits_every_production_host(total: int) -> None:
    budget = helpers.memory_budget(total)
    assert budget.allocated <= total, budget
    assert budget.headroom == total - budget.allocated


def test_the_budget_at_the_minimum_adds_up_where_the_fixed_overlay_did_not() -> None:
    budget = helpers.memory_budget(16)
    assert (budget.neo4j, budget.postgres, budget.other_services, budget.os_reserve) == (8, 2.25, 4, 1)
    assert budget.headroom == 0.75
    # The overlay's fixed 6 GB shared_buffers and 1 GB maintenance memory beside the same Neo4j: 20 GB on a 16 GB host.
    fixed = budget.neo4j + helpers.PROD_PG_SHARED_BUFFERS_GB + helpers.PROD_PG_MAINTENANCE_MB / 1024 + budget.other_services + budget.os_reserve
    assert fixed > 16


def test_the_documented_postgres_sizing_and_budget_match_the_code() -> None:
    configuration = (ROOT / "docs" / "configuration.md").read_text()
    for total, label in ((16, "16 GB"), (32, "32 GB"), (64, "64 GB or more")):
        env = helpers.postgres_sizing(total).env()
        row = (
            f"| {label} | `{env['POSTGRES_SHARED_BUFFERS']}` | `{env['POSTGRES_EFFECTIVE_CACHE_SIZE']}` | `{env['POSTGRES_MAINTENANCE_WORK_MEM']}` |"
        )
        assert row in configuration
    homelab = (ROOT / "docs" / "homelab.md").read_text()

    def gb(value: float) -> str:
        return f"{value:g} GB"

    for total in (16, 32, 64):
        budget = helpers.memory_budget(total)
        row = (
            f"| {total} GB | {gb(budget.neo4j)} | {gb(budget.postgres)} | {gb(budget.other_services)} | {gb(budget.os_reserve)} "
            f"| {gb(budget.headroom)} |"
        )
        assert row in homelab
    assert "about 16 GB of memory" not in (ROOT / "README.md").read_text()


@pytest.mark.parametrize(("heap", "expected"), [(0.5, 1), (1, 1), (2, 1), (4.5, 3), (8, 5), (16, 11)])
def test_transaction_cap_is_70_percent_of_the_heap_floor_1g(heap: float, expected: int) -> None:
    assert helpers.transaction_max_gb(heap) == expected


@pytest.mark.parametrize(
    ("value", "gb"), [("2G", 2.0), ("4096m", 4.0), ("1048576k", 1.0), ("8589934592", 8.0), ("1.5g", 1.5), ("lots", None), ("", None)]
)
def test_neo4j_memory_values_are_read_in_gb(value: str, gb: float | None) -> None:
    assert helpers.memory_gb(value) == gb


def test_memory_rounds_up_to_what_the_machine_was_sold_as() -> None:
    assert helpers.nominal_gb(int(15.4 * GIB)) == 16
    assert helpers.nominal_gb(32 * GIB) == 32


def test_template_heap_counts_as_unset_but_an_operator_choice_is_kept() -> None:
    template = helpers.parse_env((ROOT / ".env.example").read_text())
    assert template["NEO4J_HEAP_SIZE"] == "2G", "the template value this rule is about"
    sizing = helpers.neo4j_sizing(32)
    assert helpers.plan_sizing("NEO4J_HEAP_SIZE=2G\n", template, sizing) == sizing.env()
    # An operator's heap is kept, and the transaction cap follows it rather than the formula's 5g.
    assert helpers.plan_sizing("NEO4J_HEAP_SIZE=6144m\nNEO4J_PAGECACHE_SIZE=\n", template, sizing) == {
        "NEO4J_PAGECACHE_SIZE": "11g",
        "NEO4J_MEMORY_LIMIT": "28G",
        "NEO4J_TRANSACTION_MEMORY_MAX": "4g",
    }
    assert helpers.plan_sizing("NEO4J_HEAP_SIZE=big\n", template, sizing)["NEO4J_TRANSACTION_MEMORY_MAX"] == "3g"
    assert helpers.plan_sizing("NEO4J_TRANSACTION_MEMORY_MAX=2g\n", template, sizing).keys() == set(helpers.SIZING_KEYS) - {
        "NEO4J_TRANSACTION_MEMORY_MAX"
    }
    assert helpers.plan_sizing(f"{helpers.SIZING_MARKER}\nNEO4J_HEAP_SIZE=2G\n", template, sizing) == {}


def test_configure_writes_sizing_and_base_url_once(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("NEO4J_HEAP_SIZE=2G\n# APP_BASE_URL=\n")
    messages = helpers.configure(env, ROOT / ".env.example", 32 * GIB, "lab", {})
    values = helpers.parse_env(env.read_text())
    assert values["NEO4J_HEAP_SIZE"] == "5g"
    assert values["NEO4J_PAGECACHE_SIZE"] == "11g"
    assert values["NEO4J_MEMORY_LIMIT"] == "28G"
    assert values["NEO4J_TRANSACTION_MEMORY_MAX"] == "3g"
    assert values["APP_BASE_URL"] == "http://lab:8006"
    assert values["POSTGRES_SHARED_BUFFERS"] == "4GB"
    assert values["POSTGRES_EFFECTIVE_CACHE_SIZE"] == "11GB"
    assert values["POSTGRES_MAINTENANCE_WORK_MEM"] == "512MB"
    assert "Sized Neo4j" in messages[0]
    assert "Sized PostgreSQL" in messages[1]

    env.write_text(env.read_text().replace("NEO4J_HEAP_SIZE=5g", "NEO4J_HEAP_SIZE=6g"))
    before = env.read_text()
    messages = helpers.configure(env, ROOT / ".env.example", 128 * GIB, "lab", {})
    assert env.read_text() == before
    assert "Keeping the Neo4j sizing" in messages[0]
    assert "Keeping the PostgreSQL sizing" in messages[1]


def test_configure_sizes_the_similar_artists_job_for_the_cores(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("APP_BASE_URL=http://lab:8006\n")
    messages = helpers.configure(env, ROOT / ".env.example", 32 * GIB, "lab", {}, cpus=4)
    assert helpers.parse_env(env.read_text())["SIMILAR_ARTISTS_THREADS"] == "4"
    assert any("SIMILAR_ARTISTS_THREADS=4" in message for message in messages)
    env.write_text(env.read_text().replace("SIMILAR_ARTISTS_THREADS=4", "SIMILAR_ARTISTS_THREADS=2"))
    helpers.configure(env, ROOT / ".env.example", 32 * GIB, "lab", {}, cpus=16)
    assert helpers.parse_env(env.read_text())["SIMILAR_ARTISTS_THREADS"] == "2"
    other = tmp_path / "other.env"
    other.write_text("APP_BASE_URL=http://lab:8006\n")
    helpers.configure(other, ROOT / ".env.example", 32 * GIB, "lab", {}, cpus=64)
    assert helpers.parse_env(other.read_text())["SIMILAR_ARTISTS_THREADS"] == "8"


def test_configure_names_the_mail_sender_when_a_key_is_present(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("APP_BASE_URL=http://lab:8006\n")
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "resend_api_key.txt").write_text("\n")
    quiet = helpers.configure(env, ROOT / ".env.example", 32 * GIB, "lab", {}, secrets_dir=secrets_dir)
    assert not any("RESEND_SENDER_EMAIL" in message for message in quiet)
    (secrets_dir / "resend_api_key.txt").write_text("re_key\n")
    noisy = helpers.configure(env, ROOT / ".env.example", 32 * GIB, "lab", {}, secrets_dir=secrets_dir)
    assert any("RESEND_SENDER_EMAIL" in message for message in noisy)
    env.write_text(env.read_text() + "RESEND_SENDER_EMAIL=me@example.org\n")
    assert not any("RESEND_SENDER_EMAIL" in m for m in helpers.configure(env, ROOT / ".env.example", 32 * GIB, "lab", {}, secrets_dir=secrets_dir))


def test_configure_sizes_postgres_on_the_minimum_host(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("APP_BASE_URL=http://lab:8006\n")
    helpers.configure(env, ROOT / ".env.example", int(15.4 * GIB), "lab", {})
    values = helpers.parse_env(env.read_text())
    assert (values["POSTGRES_SHARED_BUFFERS"], values["POSTGRES_EFFECTIVE_CACHE_SIZE"], values["POSTGRES_MAINTENANCE_WORK_MEM"]) == (
        "2GB",
        "3GB",
        "256MB",
    )
    assert f"{helpers.PG_SIZING_MARKER} for about 16 GB" in env.read_text()


def test_a_deployment_sized_before_postgres_was_gets_postgres_sizing_and_keeps_neo4j(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    neo4j = f"{helpers.SIZING_MARKER} for about 16 GB\nNEO4J_HEAP_SIZE=3g\nAPP_BASE_URL=http://lab:8006\n"
    env.write_text(neo4j)
    helpers.configure(env, ROOT / ".env.example", 16 * GIB, "lab", {})
    text = env.read_text()
    assert text.startswith(neo4j)
    assert helpers.parse_env(text)["POSTGRES_SHARED_BUFFERS"] == "2GB"


def test_postgres_sizing_keeps_an_operator_choice_and_never_rewrites() -> None:
    sizing = helpers.postgres_sizing(32)
    assert helpers.plan_postgres_sizing("POSTGRES_SHARED_BUFFERS=8GB\nPOSTGRES_EFFECTIVE_CACHE_SIZE=\n", {}, sizing) == {
        "POSTGRES_EFFECTIVE_CACHE_SIZE": "11GB",
        "POSTGRES_MAINTENANCE_WORK_MEM": "512MB",
    }
    template = {"POSTGRES_SHARED_BUFFERS": "6GB"}
    assert helpers.plan_postgres_sizing("POSTGRES_SHARED_BUFFERS=6GB\n", template, sizing)["POSTGRES_SHARED_BUFFERS"] == "4GB"
    assert helpers.plan_postgres_sizing(f"{helpers.PG_SIZING_MARKER}\n", {}, sizing) == {}


def test_configure_writes_no_postgres_sizing_for_an_external_postgres(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("GROOVEMAP_POSTGRES=external\nAPP_BASE_URL=http://lab:8006\n")
    messages = helpers.configure(env, ROOT / ".env.example", 16 * GIB, "lab", {})
    assert not set(helpers.PG_SIZING_KEYS) & helpers.parse_env(env.read_text()).keys()
    assert "PostgreSQL is external" in messages[1]


def test_configure_keeps_a_set_base_url_and_uses_the_web_bind_address(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("APP_BASE_URL=https://music.example\n")
    helpers.configure(env, ROOT / ".env.example", 64 * GIB, "lab", {})
    assert helpers.parse_env(env.read_text())["APP_BASE_URL"] == "https://music.example"
    env.write_text("WEB_BIND_ADDRESS=192.168.1.5\nEXPLORE_HOST_PORT=9006\n")
    helpers.configure(env, ROOT / ".env.example", 64 * GIB, "lab", {})
    assert helpers.parse_env(env.read_text())["APP_BASE_URL"] == "http://192.168.1.5:9006"


# --- preflight findings ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("version", "level"),
    [(None, "stop"), ("1.29.2", "stop"), ("garbage", "stop"), ("v2.29.1", "ok"), ("5.6.1", "ok")],
)
def test_compose_version(version: str | None, level: str) -> None:
    assert helpers.check_compose(version).level == level


def test_engine_finding() -> None:
    assert helpers.check_engine(None, "permission denied").level == "stop"
    assert "Docker Desktop" in helpers.check_engine({"ServerVersion": "29.5.2", "OperatingSystem": "Docker Desktop"}, "").message


def test_both_published_architectures_run_natively_and_others_stop() -> None:
    for arch in ("x86_64", "amd64", "aarch64", "arm64"):
        finding = helpers.check_architecture(arch)
        assert finding.level == "ok", arch
        assert "emulat" not in finding.message
    unsupported = helpers.check_architecture("s390x")
    assert unsupported.level == "stop"
    assert "linux/amd64 and linux/arm64" in unsupported.message
    assert helpers.check_architecture("").level == "stop"


@pytest.mark.parametrize(
    ("mode", "gib", "level"),
    [("prod", 12, "stop"), ("prod", 15.4, "warn"), ("prod", 31.3, "ok"), ("dev", 7, "stop"), ("dev", 8, "warn"), ("dev", 16, "ok")],
)
def test_memory_minimums(mode: str, gib: float, level: str) -> None:
    finding = helpers.check_memory(int(gib * GIB), mode, desktop=False)
    assert finding.level == level
    assert finding.forcible == (level == "stop")


def test_docker_desktop_memory_points_at_its_settings() -> None:
    assert "Settings > Resources" in helpers.check_memory(8 * GIB, "prod", desktop=True).message


def volume(name: str) -> Any:
    return next(item for item in helpers.DATA_VOLUMES if item.name == name)


def mounts(**overrides: dict[str, Any]) -> dict[str, Any]:
    """A rendered stack (`docker compose config --format json`) with every data volume named."""
    services: dict[str, Any] = {
        item.service: {"volumes": [{"type": "volume", "source": item.name, "target": item.target}]} for item in helpers.DATA_VOLUMES
    }
    return {"services": services, "volumes": {item.name: {} for item in helpers.DATA_VOLUMES}} | overrides


def bind_volume(device: str) -> dict[str, Any]:
    return {"driver": "local", "driver_opts": {"type": "none", "o": "bind", "device": device}}


class Disks:
    """A stub for the filesystem probe: the longest matching prefix decides the disk and its free GB."""

    def __init__(self, **free_gb: int) -> None:
        self.free_gb = free_gb  # prefix -> free GB; prefix "/tank" and "/docker" are two filesystems

    def __call__(self, path: str) -> tuple[int, int]:
        prefix = max((p for p in self.free_gb if path.startswith(p)), key=len, default=None)
        if prefix is None:
            raise FileNotFoundError(2, "No such file or directory")
        return hash(prefix), self.free_gb[prefix] * 10**9


def run_disk_check(config: dict[str, Any] | None, disks: Disks, *, local: bool = True, desktop: bool = False, existing: bool = False) -> list[Any]:
    root = "/docker"
    locations = helpers.resolve_locations(config, root, local, desktop)
    findings: list[Any] = helpers.check_volumes(locations, root, local, desktop, existing, disks)
    return findings


@pytest.mark.parametrize(
    ("free_gb", "existing", "level"),
    [(200, False, "stop"), (380, False, "warn"), (500, False, "ok"), (15, True, "warn"), (80, True, "ok")],
)
def test_default_volumes_share_the_docker_root_and_keep_the_old_minimums(free_gb: int, existing: bool, level: str) -> None:
    (finding,) = run_disk_check(mounts(), Disks(**{"/docker": free_gb}), existing=existing)
    assert finding.level == level


def test_the_shares_add_up_to_the_documented_minimum_and_recommendation() -> None:
    shares = [*helpers.DATA_VOLUMES, helpers.DOCKER_ROOT_SHARE]
    assert sum(item.minimum_gb for item in shares) == 310
    assert sum(item.recommended_gb for item in shares) == 450
    # Measured on lux, 2026-11-06/07: PostgreSQL 252 GB (209 GB without the musicbrainz schema), Neo4j 61 GB, dump ~11.3 GB.
    assert (volume("postgres_data").minimum_gb, volume("neo4j_data").minimum_gb, volume("discogs_data").minimum_gb) == (220, 65, 12)
    assert volume("musicbrainz_data").recommended_gb >= 40


def test_a_relocated_override_bind_is_measured_where_it_lives() -> None:
    config = mounts()
    config["services"]["postgres"]["volumes"] = [{"type": "bind", "source": "/tank/pg", "target": "/var/lib/postgresql/data"}]
    findings = run_disk_check(config, Disks(**{"/docker": 30, "/tank": 400}))
    docker, tank = sorted(findings, key=lambda finding: "/tank" in finding.message)
    assert tank.level == "ok"
    assert "postgres_data" in tank.message
    # postgres_data left the data root, so what is left there needs 310 - 220 = 90 GB: 30 GB is not enough.
    assert docker.level == "stop"
    assert "postgres_data" not in docker.message
    assert "90 GB" in docker.message


def test_named_volume_driver_options_move_the_volume_too() -> None:
    config = mounts()
    for name in ("postgres_data", "neo4j_data", "discogs_data", "musicbrainz_data"):
        config["volumes"][name] = bind_volume(f"/tank/{name}")
    # The data root keeps only 9 GB of images and 4 GB of small volumes; /tank holds the 297 GB of data.
    findings = run_disk_check(config, Disks(**{"/docker": 15, "/tank": 400}))
    levels = {("/tank" in finding.message): finding.level for finding in findings}
    assert levels == {True: "warn", False: "ok"}
    tank = next(finding for finding in findings if "/tank" in finding.message)
    assert "437 GB is recommended" in tank.message


def test_two_filesystems_are_each_judged_against_their_own_share() -> None:
    config = mounts()
    config["volumes"]["postgres_data"] = bind_volume("/tank/pg")
    config["volumes"]["neo4j_data"] = bind_volume("/ssd/neo4j")
    findings = run_disk_check(config, Disks(**{"/docker": 70, "/tank": 300, "/ssd": 50}))
    by_disk = {("/tank" if "/tank" in finding.message else "/ssd" if "/ssd" in finding.message else "/docker"): finding for finding in findings}
    assert by_disk["/tank"].level == "ok"  # PostgreSQL alone needs 220 GB
    assert by_disk["/ssd"].level == "stop"  # 65 GB needed
    assert by_disk["/docker"].level == "warn"  # the 25 GB minimum fits; the 78 GB recommendation, which counts MusicBrainz, does not
    assert "neo4j_data" in by_disk["/ssd"].message


def test_volumes_on_one_filesystem_pool_their_shares() -> None:
    config = mounts()
    config["volumes"]["postgres_data"] = bind_volume("/tank/pg")
    config["volumes"]["neo4j_data"] = bind_volume("/tank/neo4j")
    findings = run_disk_check(config, Disks(**{"/docker": 500, "/tank": 280}))
    tank = next(finding for finding in findings if "/tank" in finding.message)
    # 220 + 65 = 285 GB needed together; 280 GB would pass either volume alone.
    assert tank.level == "stop"
    assert "285 GB" in tank.message


@pytest.mark.parametrize(
    "driver_opts",
    [{"type": "nfs", "o": "addr=nas,rw", "device": ":/export"}, {"type": "none", "o": "ro", "device": "/x"}],
)
def test_network_and_non_bind_mounts_are_unmeasurable(driver_opts: dict[str, str]) -> None:
    config = mounts()
    config["volumes"]["postgres_data"] = {"driver": "local", "driver_opts": driver_opts}
    findings = run_disk_check(config, Disks(**{"/docker": 500}))
    unmeasured = next(finding for finding in findings if "Could not measure" in finding.message)
    assert "postgres_data" in unmeasured.message
    assert unmeasured.level == "warn"


@pytest.mark.parametrize(("local", "desktop"), [(False, False), (True, True)])
def test_an_unmeasurable_host_warns_with_the_sizes(local: bool, desktop: bool) -> None:
    (finding,) = run_disk_check(mounts(), Disks(), local=local, desktop=desktop)
    # A remote engine is the operator's to judge (warn); a local VM disk is stopped on, --force goes ahead.
    assert finding.level == ("stop" if desktop else "warn")
    assert "measure free disk space" in finding.message
    assert "310 GB" in finding.message
    assert "450 GB" in finding.message


def test_a_vm_engine_is_measured_from_inside_the_vm_when_it_can_be() -> None:
    findings = helpers.check_volumes(
        helpers.resolve_locations(mounts(), "/var/lib/docker", True, True), "/var/lib/docker", True, True, False, Disks(), 500 * 10**9
    )
    assert [finding.level for finding in findings] == ["ok"]
    assert "VM disk" in findings[0].message


def test_a_vm_engine_that_cannot_be_measured_stops_unless_forced() -> None:
    """macOS with Colima or OrbStack: /var/lib/docker is inside the VM, so it used to warn and start the load."""
    (finding,) = run_disk_check(mounts(), Disks(), desktop=True)
    assert finding.level == "stop"
    assert "--force" in finding.hint


def test_the_vm_disk_is_read_with_df_in_an_image_already_on_the_engine() -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv[1:3] == ["image", "ls"]:
            return subprocess.CompletedProcess(argv, 0, "<none>:<none>\ndistroless:1\nalpine:3\n", "")
        if argv[-3:] == ["distroless:1", "-Pk", "/"]:
            return subprocess.CompletedProcess(argv, 127, "", "no df")
        return subprocess.CompletedProcess(argv, 0, "Filesystem 1024-blocks Used Available Capacity Mounted on\noverlay 100 40 60 40% /\n", "")

    assert helpers.Docker(runner).vm_disk_free() == 60 * 1024
    runs = [call for call in calls if call[1] == "run"]
    assert all("--pull" in call and call[call.index("--pull") + 1] == "never" for call in runs)
    assert helpers.Docker(lambda argv, **_k: subprocess.CompletedProcess(argv, 0, "", "")).vm_disk_free() is None


def test_the_vm_disk_probe_tries_images_with_a_shell_before_distroless_ones_and_goes_past_four() -> None:
    tried: list[str] = []
    listing = [f"gcr.io/distroless/static-{n}:1" for n in range(8)] + ["groovemap-music/postgres:19", "valkey/valkey:9.2.2-alpine"]

    def runner(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if argv[1:3] == ["image", "ls"]:
            return subprocess.CompletedProcess(argv, 0, "\n".join(listing) + "\n", "")
        tried.append(argv[-3])
        return subprocess.CompletedProcess(argv, 127, "", "no df")

    assert helpers.Docker(runner).vm_disk_free() is None
    assert tried[:2] == ["groovemap-music/postgres:19", "valkey/valkey:9.2.2-alpine"]
    assert len(tried) == len(listing)  # all ten, under the limit of twelve

    tried.clear()
    listing[:] = [f"gcr.io/distroless/static-{n}:1" for n in range(20)] + ["alpine:3"]
    helpers.Docker(runner).vm_disk_free()
    assert tried[0] == "alpine:3" and len(tried) == 12


def test_disk_check_on_a_mac_engine_does_not_look_for_the_data_root_on_this_host(capsys: pytest.CaptureFixture[str]) -> None:
    docker = helpers.Docker(FakeRunner(docker_info(DockerRootDir="/var/lib/docker", OperatingSystem="Colima")))
    assert helpers.disk_check(mounts(), force=False, docker=docker, environ={}, linux=False) == 3
    assert "/var/lib/docker:" not in capsys.readouterr().out
    assert helpers.disk_check(mounts(), force=True, docker=docker, environ={}, linux=False) == 0


def test_docker_desktop_still_measures_a_host_bind_mount() -> None:
    config = mounts()
    config["services"]["postgres"]["volumes"] = [{"type": "bind", "source": "/tank/pg", "target": "/var/lib/postgresql/data"}]
    findings = run_disk_check(config, Disks(**{"/tank": 300}), desktop=True)
    assert [finding.level for finding in findings if "Could not" not in finding.message] == ["ok"]
    # The VM disk behind the other volumes is unmeasured, and that stops the check (--force goes ahead).
    (unmeasured,) = [finding for finding in findings if "Could not measure" in finding.message]
    assert "postgres_data" not in unmeasured.message
    assert unmeasured.level == "stop"
    # With the VM disk measured there is nothing left to stop on.
    locations = helpers.resolve_locations(config, "/docker", True, True)
    measured = helpers.check_volumes(locations, "/docker", True, True, False, Disks(**{"/tank": 300}), 500 * 10**9)
    assert [finding.level for finding in measured] == ["ok", "ok"]


def test_a_path_that_cannot_be_read_is_reported_not_raised() -> None:
    config = mounts()
    config["volumes"]["postgres_data"] = bind_volume("/nowhere/pg")
    findings = run_disk_check(config, Disks(**{"/docker": 500}))
    assert any("Could not measure" in finding.message and "/nowhere/pg" in finding.message for finding in findings)


def test_a_render_without_a_service_skips_its_volume() -> None:
    config = mounts()
    del config["services"]["extractor-musicbrainz"]
    (finding,) = run_disk_check(config, Disks(**{"/docker": 500}))
    assert "musicbrainz_data" not in finding.message


def test_probe_path_walks_up_to_the_nearest_existing_directory(tmp_path: Path) -> None:
    device, free = helpers.probe_path(str(tmp_path / "not" / "yet" / "created"))
    assert device == tmp_path.stat().st_dev
    assert free > 0


def test_disk_check_command_reads_the_render_and_honours_force(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = mounts()
    config["volumes"]["postgres_data"] = bind_volume("/tank/pg")
    render = tmp_path / "config.json"
    render.write_text(json.dumps(config))
    docker = helpers.Docker(FakeRunner(docker_info(DockerRootDir="/docker")))
    low = Disks(**{"/docker": 500, "/tank": 10})
    assert helpers.disk_check(config, force=False, docker=docker, environ={}, probe=low, linux=True) == 3
    assert "[stop]" in capsys.readouterr().out
    assert helpers.disk_check(config, force=True, docker=docker, environ={}, probe=low, linux=True) == 0
    assert "going ahead below the disk minimums" in capsys.readouterr().out
    assert helpers.main(["disk-check", str(tmp_path / "missing.json")], docker=docker, environ={}) == 1
    assert helpers.disk_check(None, force=False, docker=helpers.Docker(FakeRunner(info={})), environ={}) == 1


def test_configured_ports_follow_the_overlay_bind_groups() -> None:
    prod = {port.variable: port for port in helpers.configured_ports("prod", {"POSTGRES_HOST_PORT": "6543"}, {"DATA_BIND_ADDRESS": "10.0.0.2"})}
    dev = {port.variable: port for port in helpers.configured_ports("dev", {}, {})}
    assert len(prod) == 15
    assert (prod["POSTGRES_HOST_PORT"].address, prod["POSTGRES_HOST_PORT"].port) == ("10.0.0.2", 6543)
    assert prod["VALKEY_HOST_PORT"].address == "127.0.0.1"
    assert dev["VALKEY_HOST_PORT"].address == ""
    assert prod["GRAFANA_HOST_PORT"].port == 3000


def test_prod_data_ports_are_checked_and_advertised_on_loopback() -> None:
    prod = {port.variable: port for port in helpers.configured_ports("prod", {}, {})}
    for variable in (
        "POSTGRES_HOST_PORT",
        "NEO4J_HTTP_HOST_PORT",
        "NEO4J_BOLT_HOST_PORT",
        "RABBITMQ_AMQP_HOST_PORT",
        "RABBITMQ_MANAGEMENT_HOST_PORT",
    ):
        assert prod[variable].address == "127.0.0.1", variable
    assert prod["GRAFANA_HOST_PORT"].address == "127.0.0.1"
    assert prod["API_HOST_PORT"].address == ""
    assert prod["API_HEALTH_HOST_PORT"].address == prod["EXPLORE_HEALTH_HOST_PORT"].address == "127.0.0.1"
    urls = {label: url for label, url, _ in helpers.endpoints("prod", {}, {}, "lab")}
    assert urls["Neo4j Browser"] == "http://127.0.0.1:7474"
    assert urls["RabbitMQ management"] == "http://127.0.0.1:15672"
    assert urls["Operations console"] == "http://lab:8003"


def test_port_table_covers_every_published_host_port() -> None:
    compose = (ROOT / "docker-compose.yml").read_text() + (ROOT / "docker-compose.prod.yml").read_text()
    published = dict(re.findall(r"\$\{([A-Z0-9_]+_HOST_PORT):-(\d+)\}", compose))
    assert published == {variable: str(default) for variable, default, *_ in helpers.PORTS}


def _bind_groups(name: str) -> dict[str, str]:
    lines = (ROOT / name).read_text().splitlines()
    return {
        port: group.lower()
        for line in lines
        for group, port in re.findall(r"\$\{(WEB|DATA|INTERNAL|GRAFANA)_BIND_ADDRESS.*?\$\{([A-Z0-9_]+_HOST_PORT):-", line)
    }


def test_port_bind_groups_match_the_compose_files() -> None:
    base = _bind_groups("docker-compose.yml")
    prod = base | _bind_groups("docker-compose.prod.yml")
    assert {variable: dev for variable, _, _, dev, _ in helpers.PORTS} == base
    assert {variable: group for variable, _, group, _, _ in helpers.PORTS} == prod


def test_data_tier_is_every_service_published_on_the_data_or_internal_address() -> None:
    services = {**_load_compose(ROOT / "docker-compose.yml")["services"]}
    for name, overlay in _load_compose(ROOT / "docker-compose.prod.yml")["services"].items():
        services[name] = {**services.get(name, {}), **overlay}
    published = {name for name, service in services.items() if re.search(r"(DATA|INTERNAL)_BIND_ADDRESS", str(service.get("ports", "")))}
    # api and explore also publish their health ports on INTERNAL_BIND_ADDRESS in production; their web ports are not data tier.
    assert published == set(helpers.DATA_TIER) | {"api", "explore"}


def _render(**services: dict[str, Any]) -> dict[str, Any]:
    stack: dict[str, dict[str, Any]] = {
        "postgres": {"image": "postgres@sha256:aa", "container_name": "groovemap-postgres", "ports": [{"target": 5432, "published": "5433"}]},
        "explore": {"image": "explore@sha256:bb", "container_name": "groovemap-explore", "networks": {"groovemap": None}},
        "extractor-musicbrainz": {"image": "mb@sha256:cc", "container_name": "groovemap-extractor-musicbrainz", "profiles": ["musicbrainz"]},
    }
    return {"services": {name: {**service, **services.get(name, {})} for name, service in stack.items()}}


PINNED = "backup@sha256:" + "ab" * 32
FORWARDER = {"image": PINNED, "ports": [{"target": 5432, "published": "5432"}], "networks": {"groovemap": None}}


def _with_new(name: str, service: dict[str, Any]) -> dict[str, Any]:
    after = _render()
    after["services"][name] = service
    after["networks"] = {"groovemap": {"name": "lab_groovemap"}, "proxy": {"name": "proxy_network"}}
    return after


def test_override_may_add_proxy_networks_labels_storage_and_restart_policies() -> None:
    proxied = _render(
        explore={"networks": {"groovemap": None, "proxy": {}}, "labels": {"traefik.enable": "true"}, "restart": "unless-stopped"},
        postgres={"volumes": [{"type": "bind", "source": "/mnt/tank/pg", "target": "/var/lib/postgresql/data"}]},
    )
    proxied["services"]["sidecar"] = {"image": PINNED}
    findings = helpers.check_override(_render(), proxied)
    assert [finding.level for finding in findings] == ["ok"]


@pytest.mark.parametrize(
    ("service", "change", "why"),
    [
        ("explore", {"image": "explore:latest"}, "never a tag or `latest`"),
        ("explore", {"build": {"context": "."}}, "never builds them"),
        ("explore", {"platform": "linux/arm64"}, "nothing may pin a platform"),
        ("explore", {"container_name": "explore"}, "groovemap-* container names"),
        ("extractor-musicbrainz", {"profiles": []}, "import gate reports complete"),
        ("postgres", {"ports": [{"target": 5432, "published": "5432", "host_ip": "192.168.1.20"}]}, "DATA_BIND_ADDRESS"),
        ("postgres", {"network_mode": "host"}, "stay off the LAN"),
    ],
)
def test_override_must_not_bypass_digests_the_gate_or_the_data_tier_binds(service: str, change: dict[str, Any], why: str) -> None:
    findings = helpers.check_override(_render(), _render(**{service: change}))
    assert [finding.level for finding in findings] == ["stop"]
    assert service in findings[0].message
    assert why in findings[0].hint


@pytest.mark.parametrize(
    ("service", "change", "rule"),
    [
        ("postgres", {"networks": {"groovemap": None, "proxy": {}}}, "changes networks on postgres"),
        ("neo4j", {"labels": {"traefik.tcp.routers.bolt.rule": "HostSNI(`*`)"}}, "changes labels on neo4j"),
        ("rabbitmq", {"extra_hosts": ["postgres:10.0.0.9"]}, "changes extra_hosts on rabbitmq"),
    ],
)
def test_override_keeps_the_data_tier_off_proxies_and_hosts_entries(service: str, change: dict[str, Any], rule: str) -> None:
    before = _render(neo4j={"image": "n@sha256:dd"}, rabbitmq={"image": "r@sha256:ee"})
    before["services"]["neo4j"] = {"image": "n@sha256:dd"}
    before["services"]["rabbitmq"] = {"image": "r@sha256:ee"}
    after = json.loads(json.dumps(before))
    after["services"].setdefault(service, {}).update(change)
    findings = helpers.check_override(before, after)
    assert [finding.level for finding in findings] == ["stop"]
    assert rule in findings[0].message


def test_override_may_still_proxy_a_service_outside_the_data_tier() -> None:
    after = _render(explore={"networks": {"groovemap": None, "proxy": {}}, "labels": {"traefik.enable": "true"}, "extra_hosts": ["a:10.0.0.1"]})
    assert [finding.level for finding in helpers.check_override(_render(), after)] == ["ok"]


@pytest.mark.parametrize("image", ["backup:latest", "backup@sha256:aa", ""])
def test_a_new_service_needs_a_digest_pinned_image(image: str) -> None:
    findings = helpers.check_override(_render(), _with_new("backup", {"image": image}), frozenset({"backup"}))
    assert [finding.level for finding in findings] == ["stop"]
    assert "adds the backup service with an image that is not pinned by digest" in findings[0].message


def test_a_new_forwarder_publishing_a_port_into_the_stack_network_stops() -> None:
    findings = helpers.check_override(_render(), _with_new("pg-forward", FORWARDER))
    assert [finding.level for finding in findings] == ["stop", "stop"]
    assert "adds the pg-forward service and publishes ports" in findings[0].message
    assert "adds the pg-forward service on the groovemap network" in findings[1].message
    assert "OVERRIDE_ALLOW_SERVICES" in findings[0].hint


def test_a_new_service_on_a_renamed_stack_network_or_a_shared_namespace_counts_as_joining() -> None:
    renamed = _with_new("tool", {"image": PINNED, "networks": {"proxy": None}})
    renamed["networks"]["proxy"] = {"name": "lab_groovemap"}
    assert "on the groovemap network" in helpers.check_override(_render(), renamed)[0].message
    shared = _with_new("tool", {"image": PINNED, "network_mode": "service:postgres"})
    assert "on the groovemap network" in helpers.check_override(_render(), shared)[0].message


def test_an_allowlisted_new_service_may_publish_and_join_but_still_needs_a_digest() -> None:
    assert [finding.level for finding in helpers.check_override(_render(), _with_new("pg-forward", FORWARDER), frozenset({"pg-forward"}))] == ["ok"]
    unpinned = _with_new("pg-forward", {**FORWARDER, "image": "alpine/socat:latest"})
    assert [finding.level for finding in helpers.check_override(_render(), unpinned, frozenset({"pg-forward"}))] == ["stop"]


def test_a_new_service_on_the_default_network_only_is_allowed() -> None:
    assert [
        finding.level for finding in helpers.check_override(_render(), _with_new("backup", {"image": PINNED, "networks": {"default": None}}))
    ] == ["ok"]


def test_the_allowlist_variable_comes_from_env_or_the_shell() -> None:
    assert helpers.parse_allowed_services("a, b  c,") == {"a", "b", "c"}


def test_override_check_command_honours_the_allowlist(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    before.write_text(json.dumps(_render()))
    after.write_text(json.dumps(_with_new("pg-forward", FORWARDER)))
    monkeypatch.delenv("OVERRIDE_ALLOW_SERVICES", raising=False)
    assert helpers.main(["override-check", str(before), str(after)]) == 3
    monkeypatch.setenv("OVERRIDE_ALLOW_SERVICES", "pg-forward")
    assert helpers.main(["override-check", str(before), str(after)]) == 0


def _stack_with_volumes() -> dict[str, Any]:
    stack = _render(
        postgres={"volumes": [{"type": "volume", "source": "postgres_data", "target": "/var/lib/postgresql/data"}]},
        explore={"volumes": [{"type": "volume", "source": "explore_cache", "target": "/cache"}]},
    )
    stack["name"] = "groovemap"
    stack["volumes"] = {key: {"name": f"groovemap_{key}"} for key in ("postgres_data", "explore_cache", "unused_data")}
    return stack


def _stack_after(service: str, change: dict[str, Any], volumes: dict[str, Any] | None = None) -> dict[str, Any]:
    after: dict[str, Any] = json.loads(json.dumps(_stack_with_volumes()))
    after["services"].setdefault(service, {"image": PINNED}).update(change)
    after["volumes"].update(volumes or {})
    return after


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("privileged", True),
        ("cap_add", ["SYS_ADMIN"]),
        ("devices", ["/dev/sda:/dev/sda"]),
        ("security_opt", ["seccomp:unconfined"]),
        ("pid", "host"),
        ("ipc", "service:postgres"),
        ("uts", "host"),
        ("cgroup", "host"),
        ("volumes_from", ["postgres"]),
        ("device_cgroup_rules", ["c 1:3 mr"]),
        ("sysctls", {"net.ipv4.ip_forward": "1"}),
        ("runtime", "runc-privileged"),
        ("isolation", "process"),
        ("group_add", ["docker"]),
    ],
)
def test_existing_service_may_not_gain_host_access(key: str, value: Any) -> None:
    findings = helpers.check_override(_stack_with_volumes(), _stack_after("explore", {key: value}))
    assert [finding.level for finding in findings] == ["stop"]
    assert f"adds {key} to explore" in findings[0].message
    assert "no opt-in" in findings[0].hint


@pytest.mark.parametrize(
    "mount",
    [
        {"type": "bind", "source": "/var/run/docker.sock", "target": "/var/run/docker.sock"},
        {"type": "bind", "source": "/run/podman/podman.sock", "target": "/p.sock"},
        {"type": "bind", "source": "/run/user/1000/podman/podman.sock", "target": "/p.sock"},
        {"type": "bind", "source": "/var/lib/docker/", "target": "/d"},
        {"type": "bind", "source": "/var/lib", "target": "/d"},
        {"type": "bind", "source": "/proc/1/root", "target": "/h"},
        {"type": "bind", "source": "/etc/../etc/shadow", "target": "/h"},
        {"type": "bind", "source": "/", "target": "/host"},
        {"type": "bind", "source": "/root", "target": "/r"},
        {"type": "bind", "source": "/boot", "target": "/b"},
        {"type": "bind", "source": "/dev", "target": "/dev"},
        {"type": "bind", "source": "/sys", "target": "/sys"},
    ],
)
def test_sensitive_host_paths_stop_on_existing_and_new_services(mount: dict[str, Any]) -> None:
    findings = helpers.check_override(_stack_with_volumes(), _stack_after("explore", {"volumes": [mount]}))
    assert [finding.level for finding in findings] == ["stop"]
    assert "sensitive host path" in findings[0].message
    assert "explore" in findings[0].message
    added = helpers.check_override(_stack_with_volumes(), _stack_after("backup", {"image": PINNED, "volumes": [mount]}))
    assert [finding.level for finding in added] == ["stop"]
    assert "backup service" in added[0].message
    assert "OVERRIDE_ALLOW_SERVICES" in added[0].hint


@pytest.mark.parametrize(
    "path",
    [
        "//var/run/docker.sock",
        "///etc",
        "/var//run/../run/docker.sock",
        "//",
        "///",
        "/./etc/",
        "//proc/1/root",
        "/etc/../etc",
    ],
)
@pytest.mark.parametrize("resolve", [False, True])
def test_every_spelling_of_a_sensitive_host_path_is_sensitive(path: str, resolve: bool) -> None:
    assert helpers.sensitive_host_path(path, resolve)
    bind = {"volumes": [{"type": "bind", "source": path, "target": "/h"}]}
    findings = helpers.check_override(_stack_with_volumes(), _stack_after("backup", {"image": PINNED, **bind}), resolve=resolve)
    assert [finding.level for finding in findings] == ["stop"]


def test_a_symlink_to_a_sensitive_path_is_sensitive_on_a_local_engine_only(tmp_path: Path) -> None:
    link = tmp_path / "innocent"
    link.symlink_to("/etc")
    below = str(link / "shadow")
    assert helpers.sensitive_host_path(str(link), True)
    assert helpers.sensitive_host_path(below, True)
    assert not helpers.sensitive_host_path(str(link), False)
    bind = {"volumes": [{"type": "bind", "source": str(link), "target": "/h"}]}
    after = _stack_after("explore", bind)
    assert helpers.check_override(_stack_with_volumes(), after, resolve=True)[0].level == "stop"
    assert helpers.check_override(_stack_with_volumes(), after, resolve=False)[0].level == "ok"


def test_a_symlink_into_a_relocated_data_path_is_path_reuse_and_other_spellings_too(tmp_path: Path) -> None:
    data = tmp_path / "pg"
    data.mkdir()
    link = tmp_path / "alias"
    link.symlink_to(data)
    moved = {"name": "groovemap_postgres_data", "driver_opts": {"type": "none", "o": "bind", "device": str(data)}}
    for spelling, resolve in ((str(link), True), (f"//{str(data).lstrip('/')}", False), (f"{data}/../pg", False), (f"{link}/sub", True)):
        bind = {"volumes": [{"type": "bind", "source": spelling, "target": "/d"}]}
        after = _stack_after("postgres", {}, {"postgres_data": moved})
        after["services"]["explore"].update(bind)
        findings = helpers.check_override(_stack_with_volumes(), after, resolve=resolve)
        assert [finding.level for finding in findings] == ["stop"], spelling
        assert "where the data of postgres lives" in findings[0].message
    bind = {"volumes": [{"type": "bind", "source": str(link), "target": "/d"}]}
    after = _stack_after("postgres", {}, {"postgres_data": moved})
    after["services"]["explore"].update(bind)
    assert [finding.level for finding in helpers.check_override(_stack_with_volumes(), after, resolve=False)] == ["ok"]


def _case_insensitive_stat(monkeypatch: pytest.MonkeyPatch, directories: dict[str, tuple[int, int]]) -> None:
    """Stand in for a case-insensitive filesystem: every case variant of a listed directory stats to its identity."""

    def stat(path: str, *_args: Any, **_kwargs: Any) -> os.stat_result:
        key = os.path.normpath(str(path)).lower()
        if key not in directories:
            raise FileNotFoundError(path)
        dev, ino = directories[key]
        return os.stat_result((0, ino, dev, 0, 0, 0, 0, 0, 0, 0))

    monkeypatch.setattr(helpers.os, "stat", stat)


_CASE_FOLDED_HOST = {
    "/": (1, 1),
    "/etc": (1, 100),
    "/var": (1, 2),
    "/var/lib": (1, 3),
    "/users/example/pg": (1, 500),
}


@pytest.mark.parametrize("source", ["/ETC", "/Etc/SHADOW", "/eTc/../ETC/hosts"])
def test_sensitive_host_path_matches_by_stat_identity_on_a_local_engine(monkeypatch: pytest.MonkeyPatch, source: str) -> None:
    _case_insensitive_stat(monkeypatch, _CASE_FOLDED_HOST)
    bind = {"volumes": [{"type": "bind", "source": source, "target": "/h"}]}
    after = _stack_after("explore", bind)
    assert helpers.sensitive_host_path(source, True)
    assert [finding.level for finding in helpers.check_override(_stack_with_volumes(), after, resolve=True)] == ["stop"]
    assert [finding.level for finding in helpers.check_override(_stack_with_volumes(), after, resolve=False)] == ["ok"]


def test_a_parent_that_contains_a_sensitive_path_matches_by_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    _case_insensitive_stat(monkeypatch, _CASE_FOLDED_HOST)
    assert helpers.sensitive_host_path("/VAR", True)
    assert not helpers.sensitive_host_path("/VAR", False)
    assert not helpers.sensitive_host_path("/Users/example/projects", True)


def test_a_case_variant_of_another_services_data_path_stops_by_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    _case_insensitive_stat(monkeypatch, _CASE_FOLDED_HOST)
    moved = {"name": "groovemap_postgres_data", "driver_opts": {"type": "none", "o": "bind", "device": "/Users/example/pg"}}
    for source in ("/USERS/example/PG", "/users/example/pg/sub"):
        bind = {"volumes": [{"type": "bind", "source": source, "target": "/d"}]}
        after = _stack_after("postgres", {}, {"postgres_data": moved})
        after["services"]["explore"].update(bind)
        findings = helpers.check_override(_stack_with_volumes(), after, resolve=True)
        assert [finding.level for finding in findings] == ["stop"], source
        assert "where the data of postgres lives" in findings[0].message
        assert [finding.level for finding in helpers.check_override(_stack_with_volumes(), after, resolve=False)] == ["ok"], source


def test_identity_matching_does_not_flag_unrelated_directories(monkeypatch: pytest.MonkeyPatch) -> None:
    _case_insensitive_stat(monkeypatch, _CASE_FOLDED_HOST)
    moved = {"name": "groovemap_postgres_data", "driver_opts": {"type": "none", "o": "bind", "device": "/Users/example/pg"}}
    after = _stack_after("postgres", {}, {"postgres_data": moved})
    after["services"]["explore"].update({"volumes": [{"type": "bind", "source": "/Users/example/pgx", "target": "/d"}]})
    assert [finding.level for finding in helpers.check_override(_stack_with_volumes(), after, resolve=True)] == ["ok"]


def test_short_volume_syntax_is_judged_like_the_long_form() -> None:
    findings = helpers.check_override(
        _stack_with_volumes(), _stack_after("backup", {"image": PINNED, "volumes": ["/var/run/docker.sock:/s:ro", "postgres_data:/pg"]})
    )
    assert len(findings) == 2
    assert all(finding.level == "stop" for finding in findings)


def test_another_services_data_volume_stops_but_the_services_own_may_move() -> None:
    stolen = {"volumes": [{"type": "volume", "source": "postgres_data", "target": "/pg"}]}
    findings = helpers.check_override(_stack_with_volumes(), _stack_after("explore", stolen))
    assert [finding.level for finding in findings] == ["stop"]
    assert "stack volume groovemap_postgres_data (used by postgres) into explore" in findings[0].message
    unused = {"volumes": [{"type": "volume", "source": "unused_data", "target": "/u"}]}
    assert helpers.check_override(_stack_with_volumes(), _stack_after("explore", unused))[0].level == "stop"
    bind = {"volumes": [{"type": "bind", "source": "/mnt/tank/pg", "target": "/var/lib/postgresql/data"}]}
    assert [finding.level for finding in helpers.check_override(_stack_with_volumes(), _stack_after("postgres", bind))] == ["ok"]


def test_relocating_a_services_own_volume_with_driver_opts_is_allowed_unless_the_path_is_sensitive() -> None:
    def relocate(device: str) -> dict[str, Any]:
        return _stack_after(
            "postgres",
            {},
            {"postgres_data": {"name": "groovemap_postgres_data", "driver": "local", "driver_opts": {"type": "none", "o": "bind", "device": device}}},
        )

    assert [finding.level for finding in helpers.check_override(_stack_with_volumes(), relocate("/mnt/tank/groovemap/postgres"))] == ["ok"]
    findings = helpers.check_override(_stack_with_volumes(), relocate("/var/run/docker.sock"))
    assert [finding.level for finding in findings] == ["stop"]
    assert "backs the volume postgres_data of postgres" in findings[0].message


def test_a_new_service_may_not_reach_a_stack_volume_through_a_relocated_definition() -> None:
    relocated = {"postgres_data": {"driver_opts": {"type": "none", "o": "bind", "device": "/mnt/tank/pg"}}}
    mount = {"volumes": [{"type": "volume", "source": "postgres_data", "target": "/pg"}]}
    findings = helpers.check_override(_stack_with_volumes(), _stack_after("backup", {"image": PINNED, **mount}, relocated))
    assert {finding.level for finding in findings} == {"stop"}
    assert any("stack volume groovemap_postgres_data" in finding.message for finding in findings)


PG_MOUNT = {"volumes": [{"type": "volume", "source": "x", "target": "/pg"}]}


@pytest.mark.parametrize(
    "alias",
    [
        {"name": "groovemap_postgres_data"},
        {"external": True, "name": "groovemap_postgres_data"},
        {"name": "groovemap_postgres_data", "driver": "local"},
    ],
)
def test_a_volume_aliased_to_a_stack_volume_is_the_stack_volume(alias: dict[str, Any]) -> None:
    after = _stack_after("backup", {"image": PINNED, **PG_MOUNT}, {"x": alias})
    findings = helpers.check_override(_stack_with_volumes(), after)
    assert [finding.level for finding in findings] == ["stop"]
    assert "stack volume groovemap_postgres_data as x (used by postgres) into backup service" in findings[0].message
    assert [finding.level for finding in helpers.check_override(_stack_with_volumes(), after, frozenset({"backup"}))] == ["ok"]


def test_an_alias_made_by_the_default_project_name_is_caught() -> None:
    before = _stack_with_volumes()
    for volume in before["volumes"].values():
        del volume["name"]
    after = json.loads(json.dumps(before))
    after["services"]["backup"] = {"image": PINNED, "volumes": [{"type": "volume", "source": "postgres_data", "target": "/pg"}]}
    assert helpers.check_override(before, after)[0].level == "stop"
    after["services"]["backup"]["volumes"][0]["source"] = "x"
    after["volumes"]["x"] = {"name": "groovemap_postgres_data"}
    assert "as x" in helpers.check_override(before, after)[0].message


def test_an_existing_service_may_not_mount_an_alias_of_another_services_volume() -> None:
    after = _stack_after("explore", PG_MOUNT, {"x": {"external": True, "name": "groovemap_postgres_data"}})
    assert helpers.check_override(_stack_with_volumes(), after)[0].level == "stop"


@pytest.mark.parametrize(
    ("change", "field"),
    [({"name": "groovemap_neo4j_data"}, "name"), ({"external": True}, "external"), ({"driver": "nfs"}, "driver")],
)
def test_override_may_not_re_point_an_existing_top_level_volume(change: dict[str, Any], field: str) -> None:
    findings = helpers.check_override(
        _stack_with_volumes(), _stack_after("postgres", {}, {"postgres_data": {"name": "groovemap_postgres_data", **change}})
    )
    assert [finding.level for finding in findings] == ["stop"]
    assert f"changes {field} of the volume postgres_data" in findings[0].message


def test_driver_local_and_driver_opts_on_a_stack_volume_stay_allowed() -> None:
    moved = {"name": "groovemap_postgres_data", "driver": "local", "driver_opts": {"type": "none", "o": "bind", "device": "/mnt/tank/pg"}}
    assert [finding.level for finding in helpers.check_override(_stack_with_volumes(), _stack_after("postgres", {}, {"postgres_data": moved}))] == [
        "ok"
    ]


def _relocated_pg(**extra: Any) -> dict[str, Any]:
    moved = {"name": "groovemap_postgres_data", "driver_opts": {"type": "none", "o": "bind", "device": "/mnt/tank/pg"}}
    after = _stack_after("postgres", {}, {"postgres_data": moved})
    for service, change in extra.items():
        after["services"].setdefault(service, {"image": PINNED}).update(change)
    return after


@pytest.mark.parametrize("path", ["/mnt/tank/pg", "/mnt/tank/pg/sub", "/mnt/tank", "/mnt/tank/pg/../pg"])
def test_binding_the_host_path_of_another_services_relocated_data_stops(path: str) -> None:
    for service in ("explore", "backup"):
        bind = {"volumes": [{"type": "bind", "source": path, "target": "/d"}]}
        findings = helpers.check_override(_stack_with_volumes(), _relocated_pg(**{service: bind}))
        assert [finding.level for finding in findings] == ["stop"], (service, path)
        assert "where the data of postgres lives (/mnt/tank/pg)" in findings[0].message


def test_binding_a_relocated_postgres_bind_source_stops_for_others_and_is_fine_for_the_owner() -> None:
    owner = {"volumes": [{"type": "volume", "source": "postgres_data", "target": "/var/lib/postgresql/data"}]}
    relocated = _stack_with_volumes()
    relocated["services"]["postgres"].update(owner)
    after = json.loads(json.dumps(relocated))
    after["services"]["postgres"]["volumes"] = [{"type": "bind", "source": "/mnt/tank/pg", "target": "/var/lib/postgresql/data"}]
    after["services"]["explore"]["volumes"] = [{"type": "bind", "source": "/mnt/tank/pg", "target": "/x"}]
    assert helpers.check_override(relocated, after)[0].level == "stop"
    del after["services"]["explore"]["volumes"]
    assert [finding.level for finding in helpers.check_override(relocated, after)] == ["ok"]


def test_a_volume_backed_by_another_services_data_path_stops_but_a_distinct_path_passes() -> None:
    stolen = {"x": {"driver_opts": {"type": "none", "o": "bind", "device": "/mnt/tank/pg/"}}}
    after = _relocated_pg(backup={"image": PINNED, **PG_MOUNT})
    after["volumes"].update(stolen)
    findings = helpers.check_override(_stack_with_volumes(), after)
    assert [finding.level for finding in findings] == ["stop"]
    assert "where the data of postgres lives" in findings[0].message
    after["volumes"]["x"]["driver_opts"]["device"] = "/mnt/tank/other"
    assert [finding.level for finding in helpers.check_override(_stack_with_volumes(), after)] == ["ok"]


def test_two_services_may_not_relocate_their_data_to_overlapping_paths() -> None:
    def device(path: str) -> dict[str, Any]:
        return {"driver_opts": {"type": "none", "o": "bind", "device": path}}

    before = _stack_with_volumes()
    before["services"]["explore"]["volumes"] = [{"type": "volume", "source": "explore_cache", "target": "/cache"}]
    before["services"]["postgres"]["volumes"] = [{"type": "volume", "source": "postgres_data", "target": "/pg"}]
    after = json.loads(json.dumps(before))
    after["volumes"]["postgres_data"].update(device("/mnt/tank/data"))
    after["volumes"]["explore_cache"].update(device("/mnt/tank/data/cache"))
    findings = helpers.check_override(before, after)
    assert {finding.level for finding in findings} == {"stop"}
    assert any("overlapping host paths" in finding.message for finding in findings)
    after["volumes"]["explore_cache"].update(device("/mnt/tank/cache"))
    assert [finding.level for finding in helpers.check_override(before, after)] == ["ok"]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("privileged", True),
        ("cap_add", ["NET_ADMIN"]),
        ("devices", ["/dev/fuse"]),
        ("security_opt", ["apparmor:unconfined"]),
        ("pid", "host"),
        ("volumes_from", ["postgres"]),
        ("cpu_shares", 512),
        ("deploy", {"replicas": 2}),
    ],
)
def test_a_new_service_may_set_only_allowlisted_keys(key: str, value: Any) -> None:
    findings = helpers.check_override(_stack_with_volumes(), _stack_after("backup", {"image": PINNED, key: value}))
    assert [finding.level for finding in findings] == ["stop"]
    assert "backup service" in findings[0].message
    assert key in findings[0].message
    assert "OVERRIDE_ALLOW_SERVICES" in findings[0].hint


def test_a_new_service_may_use_the_allowlisted_keys_and_new_or_safe_volumes() -> None:
    backup = {
        "image": PINNED,
        "command": ["sh", "-c", "backup"],
        "environment": {"A": "b"},
        "restart": "unless-stopped",
        "user": "1000",
        "read_only": True,
        "deploy": {"resources": {"limits": {"memory": "256M"}}},
        "volumes": [
            {"type": "volume", "source": "backup_scratch", "target": "/scratch"},
            {"type": "bind", "source": "/mnt/tank/backups", "target": "/backups"},
            {"type": "tmpfs", "target": "/scratch-ram"},
        ],
        "privileged": False,
        "ports": [],
    }
    after = _stack_after("backup", backup, {"backup_scratch": {}})
    assert [finding.level for finding in helpers.check_override(_stack_with_volumes(), after)] == ["ok"]


def test_opt_in_lets_a_backup_sidecar_mount_stack_data_but_not_skip_the_digest() -> None:
    sidecar = {
        "image": PINNED,
        "privileged": False,
        "cap_add": ["DAC_READ_SEARCH"],
        "volumes": [
            {"type": "volume", "source": "postgres_data", "target": "/pg", "read_only": True},
            {"type": "bind", "source": "/var/run/docker.sock", "target": "/var/run/docker.sock"},
        ],
    }
    before = _stack_with_volumes()
    assert [finding.level for finding in helpers.check_override(before, _stack_after("backup", sidecar))] != ["ok"]
    assert [finding.level for finding in helpers.check_override(before, _stack_after("backup", sidecar), frozenset({"backup"}))] == ["ok"]
    unpinned = _stack_after("backup", {**sidecar, "image": "backup:latest", "build": {"context": "."}})
    findings = helpers.check_override(before, unpinned, frozenset({"backup"}))
    assert [finding.level for finding in findings] == ["stop", "stop"]


def _networked(**network: Any) -> dict[str, Any]:
    stack = _render()
    stack["services"]["postgres"]["networks"] = {"groovemap": None}
    stack["networks"] = {"groovemap": {"name": "lab_groovemap", "driver": "bridge", **network}}
    return stack


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"external": True}, "external"),
        ({"name": "proxy_network"}, "name"),
        ({"driver": "host"}, "driver"),
        ({"attachable": True}, "attachable"),
        ({"internal": False}, "internal"),
        ({"driver_opts": {"com.docker.network.bridge.name": "br0"}}, "driver_opts"),
    ],
)
def test_override_may_not_redefine_a_network_the_data_tier_uses(change: dict[str, Any], field: str) -> None:
    findings = helpers.check_override(_networked(internal=True), _networked(**{"internal": True, **change}))
    assert [finding.level for finding in findings] == ["stop"]
    assert field in findings[0].message
    assert "groovemap network used by the data tier" in findings[0].message


def test_override_may_change_the_stack_networks_subnet() -> None:
    after = _networked(ipam={"config": [{"subnet": "172.28.0.0/16"}]})
    assert [finding.level for finding in helpers.check_override(_networked(), after)] == ["ok"]


@pytest.mark.parametrize("mode", ["host", "service:postgres", "container:other", "none"])
def test_network_mode_of_a_web_tier_service_may_not_change(mode: str) -> None:
    findings = helpers.check_override(_render(), _render(explore={"network_mode": mode}))
    assert [finding.level for finding in findings] == ["stop"]
    assert "changes network_mode on explore" in findings[0].message


def test_override_must_not_drop_a_service() -> None:
    after = _render()
    del after["services"]["explore"]
    assert helpers.check_override(_render(), after)[0].message == "docker-compose.override.yml removes the explore service"


def test_override_check_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    before.write_text(json.dumps(_render()))
    after.write_text(json.dumps(_render(explore={"labels": {"a": "b"}})))
    assert helpers.main(["override-check", str(before), str(after)]) == 0
    after.write_text(json.dumps(_render(explore={"image": "explore:latest"})))
    assert helpers.main(["override-check", str(before), str(after)]) == 3
    assert "Stopping before the stack starts" in capsys.readouterr().out


def test_port_conflicts_skip_the_stacks_own_ports() -> None:
    ports = [helpers.Port("GRAFANA_HOST_PORT", "Grafana", "", 3000), helpers.Port("API_HOST_PORT", "Catalog API", "", 8004)]
    findings = helpers.check_ports(ports, {3000}, lambda _address, _port: True)
    assert [finding.level for finding in findings] == ["stop"]
    assert "8004" in findings[0].message
    assert "API_HOST_PORT" in findings[0].hint
    assert not findings[0].forcible
    assert helpers.check_ports(ports, set(), lambda _address, _port: False)[0].level == "ok"
    assert helpers.check_ports([helpers.Port("X_HOST_PORT", "X", "", -1)], set(), lambda _address, _port: False)[0].level == "stop"


def test_port_probe_sees_a_listener_and_a_free_port() -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        assert helpers.port_in_use("", port)
        assert helpers.port_in_use("127.0.0.1", port)
    # Port 0 is never a listening port, and binding it always succeeds, so this does not depend on
    # which ports the host happens to have free at the moment.
    assert not helpers.port_in_use("127.0.0.1", 0)


def test_published_ports_are_read_from_docker_ps() -> None:
    assert helpers.published_ports("groovemap-postgres\t0.0.0.0:5433->5432/tcp, [::]:5433->5432/tcp, 127.0.0.1:15692->15692/tcp") == {5433, 15692}
    # Docker prints consecutive ports as a range; the homelab smoke's resume found them missed.
    assert helpers.published_ports("groovemap-api\t127.0.0.1:8004-8005->8004-8005/tcp") == {8004, 8005}
    assert helpers.published_ports("groovemap-explore\t0.0.0.0:8006-8007->8006-8007/tcp, [::]:8006-8007->8006-8007/tcp") == {8006, 8007}


# --- preflight end to end, with Docker faked -------------------------------------------


def docker_info(**overrides: Any) -> dict[str, Any]:
    info = {
        "ServerVersion": "29.5.2",
        "OperatingSystem": "Ubuntu 26.04 LTS",
        "Architecture": "x86_64",
        "MemTotal": 64 * GIB,
        "DockerRootDir": "/nonexistent/docker",
    }
    return info | overrides


class FakeRunner:
    """Answers `docker ...` argv the way the CLI does; records every call."""

    def __init__(
        self, info: dict[str, Any] | None = None, compose: str | None = "5.6.1", containers: str = "", running: str = "", stats: str | None = None
    ) -> None:
        self.stats = stats
        self.info = info if info is not None else docker_info()
        self.compose = compose
        self.containers = containers
        self.running = running
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        args = argv[1:]
        if args[:1] == ["info"]:
            if not self.info:
                return subprocess.CompletedProcess(argv, 1, '{"ServerErrors":["down"]}', "Cannot connect to the Docker daemon\n")
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.info), "")
        if args[:2] == ["compose", "version"]:
            return subprocess.CompletedProcess(argv, 0 if self.compose else 1, self.compose or "", "")
        if args[:1] == ["ps"]:
            return subprocess.CompletedProcess(argv, 0, self.containers if "-a" in args else self.running, "")
        if args[:1] == ["stats"]:
            return subprocess.CompletedProcess(argv, 0 if self.stats is not None else 1, self.stats or "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")


def run_preflight(runner: FakeRunner, mode: str = "prod", **kwargs: Any) -> int:
    options: dict[str, Any] = {
        "force": False,
        "environ": {},
        "env_values": {},
        "in_use": lambda _address, _port: False,
        # FakeRunner's Docker total is fixture data. Keep ordinary direct tests deterministic;
        # the available-memory cases below pass their own values explicitly.
        "linux": True,
        "meminfo": lambda: None,
    } | kwargs
    result: int = helpers.preflight(mode, docker=helpers.Docker(runner), **options)
    return result


def test_preflight_passes_a_ready_host(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_preflight(FakeRunner()) == 0
    out = capsys.readouterr().out
    assert "[ok  ] Docker Engine 29.5.2" in out
    assert "[ok  ] Docker Compose 5.6.1" in out


@pytest.mark.parametrize("runner", [FakeRunner(info={}), FakeRunner(compose=None)])
def test_preflight_stops_without_working_docker(runner: FakeRunner, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_preflight(runner, force=True) == 3
    assert "[stop]" in capsys.readouterr().out


def test_missing_docker_binary_is_reported() -> None:
    def missing(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(argv[0])

    assert helpers.Docker(missing).info() == (None, "the docker command is not installed or not on PATH")
    assert helpers.Docker(missing).compose_version() is None
    assert helpers.Docker(missing).lines("ps") == []


def test_low_memory_stops_unless_forced(capsys: pytest.CaptureFixture[str]) -> None:
    low = FakeRunner(docker_info(MemTotal=8 * GIB))
    assert run_preflight(low) == 3
    assert "--force" in capsys.readouterr().out
    assert run_preflight(low, force=True) == 0
    assert "going ahead below the minimums" in capsys.readouterr().out


# Memory: total (docker info) and available, each from the source that fits the engine.


def test_linux_mem_available_is_read_from_proc_meminfo(tmp_path: Path) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       131072000 kB\nMemFree:         1000 kB\nMemAvailable:   65011712 kB\n")
    assert helpers.linux_mem_available(meminfo) == 65011712 * 1024
    meminfo.write_text("MemTotal: 1 kB\n")
    assert helpers.linux_mem_available(meminfo) is None
    assert helpers.linux_mem_available(tmp_path / "missing") is None


@pytest.mark.parametrize(
    ("text", "expected"), [("1GiB", GIB), ("512MiB", 512 * 1024**2), ("1.5GiB", int(1.5 * GIB)), ("0B", 0), ("12kB", 12000), ("n/a", None)]
)
def test_parse_size_reads_docker_stats_figures(text: str, expected: int | None) -> None:
    assert helpers.parse_size(text) == expected


def test_a_local_linux_engine_judges_the_hosts_mem_available_and_says_so(capsys: pytest.CaptureFixture[str]) -> None:
    ready = FakeRunner(docker_info(MemTotal=128 * GIB))
    assert run_preflight(ready, linux=True, meminfo=lambda: 62 * GIB) == 0
    assert "Memory: 128 GB total (docker info), 62.0 GiB available (the host's MemAvailable, /proc/meminfo)" in capsys.readouterr().out

    assert run_preflight(ready, linux=True, meminfo=lambda: 12 * GIB) == 3  # plenty in total, little left
    out = capsys.readouterr().out
    assert "12.0 GiB available (the host's MemAvailable, /proc/meminfo)" in out
    assert "needs at least 16 GB available" in out
    assert run_preflight(ready, linux=True, meminfo=lambda: 12 * GIB, force=True) == 0

    assert run_preflight(ready, linux=True, meminfo=lambda: 20 * GIB) == 0  # above the minimum, below the recommended: a warning
    assert "[warn] Memory:" in capsys.readouterr().out


def test_a_running_stack_makes_low_available_memory_a_warning_not_a_refusal(capsys: pytest.CaptureFixture[str]) -> None:
    running = FakeRunner(docker_info(MemTotal=128 * GIB), running="groovemap-postgres\t5432/tcp")
    assert run_preflight(running, linux=True, meminfo=lambda: 6 * GIB) == 0
    out = capsys.readouterr().out
    assert "[warn] Memory:" in out
    assert "GrooveMap is already running here" in out


def test_docker_desktop_judges_the_vm_total_minus_what_its_containers_use(capsys: pytest.CaptureFixture[str]) -> None:
    desktop = docker_info(OperatingSystem="Docker Desktop", MemTotal=24 * GIB)
    busy = FakeRunner(desktop, stats="10GiB / 24GiB\n3.5GiB / 24GiB\n512MiB / 24GiB")
    assert run_preflight(busy, linux=False) == 3
    out = capsys.readouterr().out
    assert "10.0 GiB available (Docker Desktop VM total minus its running containers' use, from docker stats)" in out
    assert "raise it in Settings > Resources" in out

    idle = FakeRunner(desktop, stats="")
    assert run_preflight(idle, linux=False) == 0
    assert "24.0 GiB available (Docker Desktop VM" in capsys.readouterr().out


@pytest.mark.parametrize(
    "runner",
    [
        FakeRunner(docker_info(OperatingSystem="Docker Desktop", MemTotal=40 * GIB), stats=None),
        FakeRunner(docker_info(OperatingSystem="Docker Desktop", MemTotal=40 * GIB), stats="x / y"),
    ],
    ids=["stats-fails", "stats-unreadable"],
)
def test_docker_desktop_without_readable_stats_falls_back_to_the_total(runner: FakeRunner, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_preflight(runner, linux=False) == 0
    assert "available memory cannot be read for this engine, so only the total was checked" in capsys.readouterr().out


def test_a_remote_engine_has_a_total_only_and_the_hosts_meminfo_is_never_read(capsys: pytest.CaptureFixture[str]) -> None:
    def explode() -> int:
        raise AssertionError("the local /proc/meminfo says nothing about a remote engine")

    assert run_preflight(FakeRunner(), environ={"DOCKER_HOST": "ssh://lab"}, linux=True, meminfo=explode) == 0
    assert "so only the total was checked" in capsys.readouterr().out


def test_a_low_total_is_still_refused_whatever_is_available(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_preflight(FakeRunner(docker_info(MemTotal=8 * GIB)), linux=True, meminfo=lambda: 8 * GIB) == 3
    assert "8 GB of memory (total, from docker info)" in capsys.readouterr().out


def test_preflight_reports_the_decisions_recorded_in_env(capsys: pytest.CaptureFixture[str]) -> None:
    env = {"GROOVEMAP_POSTGRES": "external", "GROOVEMAP_VALKEY": "local", "GROOVEMAP_MONITORING": "shared"}
    assert run_preflight(FakeRunner(), env_values=env, linux=False) == 0
    out = capsys.readouterr().out
    assert "Decision PostgreSQL: external (.env); recorded, not asked again" in out
    assert "Decision Valkey: local (.env); recorded, not asked again" in out
    assert "Decision Monitoring: shared (.env); recorded, not asked again" in out

    assert run_preflight(FakeRunner(), environ={"GROOVEMAP_VALKEY": "external"}, linux=False) == 0
    out = capsys.readouterr().out
    assert "Decision PostgreSQL: local (default)" in out and "Decision Valkey: external (the shell)" in out
    assert "Decision Monitoring: local (default)" in out


def test_force_never_overrides_a_port_conflict(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_preflight(FakeRunner(), force=True, in_use=lambda _address, port: port == 3000) == 3
    out = capsys.readouterr().out
    assert "Port 3000 (Grafana) is already in use" in out
    assert "--force to go ahead" not in out


def test_rerun_ignores_ports_the_stack_already_holds() -> None:
    runner = FakeRunner(running="groovemap-grafana\t0.0.0.0:3000->3000/tcp")
    assert run_preflight(runner, in_use=lambda _address, port: port == 3000) == 0


def test_remote_engine_skips_the_local_port_probe(capsys: pytest.CaptureFixture[str]) -> None:
    def explode(_address: str, _port: int) -> bool:
        raise AssertionError("probed a local port for a remote engine")

    assert run_preflight(FakeRunner(), environ={"DOCKER_HOST": "ssh://lab"}, in_use=explode) == 0
    assert "remote" in capsys.readouterr().out


def test_arm64_runs_natively_with_no_question(capsys: pytest.CaptureFixture[str]) -> None:
    arm = FakeRunner(docker_info(Architecture="aarch64"))
    assert run_preflight(arm) == 0
    out = capsys.readouterr().out
    assert "[ok  ] CPU architecture aarch64" in out
    assert "--yes" not in out and "emulation" not in out
    assert run_preflight(FakeRunner(docker_info(Architecture="s390x"))) == 3
    assert "[stop]" in capsys.readouterr().out


# --- endpoints and the command line ----------------------------------------------------


def test_endpoints_use_configured_ports_and_addresses() -> None:
    rows = helpers.endpoints("prod", {"DASHBOARD_HOST_PORT": "9003", "WEB_BIND_ADDRESS": "192.168.1.5"}, {}, "lab")
    urls = {label: url for label, url, _ in rows}
    assert urls["Operations console"] == "http://192.168.1.5:9003"
    assert urls["Neo4j Browser"] == "http://127.0.0.1:7474"
    assert "secrets/grafana_admin_password.txt" in {label: note for label, _, note in rows}["Grafana"]
    dev = helpers.render_endpoints(helpers.endpoints("dev", {"DATA_BIND_ADDRESS": "::1"}, {}, "lab"))
    assert "http://[::1]:15672" in dev
    assert "password groovemap" in dev


@pytest.fixture
def scratch_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    env = tmp_path / ".env"
    monkeypatch.setattr(helpers, "ENV_FILE", env)
    monkeypatch.setattr(helpers, "TEMPLATE", ROOT / ".env.example")
    return env


def test_main_profile_commands(scratch_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    scratch_env.write_text("# COMPOSE_PROFILES=musicbrainz\nCOMPOSE_PROJECT_NAME=lab\n")
    assert helpers.main(["profile-enabled"], environ={}) == 1
    assert helpers.main(["profile-enabled"], environ={"COMPOSE_PROFILES": "musicbrainz"}) == 0
    assert helpers.main(["enable-profile"], environ={}) == 0
    assert helpers.parse_env(scratch_env.read_text())["COMPOSE_PROFILES"] == "musicbrainz"
    assert helpers.main(["profile-enabled"], environ={}) == 0
    assert helpers.main(["project-name"], environ={}) == 0
    assert helpers.main(["project-name", "--project-name", "Other"], environ={}) == 0
    assert capsys.readouterr().out.splitlines()[-2:] == ["lab", "other"]


def test_main_configure_and_endpoints(scratch_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    scratch_env.write_text("NEO4J_HEAP_SIZE=2G\n")
    assert helpers.main(["configure", "--mode", "dev"], docker=helpers.Docker(FakeRunner()), environ={}) == 0
    assert scratch_env.read_text() == "NEO4J_HEAP_SIZE=2G\n"
    assert helpers.main(["configure"], docker=helpers.Docker(FakeRunner(info={})), environ={}) == 1
    assert helpers.main(["configure"], docker=helpers.Docker(FakeRunner()), environ={}) == 0
    assert helpers.parse_env(scratch_env.read_text())["NEO4J_MEMORY_LIMIT"] == "48G"
    assert helpers.main(["endpoints", "--mode", "prod"], environ={}) == 0
    assert "Operations console" in capsys.readouterr().out
    assert helpers.main(["preflight", "--yes"], docker=helpers.Docker(FakeRunner(info={})), environ={}) == 3


def test_main_configure_stops_on_a_store_mode_it_cannot_read(scratch_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
    scratch_env.write_text("GROOVEMAP_POSTGRES=elsewhere\n")
    assert helpers.main(["configure"], docker=helpers.Docker(FakeRunner()), environ={}) == 3
    assert "is not a store mode" in capsys.readouterr().err


# --- the image pins in an existing .env ----------------------------------------------------

PLACEHOLDER = "@sha256:REPLACE_WITH_64_HEX_CHARACTERS"


def test_template_image_keys_are_the_assigned_image_variables_in_order() -> None:
    text = f"# OLD_IMAGE=x{PLACEHOLDER}\nB_IMAGE=b{PLACEHOLDER}\nAPI_HOST_PORT=8004\nA_IMAGE=a{PLACEHOLDER}\nB_IMAGE=again\n"
    assert helpers.template_image_keys(text) == ["B_IMAGE", "A_IMAGE"]


def test_the_repository_template_lists_every_image_compose_requires() -> None:
    keys = helpers.template_image_keys((ROOT / ".env.example").read_text())
    required = set(re.findall(r"\$\{([A-Z0-9_]+_IMAGE):\?", (ROOT / "docker-compose.yml").read_text()))
    assert required
    assert required <= set(keys)


def test_an_image_is_unset_when_empty_missing_or_still_the_template_placeholder() -> None:
    keys = ["A_IMAGE", "B_IMAGE", "C_IMAGE", "D_IMAGE", "E_IMAGE"]
    env_values = {"A_IMAGE": "a@sha256:" + "1" * 64, "B_IMAGE": "", "C_IMAGE": f"c{PLACEHOLDER}", "E_IMAGE": "e@sha256:" + "2" * 64}
    environ = {"E_IMAGE": "", "D_IMAGE": "d@sha256:" + "3" * 64}  # the shell outranks .env, as in Compose
    assert helpers.unset_images(keys, env_values, environ) == ["B_IMAGE", "C_IMAGE", "E_IMAGE"]


def test_env_images_goes_ahead_when_every_pin_or_none_is_set_and_stops_on_some() -> None:
    keys = ["A_IMAGE", "B_IMAGE"]
    pinned = {"A_IMAGE": "a@sha256:" + "1" * 64, "B_IMAGE": "b@sha256:" + "2" * 64}
    assert helpers.env_images_finding(keys, pinned, {}) is None
    assert helpers.env_images_finding(keys, {"API_HOST_PORT": "18004"}, {}) is None  # deploy runs env-init then
    finding = helpers.env_images_finding(keys, {"A_IMAGE": pinned["A_IMAGE"]}, {})
    assert finding is not None
    assert finding.level == "stop"
    assert "B_IMAGE" in finding.message
    assert "A_IMAGE" not in finding.message
    assert "just env-init" in finding.hint


# --- scripts/deploy.sh, with docker and the gate faked ---------------------------------


FAKE_DOCKER = r"""#!/usr/bin/env bash
printf 'docker %s\n' "$*" >>"$DEPLOY_LOG"
empty='{"services": {}}'
case "$*" in
  "info --format {{json .}}") printf '%s\n' "$FAKE_DOCKER_INFO" ;;
  "compose version --short") echo 5.6.1 ;;
  *"name=^groovemap-extractor-musicbrainz\$"*) printf '%s' "${FAKE_MUSICBRAINZ_CONTAINERS:-}" ;;
  *"name=^groovemap-postgres\$"*) printf '%s' "${FAKE_RUNNING:-}" ;;
  *"name=^groovemap-neo4j\$"*) printf '%s' "${FAKE_RUNNING_NEO4J:-}" ;;
  "ps -a --filter name=^groovemap- "*) printf '%s' "${FAKE_CONTAINERS:-}" ;;
  "volume ls "*) printf '%s' "${FAKE_VOLUMES:-}" ;;
  "volume inspect "*) [[ -n "${FAKE_PG_PROBE:-}" ]] || { echo "Error response from daemon: get $3: no such volume" >&2; exit 1; } ;;
  "run --rm --network none --user 0 --mount "*) printf '%s' "${FAKE_PG_PROBE:-}" ;;
  *" up -d --wait") [[ -z "${FAKE_UP_FAIL:-}" ]] || exit 1 ;;
  "ps --filter health=unhealthy"*) printf '%s' "${FAKE_UNHEALTHY:-}" ;;
  *" config --services") printf 'api\nbrainzgraphinator\nneo4j\n' ;;
  *"catalog-admin-setup --list") printf '%s' "${FAKE_ADMINS:-}" ;;
  *"-f docker-compose.override.yml --profile * config --format json") printf '%s' "${FAKE_RENDER_OVERRIDE:-$empty}" ;;
  *"exec -T postgres sh -c"* | *"run --rm --no-deps -T store-check-postgres sh -c"*) printf '%s' "${FAKE_LATCH:-}"; [[ -n "${FAKE_LATCH:-}" ]] || exit 1 ;;
  *"run --rm --no-deps -T"*"store-check-"*) printf '%s' "${FAKE_STORE_CHECK_OUTPUT:-}"; exit "${FAKE_STORE_CHECK:-0}" ;;
  *"--profile * config --format json") if [[ -n "${FAKE_RENDER_FILE:-}" ]]; then cat "$FAKE_RENDER_FILE"; else printf '%s' "${FAKE_RENDER:-$empty}"; fi ;;
esac
exit 0
"""

# Stands in for scripts/discogs_import_status.py: one exit code for the quick probe, one for --wait.
FAKE_GATE = r"""import os, sys
argv = sys.argv[1:]
with open(os.environ["DEPLOY_LOG"], "a") as log:
    log.write("gate " + " ".join(argv) + "\n")
sys.exit(int(os.environ.get("FAKE_GATE_WAIT" if "--wait" in argv else "FAKE_GATE", "2")))
"""

COPIED = (
    "scripts/deploy.sh",
    "scripts/deploy_helpers.py",
    "scripts/stores.py",
    "scripts/env-init.py",
    "scripts/check-images.py",
    "scripts/create-secrets.sh",
    "scripts/recovery_manifest.py",
    ".env.example",
)
PROD = "-f docker-compose.yml -f docker-compose.prod.yml"


# Runs deploy_helpers.py for a scratch repository with its preflight port probe pinned to "nothing
# listens". The probe reads real host sockets, so a port chosen as free in the test process can be
# taken by the time deploy.sh probes it (another xdist worker, a stray listener); pinning it keeps
# every scratch run independent of the host. The real probe stays covered by test_port_probe_*.
PROBE_PINNED_WRAPPER = """\
import os
import runpy
import sys

if sys.argv[1] == "-c":
    exec(sys.argv[2], {"__name__": "__main__"})
    sys.exit(0)
script = sys.argv[1]
if os.path.basename(script) == "deploy_helpers.py":
    sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
    import deploy_helpers

    deploy_helpers.preflight.__kwdefaults__["in_use"] = lambda _address, _port: False
    sys.argv = sys.argv[1:]
    sys.exit(deploy_helpers.main())
sys.argv = sys.argv[1:]
runpy.run_path(script, run_name="__main__")
"""


class Deploy:
    """A scratch repository with a fake docker and gate; `run` executes scripts/deploy.sh in it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        for relative in COPIED:
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / relative, root / relative)
        # The deploy subprocess uses a fake, local Docker engine. Give its copied helper a
        # fixture-owned /proc-like file, leaving locality, port checks, and disk checks intact.
        fake_meminfo = root / "fake-meminfo"
        # The CLI test's FakeRunner models only Docker's total; it has no fixture for free RAM.
        # Omitting MemAvailable exercises the existing unknown-availability behavior without
        # making a false claim that a low-total fake engine has ample available memory.
        fake_meminfo.write_text("MemTotal: 65536000 kB\n")
        deploy_helpers = root / "scripts" / "deploy_helpers.py"
        helper_source = deploy_helpers.read_text()
        binding = 'MEMINFO = Path("/proc/meminfo")'
        assert helper_source.count(binding) == 1
        helper_source = helper_source.replace(binding, f"MEMINFO = Path({str(fake_meminfo)!r})")
        # These end-to-end runs model a Linux engine whatever host runs the tests (a Mac's engine lives in a VM).
        host_check = 'on_linux = platform.system() == "Linux" if linux is None else linux'
        assert helper_source.count(host_check) == 1
        deploy_helpers.write_text(helper_source.replace(host_check, "on_linux = True"))
        (root / "scripts" / "discogs_import_status.py").write_text(FAKE_GATE)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        (bin_dir / "docker").write_text(FAKE_DOCKER)
        (bin_dir / "docker").chmod(0o755)
        self.log = root / "deploy.log"
        self.env = {key: value for key, value in os.environ.items() if not key.startswith(("COMPOSE_", "DOCKER_"))}
        (root / "probe-pinned.py").write_text(PROBE_PINNED_WRAPPER)
        self.python = f"{sys.executable} {root / 'probe-pinned.py'}"
        self.env |= {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "DEPLOY_LOG": str(self.log),
            "DEPLOY_PYTHON": self.python,
            "FAKE_DOCKER_INFO": json.dumps(docker_info()),
        }

    def run(self, *args: str, **fake: str) -> subprocess.CompletedProcess[str]:
        self.log.write_text("")
        return subprocess.run(
            [_BASH, str(self.root / "scripts" / "deploy.sh"), *args],
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
            env=self.env | fake,
        )

    @property
    def calls(self) -> list[str]:
        return [line for line in self.log.read_text().splitlines() if line.startswith("gate ") or " compose " in f" {line}"]

    @property
    def ups(self) -> list[str]:
        return [line for line in self.calls if line.endswith(" up -d --wait")]

    @property
    def env_values(self) -> dict[str, str]:
        result: dict[str, str] = helpers.read_env(self.root / ".env")
        return result

    def write_env(self, text: str) -> None:
        (self.root / ".env").write_text(text)


@pytest.fixture
def deploy(tmp_path: Path) -> Iterator[Deploy]:
    yield Deploy(tmp_path)


def _compose_calls(calls: Sequence[str]) -> list[str]:
    return [call for call in calls if not call.startswith("docker compose version")]


def test_a_start_that_fails_names_the_unhealthy_container_and_the_way_round(deploy: Deploy) -> None:
    result = deploy.run(FAKE_GATE_WAIT="0", FAKE_UP_FAIL="1", FAKE_UNHEALTHY="brainzgraphinator\n")
    assert result.returncode == 1
    assert "these containers are unhealthy" in result.stderr
    assert "brainzgraphinator" in result.stderr
    assert "--no-deps api neo4j" in result.stderr
    assert "--no-deps api brainzgraphinator" not in result.stderr


def test_a_start_that_fails_without_an_unhealthy_container_adds_nothing(deploy: Deploy) -> None:
    result = deploy.run(FAKE_GATE_WAIT="0", FAKE_UP_FAIL="1")
    assert result.returncode == 1
    assert "unhealthy" not in result.stderr


def test_fresh_host_runs_both_phases_in_order(deploy: Deploy) -> None:
    result = deploy.run(FAKE_GATE_WAIT="0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _compose_calls(deploy.calls) == [
        f"docker compose {PROD} --profile * config --format json",  # the disk check's render
        f"docker compose {PROD} up -d --wait",
        "gate --prod --wait --interval 300",
        f"docker compose {PROD} up -d --wait",
        f"docker compose {PROD} exec -T api catalog-admin-setup --list",
    ]
    values = deploy.env_values
    assert values["CATALOG_API_IMAGE"].startswith("ghcr.io/groovemap-music/catalog-api@sha256:")
    assert tuple(values[key] for key in helpers.SIZING_KEYS) == ("8g", "16g", "48G", "5g")
    assert tuple(values[key] for key in helpers.PG_SIZING_KEYS) == ("6GB", "18GB", "1GB")
    assert values["APP_BASE_URL"].startswith("http://")
    assert values["COMPOSE_PROFILES"] == "musicbrainz"
    assert (deploy.root / "secrets" / "neo4j_password.txt").exists()
    out = result.stdout
    assert out.index("Phase 1 of 2") < out.index("about 22 hours") < out.index("Phase 2 of 2") < out.index("Your GrooveMap")
    assert "catalog-admin-setup --email" in out


def test_the_profile_is_off_while_phase_one_runs(deploy: Deploy) -> None:
    result = deploy.run("--no-wait")
    assert result.returncode == 0, result.stderr
    assert deploy.ups == [f"docker compose {PROD} up -d --wait"]
    assert not any(call.startswith("gate") for call in deploy.calls)
    assert "COMPOSE_PROFILES" not in deploy.env_values
    assert "bash scripts/deploy.sh\n" in result.stdout
    assert f"{deploy.python} scripts/discogs_import_status.py --prod" in result.stdout
    assert "just" not in result.stdout


def test_hints_print_the_just_form_when_started_through_just(deploy: Deploy) -> None:
    result = deploy.run("--no-wait", DEPLOY_INVOKED_AS="just deploy")
    assert result.returncode == 0, result.stderr
    assert "just deploy\n" in result.stdout
    assert "just discogs-import-status --prod" in result.stdout
    assert "bash scripts/deploy.sh" not in result.stdout


def test_help_and_usage_errors_name_the_form_the_user_typed(deploy: Deploy) -> None:
    assert "Usage: bash scripts/deploy.sh [options]" in deploy.run("--help").stdout
    assert "Usage: just deploy [options]" in deploy.run("--help", DEPLOY_INVOKED_AS="just deploy").stdout
    failed = deploy.run("--bogus")
    assert failed.returncode == 2
    assert "Run 'bash scripts/deploy.sh --help'" in failed.stderr


def test_a_python_older_than_3_10_stops_with_a_clear_message(deploy: Deploy) -> None:
    (deploy.root / "bin" / "python3").write_text("#!/bin/sh\nexit 1\n")
    (deploy.root / "bin" / "python3").chmod(0o755)
    result = deploy.run(DEPLOY_PYTHON="python3")
    assert result.returncode == 1
    assert "Python 3.10 or newer is needed" in result.stderr
    assert not any(call.startswith("gate") or "compose" in call for call in deploy.calls)


def test_rerun_during_the_import_resumes_the_wait(deploy: Deploy) -> None:
    deploy.run("--no-wait")
    env_before = (deploy.root / ".env").read_text()
    result = deploy.run(FAKE_RUNNING="abc", FAKE_GATE="3", FAKE_GATE_WAIT="0")
    assert result.returncode == 0, result.stderr
    calls = [call for call in _compose_calls(deploy.calls) if "exec -T postgres" not in call]  # the latch probe
    assert any("exec -T postgres" in call for call in deploy.calls)
    assert calls[1:5] == [
        "gate --prod",
        f"docker compose {PROD} up -d --wait",
        "gate --prod --wait --interval 300",
        f"docker compose {PROD} up -d --wait",
    ]
    assert ".env already exists; keeping it." in result.stdout
    assert helpers.read_env(deploy.root / ".env") == helpers.parse_env(env_before) | {"COMPOSE_PROFILES": "musicbrainz"}


def _reviewed_images(deploy: Deploy) -> dict[str, str]:
    """Every image .env.example lists, as `just env-init` pins it."""
    digests = helpers.load_image_policy().RELEASED_IMAGE_DIGESTS
    template = helpers.parse_env((deploy.root / ".env.example").read_text())
    keys = helpers.template_image_keys((deploy.root / ".env.example").read_text())
    return {key: template[key].replace("REPLACE_WITH_64_HEX_CHARACTERS", digests[key]) for key in keys}


def test_an_env_holding_only_the_port_the_preflight_asked_for_is_completed_by_env_init(deploy: Deploy) -> None:
    # The first-run trap: the preflight's port hint leads to a .env with just that line. Deploy
    # used to keep it as it was, and every Compose call then failed on the missing image pins.
    deploy.write_env("API_HOST_PORT=18004\n")
    result = deploy.run("--no-wait", "--no-admin")
    assert result.returncode == 0, result.stdout + result.stderr
    assert ".env already exists; keeping it." not in result.stdout
    assert ".env has no image digests yet" in result.stdout
    assert "added new keys from .env.example" in result.stdout
    text = (deploy.root / ".env").read_text()
    assert text.startswith("API_HOST_PORT=18004\n")
    values = deploy.env_values
    assert values["API_HOST_PORT"] == "18004"
    assert {key: values.get(key) for key in _reviewed_images(deploy)} == _reviewed_images(deploy)
    assert helpers.unset_images(_reviewed_images(deploy), values, {}) == []
    assert deploy.ups == [f"docker compose {PROD} up -d --wait"]
    # The previous file is kept, as `just env-init` keeps it.
    backups = list(deploy.root.glob(".env.*.bak"))
    assert [backup.read_text() for backup in backups] == ["API_HOST_PORT=18004\n"]


def test_a_copied_template_with_placeholder_digests_is_completed_too(deploy: Deploy) -> None:
    shutil.copy(deploy.root / ".env.example", deploy.root / ".env")
    result = deploy.run("--no-wait", "--no-admin")
    assert result.returncode == 0, result.stdout + result.stderr
    assert ".env has no image digests yet" in result.stdout
    values = deploy.env_values
    assert {key: values.get(key) for key in _reviewed_images(deploy)} == _reviewed_images(deploy)
    assert deploy.ups == [f"docker compose {PROD} up -d --wait"]


def test_an_env_pinning_only_some_images_stops_and_names_env_init(deploy: Deploy) -> None:
    assert deploy.run("--no-wait").returncode == 0
    dropped = next(iter(_reviewed_images(deploy)))
    older = "".join(line for line in (deploy.root / ".env").read_text().splitlines(keepends=True) if not line.startswith(f"{dropped}="))
    deploy.write_env(older)
    result = deploy.run("--no-wait")
    assert result.returncode == 3, result.stdout + result.stderr
    assert "[stop]" in result.stdout
    assert dropped in result.stdout
    assert "just env-init" in result.stdout
    assert "python3 scripts/env-init.py" in result.stdout
    assert (deploy.root / ".env").read_text() == older
    assert _compose_calls(deploy.calls) == []


def test_interrupting_the_wait_exits_130_and_says_how_to_resume(deploy: Deploy) -> None:
    result = deploy.run("--interval", "60", "--no-admin", FAKE_GATE_WAIT="130")
    assert result.returncode == 130
    assert "COMPOSE_PROFILES" not in deploy.env_values
    assert "bash scripts/deploy.sh --no-admin --interval 60" in result.stdout
    assert not any("catalog-admin-setup" in call for call in deploy.calls)


def test_a_failed_wait_is_an_error(deploy: Deploy) -> None:
    assert deploy.run(FAKE_GATE_WAIT="2").returncode == 1
    assert "COMPOSE_PROFILES" not in deploy.env_values


def test_an_enabled_profile_only_reconciles(deploy: Deploy) -> None:
    deploy.run("--no-wait")
    deploy.write_env((deploy.root / ".env").read_text() + "COMPOSE_PROFILES=musicbrainz\n")
    result = deploy.run(FAKE_GATE="3", FAKE_GATE_WAIT="3")
    assert result.returncode == 0, result.stderr
    assert deploy.ups == [f"docker compose {PROD} up -d --wait"]
    assert not any(call.startswith("gate") for call in deploy.calls)
    assert "only brings the stack up to date" in result.stdout


def test_profile_exported_in_the_shell_counts_as_enabled(deploy: Deploy) -> None:
    result = deploy.run(COMPOSE_PROFILES="musicbrainz", FAKE_GATE_WAIT="3")
    assert result.returncode == 0, result.stderr
    assert not any(call.startswith("gate") for call in deploy.calls)


@pytest.mark.parametrize(
    "fake",
    [
        {"FAKE_MUSICBRAINZ_CONTAINERS": "0123456789ab\n"},
        {"FAKE_VOLUMES": "postgres_data\nextractor_musicbrainz_logs\n", "FAKE_RENDER_FILE": "RENDER"},
        {"FAKE_RUNNING": "abc", "FAKE_LATCH": "t\n", "FAKE_GATE": "3"},
        {"FAKE_RUNNING": "abc", "FAKE_GATE": "0"},
    ],
    ids=["musicbrainz-containers", "musicbrainz-only-volume", "musicbrainz-latch-row", "import-already-complete"],
)
def test_an_existing_musicbrainz_path_is_kept_running(deploy: Deploy, fake: dict[str, str], real_render: Path) -> None:
    fake = {key: str(real_render) if value == "RENDER" else value for key, value in fake.items()}
    result = deploy.run(FAKE_GATE_WAIT="3", **fake)
    assert result.returncode == 0, result.stderr
    assert deploy.env_values["COMPOSE_PROFILES"] == "musicbrainz"
    assert deploy.ups == [f"docker compose {PROD} up -d --wait"]
    assert not any("--wait --interval" in call for call in deploy.calls)
    assert not any(call.startswith("gate") and "--wait" in call for call in deploy.calls)
    assert not any(" stop" in call or " down" in call for call in deploy.calls)


# --- which volumes say "MusicBrainz ran here"? -----------------------------------------


@pytest.fixture(scope="module")
def real_render(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """`docker compose config` for the real production stack, every profile, as deploy.sh renders it."""
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("no docker binary to render the Compose files")
    rendered = subprocess.run(
        [
            docker,
            "compose",
            "--env-file",
            "config/validation.env",
            "-f",
            "docker-compose.yml",
            "-f",
            "docker-compose.prod.yml",
            "--profile",
            "*",
            "config",
            "--format",
            "json",
        ],
        cwd=ROOT,
        capture_output=True,
        check=True,
        env={"PATH": str(Path(docker).parent), "HOME": str(Path.home())},
        timeout=60,
    ).stdout
    path = tmp_path_factory.mktemp("render") / "stack.json"
    path.write_bytes(rendered)
    return path


def _mounted_volumes(config: dict[str, Any], keep: Any) -> set[str]:
    return {
        mount["source"]
        for service in config["services"].values()
        if keep(service)
        for mount in service.get("volumes") or []
        if mount.get("type") == "volume"
    }


def _phase_one_volumes(config: dict[str, Any]) -> set[str]:
    """The volumes `up` creates without the musicbrainz profile: those a profile-less service mounts."""
    return _mounted_volumes(config, lambda service: not service.get("profiles"))


def test_musicbrainz_evidence_volumes_are_only_what_no_other_service_mounts(real_render: Path) -> None:
    config = json.loads(real_render.read_text())
    evidence = helpers.musicbrainz_exclusive_volumes(config)
    # No compose volume is MusicBrainz-only any more (/logs is tmpfs); the legacy log volumes of upgraded hosts remain evidence.
    assert evidence == helpers.LEGACY_MUSICBRAINZ_LOG_VOLUMES
    assert not evidence & set(config["volumes"])
    assert not evidence & _mounted_volumes(config, lambda service: "musicbrainz" not in (service.get("profiles") or []))
    # The API mounts musicbrainz_data read-only, so phase 1 creates it.
    assert "musicbrainz_data" in _phase_one_volumes(config)
    assert not evidence & _phase_one_volumes(config)


def test_a_render_that_cannot_tell_is_no_evidence() -> None:
    assert helpers.musicbrainz_exclusive_volumes(None) is None
    assert helpers.musicbrainz_exclusive_volumes({"services": {}}) is None


def test_a_service_in_several_profiles_does_not_make_its_volumes_musicbrainz_only() -> None:
    config = {"services": {"a": {"profiles": ["musicbrainz", "other"], "volumes": [{"type": "volume", "source": "v", "target": "/v"}]}}}
    assert helpers.musicbrainz_exclusive_volumes(config) == helpers.LEGACY_MUSICBRAINZ_LOG_VOLUMES


def test_latch_probe_reads_one_boolean_and_treats_every_failure_as_no_evidence() -> None:
    def runner(stdout: str, code: int = 0) -> Any:
        return lambda argv, **_: subprocess.CompletedProcess(argv, code, stdout, "")

    assert helpers.musicbrainz_latch(["docker", "compose"], runner("t\n"))
    assert not helpers.musicbrainz_latch(["docker", "compose"], runner("f\n"))
    assert not helpers.musicbrainz_latch(["docker", "compose"], runner("t\n", 1))

    def missing(_argv: list[str], **_kwargs: Any) -> Any:
        raise FileNotFoundError

    assert not helpers.musicbrainz_latch(["docker", "compose"], missing)


def test_the_latch_shell_matches_the_gates() -> None:
    spec = importlib.util.spec_from_file_location("discogs_import_status", ROOT / "scripts" / "discogs_import_status.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    assert helpers.PSQL_SHELL == module.PSQL_SHELL


def test_resuming_after_phase_one_keeps_waiting_on_the_gate_until_it_reports_complete(deploy: Deploy, real_render: Path) -> None:
    config = json.loads(real_render.read_text())
    created = "\n".join(sorted(_phase_one_volumes(config))) + "\n"
    fake = {"FAKE_RENDER_FILE": str(real_render)}

    # Phase 1, then stop: the profile stays off.
    first = deploy.run("--no-wait", **fake)
    assert first.returncode == 0, first.stderr
    assert "COMPOSE_PROFILES" not in deploy.env_values

    # The resume during the import: phase 1's own volumes exist (musicbrainz_data included), the gate says 3.
    resumed = {**fake, "FAKE_VOLUMES": created, "FAKE_RUNNING": "abc", "FAKE_GATE": "3"}
    for code in ("3", "2"):
        result = deploy.run(**resumed | {"FAKE_GATE": code, "FAKE_GATE_WAIT": code})
        assert "COMPOSE_PROFILES" not in deploy.env_values, result.stdout
        assert any(call.startswith("gate") and "--wait" in call for call in deploy.calls), deploy.calls
        assert deploy.ups == [f"docker compose {PROD} up -d --wait"]
        assert "MusicBrainz goes next" not in result.stdout
        assert "stays on" not in result.stdout

    # The gate reports complete: now MusicBrainz is enabled.
    done = deploy.run(**resumed | {"FAKE_GATE": "0", "FAKE_GATE_WAIT": "0"})
    assert done.returncode == 0, done.stderr
    assert deploy.env_values["COMPOSE_PROFILES"] == "musicbrainz"
    assert "The Discogs import has already finished" in done.stdout


def test_a_render_that_cannot_tell_does_not_enable_on_a_guess(deploy: Deploy) -> None:
    result = deploy.run(
        FAKE_RENDER='{"services": {}}',
        FAKE_VOLUMES="musicbrainz_data\nextractor_musicbrainz_logs\n",
        FAKE_GATE="3",
        FAKE_GATE_WAIT="2",
        FAKE_RUNNING="abc",
    )
    assert "COMPOSE_PROFILES" not in deploy.env_values, result.stdout
    assert any(call.startswith("gate") for call in deploy.calls)


def test_dev_uses_the_base_stack_without_secrets_or_sizing(deploy: Deploy) -> None:
    result = deploy.run("--dev", FAKE_GATE_WAIT="0")
    assert result.returncode == 0, result.stderr
    assert deploy.ups == ["docker compose -f docker-compose.yml up -d --wait"] * 2
    assert "gate --wait --interval 300" in deploy.calls
    assert not (deploy.root / "secrets").exists()
    assert deploy.env_values["NEO4J_HEAP_SIZE"] == "2G"
    assert not {"NEO4J_MEMORY_LIMIT", "NEO4J_TRANSACTION_MEMORY_MAX", *helpers.PG_SIZING_KEYS} & deploy.env_values.keys()
    assert "user admin, password groovemap" in result.stdout


def test_project_name_reaches_compose_the_gate_and_the_volume_lookup(deploy: Deploy, real_render: Path) -> None:
    result = deploy.run("-p", "lab", "--no-admin", FAKE_GATE_WAIT="0", FAKE_RENDER_FILE=str(real_render))
    assert result.returncode == 0, result.stderr
    assert deploy.ups[0] == f"docker compose --project-name lab {PROD} up -d --wait"
    assert "gate --project-name lab --prod --wait --interval 300" in deploy.calls
    assert "label=com.docker.compose.project=lab" in deploy.log.read_text()


def test_no_admin_skips_the_admin_offer(deploy: Deploy) -> None:
    result = deploy.run("--no-admin", FAKE_GATE_WAIT="0")
    assert result.returncode == 0, result.stderr
    assert not any("catalog-admin-setup" in call for call in deploy.calls)
    assert "catalog-admin-setup" not in result.stdout


def test_admin_email_creates_the_admin_interactively(deploy: Deploy) -> None:
    result = deploy.run("--admin-email", "me@example.com", FAKE_GATE_WAIT="0")
    assert result.returncode == 0, result.stderr
    assert deploy.calls[-1] == f"docker compose {PROD} exec api catalog-admin-setup --email me@example.com"


def test_an_existing_admin_is_not_offered_again(deploy: Deploy) -> None:
    result = deploy.run(FAKE_GATE_WAIT="0", FAKE_ADMINS="admin@example.com\n")
    assert result.returncode == 0, result.stderr
    assert "An admin account already exists" in result.stdout


def test_arm64_deploys_without_a_confirmation(deploy: Deploy) -> None:
    arm = json.dumps(docker_info(Architecture="aarch64"))
    result = deploy.run("--no-wait", FAKE_DOCKER_INFO=arm)
    assert result.returncode == 0
    assert "emulation" not in result.stdout
    assert deploy.ups
    # --yes is still accepted, so an existing invocation keeps working.
    assert deploy.run("--yes", "--no-wait", FAKE_DOCKER_INFO=arm).returncode == 0
    unsupported = json.dumps(docker_info(Architecture="s390x"))
    assert deploy.run(FAKE_DOCKER_INFO=unsupported).returncode == 3


def test_deploy_stops_on_low_memory_unless_forced(deploy: Deploy) -> None:
    small = json.dumps(docker_info(MemTotal=8 * GIB))
    result = deploy.run(FAKE_DOCKER_INFO=small)
    assert result.returncode == 3
    assert "needs at least 16 GB" in result.stdout
    assert not (deploy.root / ".env").exists()
    assert deploy.run("--force", "--no-wait", FAKE_DOCKER_INFO=small).returncode == 0
    assert tuple(deploy.env_values[key] for key in helpers.SIZING_KEYS) == ("1g", "3g", "5G", "1g")


@pytest.mark.parametrize("args", [["--bogus"], ["--interval", "0"], ["--interval", "soon"], ["--admin-email"], ["-p", ""]])
def test_bad_arguments_exit_2_before_doing_anything(deploy: Deploy, args: list[str]) -> None:
    result = deploy.run(*args)
    assert result.returncode == 2
    assert deploy.log.read_text() == ""


def test_help_lists_every_option(deploy: Deploy) -> None:
    result = deploy.run("--help")
    assert result.returncode == 0
    for option in ("--dev", "--no-wait", "--no-admin", "--admin-email", "--project-name", "--interval", "--yes", "--force"):
        assert option in result.stdout
    assert deploy.log.read_text() == ""


OVERRIDE = "-f docker-compose.override.yml"


def test_an_override_file_reaches_every_compose_call_and_the_gate(deploy: Deploy) -> None:
    (deploy.root / "docker-compose.override.yml").write_text("---\nservices: {}\n")
    result = deploy.run(FAKE_GATE_WAIT="0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _compose_calls(deploy.calls) == [
        f"docker compose {PROD} --profile * config --format json",
        f"docker compose {PROD} {OVERRIDE} --profile * config --format json",
        f"docker compose {PROD} {OVERRIDE} --profile * config --format json",  # the disk check's render
        f"docker compose {PROD} {OVERRIDE} up -d --wait",
        f"gate --prod {OVERRIDE} --wait --interval 300",
        f"docker compose {PROD} {OVERRIDE} up -d --wait",
        f"docker compose {PROD} {OVERRIDE} exec -T api catalog-admin-setup --list",
    ]
    assert "changes only host-specific settings" in result.stdout


def test_no_wait_with_an_override_names_it_in_the_status_command(deploy: Deploy) -> None:
    (deploy.root / "docker-compose.override.yml").write_text("---\nservices: {}\n")
    result = deploy.run("--no-wait", "-p", "lab", "--dev", DEPLOY_INVOKED_AS="just deploy")
    assert result.returncode == 0, result.stderr
    assert "just discogs-import-status -p lab -f docker-compose.override.yml\n" in result.stdout
    assert deploy.ups == [f"docker compose --project-name lab -f docker-compose.yml {OVERRIDE} up -d --wait"]


def test_an_override_that_bypasses_the_rules_stops_before_anything_starts(deploy: Deploy) -> None:
    (deploy.root / "docker-compose.override.yml").write_text("---\nservices: {}\n")
    before = json.dumps(_render())
    after = json.dumps(_render(**{"extractor-musicbrainz": {"profiles": []}}))
    result = deploy.run(FAKE_GATE_WAIT="0", FAKE_RENDER=before, FAKE_RENDER_OVERRIDE=after)
    assert result.returncode == 3
    assert "changes profiles on extractor-musicbrainz" in result.stdout
    assert deploy.ups == []
    assert not any(call.startswith("gate") for call in deploy.calls)


def _real_override_render(tmp_path: Path, override: str, files: dict[str, str] | None = None) -> dict[str, Any]:
    """`docker compose config` for the production stack with `override` (and any files it names) merged last."""
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("no docker binary to render the Compose files")
    for name, text in (files or {}).items():
        (tmp_path / name).write_text(text)
    (tmp_path / "override.yml").write_text(override)
    out = subprocess.run(
        [docker, "compose", "--env-file", "config/validation.env", "-f", "docker-compose.yml", "-f", "docker-compose.prod.yml",
         "-f", str(tmp_path / "override.yml"), "--profile", "*", "config", "--format", "json"],
        cwd=ROOT, capture_output=True, check=True, timeout=60, env={"PATH": str(Path(docker).parent), "HOME": str(Path.home())},
    ).stdout  # fmt: skip
    rendered: dict[str, Any] = json.loads(out)
    return rendered


def _stores(service: dict[str, Any]) -> dict[str, Any]:
    return {"environment": {"POSTGRES_HOST": "postgres", "VALKEY_PORT": "6379"}, **service}


def test_the_dedicated_stores_are_accepted() -> None:
    before = _render(explore=_stores({}))
    assert [finding.level for finding in helpers.check_override(before, json.loads(json.dumps(before)))] == ["ok"]


@pytest.mark.parametrize(
    "variable",
    [
        "POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_DATABASE", "POSTGRES_USERNAME", "VALKEY_HOST", "VALKEY_PORT",
        "POSTGRES_HOST_FILE", "POSTGRES_PORT_FILE", "POSTGRES_DATABASE_FILE", "POSTGRES_USERNAME_FILE", "VALKEY_HOST_FILE", "VALKEY_PORT_FILE",
        "EMBEDDING_PIPELINE_POSTGRES_USERNAME_FILE",
    ],
)  # fmt: skip
@pytest.mark.parametrize("service", ["explore", "postgres"])
def test_override_may_not_point_a_service_at_an_external_store(service: str, variable: str) -> None:
    before = _render(**{service: _stores({})})
    after = _render(**{service: {"environment": {"POSTGRES_HOST": "postgres", "VALKEY_PORT": "6379", variable: "db.lan"}}})
    findings = helpers.check_override(before, after)
    stops = [finding for finding in findings if finding.level == "stop"]
    assert len(stops) == 1, findings
    assert f"changes {variable} on {service}" in stops[0].message
    assert "only through the supported external-stores mode" in stops[0].hint
    assert "never through the override" in stops[0].hint
    assert "docs/homelab.md, Existing PostgreSQL and Valkey" in stops[0].hint
    assert "gm-deployment" not in stops[0].hint


def test_override_may_still_change_the_published_store_ports_and_other_variables() -> None:
    before = _render(explore=_stores({}))
    after = _render(
        explore=_stores({"environment": {"POSTGRES_HOST": "postgres", "VALKEY_PORT": "6379", "POSTGRES_HOST_PORT": "5444", "LOG_LEVEL": "debug"}})
    )
    assert [finding.level for finding in helpers.check_override(before, after)] == ["ok"]


def test_override_may_not_swap_the_source_of_a_store_credential_secret() -> None:
    plain = {"secrets": [{"source": "postgres_password", "target": "/run/secrets/postgres_password"}]}
    swapped = {"secrets": [{"source": "other_password", "target": "/run/secrets/postgres_password"}]}
    findings = helpers.check_override(_render(explore=plain), _render(explore=swapped))
    assert [finding.level for finding in findings] == ["stop"]
    assert "changes the /run/secrets/postgres_password secret on explore" in findings[0].message
    before = {**_render(), "secrets": {"valkey_password": {"file": "/a/valkey_password.txt"}}}
    after = {**_render(), "secrets": {"valkey_password": {"file": "/elsewhere.txt"}}}
    findings = helpers.check_override(before, after)
    assert [finding.level for finding in findings] == ["stop"]
    assert "changes the valkey_password secret" in findings[0].message


def test_the_env_file_route_is_refused(tmp_path: Path, real_render: Path) -> None:
    before = json.loads(real_render.read_text())
    after = _real_override_render(
        tmp_path, f"services:\n  api:\n    env_file: {tmp_path / 'stores.env'}\n", {"stores.env": "POSTGRES_PORT=6000\nVALKEY_PORT=7000\n"}
    )
    api = after["services"]["api"]
    assert "env_file" not in api and api["environment"]["POSTGRES_PORT"] == "6000"  # Compose inlines env_file into environment
    stops = [finding for finding in helpers.check_override(before, after) if finding.level == "stop"]
    assert any("changes POSTGRES_PORT on api" in finding.message for finding in stops), stops


def test_a_real_secret_source_swap_is_refused(tmp_path: Path, real_render: Path) -> None:
    before = json.loads(real_render.read_text())
    after = _real_override_render(tmp_path, f"secrets:\n  postgres_password:\n    file: {tmp_path / 'other.txt'}\n", {"other.txt": "x"})
    stops = [finding for finding in helpers.check_override(before, after) if finding.level == "stop"]
    assert any("changes the postgres_password secret" in finding.message for finding in stops), stops


def test_an_external_store_override_stops_a_resumed_first_load_before_any_start(deploy: Deploy, real_render: Path) -> None:
    config = json.loads(real_render.read_text())
    after = json.loads(real_render.read_text())
    after["services"]["api"]["environment"]["POSTGRES_HOST"] = "db.lan"
    (deploy.root / "docker-compose.override.yml").write_text("---\nservices: {}\n")
    created = "\n".join(sorted(_phase_one_volumes(config))) + "\n"
    # Phase 1 is done and the gate is still waiting on the import.
    result = deploy.run(
        FAKE_RENDER_FILE=str(real_render), FAKE_RENDER_OVERRIDE=json.dumps(after), FAKE_VOLUMES=created, FAKE_RUNNING="abc", FAKE_GATE="3", FAKE_GATE_WAIT="3"
    )  # fmt: skip
    assert result.returncode == 3, result.stdout + result.stderr
    assert "changes POSTGRES_HOST on api" in result.stdout
    assert "docs/homelab.md, Existing PostgreSQL and Valkey" in result.stdout
    assert "gm-deployment-" not in result.stdout
    assert deploy.ups == []
    assert not any(call.startswith("gate") for call in deploy.calls)
    assert "COMPOSE_PROFILES" not in deploy.env_values


def test_an_unreadable_override_stops_before_anything_starts(deploy: Deploy) -> None:
    (deploy.root / "docker-compose.override.yml").write_text("---\nservices: {}\n")
    result = deploy.run(FAKE_GATE_WAIT="0", FAKE_RENDER_OVERRIDE="not json")
    assert result.returncode == 1
    assert deploy.ups == []


def test_recipe_runs_the_script_and_check_never_does() -> None:
    justfile = (ROOT / "Justfile").read_text()
    assert 'deploy *args:\n    DEPLOY_INVOKED_AS="just deploy" bash scripts/deploy.sh "$@"' in justfile
    check_line = next(line for line in justfile.splitlines() if line.startswith("check:"))
    assert "deploy" not in check_line
    for workflow in (ROOT / ".github/workflows").glob("*.yml"):
        assert "deploy.sh" not in workflow.read_text()
        assert "just deploy" not in workflow.read_text()


# --- .env file mode on every write path -------------------------------------------------


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


@pytest.mark.usefixtures("permissive_umask")
def test_write_env_text_makes_a_new_file_private_and_keeps_an_existing_mode(tmp_path: Path) -> None:
    fresh = tmp_path / ".env"
    helpers.write_env_text(fresh, "A=1\n")
    assert _mode(fresh) == helpers.ENV_MODE == 0o600

    existing = tmp_path / "other.env"
    existing.write_text("A=1\n")
    existing.chmod(0o640)
    helpers.write_env_text(existing, "A=2\n")
    assert _mode(existing) == 0o640
    assert existing.read_text() == "A=2\n"
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.usefixtures("permissive_umask")
def test_configure_and_enable_profile_keep_the_env_private(scratch_env: Path) -> None:
    scratch_env.write_text("COMPOSE_PROJECT_NAME=lab\n")
    scratch_env.chmod(0o600)
    helpers.configure(scratch_env, ROOT / ".env.example", 32 * GIB, "lab", {})
    assert _mode(scratch_env) == 0o600
    assert helpers.main(["enable-profile"], environ={}) == 0
    assert _mode(scratch_env) == 0o600
    assert helpers.parse_env(scratch_env.read_text())["COMPOSE_PROFILES"] == "musicbrainz"


def test_import_duration_is_one_answer_everywhere() -> None:
    """The measured Discogs import time (docs/homelab.md) is the only figure stated anywhere."""
    sources = ["README.md", "docs/homelab.md", "docs/quick-start.md", "scripts/deploy.sh", "docs/architecture.md"]
    for rel in sources:
        text = " ".join((ROOT / rel).read_text(encoding="utf-8").split())
        assert "about 22 hours" in text, rel
        assert "about two days" not in text, rel
        assert "~40 hours" not in text or rel == "docs/architecture.md", rel
        assert "hours to about two days" not in text, rel
    homelab = " ".join((ROOT / "docs/homelab.md").read_text(encoding="utf-8").split())
    assert "Discogs took about 22 hours and MusicBrainz about 10 hours" in homelab
