"""Rehearse the PostgreSQL 18 to 19 upgrade end to end on a disposable stack (`just smoke-pg-upgrade`).

Its own Compose project (groovemap-pg-upgrade-smoke), config/validation.env with the two images it
starts set to their reviewed digests (postgres v18.6.1 and database-schema), no published ports and
no secrets. Everything it creates carries the project's label and is removed by label on every
exit, success or not. It never addresses another project, a live environment or real data.

1. v18.6.1 on a fresh postgres_data, schema-init (the real schema), then the fixture
   (scripts/pg-upgrade-rehearsal-seed.sql, --rows) and the probe (scripts/pg-upgrade-rehearsal-probe.sql).
2. A backup the way the runbook says: pg_dumpall with the PostgreSQL 19 client, and its record.
3. The stack stopped, then `scripts/pg_upgrade.py run`, the operator's recipe itself.
4. Cutover (`pg_upgrade.py cutover`, then postgres up): PostgreSQL 19.0, the probe unchanged, and a
   row written on 19.
5. Rollback (`pg_upgrade.py rollback`, then postgres up): v18.6.1 restarts on the 18 volume, with the
   catalog and every row count equal to the snapshot, the probe unchanged, the row written on 19 gone.
6. The dump/restore fallback: the dump restored into a fresh PostgreSQL 19 volume, compared the same way.

Prints a timing table for docs/postgres-upgrade.md and, with --out, writes it as JSON. Starts
containers, so it is never part of `just check`. Exit 0 rehearsed, 1 a step or check failed.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
PROJECT = "groovemap-pg-upgrade-smoke"
FALLBACK_READY_SECONDS = 180
FILES = ("docker-compose.yml", "docker-compose.smoke.yml", "docker-compose.pg-upgrade-smoke.yml")
SEED = SCRIPTS / "pg-upgrade-rehearsal-seed.sql"
PROBE = SCRIPTS / "pg-upgrade-rehearsal-probe.sql"
DEFAULT_ROWS = 100_000
# The dev stack's fixed credentials (docker-compose.yml); this stack holds nothing else.
USER = "groovemap"
DATABASE = "groovemap"
# Variables that would override the rehearsal's env file for Compose (shell beats .env).
SHELL_OVERRIDES = ("POSTGRES_IMAGE", "POSTGRES_DATA_VOLUME", "DATABASE_SCHEMA_IMAGE", "COMPOSE_FILE", "COMPOSE_PROFILES", "COMPOSE_PROJECT_NAME")


def _load(name: str, filename: str) -> Any:
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _exec(argv: Sequence[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
    """Every process this rehearsal starts: docker, and check-images.py on this interpreter. Never a shell."""
    return subprocess.run(list(argv), check=False, **kwargs)  # noqa: S603


upgrade = _load("groovemap_pg_upgrade", "pg_upgrade.py")


class RehearsalFailed(Exception):
    pass


def released_digests(root: Path = ROOT) -> dict[str, str]:
    out = _exec([sys.executable, str(root / "scripts" / "check-images.py"), "--released-digests"], capture_output=True, text=True)
    if out.returncode != 0:
        raise RehearsalFailed(f"check-images.py --released-digests exited {out.returncode}: {out.stderr}")
    return dict(line.split() for line in out.stdout.splitlines() if line.strip())


def env_file_text(validation: str, digests: Mapping[str, str]) -> str:
    """validation.env with the two images this rehearsal starts set to their reviewed digests (postgres at v18.6.1)."""
    schema = f"ghcr.io/groovemap-music/database-schema@sha256:{digests['DATABASE_SCHEMA_IMAGE']}"
    return str(upgrade.set_env(validation, {"POSTGRES_IMAGE": upgrade.PG18.reference, "DATABASE_SCHEMA_IMAGE": schema}))


def backup_record(dump: Path, taken_at: datetime) -> str:
    digest = hashlib.sha256(dump.read_bytes()).hexdigest()
    return "\n".join(
        [
            "# The rehearsal's backup: pg_dumpall with the PostgreSQL 19 client (docs/postgres-upgrade.md, step 3).",
            f"tool: pg_dumpall ({upgrade.PG19.version} image, PostgreSQL {upgrade.TARGET_SERVER_VERSION} client)",
            f"timestamp: {taken_at.strftime('%Y-%m-%dT%H:%M:%SZ')}",
            f"size: {dump.stat().st_size} bytes",
            f"checksum: sha256:{digest}",
            f"location: {dump}",
            "",
        ]
    )


def timing_table(timings: Mapping[str, float], facts: Mapping[str, Any]) -> str:
    rows = [
        ("fixture size (18 data directory)", f"{facts.get('source_bytes', 0) / upgrade.GIB:.2f} GiB"),
        *((step, f"{seconds:.1f} s") for step, seconds in timings.items()),
    ]
    width = max(len(step) for step, _ in rows)
    return "\n".join(["| step | measured |", "| --- | --- |", *(f"| {step:<{width}} | {value} |" for step, value in rows)])


class Rehearsal:
    def __init__(self, work: Path, rows: int, environ: Mapping[str, str]) -> None:
        self.work = work
        self.rows = rows
        self.env_file = work / "rehearsal.env"
        self.environ = {key: value for key, value in environ.items() if key not in SHELL_OVERRIDES}
        self.timings: dict[str, float] = {}
        self.facts: dict[str, Any] = {}

    # -- plumbing --

    def compose(self, *args: str) -> list[str]:
        command = ["docker", "compose", "--project-name", PROJECT, "--env-file", str(self.env_file)]
        for path in FILES:
            command += ["-f", str(ROOT / path)]
        return [*command, *args]

    def run(self, command: Sequence[str], *, stdin: str | None = None, capture: bool = True, what: str = "") -> str:
        completed = _exec(list(command), input=stdin, capture_output=capture, text=True, env=self.environ, cwd=ROOT)
        if completed.returncode != 0:
            detail = ((completed.stderr or "") + (completed.stdout or "")).strip()[-3000:] if capture else "(output above)"
            raise RehearsalFailed(f"{what or ' '.join(command[:4])} exited {completed.returncode}: {detail}")
        return str(completed.stdout or "")

    def psql(self, sql: str, *, what: str = "psql") -> list[str]:
        out = self.run(
            self.compose("exec", "-T", "postgres", "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-At", "-U", USER, "-d", DATABASE),
            stdin=sql,
            what=what,
        )
        return [line for line in out.splitlines() if line.strip()]

    def timed(self, step: str, started: float) -> None:
        self.timings[step] = round(time.monotonic() - started, 2)
        print(f"   {step}: {self.timings[step]:.1f} s", flush=True)

    def recipe(self, *args: str) -> None:
        self.run(
            [sys.executable, str(SCRIPTS / "pg_upgrade.py"), *args, "--dev", *(arg for path in FILES for arg in ("-f", str(ROOT / path))),
             "-p", PROJECT, "--env-file", str(self.env_file)],
            capture=False, what=f"pg_upgrade.py {args[0]}",
        )  # fmt: skip

    def up_postgres(self) -> None:
        self.run(self.compose("up", "-d", "--wait", "--no-deps", "postgres"), what="postgres up")

    def cleanup(self) -> None:
        """Everything of this project, by label: containers, volumes (the upgrade's own included), networks, and the containers' anonymous volumes."""
        labels = (f"com.docker.compose.project={PROJECT}", f"{upgrade.LABEL}={PROJECT}")
        containers = sorted({i for label in labels for i in self.ids(["ps", "--all", "--quiet"], label)})
        # The postgres image declares VOLUME /var/lib/postgresql while the stack mounts the data volume one level down, so each postgres
        # container carries an anonymous parent volume (an empty data directory). Compose keeps it across a recreate by attaching it
        # BY NAME, and `docker rm --volumes` and `compose down --volumes` skip a volume attached by name. Read the names from this
        # project's own containers' mounts first, keep those Docker labels anonymous, and remove exactly those once the containers are gone.
        anonymous: set[str] = set()
        if containers:
            mounts = _exec(
                ["docker", "inspect", "--format", '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}}{{"\\n"}}{{end}}{{end}}', *containers],
                capture_output=True, text=True,
            ).stdout.split()  # fmt: skip
            labelled = set(
                _exec(
                    ["docker", "volume", "ls", "--quiet", "--filter", "label=com.docker.volume.anonymous"], capture_output=True, text=True
                ).stdout.split()
            )
            anonymous = set(mounts) & labelled
            _exec(["docker", "rm", "--force", "--volumes", *containers], capture_output=True)
        _exec(self.compose("down", "--volumes", "--remove-orphans"), capture_output=True, env=self.environ, cwd=ROOT)
        named = sorted({v for label in labels for v in self.ids(["volume", "ls", "--quiet"], label)} | anonymous)
        if named:
            _exec(["docker", "volume", "rm", "--force", *named], capture_output=True)
        _exec(["docker", "network", "prune", "--force", "--filter", f"label=com.docker.compose.project={PROJECT}"], capture_output=True)

    @staticmethod
    def ids(listing: Sequence[str], label: str) -> list[str]:
        found: list[str] = _exec(["docker", *listing, "--filter", f"label={label}"], capture_output=True, text=True).stdout.split()
        return found

    # -- the rehearsal --

    def fixture(self) -> list[str]:
        print(f"== fixture: {upgrade.PG18.version}, schema-init, {self.rows} rows", flush=True)
        self.env_file.write_text(env_file_text((ROOT / "config" / "validation.env").read_text(), released_digests()))
        started = time.monotonic()
        self.run(self.compose("up", "-d", "--wait", "postgres", "neo4j"), what="postgres and neo4j up")
        self.run(self.compose("run", "--rm", "schema-init"), capture=False, what="schema-init")
        self.timed("fixture_schema_init", started)
        started = time.monotonic()
        self.run(
            self.compose("exec", "-T", "postgres", "psql", "-X", "-q", "-v", f"rows={self.rows}", "-U", USER, "-d", DATABASE),
            stdin=SEED.read_text(),
            what="seed",
        )
        self.timed("fixture_seed", started)
        return self.psql(PROBE.read_text(), what="probe on 18")

    def backup(self) -> Path:
        print("== backup: pg_dumpall with the PostgreSQL 19 client", flush=True)
        dump = self.work / "groovemap-pg18.sql"
        started = time.monotonic()
        with dump.open("w") as handle:
            completed = _exec(
                ["docker", "run", "--rm", "--platform", upgrade.PLATFORM, "--network", f"{PROJECT}_groovemap", "--label", f"{upgrade.LABEL}={PROJECT}", "--env", "PGPASSWORD=groovemap",
                 "--entrypoint", "pg_dumpall", upgrade.PG19.reference, "--host", "postgres", "--username", USER],
                stdout=handle, stderr=subprocess.PIPE, text=True, env=self.environ,
            )  # fmt: skip
        if completed.returncode != 0:
            raise RehearsalFailed(f"pg_dumpall exited {completed.returncode}: {completed.stderr[-2000:]}")
        self.timed("fallback_pg_dumpall", started)
        self.facts["dump_bytes"] = dump.stat().st_size
        record = self.work / "backup-record.txt"
        record.write_text(backup_record(dump, datetime.now(UTC)))
        return record

    def upgrade(self, record: Path) -> dict[str, Any]:
        print("== the stack stopped, then pg_upgrade.py run (the operator's recipe)", flush=True)
        self.run(self.compose("stop"), what="stack stop")
        report_path = self.work / "upgrade-report.json"
        started = time.monotonic()
        self.recipe("run", "--backup-record", str(record), "--report", str(report_path))
        self.timed("recipe_run_total", started)
        report: dict[str, Any] = json.loads(report_path.read_text())
        self.facts.update({key: value for key, value in report["facts"].items() if key != "before"})
        for step, seconds in report["timings"].items():
            self.timings[f"recipe_{step}"] = seconds
        return report

    def cutover(self, probe_18: list[str]) -> None:
        print("== cutover: pg_upgrade.py cutover, then postgres up on PostgreSQL 19", flush=True)
        started = time.monotonic()
        self.recipe("cutover")
        self.up_postgres()
        self.timed("cutover_start", started)
        version = self.psql("SHOW server_version;")[0]
        if version.split()[0] != upgrade.TARGET_SERVER_VERSION:
            raise RehearsalFailed(f"after cutover postgres runs {version}, not {upgrade.TARGET_SERVER_VERSION}")
        probe_19 = self.psql(PROBE.read_text(), what="probe on 19")
        if probe_19 != probe_18:
            raise RehearsalFailed("the probe differs on 19:\n" + "\n".join(upgrade.compare_lines("probe", probe_18, probe_19)))
        self.psql("INSERT INTO public.pg_upgrade_rehearsal_text VALUES (-1, 'written on PostgreSQL 19 after cutover');")
        if self.psql("SELECT count(*) FROM public.pg_upgrade_rehearsal_text WHERE id < 0;") != ["1"]:
            raise RehearsalFailed("the row written after cutover is not on 19")
        print(f"ok: PostgreSQL {version}; probe unchanged; one row written after cutover", flush=True)

    def rollback(self, probe_18: list[str], before: Mapping[str, Any]) -> None:
        print("== rollback: pg_upgrade.py rollback, then postgres up on the PostgreSQL 18 volume", flush=True)
        started = time.monotonic()
        self.run(self.compose("stop", "postgres"), what="postgres stop")
        self.recipe("rollback")
        self.up_postgres()
        self.timed("rollback", started)
        version = self.psql("SHOW server_version;")[0]
        if not version.startswith("18."):
            raise RehearsalFailed(f"after rollback postgres runs {version}, not 18")
        findings = upgrade.compare_lines("catalog", before["catalog"], self.psql(upgrade.CATALOG_SQL, what="catalog on 18"))  # 18 to 18: exact
        findings += upgrade.compare_lines("rows", before["rows"], self.psql(upgrade.ROW_COUNTS_SQL, what="row counts on 18"))
        findings += upgrade.compare_lines("probe", probe_18, self.psql(PROBE.read_text(), what="probe on 18 after rollback"))
        if findings:
            raise RehearsalFailed("the PostgreSQL 18 volume changed:\n" + "\n".join(findings))
        print(f"ok: PostgreSQL {version} restarted on the 18 volume; catalog, row counts and probe equal; the row written on 19 is gone", flush=True)

    def fallback(self, probe_18: list[str], before: Mapping[str, Any]) -> None:
        print("== fallback: the dump restored into a fresh PostgreSQL 19 volume", flush=True)
        name, volume = f"{PROJECT}-fallback", f"{PROJECT}_fallback"
        self.run(["docker", "volume", "create", "--label", f"{upgrade.LABEL}={PROJECT}", volume], what="fallback volume")
        self.run(
            ["docker", "run", "--detach", "--platform", upgrade.PLATFORM, "--name", name, "--network", "none", "--label", f"{upgrade.LABEL}={PROJECT}",
             "--volume", f"{volume}:{upgrade.MOUNT}", "--env", f"PGDATA={upgrade.MOUNT}/{upgrade.PGDATA_DIR}", "--env", f"POSTGRES_USER={USER}",
             "--env", "POSTGRES_PASSWORD=groovemap", "--env", "POSTGRES_DB=postgres",
             "--env", "POSTGRES_INITDB_ARGS=--encoding=UTF8 --lc-collate=en_US.UTF-8 --lc-ctype=en_US.UTF-8", upgrade.PG19.reference],
            what="fresh PostgreSQL 19",
        )  # fmt: skip
        try:
            # Over TCP on loopback (it exists with --network none): the entrypoint first runs a temporary server on
            # the local socket only, for initdb's init steps, and stops it. pg_isready over the socket answers during
            # that phase, so a restore started then is cut off when the temporary server stops.
            for _ in range(FALLBACK_READY_SECONDS):
                if _exec(["docker", "exec", name, "pg_isready", "-q", "-h", "127.0.0.1", "-U", USER, "-d", "postgres"]).returncode == 0:
                    break
                time.sleep(1)
            else:
                logs = _exec(["docker", "logs", "--tail", "40", name], capture_output=True, text=True)
                raise RehearsalFailed(
                    f"the fresh PostgreSQL 19 never accepted TCP connections on 127.0.0.1 within {FALLBACK_READY_SECONDS} s:\n{logs.stdout}{logs.stderr}"
                )
            started = time.monotonic()
            # The dump recreates the bootstrap role, which initdb already made: that one error is expected.
            completed = _exec(
                ["docker", "exec", "-i", name, "psql", "-X", "-q", "-U", USER, "-d", "postgres"],
                input=(self.work / "groovemap-pg18.sql").read_text(), capture_output=True, text=True,
            )  # fmt: skip
            self.timed("fallback_restore", started)
            errors = [line for line in completed.stderr.splitlines() if "ERROR" in line]
            unexpected = [line for line in errors if f'role "{USER}" already exists' not in line]
            if completed.returncode != 0 or unexpected:
                raise RehearsalFailed(
                    f"the restore reported errors (psql exit code {completed.returncode}):\n"
                    + "\n".join(unexpected or errors or completed.stderr.splitlines()[-20:])
                )
            psql = ["docker", "exec", "-i", name, "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-At", "-U", USER, "-d", DATABASE]
            rows = [line for line in self.run(psql, stdin=upgrade.ROW_COUNTS_SQL).splitlines() if line.strip()]
            probe = [line for line in self.run(psql, stdin=PROBE.read_text()).splitlines() if line.strip()]
            findings = upgrade.compare_lines("rows", before["rows"], rows) + upgrade.compare_lines("probe", probe_18, probe)
            if findings:
                raise RehearsalFailed("the restored copy differs:\n" + "\n".join(findings))
        finally:
            _exec(["docker", "rm", "--force", "--volumes", name], capture_output=True)
        print("ok: the restored PostgreSQL 19 copy has the same row counts and probe", flush=True)


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="smoke-pg-upgrade", description=__doc__.split("\n\n")[0])
    parser.add_argument("--rows", type=int, default=DEFAULT_ROWS, help=f"fixture scale: Discogs releases and artists (default {DEFAULT_ROWS})")
    parser.add_argument("--no-fallback", action="store_true", help="skip the dump/restore fallback rehearsal")
    parser.add_argument("--out", help="write the timings and facts as JSON here")
    args = parser.parse_args(argv)
    if args.rows < 1:
        parser.error("--rows must be at least 1")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if shutil.which("docker") is None:
        print("smoke-pg-upgrade: docker is not on PATH", file=sys.stderr)
        return 1
    work = Path(tempfile.mkdtemp(prefix="groovemap-pg-upgrade-smoke-"))
    rehearsal = Rehearsal(work, args.rows, os.environ)
    rehearsal.cleanup()
    started = time.monotonic()
    try:
        probe_18 = rehearsal.fixture()
        record = rehearsal.backup()
        report = rehearsal.upgrade(record)
        rehearsal.cutover(probe_18)
        rehearsal.rollback(probe_18, report["facts"]["before"])
        if not args.no_fallback:
            rehearsal.fallback(probe_18, report["facts"]["before"])
        rehearsal.timings["rehearsal_total"] = round(time.monotonic() - started, 2)
    except RehearsalFailed as error:
        print(f"smoke-pg-upgrade: FAILED: {error}", file=sys.stderr)
        return 1
    finally:
        rehearsal.cleanup()
        shutil.rmtree(work, ignore_errors=True)
    print("\n" + timing_table(rehearsal.timings, rehearsal.facts))
    if args.out:
        Path(args.out).write_text(json.dumps({"rows": args.rows, "timings": rehearsal.timings, "facts": rehearsal.facts}, indent=2) + "\n")
    print("smoke-pg-upgrade: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
