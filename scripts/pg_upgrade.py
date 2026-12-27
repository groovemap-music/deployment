"""Upgrade the dedicated stack's PostgreSQL 18 data directory to PostgreSQL 19 (`just pg-upgrade`).

pg_upgrade --copy reads the PostgreSQL 18 volume (`postgres_data`) and writes a new, empty volume
(`postgres19_data`). The user data in the 18 cluster is not modified, and the cluster stays startable
under v18.6.1, which is the rollback. The 18 volume is still mounted read-write where the old server
runs (this run's snapshot, then pg_upgrade, each start and stop the old server once), because those
start/stops write the server's own bookkeeping files (postmaster.pid, pg_control, WAL, the shutdown
checkpoint, logs). Every step that only reads it mounts it read-only. `just smoke-pg-upgrade` checks
that v18.6.1 restarts on it with the same catalog, row counts and probe. Only the two reviewed images run: v18.6.1 supplies the old binaries, which reach the
v19.0.3 container through a scratch volume (`cp -a /usr/local`, no image build), and v19.0.3 runs
initdb, pg_upgrade and the checks. The runbook is docs/postgres-upgrade.md.

    run       refuse unless it is safe, then snapshot the 18 cluster, pg_upgrade --check, pg_upgrade
              --copy, verify the 19 cluster against the snapshot, and re-run schema-init on it.
              --check-only stops after pg_upgrade --check and removes the new volume it made.
    cutover   point .env at the new volume and the v19.0.3 image (then `just deploy`).
    rollback  point .env back at postgres_data and v18.6.1 (then `just deploy`). Writes made on 19
              after cutover are not in the 18 volume and are lost.

`run` refuses unless: PostgreSQL is the stack's own (not GROOVEMAP_POSTGRES=external); .env still
selects postgres_data; postgres and every service that uses it are stopped and no running
container mounts the 18 volume; --backup-record names a record of a backup taken after the last
consumer stopped (docs/maintenance.md "Backups and restore drills"); the 18 volume's PG_VERSION is
18 and it was shut down cleanly; the new volume is absent or empty; and its filesystem has room
for the 18 data directory plus a margin. pg_upgrade --check must pass before anything is copied.

After the copy it checks, on the new volume: the server is PostgreSQL 19.0; every extension
(vector and pg_stat_statements included) is at the version the image ships, after pg_upgrade's
update_extensions.sql; the schema catalog equals the 18 snapshot; every table's row count equals
the snapshot (the Discogs tables and the musicbrainz schema among them); amcheck's
bt_index_parent_check with heapallindexed is clean on every B-tree index, timed; planner
statistics pg_upgrade did not carry are rebuilt (vacuumdb --analyze-in-stages --missing-stats-only);
and schema-init, re-run through Compose on the new volume, exits 0.

Exit codes: 0 done, 1 a check failed or a step failed, 2 refused before changing anything.
Stdlib only and Python 3.10, like the other operator scripts. Starts and stops containers, so it is
operator-run only and never part of `just check`.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence


SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent


def _load(name: str, filename: str) -> Any:
    """A sibling script by path: these run without the repository on sys.path."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


stores = _load("groovemap_stores", "stores.py")


@dataclass(frozen=True)
class Image:
    version: str
    reference: str
    major: int


REPOSITORY = "ghcr.io/groovemap-music/postgres"
# The two reviewed releases (docs/maintenance.md release log), by digest, never by tag.
PG18 = Image("v18.6.1", f"{REPOSITORY}@sha256:7887f0365c4c36f007bd9238e69051483ed1617fc93f1e2b672b2cccdb10ae10", 18)  # gitleaks:allow
PG19 = Image("v19.0.3", f"{REPOSITORY}@sha256:58daa94571f78c5a787a5bf5be7f1e54f50b64637265ddfa5ee887d2236ab5d4", 19)  # gitleaks:allow
TARGET_SERVER_VERSION = "19.0"
# v19.0.3 is a multi-arch index, but v18.6.1 (the release being upgraded from) is still linux/amd64 only
# and pg_upgrade runs the old release's binaries inside the new release's container, so both must run as
# the one platform the old release offers. Naming it lets an arm64 engine with emulation run the rehearsal
# (a containerd image store refuses an amd64-only index otherwise); on amd64 it changes nothing. Drop it
# when the upgrade source is a multi-arch release.
PLATFORM = "linux/amd64"

VOLUME_VARIABLE = "POSTGRES_DATA_VOLUME"
IMAGE_VARIABLE = "POSTGRES_IMAGE"
SOURCE_VOLUME = "postgres_data"
TARGET_VOLUME = "postgres19_data"
VOLUME_KEYS = (SOURCE_VOLUME, TARGET_VOLUME)
SERVICE = "postgres"
EXPORTER = "postgres-exporter"
SCHEMA_INIT = "schema-init"
MOUNT = "/var/lib/postgresql/data"
PGDATA_DIR = "pgdata"  # PGDATA=/var/lib/postgresql/data/pgdata in docker-compose.yml
OLD_BIN = "/opt/pg-old"
LABEL = "org.groovemap.pg-upgrade.project"
PROJECT_LABEL = "com.docker.compose.project"
SERVICE_LABEL = "com.docker.compose.service"
VOLUME_LABEL = "com.docker.compose.volume"
ENV_COMMENT = "# Set by just pg-upgrade (docs/postgres-upgrade.md)"
DOCS = "docs/postgres-upgrade.md"

KIB = 1024
GIB = 1024**3
# Room for the copy beyond the 18 data directory: WAL and statistics written while it is verified.
MARGIN_FRACTION = 0.10
MARGIN_MINIMUM = 2 * GIB
READY_TIMEOUT_SECONDS = 600
STOP_TIMEOUT_SECONDS = 600

BACKUP_FIELDS = ("tool", "timestamp", "size", "checksum", "location")
BACKUP_LINE = re.compile(r"^\s*(?P<key>[A-Za-z_]+)\s*:\s*(?P<value>.*?)\s*$")
CHECKSUM = re.compile(r"^(?:[a-z0-9-]+:)?[0-9a-fA-F]{32,}$")
FUTURE_TOLERANCE = timedelta(minutes=5)

DONE, FAILED, REFUSED = 0, 1, 2

# --- SQL, run with psql -At inside the server's own container (local socket) -----------

# Objects that belong to an extension are left out: an extension update (pg_stat_statements on a new
# major) may add or drop its own functions and views, which is not a change to GrooveMap's schema.
_USER_SCHEMAS = (
    "SELECT oid, nspname FROM pg_namespace WHERE nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast') "
    "AND nspname NOT LIKE 'pg\\_temp\\_%' AND nspname NOT LIKE 'pg\\_toast\\_temp\\_%'"
)


def _not_extension_member(catalog: str, oid: str) -> str:
    return f"NOT EXISTS (SELECT 1 FROM pg_depend e WHERE e.classid = '{catalog}'::regclass AND e.objid = {oid} AND e.deptype = 'e')"  # noqa: S608 -- module constants only


CATALOG_SQL = f"""
WITH s AS ({_USER_SCHEMAS}),
r AS (SELECT c.oid, s.nspname, c.relname, c.relkind, c.relacl FROM pg_class c JOIN s ON s.oid = c.relnamespace
      WHERE {_not_extension_member("pg_class", "c.oid")})
SELECT line FROM (
    SELECT 'schema ' || nspname AS line FROM s
    UNION ALL SELECT format('relation %s.%s kind=%s acl=%s', nspname, relname, relkind, coalesce(relacl::text, '')) FROM r
        WHERE relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
    UNION ALL SELECT format('column %s.%s %s %s notnull=%s default=%s', r.nspname, r.relname, a.attname, format_type(a.atttypid, a.atttypmod),
        a.attnotnull, coalesce(pg_get_expr(d.adbin, d.adrelid), ''))
        FROM pg_attribute a JOIN r ON r.oid = a.attrelid LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE a.attnum > 0 AND NOT a.attisdropped AND r.relkind IN ('r', 'p', 'v', 'm', 'f')
    UNION ALL SELECT format('index %s.%s %s', r.nspname, r.relname, pg_get_indexdef(r.oid)) FROM r WHERE relkind IN ('i', 'I')
    UNION ALL SELECT format('constraint %s.%s %s %s', s.nspname, co.conrelid::regclass, co.conname, pg_get_constraintdef(co.oid))
        FROM pg_constraint co JOIN s ON s.oid = co.connamespace WHERE {_not_extension_member("pg_constraint", "co.oid")}
    UNION ALL SELECT format('function %s.%s(%s) kind=%s returns=%s', s.nspname, p.proname, pg_get_function_identity_arguments(p.oid), p.prokind,
        pg_get_function_result(p.oid))
        FROM pg_proc p JOIN s ON s.oid = p.pronamespace WHERE {_not_extension_member("pg_proc", "p.oid")}
    UNION ALL SELECT format('trigger %s %s enabled=%s', t.tgrelid::regclass, t.tgname, t.tgenabled)
        FROM pg_trigger t JOIN r ON r.oid = t.tgrelid WHERE NOT t.tgisinternal
    UNION ALL SELECT format('sequence %s.%s last=%s', schemaname, sequencename, last_value) FROM pg_sequences
        WHERE schemaname IN (SELECT nspname FROM s)
    UNION ALL SELECT format('type %s.%s kind=%s', s.nspname, t.typname, t.typtype) FROM pg_type t JOIN s ON s.oid = t.typnamespace
        WHERE t.typtype IN ('e', 'd', 'c') AND {_not_extension_member("pg_type", "t.oid")}
        AND NOT EXISTS (SELECT 1 FROM pg_class c WHERE c.oid = t.typrelid AND c.relkind <> 'c')
    UNION ALL SELECT format('extension %s', extname) FROM pg_extension
    UNION ALL SELECT format('role %s super=%s login=%s', rolname, rolsuper, rolcanlogin) FROM pg_roles WHERE rolname NOT LIKE 'pg\\_%'
    UNION ALL SELECT format('database %s encoding=%s collate=%s ctype=%s', datname, pg_encoding_to_char(encoding), datcollate, datctype)
        FROM pg_database
) lines ORDER BY line;
"""  # noqa: S608 -- composed of module constants only

# One exact count per table (leaf partitions and inheritance children counted ONLY once each).
ROW_COUNTS_SQL = f"""
WITH s AS ({_USER_SCHEMAS})
SELECT format('%I.%I', s.nspname, c.relname) || ' ' ||
    (xpath('/row/n/text()', query_to_xml(format('SELECT count(*) AS n FROM ONLY %I.%I', s.nspname, c.relname), false, true, '')))[1]::text
FROM pg_class c JOIN s ON s.oid = c.relnamespace
WHERE c.relkind IN ('r', 'm') AND c.relpersistence <> 't'
ORDER BY 1;
"""  # noqa: S608 -- composed of module constants only

EXTENSIONS_SQL = """
SELECT e.extname || ' ' || e.extversion || ' ' || coalesce(a.default_version, '?')
FROM pg_extension e LEFT JOIN pg_available_extensions a ON a.name = e.extname ORDER BY 1;
"""

TEMPLATE_SQL = """
SELECT pg_encoding_to_char(encoding) || ' ' || datlocprovider::text || ' ' || datcollate || ' ' || datctype || ' ' || coalesce(datlocale, '-')
FROM pg_database WHERE datname = 'template0';
"""

INSTALL_USER_SQL = "SELECT rolname FROM pg_roles WHERE oid = 10;"

AMCHECK_INDEXES = """
FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_am am ON am.oid = c.relam
WHERE am.amname = 'btree' AND c.relkind = 'i' AND c.relpersistence <> 't' AND i.indisvalid AND i.indisready
"""


def amcheck_sql(created: bool) -> str:
    """bt_index_parent_check(heapallindexed) on every B-tree index; drops amcheck again when this run created it."""
    return "\n".join(
        [
            "CREATE EXTENSION IF NOT EXISTS amcheck;",
            f"SELECT count(*) FROM (SELECT bt_index_parent_check(c.oid, true) {AMCHECK_INDEXES}) checked;",  # noqa: S608 -- module constants only
            *(["DROP EXTENSION amcheck;"] if created else []),
        ]
    )


# --- pure decisions ----------------------------------------------------------------------


class Refused(Exception):
    """A precondition does not hold; nothing has been changed."""


class StepFailed(Exception):
    """A step or a verification failed after the run started changing things."""


@dataclass(frozen=True)
class BackupRecord:
    fields: dict[str, str]
    taken_at: datetime


def parse_timestamp(text: str) -> datetime | None:
    """An ISO 8601 time with its offset (`Z` allowed, any fraction): Docker's and an operator's, on Python 3.10."""
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})", text.strip())
    if not match:
        return None
    day, clock, fraction, offset = match.groups()
    offset = "+00:00" if offset == "Z" else (offset if ":" in offset else f"{offset[:3]}:{offset[3:]}")
    try:
        return datetime.fromisoformat(f"{day}T{clock}.{(fraction or '0')[:6].ljust(6, '0')}{offset}")
    except ValueError:
        return None


def parse_backup_record(text: str) -> tuple[BackupRecord | None, list[str]]:
    """The record of the backup (docs/maintenance.md "Backups and restore drills"): `key: value` lines."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        match = BACKUP_LINE.match(line)
        if match and match["key"].lower() in BACKUP_FIELDS:
            fields[match["key"].lower()] = match["value"]
    problems = [f"the backup record has no {name}" for name in BACKUP_FIELDS if not fields.get(name)]
    taken_at = parse_timestamp(fields.get("timestamp", "")) if fields.get("timestamp") else None
    if fields.get("timestamp") and taken_at is None:
        problems.append(f"the backup record's timestamp {fields['timestamp']!r} is not an ISO 8601 time with an offset (2026-12-01T02:00:00Z)")
    if fields.get("checksum") and not CHECKSUM.match(fields["checksum"]):
        problems.append(f"the backup record's checksum {fields['checksum']!r} is not a hex digest (sha256:<hex> or <hex>)")
    if problems or taken_at is None:
        return None, problems
    return BackupRecord(fields, taken_at), []


def backup_problems(record: BackupRecord, last_writer_stop: datetime | None, now: datetime) -> list[str]:
    """The backup must be the last copy: taken after every service that writes stopped, and not in the future."""
    problems = []
    if record.taken_at > now + FUTURE_TOLERANCE:
        problems.append(f"the backup record's timestamp {record.fields['timestamp']} is in the future")
    if last_writer_stop is not None and record.taken_at < last_writer_stop:
        problems.append(
            f"the backup ({record.fields['timestamp']}) is older than the last stop of a service that writes to PostgreSQL "
            f"({last_writer_stop.isoformat()}): writes after it would be missing from it. Take the backup after stopping them"
        )
    return problems


def required_bytes(source_bytes: int) -> int:
    return source_bytes + max(int(source_bytes * MARGIN_FRACTION), MARGIN_MINIMUM)


def human(size: int) -> str:
    return f"{size / GIB:.1f} GiB"


def consumers(config: Mapping[str, Any]) -> list[str]:
    """Services that use the stack's PostgreSQL: postgres, its exporter, and everything that depends on it or names it as its host."""
    found = []
    for name, service in (config.get("services") or {}).items():
        environment = service.get("environment") or {}
        depends = service.get("depends_on") or {}
        if (
            name in (SERVICE, EXPORTER)
            or SERVICE in depends
            or environment.get("POSTGRES_HOST") == SERVICE
            or "postgres:5432" in str(environment.get("DATA_SOURCE_URI", ""))
        ):
            found.append(name)
    return sorted(found)


def volume_definition(config: Mapping[str, Any], key: str) -> dict[str, Any]:
    definition = (config.get("volumes") or {}).get(key)
    if not isinstance(definition, dict) or not definition.get("name"):
        raise Refused(f"the rendered stack has no {key} volume for {SERVICE}; is {VOLUME_VARIABLE} set to something else in the shell?")
    if definition.get("external"):
        raise Refused(f"{key} is an external volume; this procedure creates and labels the stack's own volumes only")
    return definition


def mounted_key(config: Mapping[str, Any]) -> str | None:
    """The volume key postgres mounts at its data path in a render."""
    for mount in ((config.get("services") or {}).get(SERVICE) or {}).get("volumes") or []:
        if isinstance(mount, dict) and mount.get("target") == MOUNT:
            return str(mount.get("source"))
    return None


def install_user(config: Mapping[str, Any]) -> str:
    """The bootstrap superuser the image created: POSTGRES_USER, or the content of the secret POSTGRES_USER_FILE names."""
    service = (config.get("services") or {}).get(SERVICE) or {}
    environment = service.get("environment") or {}
    if environment.get("POSTGRES_USER"):
        return str(environment["POSTGRES_USER"])
    path = str(environment.get("POSTGRES_USER_FILE") or "")
    if path.startswith("/run/secrets/"):
        source = ((config.get("secrets") or {}).get(path.removeprefix("/run/secrets/")) or {}).get("file")
        if source and Path(source).is_file():
            user = Path(source).read_text().strip()
            if user:
                return user
        raise Refused(f"{SERVICE}'s user comes from the secret {path}, whose file ({source or 'not defined'}) is missing or empty")
    return "postgres"


def initdb_args(template: str, checksums: bool, user: str) -> list[str]:
    """initdb arguments reproducing the 18 cluster's template0 (encoding, provider, locales) and its checksum setting."""
    parts = template.split()
    if len(parts) != 5 or parts[1] not in ("c", "i", "b"):
        raise StepFailed(f"cannot read the 18 cluster's encoding and locale from {template!r}")
    encoding, provider, collate, ctype, locale = parts
    args = [f"--username={user}", f"--encoding={encoding}", f"--lc-collate={collate}", f"--lc-ctype={ctype}"]
    args.append(f"--locale-provider={ {'c': 'libc', 'i': 'icu', 'b': 'builtin'}[provider] }")
    if provider == "i":
        args.append(f"--icu-locale={locale}")
    if provider == "b":
        args.append(f"--builtin-locale={locale}")
    args.append("--data-checksums" if checksums else "--no-data-checksums")
    return [*args, "--auth-local=trust", "--auth-host=scram-sha-256"]


# A new major can print the same stored expression differently: PostgreSQL 19 prints the CHECK
# `source::text = ANY (ARRAY[...])` of a varchar column as `ANY (ARRAY[('discogs'::character varying)::text, ...])`
# where 18 printed `ANY ((ARRAY['discogs'::character varying, ...])::text[])`. Expression-bearing catalog
# lines (constraints, column defaults, index definitions) are compared without casts, parentheses and spaces, so
# a deparser change is not reported as a schema change; every object and its name are still compared exactly.
_CAST = re.compile(r"::(?:\"[^\"]*\"|[a-z_][\w.]*)(?: (?:varying|precision|with time zone|without time zone))?(?:\(\d+(?:,\s*\d+)?\))?(?:\[\])*")
_EXPRESSION_LINES = ("constraint ", "column ", "index ")


def catalog_key(line: str) -> str:
    if not line.startswith(_EXPRESSION_LINES):
        return line
    return "".join(_CAST.sub("", line).replace("(", "").replace(")", "").split())


def compare_catalogs(before: Sequence[str], after: Sequence[str]) -> list[str]:
    """compare_lines on catalog_key: deparser differences between majors are not schema changes."""
    return compare_lines("catalog", [catalog_key(line) for line in before], [catalog_key(line) for line in after])


def compare_lines(label: str, before: Sequence[str], after: Sequence[str], limit: int = 20) -> list[str]:
    """Lines only in one side, as findings (empty when equal)."""
    removed = sorted(set(before) - set(after))
    added = sorted(set(after) - set(before))
    findings = [f"{label}: only on 18: {line}" for line in removed[:limit]] + [f"{label}: only on 19: {line}" for line in added[:limit]]
    hidden = max(0, len(removed) - limit) + max(0, len(added) - limit)
    return [*findings, *([f"{label}: {hidden} more differences"] if hidden else [])]


def extension_findings(lines: Sequence[str], source_extensions: Iterable[str]) -> tuple[dict[str, str], list[str]]:
    """{extension: version} on 19, and findings: one missing that 18 had (vector and pg_stat_statements on every
    install schema-init set up with the production overlay), or one not at the version the image ships."""
    versions: dict[str, str] = {}
    findings = []
    for line in lines:
        name, installed, default = [*line.split(), "", "", ""][:3]
        versions[name] = installed
        if installed != default:
            findings.append(f"extension {name} is at {installed}, but the v19.0.3 image ships {default}")
    for name in sorted(set(source_extensions) - set(versions)):
        findings.append(f"extension {name} was installed on 18 and is missing on 19")
    return versions, findings


def set_env(text: str, values: Mapping[str, str]) -> str:
    """Replace each key's live assignment in place, appending the rest under ENV_COMMENT."""
    remaining = dict(values)
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = None if line.lstrip().startswith("#") else stores.ASSIGNMENT.match(line)
        if match and match["key"] in remaining:
            lines[index] = f"{match['key']}={remaining.pop(match['key'])}"
    if remaining:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(ENV_COMMENT)
        lines.extend(f"{key}={value}" for key, value in remaining.items())
    return "\n".join(lines) + "\n"


def write_env(path: Path, text: str) -> None:
    """Replace .env atomically, as deploy_helpers.write_env_text does: a private same-directory temp file (mkstemp,
    never a fixed name a symlink could redirect), the existing file's mode set explicitly, fsync, then os.replace."""
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        Path(temp).replace(path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


# --- Docker --------------------------------------------------------------------------------


@dataclass
class Docker:
    """Every docker call goes through `runner`, so tests replace it."""

    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    log: Callable[[str], None] = print
    # Every container and scratch volume this run makes carries it, so a cleanup (or a smoke) finds them.
    label: str = LABEL

    def run(self, *args: str, stdin: str | None = None, env: Mapping[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return self.runner(["docker", *args], input=stdin, capture_output=True, text=True, check=False, env=env)

    def out(self, *args: str, stdin: str | None = None, what: str = "") -> str:
        completed = self.run(*args, stdin=stdin)
        if completed.returncode != 0:
            raise StepFailed(f"{what or 'docker ' + args[0]} failed: {(completed.stderr or completed.stdout).strip()[-2000:]}")
        return completed.stdout

    def stream(self, *args: str, env: Mapping[str, str] | None = None, what: str = "") -> None:
        """A long step whose output the operator watches (pg_upgrade, schema-init)."""
        completed = self.runner(["docker", *args], check=False, env=env)
        if completed.returncode != 0:
            raise StepFailed(f"{what or 'docker ' + args[0]} exited {completed.returncode} (output above)")

    def lines(self, *args: str) -> list[str]:
        completed = self.run(*args)
        return [line for line in completed.stdout.splitlines() if line.strip()] if completed.returncode == 0 else []

    def volume_exists(self, name: str) -> bool:
        return self.run("volume", "inspect", name).returncode == 0

    def shell(self, image: str, mounts: Sequence[str], script: str, *, user: str = "", what: str = "") -> str:
        """A throwaway container with no network: `sh -euc script` over the given volume mounts."""
        args = ["run", "--rm", "--platform", PLATFORM, "--network", "none", "--label", self.label, *(("--user", user) if user else ())]
        for mount in mounts:
            args += ["--volume", mount]
        return self.out(*args, "--entrypoint", "sh", image, "-euc", script, what=what)


@dataclass
class Server:
    """A postgres container on one volume with no network, reached over its local socket."""

    docker: Docker
    name: str
    image: Image
    volume: str
    user: str
    database: str

    def start(self) -> None:
        self.docker.out(
            "run", "--detach", "--platform", PLATFORM, "--name", self.name, "--network", "none", "--label", self.docker.label, "--user", "postgres",
            "--volume", f"{self.volume}:{MOUNT}", "--entrypoint", "postgres", self.image.reference,
            "-D", f"{MOUNT}/{PGDATA_DIR}", "-c", "listen_addresses=", "-c", "max_parallel_workers_per_gather=4",
            what=f"starting {self.image.version} on {self.volume}",
        )  # fmt: skip
        deadline = time.monotonic() + READY_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if self.docker.run("exec", self.name, "pg_isready", "-q", "-U", self.user, "-d", self.database).returncode == 0:
                return
            if self.docker.run("inspect", "--format", "{{.State.Running}}", self.name).stdout.strip() == "false":
                break
            time.sleep(1)
        logs = self.docker.run("logs", "--tail", "40", self.name)
        raise StepFailed(f"{self.image.version} did not start on {self.volume}:\n{logs.stdout}{logs.stderr}")

    def sql(self, statement: str, database: str | None = None, what: str = "") -> list[str]:
        out = self.docker.out(
            "exec", "-i", self.name, "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-At", "-U", self.user, "-d", database or self.database,
            stdin=statement, what=what or f"psql on {self.image.version}",
        )  # fmt: skip
        return [line for line in out.splitlines() if line.strip()]

    def stop(self) -> None:
        self.docker.out("stop", "--timeout", str(STOP_TIMEOUT_SECONDS), self.name, what=f"stopping {self.image.version}")
        self.docker.run("rm", "--force", "--volumes", self.name)


# --- the stack -----------------------------------------------------------------------------


@dataclass
class Stack:
    """How the deployment's Compose project is addressed, as `just deploy` does."""

    files: list[str]
    env_file: str | None
    project: str | None
    environ: Mapping[str, str]

    def compose(self, *args: str) -> list[str]:
        command = ["compose"]
        if self.project:
            command += ["--project-name", self.project]
        if self.env_file:
            command += ["--env-file", self.env_file]
        for path in self.files:
            command += ["-f", path]
        return [*command, *args]

    def env(self, **overrides: str) -> dict[str, str]:
        return {**self.environ, **overrides}

    def render(self, docker: Docker, volume: str, image: str | None = None) -> dict[str, Any]:
        overrides = {VOLUME_VARIABLE: volume, **({IMAGE_VARIABLE: image} if image else {})}
        completed = docker.run(*self.compose("--profile", "*", "config", "--format", "json"), env=self.env(**overrides))
        if completed.returncode != 0:
            raise Refused(f"docker compose could not render the stack with {VOLUME_VARIABLE}={volume}: {completed.stderr.strip()[-1500:]}")
        rendered: dict[str, Any] = json.loads(completed.stdout)
        return rendered


def stack_files(dev: bool, extra: Sequence[str], configured: Any, root: Path = ROOT) -> list[str]:
    """deploy's files: the production overlay and the overlays .env selects, then the override; --dev leaves the choice to Compose."""
    if dev:
        return [str(Path(path).resolve()) for path in extra]
    files = [str(root / "docker-compose.yml"), str(root / "docker-compose.prod.yml"), *(str(root / overlay) for overlay in configured.overlays)]
    if (root / "docker-compose.override.yml").exists():
        files.append(str(root / "docker-compose.override.yml"))
    return files + [str(Path(path).resolve()) for path in extra]


# --- run -------------------------------------------------------------------------------------


@dataclass
class Report:
    timings: dict[str, float] = field(default_factory=dict)
    facts: dict[str, Any] = field(default_factory=dict)

    def time(self, step: str, started: float) -> float:
        self.timings[step] = round(time.monotonic() - started, 2)
        return self.timings[step]


@dataclass
class Plan:
    project: str
    source: str
    target: str
    target_definition: dict[str, Any]
    user: str
    database: str
    consumers: list[str]


def plan(stack: Stack, docker: Docker, env_values: Mapping[str, str]) -> Plan:
    """Render the stack and work out the volumes, the install user and the consumers, refusing when it is not the dedicated 18 stack."""
    try:
        configured = stores.read_stores(env_values, stack.environ)
    except stores.StoreConfigError as error:
        raise Refused(str(error)) from error
    if configured.postgres == stores.EXTERNAL:
        raise Refused(
            "PostgreSQL is external (GROOVEMAP_POSTGRES=external): its administrator upgrades that server; this procedure is for the dedicated stack"
        )
    selected = stack.environ.get(VOLUME_VARIABLE, env_values.get(VOLUME_VARIABLE, "")) or SOURCE_VOLUME
    if selected != SOURCE_VOLUME:
        raise Refused(
            f"{VOLUME_VARIABLE}={selected}: the stack does not run on {SOURCE_VOLUME}, so it is already cut over (or set to something else)"
        )
    source_config = stack.render(docker, SOURCE_VOLUME)
    target_config = stack.render(docker, TARGET_VOLUME)
    if mounted_key(source_config) != SOURCE_VOLUME or mounted_key(target_config) != TARGET_VOLUME:
        raise Refused(
            f"{SERVICE} does not mount ${{{VOLUME_VARIABLE}}} at {MOUNT}; an override replaces its data mount, which this procedure cannot follow"
        )
    source = str(volume_definition(source_config, SOURCE_VOLUME)["name"])
    target_definition = volume_definition(target_config, TARGET_VOLUME)
    if source == target_definition["name"]:
        raise Refused(f"{SOURCE_VOLUME} and {TARGET_VOLUME} resolve to the same Docker volume ({source})")
    environment = ((source_config.get("services") or {}).get(SERVICE) or {}).get("environment") or {}
    return Plan(
        project=str(source_config.get("name") or stack.project or ""),
        source=source,
        target=str(target_definition["name"]),
        target_definition=target_definition,
        user=install_user(source_config),
        database=str(environment.get("POSTGRES_DB") or "postgres"),
        consumers=consumers(source_config),
    )


def running_problems(docker: Docker, current: Plan) -> list[str]:
    problems = []
    running = docker.lines("ps", "--filter", f"label={PROJECT_LABEL}={current.project}", "--format", f'{{{{.Label "{SERVICE_LABEL}"}}}}')
    busy = sorted(set(running) & set(current.consumers))
    if busy:
        problems.append(f"still running: {', '.join(busy)}. Stop PostgreSQL and every service that uses it first ({DOCS}, step 2)")
    holders = docker.lines("ps", "--filter", f"volume={current.source}", "--format", "{{.Names}}")
    if holders:
        problems.append(f"running containers mount {current.source}: {', '.join(sorted(holders))}")
    return problems


def last_writer_stop(docker: Docker, current: Plan) -> datetime | None:
    """When the most recently stopped container of a service that writes to PostgreSQL stopped (None if none ever ran).

    postgres itself and its exporter are left out: the backup is taken from the running server, which stops after it.
    """
    writers = set(current.consumers) - {SERVICE, EXPORTER}
    rows = docker.lines(
        "ps", "--all", "--filter", f"label={PROJECT_LABEL}={current.project}", "--format", f'{{{{.ID}}}}\t{{{{.Label "{SERVICE_LABEL}"}}}}'
    )
    ids = [row.split("\t")[0] for row in rows if row.split("\t")[-1] in writers]
    stops = [parse_timestamp(line) for line in (docker.lines("inspect", "--format", "{{.State.FinishedAt}}", *ids) if ids else [])]
    real = [stop for stop in stops if stop is not None and stop.year > 1]
    return max(real) if real else None


def source_state(docker: Docker, current: Plan) -> tuple[str, bool, int]:
    """(PG_VERSION, postmaster.pid present, data directory size in bytes) of the 18 volume, read-only."""
    out = docker.shell(
        PG18.reference,
        [f"{current.source}:/old:ro"],
        f"cat /old/{PGDATA_DIR}/PG_VERSION; if [ -e /old/{PGDATA_DIR}/postmaster.pid ]; then echo running; else echo stopped; fi; du -sk /old/{PGDATA_DIR} | cut -f1",
        what=f"reading {current.source}",
    ).split()
    if len(out) != 3 or not out[2].isdigit():
        raise Refused(f"{current.source} has no PostgreSQL data directory at {PGDATA_DIR}/")
    return out[0], out[1] == "running", int(out[2]) * KIB


def target_empty(docker: Docker, current: Plan) -> bool:
    return docker.shell(PG19.reference, [f"{current.target}:/new:ro"], "ls -A /new", what=f"reading {current.target}").strip() == ""


def target_free_bytes(docker: Docker, current: Plan) -> int:
    out = docker.shell(PG19.reference, [f"{current.target}:/new:ro"], "df -Pk /new | tail -1", what=f"measuring {current.target}").split()
    return int(out[3]) * KIB


def create_target(docker: Docker, current: Plan) -> None:
    """The new volume, labelled as Compose labels its own, with the driver and options the stack declares for it."""
    args = [
        "volume",
        "create",
        "--label",
        f"{PROJECT_LABEL}={current.project}",
        "--label",
        f"{VOLUME_LABEL}={TARGET_VOLUME}",
        "--label",
        docker.label,
    ]
    if current.target_definition.get("driver"):
        args += ["--driver", str(current.target_definition["driver"])]
    for key, value in (current.target_definition.get("driver_opts") or {}).items():
        args += ["--opt", f"{key}={value}"]
    docker.out(*args, current.target, what=f"creating {current.target}")


def preflight(docker: Docker, current: Plan, record: BackupRecord, now: datetime) -> tuple[bool, int]:
    """Every refusal that needs no change. Returns (target existed, source bytes)."""
    problems = running_problems(docker, current)
    problems += backup_problems(record, last_writer_stop(docker, current), now)
    if not docker.volume_exists(current.source):
        raise Refused(f"there is no {current.source} volume: nothing to upgrade (a fresh install starts on PostgreSQL 19 directly)")
    version, running, size = source_state(docker, current)
    if version != str(PG18.major):
        problems.append(f"{current.source} holds PostgreSQL {version} data (PG_VERSION), not {PG18.major}")
    if running:
        problems.append(
            f"{current.source} has a postmaster.pid: a server is running on it or was not shut down cleanly. Start and stop it once under v18.6.1"
        )
    existed = docker.volume_exists(current.target)
    if existed and not target_empty(docker, current):
        problems.append(
            f"{current.target} exists and is not empty. Remove it only if it is a failed earlier attempt: docker volume rm {current.target}"
        )
    if problems:
        raise Refused("\n  ".join(["not upgrading:", *problems]))
    return existed, size


def snapshot(server: Server) -> dict[str, Any]:
    return {
        "catalog": server.sql(CATALOG_SQL, what="reading the schema catalog"),
        "rows": server.sql(ROW_COUNTS_SQL, what="counting rows"),
        "extensions": server.sql(EXTENSIONS_SQL, what="listing extensions"),
    }


def bin_volume(current: Plan) -> str:
    return f"{current.project}_pg-upgrade-pg18-bin"


def pg_upgrade_args(current: Plan, check: bool) -> list[str]:
    """The 18 volume is mounted read-write: pg_upgrade starts and stops the old server, which writes its own
    bookkeeping files (postmaster.pid, pg_control, WAL, the shutdown checkpoint, logs), never user data."""
    return [
        "run", "--rm", "--platform", PLATFORM, "--network", "none", "--label", f"{LABEL}={current.project}", "--user", "postgres",
        "--volume", f"{current.source}:/old", "--volume", f"{current.target}:/new", "--volume", f"{bin_volume(current)}:{OLD_BIN}:ro",
        "--workdir", "/new", "--entrypoint", "pg_upgrade", PG19.reference,
        f"--old-bindir={OLD_BIN}/bin", "--new-bindir=/usr/local/bin",
        f"--old-datadir=/old/{PGDATA_DIR}", f"--new-datadir=/new/{PGDATA_DIR}",
        f"--username={current.user}", "--copy", *(["--check"] if check else []),
    ]  # fmt: skip


def prepare_target(docker: Docker, current: Plan, template: str) -> None:
    """The old binaries beside the new ones, then initdb on the new volume matching the 18 cluster."""
    docker.out("volume", "create", "--label", docker.label, bin_volume(current), what="creating the scratch volume for the 18 binaries")
    docker.shell(PG18.reference, [f"{bin_volume(current)}:{OLD_BIN}"], f"cp -a /usr/local/. {OLD_BIN}/", what="copying the v18.6.1 binaries")
    checksums = docker.shell(
        PG18.reference,
        [f"{current.source}:/old:ro"],
        f"pg_controldata /old/{PGDATA_DIR} | sed -n 's/^Data page checksum version: *//p'",
        user="postgres",
    ).strip()
    docker.shell(
        PG19.reference, [f"{current.target}:/new"], f"install -d -o postgres -g postgres -m 0700 /new/{PGDATA_DIR} && chown postgres:postgres /new"
    )
    args = " ".join(shlex.quote(arg) for arg in initdb_args(template, checksums not in ("", "0"), current.user))
    docker.shell(
        PG19.reference, [f"{current.target}:/new"], f"initdb {args} -D /new/{PGDATA_DIR} >/dev/null", user="postgres", what="initdb on the new volume"
    )


def carry_config(docker: Docker, current: Plan) -> list[str]:
    """pg_hba.conf, pg_ident.conf and ALTER SYSTEM settings (postgresql.auto.conf) are not carried by pg_upgrade."""
    out = docker.shell(
        PG19.reference,
        [f"{current.source}:/old:ro", f"{current.target}:/new"],
        f"cp /old/{PGDATA_DIR}/pg_hba.conf /old/{PGDATA_DIR}/pg_ident.conf /new/{PGDATA_DIR}/; "
        f"if [ -f /old/{PGDATA_DIR}/postgresql.auto.conf ]; then cp /old/{PGDATA_DIR}/postgresql.auto.conf /new/{PGDATA_DIR}/; "
        f"grep -v '^#' /new/{PGDATA_DIR}/postgresql.auto.conf || true; fi",
        user="postgres",
        what="carrying pg_hba.conf, pg_ident.conf and postgresql.auto.conf",
    )
    return [line for line in out.splitlines() if line.strip()]


def verify(docker: Docker, current: Plan, before: Mapping[str, Any], report: Report) -> list[str]:
    """Start 19 on the new volume and compare it with the 18 snapshot."""
    server = Server(docker, f"{current.project}-pg-upgrade-verify", PG19, current.target, current.user, current.database)
    started = time.monotonic()
    server.start()
    report.time("verify_start", started)
    findings = []
    try:
        version = server.sql("SHOW server_version;")[0]
        report.facts["server_version"] = version
        if version.split()[0] != TARGET_SERVER_VERSION:
            findings.append(f"the new volume runs PostgreSQL {version}, not {TARGET_SERVER_VERSION}")
        if docker.run("exec", server.name, "test", "-f", f"{MOUNT}/update_extensions.sql").returncode == 0:
            started = time.monotonic()
            docker.out(
                "exec", server.name, "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-U", current.user, "-d", current.database,
                "-f", f"{MOUNT}/update_extensions.sql", what="update_extensions.sql",
            )  # fmt: skip
            report.time("update_extensions", started)
        started = time.monotonic()
        docker.out(
            "exec", server.name, "vacuumdb", "--all", "--analyze-in-stages", "--missing-stats-only", "--username", current.user, "--quiet",
            what="vacuumdb --analyze-in-stages --missing-stats-only",
        )  # fmt: skip
        report.time("analyze_missing_stats", started)
        started = time.monotonic()
        after = snapshot(server)
        report.time("verify_snapshot", started)
        versions, extension_problems = extension_findings(after["extensions"], (line.split()[0] for line in before["extensions"]))
        report.facts["extensions_19"] = versions
        findings += extension_problems
        findings += compare_catalogs(before["catalog"], after["catalog"])
        findings += compare_lines("rows", before["rows"], after["rows"])
        report.facts["tables_counted"] = len(after["rows"])
        report.facts["catalog_lines"] = len(after["catalog"])
        started = time.monotonic()
        had_amcheck = any(line.split()[0] == "amcheck" for line in before["extensions"])
        checked = server.sql(amcheck_sql(created=not had_amcheck), what="amcheck bt_index_parent_check(heapallindexed)")
        report.time("amcheck", started)
        report.facts["btree_indexes_checked"] = int(checked[0]) if checked else 0
    finally:
        started = time.monotonic()
        server.stop()
        report.time("verify_stop", started)
    return findings


def schema_init(docker: Docker, stack: Stack) -> None:
    """schema-init through Compose on the new volume and the v19.0.3 image, then postgres stopped again until cutover."""
    env = stack.env(**{VOLUME_VARIABLE: TARGET_VOLUME, IMAGE_VARIABLE: PG19.reference})
    try:
        docker.stream(*stack.compose("run", "--rm", SCHEMA_INIT), env=env, what="schema-init on the new volume")
    finally:
        docker.stream(*stack.compose("stop", SERVICE), env=env, what=f"stopping {SERVICE}")


def cleanup(docker: Docker, current: Plan) -> None:
    """This run's throwaway containers and the scratch volume of 18 binaries; never a data volume."""
    for name in docker.lines("ps", "--all", "--filter", f"label={docker.label}", "--format", "{{.Names}}"):
        if name.startswith(f"{current.project}-pg-upgrade-"):
            docker.run("rm", "--force", "--volumes", name)
    docker.run("volume", "rm", "--force", bin_volume(current))


def discard_target(docker: Docker, current: Plan, created: bool) -> None:
    """Undo initdb on a target this run found empty (or made): remove it if made here, else empty it again. Never after a copy."""
    if created:
        docker.run("volume", "rm", current.target)
    else:
        docker.shell(PG19.reference, [f"{current.target}:/new"], "find /new -mindepth 1 -delete", what=f"emptying {current.target}")


def run(args: argparse.Namespace, docker: Docker, stack: Stack, env_values: Mapping[str, str], now: datetime) -> int:
    report = Report()
    path = Path(args.backup_record)
    if not path.is_file():
        raise Refused(f"--backup-record {path} does not exist ({DOCS}, step 3: record the backup first)")
    record, problems = parse_backup_record(path.read_text())
    if record is None:
        raise Refused("\n  ".join(["the backup record is incomplete:", *problems]))
    current = plan(stack, docker, env_values)
    docker.label = f"{LABEL}={current.project}"
    report.facts.update(project=current.project, source=current.source, target=current.target, user=current.user, database=current.database)
    started = time.monotonic()
    existed, size = preflight(docker, current, record, now)
    report.time("preflight", started)
    report.facts["source_bytes"] = size
    docker.log(
        f"ok: {current.source} holds PostgreSQL 18 data ({human(size)}); nothing that uses it is running; backup recorded at {record.fields['timestamp']}"
    )
    created = False
    if not existed:
        create_target(docker, current)
        created = True
    copied = False
    try:
        free = target_free_bytes(docker, current)
        report.facts["target_free_bytes"] = free
        if free < required_bytes(size):
            raise Refused(
                f"{current.target}'s filesystem has {human(free)} free; the copy needs {human(required_bytes(size))} ({human(size)} plus the margin)"
            )
        docker.log(f"ok: {current.target} has {human(free)} free for {human(required_bytes(size))}")

        docker.log(f"== snapshot of {current.source} under {PG18.version}")
        source = Server(docker, f"{current.project}-pg-upgrade-source", PG18, current.source, current.user, current.database)
        started = time.monotonic()
        source.start()
        try:
            actual_user = source.sql(INSTALL_USER_SQL)[0]
            if actual_user != current.user:
                docker.log(f"note: the install user is {actual_user}, not {current.user}; using it")
                current.user = source.user = actual_user
            template = source.sql(TEMPLATE_SQL)[0]
            before = snapshot(source)
        finally:
            source.stop()
        report.time("source_snapshot", started)
        report.facts.update(tables_on_18=len(before["rows"]), extensions_18=before["extensions"], before=before)

        docker.log(f"== initdb on {current.target} under {PG19.version}")
        started = time.monotonic()
        prepare_target(docker, current, template)
        report.time("prepare_target", started)

        docker.log("== pg_upgrade --check")
        started = time.monotonic()
        docker.stream(*pg_upgrade_args(current, check=True), what="pg_upgrade --check")
        report.time("pg_upgrade_check", started)
        if args.check_only:
            docker.log(f"ok: pg_upgrade --check passed. Nothing was copied; the data in {current.source} is not modified.")
            return DONE

        docker.log("== pg_upgrade --copy")
        copied = True
        started = time.monotonic()
        docker.stream(*pg_upgrade_args(current, check=False), what="pg_upgrade --copy")
        report.time("pg_upgrade_copy", started)
        report.facts["carried_settings"] = carry_config(docker, current)

        docker.log(f"== verifying {current.target} under {PG19.version}")
        findings = verify(docker, current, before, report)
        if findings:
            raise StepFailed("\n  ".join(["the new volume does not match the 18 snapshot:", *findings]))
        docker.log(
            f"ok: PostgreSQL {report.facts['server_version']}; extensions {report.facts['extensions_19']}; catalog equal "
            f"({report.facts['catalog_lines']} entries); row counts equal ({report.facts['tables_counted']} tables); "
            f"amcheck clean on {report.facts['btree_indexes_checked']} B-tree indexes in {report.timings['amcheck']:.0f}s"
        )

        docker.log("== schema-init on the new volume")
        started = time.monotonic()
        schema_init(docker, stack)
        report.time("schema_init", started)
        docker.log(
            f"done: {current.target} holds the upgraded cluster; the data in {current.source} is not modified. Next: `just pg-upgrade cutover`, then "
            f"`just deploy` ({DOCS}, step 6)."
        )
        return DONE
    except StepFailed:
        if copied:
            docker.log(
                f"failed: the data in {current.source} is not modified and the stack still points at it. {current.target} may hold a partial copy: "
                f"inspect it, then remove it before trying again: docker volume rm {current.target}"
            )
        raise
    finally:
        if not copied:
            discard_target(docker, current, created)
        cleanup(docker, current)
        report.timings["total"] = round(sum(value for key, value in report.timings.items() if key != "total"), 2)
        if args.report:
            Path(args.report).write_text(json.dumps({"timings": report.timings, "facts": report.facts}, indent=2, default=str) + "\n")


# --- cutover and rollback --------------------------------------------------------------------


def switch(args: argparse.Namespace, docker: Docker, stack: Stack, to: str) -> int:
    """Point .env at one volume and its image after checking that volume holds that major."""
    volume, image = (TARGET_VOLUME, PG19) if to == "cutover" else (SOURCE_VOLUME, PG18)
    for variable in (VOLUME_VARIABLE, IMAGE_VARIABLE):
        if variable in stack.environ:
            raise Refused(f"{variable} is set in the shell, which overrides .env for Compose; unset it first")
    config = stack.render(docker, volume, image.reference)
    name = str(volume_definition(config, volume)["name"])
    if not docker.volume_exists(name):
        raise Refused(f"there is no {name} volume" + (": run `just pg-upgrade run` first" if to == "cutover" else ""))
    running = docker.lines("ps", "--filter", f"volume={name}", "--format", "{{.Names}}")
    version = docker.shell(image.reference, [f"{name}:/data:ro"], f"cat /data/{PGDATA_DIR}/PG_VERSION", what=f"reading {name}").strip()
    if version != str(image.major):
        raise Refused(f"{name} holds PostgreSQL {version} data, not {image.major}; {image.version} cannot start on it")
    env_path = Path(args.env_file) if args.env_file else ROOT / ".env"
    if not env_path.exists():
        raise Refused(f"{env_path} does not exist")
    env_path_text = env_path.read_text()
    write_env(env_path, set_env(env_path_text, {VOLUME_VARIABLE: volume, IMAGE_VARIABLE: image.reference}))
    docker.log(f"{env_path}: {VOLUME_VARIABLE}={volume}, {IMAGE_VARIABLE}={image.version} ({image.reference})")
    if running:
        docker.log(f"note: {', '.join(running)} still mount {name}")
    if to == "rollback":
        docker.log(
            "Rolled back in .env: `just deploy` starts v18.6.1 on the PostgreSQL 18 volume. Anything written on PostgreSQL 19 since cutover is not "
            f"in it and is lost. {TARGET_VOLUME} is kept; remove it only once you will not cut over from it again ({DOCS}, Rollback)."
        )
    else:
        docker.log(f"Cut over in .env: `just deploy` starts {PG19.version} on {TARGET_VOLUME}. {SOURCE_VOLUME} is kept for the rollback ({DOCS}).")
    return DONE


# --- command line ------------------------------------------------------------------------------


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="pg-upgrade", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name, helptext in (
        ("run", "check, snapshot, pg_upgrade --check and --copy into postgres19_data, verify, schema-init"),
        ("cutover", "point .env at postgres19_data and v19.0.3"),
        ("rollback", "point .env back at postgres_data and v18.6.1"),
    ):
        command = sub.add_parser(name, help=helptext)
        command.add_argument("--dev", action="store_true", help="the development stack (Compose's default files) instead of the production overlay")
        command.add_argument(
            "-f", "--file", action="append", default=[], dest="files", help="compose file (repeatable; appended to the default files)"
        )
        command.add_argument("--env-file", help="the .env to read (and, for cutover and rollback, write); compose --env-file")
        command.add_argument("-p", "--project-name", help="compose --project-name")
        if name == "run":
            command.add_argument("--backup-record", required=True, help="file recording the backup: tool, timestamp, size, checksum, location")
            command.add_argument("--check-only", action="store_true", help="stop after pg_upgrade --check; copy nothing")
            command.add_argument("--report", help="write the timings and facts as JSON here")
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    environ: Mapping[str, str] | None = None,
    now: datetime | None = None,
) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    environ = dict(os.environ if environ is None else environ)
    env_path = Path(args.env_file) if args.env_file else ROOT / ".env"
    env_values = stores.read_env(env_path)
    try:
        configured = stores.read_stores(env_values, environ)
    except stores.StoreConfigError as error:
        print(f"refused: {error}", file=sys.stderr)
        return REFUSED
    stack = Stack(stack_files(args.dev, args.files, configured), args.env_file, args.project_name, environ)
    docker = Docker(runner or subprocess.run, log=lambda line: print(line, flush=True))
    try:
        if args.command == "run":
            return run(args, docker, stack, env_values, now or datetime.now(timezone.utc))
        return switch(args, docker, stack, args.command)
    except Refused as error:
        print(f"refused: {error}", file=sys.stderr)
        return REFUSED
    except StepFailed as error:
        print(f"failed: {error}", file=sys.stderr)
        return FAILED
    except KeyboardInterrupt:
        print(f"interrupted: the stack still points at {SOURCE_VOLUME}, whose data pg_upgrade --copy does not modify", file=sys.stderr)
        return FAILED


if __name__ == "__main__":
    sys.exit(main())
