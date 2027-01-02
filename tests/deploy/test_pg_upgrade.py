"""The PostgreSQL 18 to 19 upgrade (`just pg-upgrade`, scripts/pg_upgrade.py, docs/postgres-upgrade.md).

The recipe starts containers, so `just check` never runs it; `just smoke-pg-upgrade` rehearses it on
a disposable stack. What is checkable without a Docker engine is pinned here:

- only the two reviewed images, by digest, and no image build, push or tag anywhere in the path;
- the Compose wiring: POSTGRES_DATA_VOLUME picks postgres_data (default) or postgres19_data, and
  nothing else renders;
- every refusal the acceptance names (consumers or postgres running, no or stale backup record, not
  enough disk, PG_VERSION not 18, a target that is not empty), each before anything is changed;
- the order of a run: snapshot, initdb, pg_upgrade --check before --copy, verification, schema-init;
- a verification mismatch failing the run without touching either volume;
- cutover and rollback writing exactly the two .env values, and refusing what Compose would override.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest


ROOT = Path(__file__).resolve().parents[2]
DOCKER = shutil.which("docker")


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


upgrade = _load("groovemap_pg_upgrade", ROOT / "scripts" / "pg_upgrade.py")
rehearsal = _load("groovemap_rehearse_pg_upgrade", ROOT / "scripts" / "rehearse_pg_upgrade.py")
images = _load("groovemap_check_images_for_pg_upgrade", ROOT / "scripts" / "check-images.py")

NOW = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)
PROJECT = "groovemap"
SOURCE = f"{PROJECT}_postgres_data"
TARGET = f"{PROJECT}_postgres19_data"
RECORD = """tool: pg_dumpall (PostgreSQL 19.0 client)
timestamp: 2026-12-01T02:30:00Z
size: 41 GB
checksum: sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08
location: nas:/backups/groovemap/2026-12-01.sql.gz
"""
CATALOG = ["schema public", "relation public.artists kind=r acl=", "index public.artists CREATE UNIQUE INDEX artists_pkey ..."]
ROWS = ["musicbrainz.artists 50", "public.artists 100", "public.releases 100"]
EXTENSIONS_18 = ["pg_stat_statements 1.12 1.12", "pg_trgm 1.6 1.6", "vector 0.8.7 0.8.7"]
EXTENSIONS_19 = ["pg_stat_statements 1.13 1.13", "pg_trgm 1.6 1.6", "vector 0.8.7 0.8.7"]


# --- images and wiring ------------------------------------------------------------------------


def test_only_the_two_reviewed_images_by_digest() -> None:
    assert upgrade.PG18.reference.endswith("@sha256:7887f0365c4c36f007bd9238e69051483ed1617fc93f1e2b672b2cccdb10ae10")
    assert upgrade.PG19.reference.endswith("@sha256:58daa94571f78c5a787a5bf5be7f1e54f50b64637265ddfa5ee887d2236ab5d4")
    for image in (upgrade.PG18, upgrade.PG19):
        assert image.reference.startswith("ghcr.io/groovemap-music/postgres@sha256:")
    # v19.0.3 is the upgrade's pin; v18.6.1, the upgrade's source and rollback, stays in the release records.
    maintenance = (ROOT / "docs" / "release-records.md").read_text()
    assert upgrade.PG18.reference.split("@")[1] in maintenance
    # The upgrade runs the last image that ships pgvector 0.8.7, the version the PostgreSQL 18 cluster holds, because
    # the rehearsal and the extension check are proven with that pair. The reviewed POSTGRES_IMAGE moves on (v19.0.5
    # ships pgvector 1.0.0): same PostgreSQL release, never older, and the pgvector step follows the cutover.
    reviewed = tuple(int(n) for n in images.RELEASED_IMAGE_VERSIONS["POSTGRES_IMAGE"].split("."))
    upgrade_image = tuple(int(n) for n in upgrade.PG19.version.removeprefix("v").split("."))
    assert reviewed[:2] == upgrade_image[:2] == (19, 0)
    assert reviewed >= upgrade_image
    assert (upgrade.PG19.reference.split(":")[-1] in maintenance) or reviewed == upgrade_image


@pytest.mark.parametrize("path", ["scripts/pg_upgrade.py", "scripts/rehearse_pg_upgrade.py"])
def test_no_image_is_built_pushed_or_tagged(path: str) -> None:
    text = (ROOT / path).read_text()
    for verb in ("build", "push", "tag", "commit", "buildx"):
        assert not re.search(rf'"{verb}"', text), f"{path} runs docker {verb}"
    assert "Dockerfile" not in text and not re.search(r"^FROM \S+(?: AS \w+)?$", text, re.MULTILINE)


def test_old_binaries_reach_the_new_image_through_a_volume() -> None:
    text = (ROOT / "scripts" / "pg_upgrade.py").read_text()
    assert 'f"cp -a /usr/local/. {OLD_BIN}/"' in text
    args = upgrade.pg_upgrade_args(plan_fixture(), check=False)
    assert args[args.index("--entrypoint") + 1] == "pg_upgrade"
    assert upgrade.PG19.reference in args and upgrade.PG18.reference not in args
    assert "--copy" in args and "--check" not in args and "--link" not in args and "--swap" not in args
    assert f"--old-bindir={upgrade.OLD_BIN}/bin" in args and "--network" in args and args[args.index("--network") + 1] == "none"
    assert "--check" in upgrade.pg_upgrade_args(plan_fixture(), check=True)


def compose_render(volume: str | None) -> subprocess.CompletedProcess[str]:
    if DOCKER is None:
        pytest.skip("docker is not installed")
    environment = {key: value for key, value in os.environ.items() if not key.startswith(("COMPOSE_", "POSTGRES_"))}
    if volume is not None:
        environment["POSTGRES_DATA_VOLUME"] = volume
    command = [
        DOCKER,
        "compose",
        "-p",
        PROJECT,
        "--env-file",
        "config/validation.env",
        "-f",
        "docker-compose.yml",
        "--profile",
        "*",
        "config",
        "--format",
        "json",
    ]
    return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60, env=environment, check=False)


@pytest.mark.parametrize(
    ("volume", "key"), [(None, "postgres_data"), ("", "postgres_data"), ("postgres_data", "postgres_data"), ("postgres19_data", "postgres19_data")]
)
def test_postgres_data_volume_selects_the_mounted_volume(volume: str | None, key: str) -> None:
    result = compose_render(volume)
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    assert upgrade.mounted_key(config) == key
    assert config["volumes"][key]["name"] == f"{PROJECT}_{key}"
    # Compose creates only mounted volumes: the other key is not in the render.
    assert set(upgrade.VOLUME_KEYS) & set(config["volumes"]) == {key}


def test_an_unknown_postgres_data_volume_does_not_render() -> None:
    result = compose_render("postgres_data_typo")
    assert result.returncode != 0
    assert "postgres_data_typo" in result.stderr


def test_consumers_from_the_real_render() -> None:
    result = compose_render(None)
    assert result.returncode == 0, result.stderr
    found = upgrade.consumers(json.loads(result.stdout))
    assert {"postgres", "postgres-exporter", "schema-init", "api", "tableinator", "brainztableinator"} <= set(found)
    assert not {"neo4j", "rabbitmq", "valkey"} & set(found)


def test_justfile_recipes_are_operator_run_and_outside_check() -> None:
    justfile = (ROOT / "Justfile").read_text()
    assert 'pg-upgrade *args:\n    {{operator_python}} scripts/pg_upgrade.py "$@"' in justfile
    assert 'smoke-pg-upgrade *args: _require-uv\n    uv run python scripts/rehearse_pg_upgrade.py "$@"' in justfile
    check = re.search(r"^check:(.*)$", justfile, re.MULTILINE)
    assert check is not None and "pg-upgrade" not in check.group(1)
    for workflow in (ROOT / ".github" / "workflows").glob("*.yml"):
        assert "pg-upgrade" not in workflow.read_text() and "pg_upgrade" not in workflow.read_text(), workflow.name


def test_runbook_covers_rollback_fallback_and_timings() -> None:
    runbook = (ROOT / "docs" / "postgres-upgrade.md").read_text()
    for needed in (
        "## Rollback",
        "lost",
        "When the PostgreSQL 18 volume may be deleted",
        "## Fallback: dump and restore",
        "pg_dumpall",
        "## Downtime and disk",
        "Extrapolation",
        "just smoke-pg-upgrade",
        "not wired into CI",
        "just pg-upgrade run --backup-record",
        "just pg-upgrade cutover",
        "just pg-upgrade rollback",
    ):
        assert needed in runbook, needed
    assert "postgres-upgrade.md" in (ROOT / "docs" / "maintenance.md").read_text()
    assert "postgres-upgrade.md" in (ROOT / "docs" / "README.md").read_text()
    assert "POSTGRES_DATA_VOLUME" in (ROOT / "docs" / "configuration.md").read_text()


def test_storage_override_keeps_the_new_volume_separate() -> None:
    override = (ROOT / "skills" / "groovemap-homelab" / "assets" / "override-storage.yml").read_text()
    assert "# postgres19_data:" in override and "/mnt/tank/groovemap/postgres19" in override
    assert "postgres19_data" in (ROOT / "skills" / "groovemap-homelab" / "references" / "storage.md").read_text()


# --- pure decisions ---------------------------------------------------------------------------


def test_backup_record_parses_the_five_fields() -> None:
    record, problems = upgrade.parse_backup_record(RECORD)
    assert problems == [] and record is not None
    assert record.taken_at == datetime(2026, 12, 1, 2, 30, tzinfo=UTC)
    assert set(record.fields) == set(upgrade.BACKUP_FIELDS)


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (RECORD.replace("tool: pg_dumpall (PostgreSQL 19.0 client)\n", ""), "has no tool"),
        (RECORD.replace("location: nas:/backups/groovemap/2026-12-01.sql.gz", "location:"), "has no location"),
        (RECORD.replace("2026-12-01T02:30:00Z", "yesterday"), "not an ISO 8601 time"),
        (RECORD.replace("2026-12-01T02:30:00Z", "2026-12-01T02:30:00"), "not an ISO 8601 time"),
        (RECORD.replace("sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08", "TBD"), "not a hex digest"),
        ("", "has no timestamp"),
    ],
)
def test_backup_record_refuses_an_incomplete_record(text: str, problem: str) -> None:
    record, problems = upgrade.parse_backup_record(text)
    assert record is None
    assert any(problem in line for line in problems), problems


def test_timestamps_from_docker_and_operators() -> None:
    assert upgrade.parse_timestamp("2026-11-30T21:23:54.123456789Z") == datetime(2026, 11, 30, 21, 23, 54, 123456, tzinfo=UTC)
    assert upgrade.parse_timestamp("2026-12-01 04:30:00+0100") == datetime(2026, 12, 1, 3, 30, tzinfo=UTC)
    assert upgrade.parse_timestamp("0001-01-01T00:00:00Z") is not None
    assert upgrade.parse_timestamp("2026-12-01") is None


def test_backup_must_follow_the_last_writer_stop_and_not_be_in_the_future() -> None:
    record, _ = upgrade.parse_backup_record(RECORD)
    assert record is not None
    assert upgrade.backup_problems(record, NOW - timedelta(hours=1), NOW) == []
    assert upgrade.backup_problems(record, None, NOW) == []
    stale = upgrade.backup_problems(record, record.taken_at + timedelta(seconds=1), NOW)
    assert len(stale) == 1 and "older than the last stop" in stale[0]
    future = upgrade.backup_problems(record, None, record.taken_at - timedelta(hours=1))
    assert len(future) == 1 and "in the future" in future[0]


def test_disk_margin() -> None:
    assert upgrade.required_bytes(252 * upgrade.GIB) == int(252 * upgrade.GIB * 1.1)
    assert upgrade.required_bytes(upgrade.GIB) == 3 * upgrade.GIB


def test_install_user_from_the_environment_or_the_secret(tmp_path: Path) -> None:
    assert upgrade.install_user({"services": {"postgres": {"environment": {"POSTGRES_USER": "groovemap"}}}}) == "groovemap"
    secret = tmp_path / "postgres_username.txt"
    secret.write_text("gm_owner\n")
    prod = {
        "services": {"postgres": {"environment": {"POSTGRES_USER_FILE": "/run/secrets/postgres_username"}}},
        "secrets": {"postgres_username": {"file": str(secret)}},
    }
    assert upgrade.install_user(prod) == "gm_owner"
    secret.write_text("")
    with pytest.raises(upgrade.Refused, match="missing or empty"):
        upgrade.install_user(prod)


@pytest.mark.parametrize(
    ("template", "checksums", "expected"),
    [
        ("UTF8 c en_US.UTF-8 en_US.UTF-8 -", True, ["--locale-provider=libc", "--data-checksums", "--lc-collate=en_US.UTF-8"]),
        ("UTF8 c en_US.UTF-8 en_US.UTF-8 -", False, ["--no-data-checksums"]),
        ("UTF8 i en_US.UTF-8 en_US.UTF-8 und-x-icu", True, ["--locale-provider=icu", "--icu-locale=und-x-icu"]),
        ("UTF8 b C C C.UTF-8", True, ["--locale-provider=builtin", "--builtin-locale=C.UTF-8"]),
    ],
)
def test_initdb_matches_the_18_cluster(template: str, checksums: bool, expected: list[str]) -> None:
    args = upgrade.initdb_args(template, checksums, "groovemap")
    assert "--username=groovemap" in args and "--encoding=UTF8" in args
    for arg in expected:
        assert arg in args


def test_initdb_refuses_an_unreadable_template() -> None:
    with pytest.raises(upgrade.StepFailed):
        upgrade.initdb_args("UTF8 x", True, "groovemap")


def test_compare_lines_reports_both_sides_and_truncates() -> None:
    assert upgrade.compare_lines("rows", ROWS, ROWS) == []
    findings = upgrade.compare_lines("rows", ROWS, [*ROWS[:2], "public.releases 99"])
    assert findings == ["rows: only on 18: public.releases 100", "rows: only on 19: public.releases 99"]
    many = upgrade.compare_lines("catalog", [f"a{n}" for n in range(30)], [], limit=5)
    assert len(many) == 6 and many[-1] == "catalog: 25 more differences"


def test_catalog_comparison_ignores_how_a_major_prints_an_expression() -> None:
    on_18 = "constraint public.extraction_history extraction_history_source_check CHECK (((source)::text = ANY ((ARRAY['discogs'::character varying, 'musicbrainz'::character varying])::text[])))"
    on_19 = "constraint public.extraction_history extraction_history_source_check CHECK (((source)::text = ANY (ARRAY[('discogs'::character varying)::text, ('musicbrainz'::character varying)::text])))"
    assert upgrade.compare_catalogs([on_18, "schema public"], [on_19, "schema public"]) == []
    assert (
        upgrade.catalog_key("column public.t c timestamp with time zone notnull=true default=now()")
        == "columnpublic.tctimestampwithtimezonenotnull=truedefault=now"
    )
    # A different value, a missing object or a renamed one is still a difference.
    assert upgrade.compare_catalogs([on_18], [on_19.replace("'musicbrainz'", "'other'")])
    assert upgrade.compare_catalogs([on_18, "schema musicbrainz"], [on_19])
    assert upgrade.compare_catalogs(["relation public.a kind=r acl="], ["relation public.b kind=r acl="])


def test_extension_findings() -> None:
    versions, findings = upgrade.extension_findings(EXTENSIONS_19, ["pg_stat_statements", "pg_trgm", "vector"])
    assert findings == [] and versions == {"pg_stat_statements": "1.13", "pg_trgm": "1.6", "vector": "0.8.7"}
    _, stale = upgrade.extension_findings(["pg_stat_statements 1.12 1.13", "vector 0.8.7 0.8.7"], ["pg_stat_statements", "vector", "pg_trgm"])
    assert "extension pg_stat_statements is at 1.12, but the v19.0.3 image ships 1.13" in stale
    assert "extension pg_trgm was installed on 18 and is missing on 19" in stale
    _, missing = upgrade.extension_findings(["pg_trgm 1.6 1.6"], ["pg_trgm", "vector", "pg_stat_statements"])
    assert "extension vector was installed on 18 and is missing on 19" in missing
    assert "extension pg_stat_statements was installed on 18 and is missing on 19" in missing


def test_set_env_replaces_in_place_and_appends_once() -> None:
    text = "# header\nPOSTGRES_IMAGE=old\nOTHER=1\n"
    out = upgrade.set_env(text, {"POSTGRES_IMAGE": "new", "POSTGRES_DATA_VOLUME": "postgres19_data"})
    assert out == f"# header\nPOSTGRES_IMAGE=new\nOTHER=1\n\n{upgrade.ENV_COMMENT}\nPOSTGRES_DATA_VOLUME=postgres19_data\n"
    assert upgrade.set_env(out, {"POSTGRES_DATA_VOLUME": "postgres_data"}).count("POSTGRES_DATA_VOLUME=") == 1


def test_catalog_sql_leaves_out_extension_members_and_counts_every_table_once() -> None:
    assert upgrade.CATALOG_SQL.count("e.deptype = 'e'") == 4
    assert "FROM ONLY %I.%I" in upgrade.ROW_COUNTS_SQL
    assert "bt_index_parent_check(c.oid, true)" in upgrade.amcheck_sql(created=True)
    assert "DROP EXTENSION amcheck" in upgrade.amcheck_sql(created=True)
    assert "DROP EXTENSION" not in upgrade.amcheck_sql(created=False)


# --- a run against a fake Docker --------------------------------------------------------------


def plan_fixture() -> Any:
    return upgrade.Plan(PROJECT, SOURCE, TARGET, {"name": TARGET}, "groovemap", "groovemap", ["api", "postgres", "postgres-exporter", "schema-init"])


def rendered(volume: str) -> dict[str, Any]:
    return {
        "name": PROJECT,
        "services": {
            "postgres": {
                "environment": {"POSTGRES_USER": "groovemap", "POSTGRES_DB": "groovemap"},
                "volumes": [{"type": "volume", "source": volume, "target": upgrade.MOUNT}],
            },
            "postgres-exporter": {"environment": {"DATA_SOURCE_URI": "postgres:5432/groovemap"}},
            "api": {"depends_on": {"postgres": {}}, "environment": {"POSTGRES_HOST": "postgres"}},
            "schema-init": {"depends_on": {"postgres": {}}},
            "neo4j": {},
        },
        "volumes": {volume: {"name": f"{PROJECT}_{volume}"}},
    }


@dataclass
class FakeDocker:
    """Answers the docker commands pg_upgrade.py issues, from a small model of the engine."""

    volumes: dict[str, list[str]] = field(default_factory=lambda: {SOURCE: ["pgdata"]})
    pg_version: str = "18"
    postmaster: bool = False
    source_kib: int = 4 * 1024 * 1024
    free_kib: int = 100 * 1024 * 1024
    running: list[str] = field(default_factory=list)
    holders: list[str] = field(default_factory=list)
    stopped_at: str = "2026-12-01T02:00:00.5Z"
    rows_19: list[str] = field(default_factory=lambda: list(ROWS))
    calls: list[list[str]] = field(default_factory=list)
    envs: list[dict[str, str] | None] = field(default_factory=list)

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        self.envs.append(kwargs.get("env"))
        out, code = self.answer(argv[1:], kwargs.get("input") or "", kwargs.get("env") or {})
        return subprocess.CompletedProcess(argv, code, out, "" if code == 0 else "fake failure")

    def answer(self, args: list[str], stdin: str, env: dict[str, str]) -> tuple[str, int]:
        joined = " ".join(args)
        if args[:1] == ["compose"]:
            if "config" in args:
                return json.dumps(rendered(env.get("POSTGRES_DATA_VOLUME", "postgres_data"))), 0
            return "", 0
        if args[:2] == ["volume", "inspect"]:
            return "", 0 if args[2] in self.volumes else 1
        if args[:2] == ["volume", "create"]:
            self.volumes[args[-1]] = []
            return args[-1], 0
        if args[:2] == ["volume", "rm"]:
            self.volumes.pop(args[-1], None)
            return "", 0
        if args[:1] == ["ps"]:
            if "--all" in args and "{{.ID}}" in joined:
                return "abc\tschema-init\ndef\tpostgres\n", 0
            if any(arg.startswith("volume=") for arg in args):
                return "".join(f"{name}\n" for name in self.holders), 0
            if any(arg.startswith(f"label={upgrade.PROJECT_LABEL}=") for arg in args):
                return "".join(f"{name}\n" for name in self.running), 0
            return "", 0
        if args[:1] == ["inspect"]:
            return (f"{self.stopped_at}\n" if "FinishedAt" in joined else "true\n"), 0
        if args[:1] == ["exec"]:
            return self.exec(args, stdin)
        if args[:1] == ["run"]:
            return self.container(args)
        return "", 0

    def container(self, args: list[str]) -> tuple[str, int]:
        joined = " ".join(args)
        if "--detach" in args:
            return "container-id", 0
        if "pg_upgrade" in args:
            if "--check" not in args:
                self.volumes[TARGET] = ["pgdata", "update_extensions.sql"]
            return "", 0
        script = args[-1]
        if "PG_VERSION" in script and "du -sk" in script:
            return f"{self.pg_version}\n{'running' if self.postmaster else 'stopped'}\n{self.source_kib}\n", 0
        if "ls -A /new" in script:
            target = next(arg.split(":")[0] for arg in args if arg.endswith(":/new:ro"))
            return "".join(f"{entry}\n" for entry in self.volumes.get(target, [])), 0
        if "df -Pk" in script:
            return f"/dev/vda1 999 1 {self.free_kib} 1% /new\n", 0
        if "pg_controldata" in script:
            return "1\n", 0
        if "cat /data/pgdata/PG_VERSION" in script:
            volume = next(arg.split(":")[0] for arg in args if arg.endswith(":/data:ro"))
            return ("19\n" if volume == TARGET else "18\n"), 0
        if "initdb" in script:
            self.volumes[TARGET] = ["pgdata"]
        if "find /new -mindepth 1 -delete" in script:
            self.volumes[TARGET] = []
        del joined
        return "", 0

    def exec(self, args: list[str], stdin: str) -> tuple[str, int]:
        name = args[1] if args[1] != "-i" else args[2]
        on_19 = name.endswith("-verify")
        if "pg_isready" in args or "test" in args or "vacuumdb" in args or "-f" in args:
            return "", 0
        if "SHOW server_version" in stdin:
            return ("19.0\n" if on_19 else "18.6\n"), 0
        if "oid = 10" in stdin:
            return "groovemap\n", 0
        if "template0" in stdin:
            return "UTF8 c en_US.UTF-8 en_US.UTF-8 -\n", 0
        if stdin == upgrade.CATALOG_SQL:
            return "\n".join(CATALOG) + "\n", 0
        if stdin == upgrade.ROW_COUNTS_SQL:
            return "\n".join(self.rows_19 if on_19 else ROWS) + "\n", 0
        if stdin == upgrade.EXTENSIONS_SQL:
            return "\n".join(EXTENSIONS_19 if on_19 else EXTENSIONS_18) + "\n", 0
        if "bt_index_parent_check" in stdin:
            return "42\n", 0
        return "", 0

    def ran(self, needle: str) -> list[int]:
        return [index for index, call in enumerate(self.calls) if needle in " ".join(call)]


@pytest.fixture
def record_file(tmp_path: Path) -> Path:
    path = tmp_path / "backup.txt"
    path.write_text(RECORD)
    return path


def run_recipe(fake: FakeDocker, record: Path, tmp_path: Path, *extra: str, environ: dict[str, str] | None = None) -> int:
    env_file = tmp_path / ".env"
    if not env_file.exists():
        env_file.write_text("POSTGRES_IMAGE=x\n")
    return int(
        upgrade.main(
            ["run", "--dev", "--env-file", str(env_file), "--backup-record", str(record), "--report", str(tmp_path / "report.json"), *extra],
            runner=fake,
            environ=environ or {},
            now=NOW,
        )
    )


def changed_anything(fake: FakeDocker) -> bool:
    return bool(fake.ran("volume create") or fake.ran("pg_upgrade") or fake.ran("initdb"))


def test_a_run_goes_in_order_and_keeps_the_18_volume(record_file: Path, tmp_path: Path) -> None:
    fake = FakeDocker()
    assert run_recipe(fake, record_file, tmp_path) == upgrade.DONE
    order = [
        fake.ran("-pg-upgrade-source")[0],
        fake.ran("initdb")[0],
        fake.ran("--check")[0],
        next(i for i in fake.ran("pg_upgrade") if "--check" not in fake.calls[i]),
        fake.ran("-pg-upgrade-verify")[0],
        fake.ran("run --rm schema-init")[0],
        fake.ran("stop postgres")[0],
    ]
    assert order == sorted(order)
    schema_env = fake.envs[fake.ran("run --rm schema-init")[0]] or {}
    assert schema_env["POSTGRES_DATA_VOLUME"] == "postgres19_data" and schema_env["POSTGRES_IMAGE"] == upgrade.PG19.reference
    assert SOURCE in fake.volumes and fake.volumes[TARGET]
    assert not [call for call in fake.calls if call[1:3] == ["volume", "rm"] and call[-1] in (SOURCE, TARGET)]
    assert fake.ran(f"volume rm --force {PROJECT}_pg-upgrade-pg18-bin")
    report = json.loads((tmp_path / "report.json").read_text())
    assert {"preflight", "source_snapshot", "pg_upgrade_check", "pg_upgrade_copy", "amcheck", "analyze_missing_stats", "schema_init"} <= set(
        report["timings"]
    )
    assert report["facts"]["btree_indexes_checked"] == 42 and report["facts"]["server_version"] == "19.0"


def test_check_only_copies_nothing_and_removes_the_volume_it_made(record_file: Path, tmp_path: Path) -> None:
    fake = FakeDocker()
    assert run_recipe(fake, record_file, tmp_path, "--check-only") == upgrade.DONE
    assert fake.ran("--check")
    assert not [i for i in fake.ran("pg_upgrade") if "--check" not in fake.calls[i]]
    assert TARGET not in fake.volumes and not fake.ran("schema-init")


def test_check_only_empties_a_target_that_was_already_there(record_file: Path, tmp_path: Path) -> None:
    fake = FakeDocker(volumes={SOURCE: ["pgdata"], TARGET: []})
    assert run_recipe(fake, record_file, tmp_path, "--check-only") == upgrade.DONE
    assert fake.volumes[TARGET] == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"running": ["api"]}, "still running: api"),
        ({"running": ["postgres"]}, "still running: postgres"),
        ({"holders": ["backup-sidecar"]}, "running containers mount groovemap_postgres_data: backup-sidecar"),
        ({"pg_version": "17"}, "holds PostgreSQL 17 data"),
        ({"postmaster": True}, "postmaster.pid"),
        ({"stopped_at": "2026-12-01T02:45:00Z"}, "older than the last stop"),
        ({"volumes": {SOURCE: ["pgdata"], TARGET: ["pgdata"]}}, "exists and is not empty"),
        ({"volumes": {}}, "there is no groovemap_postgres_data volume"),
    ],
)
def test_refusals_change_nothing(change: dict[str, Any], message: str, record_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeDocker(**change)
    assert run_recipe(fake, record_file, tmp_path) == upgrade.REFUSED
    assert message in capsys.readouterr().err
    assert not changed_anything(fake)


def test_not_enough_disk_refuses_and_removes_the_volume_it_made(record_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeDocker(free_kib=4 * 1024 * 1024)
    assert run_recipe(fake, record_file, tmp_path) == upgrade.REFUSED
    assert "the copy needs" in capsys.readouterr().err
    assert TARGET not in fake.volumes and not fake.ran("pg_upgrade")


def test_a_missing_or_incomplete_backup_record_refuses_before_docker(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeDocker()
    assert run_recipe(fake, tmp_path / "missing.txt", tmp_path) == upgrade.REFUSED
    incomplete = tmp_path / "incomplete.txt"
    incomplete.write_text("tool: pg_dumpall\n")
    assert run_recipe(fake, incomplete, tmp_path) == upgrade.REFUSED
    assert "has no checksum" in capsys.readouterr().err
    assert fake.calls == []


@pytest.mark.parametrize(
    ("env_text", "environ", "message"),
    [
        ("GROOVEMAP_POSTGRES=external\n", {}, "PostgreSQL is external"),
        ("POSTGRES_DATA_VOLUME=postgres19_data\n", {}, "already cut over"),
        ("", {"POSTGRES_DATA_VOLUME": "postgres19_data"}, "already cut over"),
    ],
)
def test_refuses_a_stack_that_is_not_the_dedicated_18_one(
    env_text: str, environ: dict[str, str], message: str, record_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / ".env").write_text(env_text)
    fake = FakeDocker()
    assert run_recipe(fake, record_file, tmp_path, environ=environ) == upgrade.REFUSED
    assert message in capsys.readouterr().err
    assert not changed_anything(fake)


def test_a_verification_mismatch_fails_and_leaves_both_volumes(record_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeDocker(rows_19=[*ROWS[:2], "public.releases 99"])
    assert run_recipe(fake, record_file, tmp_path) == upgrade.FAILED
    err = capsys.readouterr()
    assert "rows: only on 19: public.releases 99" in err.err
    assert "docker volume rm groovemap_postgres19_data" in err.out
    assert SOURCE in fake.volumes and TARGET in fake.volumes and not fake.ran("schema-init")


# --- cutover and rollback -------------------------------------------------------------------


@pytest.mark.parametrize(("command", "volume", "image"), [("cutover", "postgres19_data", upgrade.PG19), ("rollback", "postgres_data", upgrade.PG18)])
def test_switch_writes_the_two_values(command: str, volume: str, image: Any, tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(f"POSTGRES_IMAGE={upgrade.PG18.reference}\nOTHER=kept\n")
    env_file.chmod(0o600)
    fake = FakeDocker(volumes={SOURCE: ["pgdata"], TARGET: ["pgdata"]})
    assert upgrade.main([command, "--dev", "--env-file", str(env_file)], runner=fake, environ={}) == upgrade.DONE
    values = upgrade.stores.parse_env(env_file.read_text())
    assert values["POSTGRES_DATA_VOLUME"] == volume and values["POSTGRES_IMAGE"] == image.reference and values["OTHER"] == "kept"
    assert env_file.stat().st_mode & 0o777 == 0o600


def test_switch_refuses_a_shell_override_and_a_wrong_major(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("POSTGRES_IMAGE=x\n")
    fake = FakeDocker(volumes={SOURCE: ["pgdata"], TARGET: ["pgdata"]})
    assert upgrade.main(["cutover", "--dev", "--env-file", str(env_file)], runner=fake, environ={"POSTGRES_IMAGE": "y"}) == upgrade.REFUSED
    assert "set in the shell" in capsys.readouterr().err
    fake = FakeDocker(volumes={SOURCE: ["pgdata"]})
    assert upgrade.main(["cutover", "--dev", "--env-file", str(env_file)], runner=fake, environ={}) == upgrade.REFUSED
    assert "run `just pg-upgrade run` first" in capsys.readouterr().err
    assert env_file.read_text() == "POSTGRES_IMAGE=x\n"


# --- the rehearsal ------------------------------------------------------------------------


def test_rehearsal_is_disposable_and_uses_the_reviewed_images() -> None:
    assert rehearsal.PROJECT == "groovemap-pg-upgrade-smoke"
    text = (ROOT / "scripts" / "rehearse_pg_upgrade.py").read_text()
    assert 'f"com.docker.compose.project={PROJECT}"' in text and 'f"{upgrade.LABEL}={PROJECT}"' in text
    assert "rehearsal.cleanup()" in text and "finally:" in text
    env = rehearsal.env_file_text((ROOT / "config" / "validation.env").read_text(), {"DATABASE_SCHEMA_IMAGE": "a" * 64})
    values = upgrade.stores.parse_env(env)
    assert values["POSTGRES_IMAGE"] == upgrade.PG18.reference
    assert values["DATABASE_SCHEMA_IMAGE"] == f"ghcr.io/groovemap-music/database-schema@sha256:{'a' * 64}"
    assert "POSTGRES_DATA_VOLUME" in rehearsal.SHELL_OVERRIDES and "POSTGRES_IMAGE" in rehearsal.SHELL_OVERRIDES
    assert rehearsal.FILES == ("docker-compose.yml", "docker-compose.smoke.yml", "docker-compose.pg-upgrade-smoke.yml")
    assert "shared_preload_libraries=pg_stat_statements" in (ROOT / "docker-compose.pg-upgrade-smoke.yml").read_text()


def test_rehearsal_never_uses_the_stack_container_names() -> None:
    result = subprocess.run(
        [*rehearsal_compose(), "config", "--format", "json"], cwd=ROOT, capture_output=True, text=True, timeout=60, check=False, env=clean_env()
    )
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    started = {"postgres", "neo4j", "schema-init", "otel-collector", "victoria-metrics", "victoria-traces"}
    assert started <= set(services)
    for name in started:
        assert "container_name" not in services[name], name
    assert services["postgres"]["platform"] == "linux/amd64"


def clean_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if not key.startswith(("COMPOSE_", "POSTGRES_"))}


def rehearsal_compose() -> list[str]:
    if DOCKER is None:
        pytest.skip("docker is not installed")
    command = [DOCKER, "compose", "-p", rehearsal.PROJECT, "--env-file", "config/validation.env"]
    for path in rehearsal.FILES:
        command += ["-f", path]
    return command


def test_rehearsal_backup_record_satisfies_the_recipe(tmp_path: Path) -> None:
    dump = tmp_path / "dump.sql"
    dump.write_text("-- dump\n")
    record, problems = upgrade.parse_backup_record(rehearsal.backup_record(dump, NOW))
    assert problems == [] and record is not None and record.taken_at == NOW


def test_rehearsal_fixture_has_hnsw_and_text_indexes() -> None:
    seed = (ROOT / "scripts" / "pg-upgrade-rehearsal-seed.sql").read_text()
    assert "USING hnsw (embedding halfvec_cosine_ops) WITH (m = 16, ef_construction = 64)" in seed
    assert "gin_trgm_ops" in seed and "(lower(t))" in seed
    for table in ("public.artists", "public.labels", "public.masters", "public.releases", "musicbrainz.artists", "musicbrainz.releases"):
        assert f"INSERT INTO {table} " in seed
    probe = (ROOT / "scripts" / "pg-upgrade-rehearsal-probe.sql").read_text()
    assert "vector_knn=" in probe and "text_index_md5=" in probe and "post_cutover_rows=" in probe


def test_timing_table_renders() -> None:
    table = rehearsal.timing_table({"pg_upgrade_copy": 12.345}, {"source_bytes": upgrade.GIB})
    assert "| fixture size (18 data directory) | 1.00 GiB |" in table.replace("  ", " ") or "1.00 GiB" in table
    assert "12.3 s" in table


# --- the rehearsal's fallback wait and its cleanup ----------------------------------------------


def _rehearsal(tmp_path: Path) -> Any:
    return rehearsal.Rehearsal(tmp_path, 10, {})


class _Recorder:
    """A stand-in for rehearse_pg_upgrade._exec: records every argv and answers from `reply`."""

    def __init__(self, reply: Any) -> None:
        self.calls: list[list[str]] = []
        self.reply = reply

    def __call__(self, argv: Any, **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        code, out, err = self.reply(list(argv))
        return subprocess.CompletedProcess(list(argv), code, out, err)


def test_fallback_waits_for_the_final_server_over_tcp_and_fails_loudly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The entrypoint's temporary init server listens on the socket only; a socket pg_isready answers during it."""
    recorder = _Recorder(lambda argv: (1, "", "") if "pg_isready" in argv else (0, "last log line", ""))
    monkeypatch.setattr(rehearsal, "_exec", recorder)
    monkeypatch.setattr(rehearsal.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(rehearsal, "FALLBACK_READY_SECONDS", 3)
    instance = _rehearsal(tmp_path)
    monkeypatch.setattr(instance, "run", lambda *_a, **_k: "")
    with pytest.raises(rehearsal.RehearsalFailed, match=r"never accepted TCP connections on 127\.0\.0\.1 within 3 s"):
        instance.fallback([], {})
    probes = [argv for argv in recorder.calls if "pg_isready" in argv]
    assert len(probes) == 3
    assert all(argv[argv.index("-h") + 1] == "127.0.0.1" for argv in probes)


def test_fallback_restore_failure_reports_the_exit_code_and_stderr(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def reply(argv: list[str]) -> tuple[int, str, str]:
        if "pg_isready" in argv:
            return 0, "", ""
        if "psql" in argv:
            return 2, "", "psql: error: connection to server was lost\n"
        return 0, "", ""

    monkeypatch.setattr(rehearsal, "_exec", _Recorder(reply))
    instance = _rehearsal(tmp_path)
    (tmp_path / "groovemap-pg18.sql").write_text("select 1;\n")
    monkeypatch.setattr(instance, "run", lambda *_a, **_k: "")
    with pytest.raises(rehearsal.RehearsalFailed, match=r"psql exit code 2[\s\S]*connection to server was lost"):
        instance.fallback([], {})


def test_cleanup_removes_the_containers_anonymous_volumes_by_name_and_nothing_else(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A recreated container has its anonymous /var/lib/postgresql volume attached by name, which `rm --volumes` and `down --volumes` skip."""

    def reply(argv: list[str]) -> tuple[int, str, str]:
        if argv[:3] == ["docker", "ps", "--all"]:
            return 0, "abc123\n", ""
        if argv[:2] == ["docker", "inspect"]:
            return 0, "anon-carried\nnamed-data\n", ""
        if "label=com.docker.volume.anonymous" in argv:
            return 0, "anon-carried\nanon-of-another-project\n", ""
        return 0, "", ""

    recorder = _Recorder(reply)
    monkeypatch.setattr(rehearsal, "_exec", recorder)
    _rehearsal(tmp_path).cleanup()
    calls = recorder.calls
    first = lambda pred: next(i for i, argv in enumerate(calls) if pred(argv))  # noqa: E731
    inspected = first(lambda a: a[:2] == ["docker", "inspect"])
    removed = first(lambda a: a[:5] == ["docker", "rm", "--force", "--volumes", "abc123"])
    down = first(lambda a: "down" in a)
    volume_removals = [i for i, a in enumerate(calls) if a[:3] == ["docker", "volume", "rm"]]
    assert inspected < removed < down < min(volume_removals)
    assert calls[volume_removals[0]] == ["docker", "volume", "rm", "--force", "anon-carried"]
    assert not any(a[:3] == ["docker", "volume", "prune"] for a in calls)
