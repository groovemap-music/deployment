"""The logic behind `just deploy` (scripts/deploy.sh): preflight, .env sizing, the override check,
the profile switch, and the endpoint summary.

The shell script owns the sequence; everything here that needs a decision lives in Python so it
can be tested without a Docker host. Every Docker call goes through an injectable runner, and
nothing here starts, stops or changes a container.

Minimums, and where they come from:

- Memory, production overlay: refuse below 16 GB, warn below 32 GB. Both databases are sized from
  total memory: Neo4j's heap and page cache (`neo4j_sizing`) and PostgreSQL's shared_buffers,
  effective_cache_size and maintenance_work_mem (`postgres_sizing`). `memory_budget` adds what
  that allocates to the other services' measured peak (`OTHER_SERVICES_GB`) and keeps
  `OS_RESERVE_GB` for the OS; at 16 GB that is 8 + 2 + 0.25 + 4 + 1 GB. The budget is arithmetic,
  not a measurement: no host near the minimum has run a full import (docs/homelab.md). From 64 GB
  both formulas reproduce the overlay's defaults (Neo4j 8g, 16g, 48G; PostgreSQL 6GB, 18GB, 1GB),
  except Neo4j's transaction cap, which comes out at 5g there, below the heap, where the
  overlay's 8G is not.
- Memory, base stack (--dev): refuse below 8 GB, warn below 16 GB. docker-compose.yml fixes Neo4j
  at a 2 GiB heap and 1 GiB page cache, and the full import still runs.
- Disk, fresh install, per filesystem: each data volume is resolved from the rendered Compose
  config (`resolve_locations`), the volumes are grouped by the filesystem they land on, and each
  filesystem needs the sum of its volumes' shares (`DATA_VOLUMES`): refuse below the minimums,
  warn below the recommended sizes. With nothing relocated everything lands on Docker's data
  root and the shares add up to 310 GB minimum and 450 GB recommended. These are measured, not
  estimated (lux, 2026-11-06/07): PostgreSQL 252 GB, Neo4j 61 GB, musicbrainz_data 39.6 GB,
  ~11.3 GB Discogs dump; images, layers, logs and the small volumes take the rest on the data
  root. The minimum covers Discogs alone (musicbrainz_data's share is 0); the recommended size
  adds MusicBrainz and about 20% headroom over the measured 373 GB.
- Disk, existing deployment: the data is already on disk, so only warn below 20 GB free on any of those filesystems.

Memory is judged twice. Total is what Docker reports (`docker info` MemTotal), which on Docker
Desktop is the VM's share, not the host's; a machine sold as 16 GB reports a little less, so total
rounds up to whole gigabytes before comparing. Available is what is free now, read from the
source that fits the engine, and the message names which one it used: the host's MemAvailable
(/proc/meminfo) for a local Linux engine, the Docker Desktop VM's total minus what its running
containers use (`docker stats`), and nothing for a remote engine, which has total only. Below the
minimum, available memory refuses just like total does, except when GrooveMap already runs here:
then the running stack holds that memory, so a shortfall only warns.
"""

from __future__ import annotations

import argparse
import base64
import importlib.util
import ipaddress
import json
import math
import os
import platform
import posixpath
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import urllib.parse
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence


ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"
TEMPLATE = ROOT / ".env.example"
SECRETS_DIR = ROOT / "secrets"


def load_script(name: str, filename: str) -> Any:
    """Import a sibling script by path, as env-init.py does: these run without the repository on sys.path."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# The store-access layer shared with scripts/discogs_import_status.py: store modes, overlays, psql routing.
stores = load_script("groovemap_stores", "stores.py")

GIB = 1024**3
PROFILE = "musicbrainz"
CONTAINER_PREFIX = "groovemap-"

# (refuse below, warn below), in GB of memory available to Docker.
RAM_MINIMUMS = {"prod": (16, 32), "dev": (8, 16)}
DISK_LOW_GB = 20
COMPOSE_MIN_MAJOR = 2

# docker-compose.prod.yml's defaults: heap + page cache = 24 GB inside a 48G container limit.
PROD_NEO4J_GB = 24
PROD_HEAP_GB = 8
# Neo4j's transaction memory cap lives inside the heap, so it has to stay below it to bound anything.
TRANSACTION_SHARE = 0.7

SIZING_KEYS = ("NEO4J_HEAP_SIZE", "NEO4J_PAGECACHE_SIZE", "NEO4J_MEMORY_LIMIT", "NEO4J_TRANSACTION_MEMORY_MAX")
SIZING_MARKER = "# Neo4j sizing written by just deploy"

# docker-compose.prod.yml's PostgreSQL defaults: shared_buffers=6GB, effective_cache_size=18GB,
# maintenance_work_mem=1GB. Hosts below 64 GB get less of each (`postgres_sizing`).
PROD_PG_SHARED_BUFFERS_GB = 6
PROD_PG_CACHE_GB = 18
PROD_PG_MAINTENANCE_MB = 1024
# The other services' peaks added up on lux's full load (docs/homelab.md "Hardware and sizing"):
# about 3.6 GiB, rounded up.
OTHER_SERVICES_GB = 4
# What the budget keeps back for the OS, besides the stack's own allocations.
OS_RESERVE_GB = 1
PG_SIZING_KEYS = ("POSTGRES_SHARED_BUFFERS", "POSTGRES_EFFECTIVE_CACHE_SIZE", "POSTGRES_MAINTENANCE_WORK_MEM")
PG_SIZING_MARKER = "# PostgreSQL sizing written by just deploy"
PROFILE_MARKER = "# Enabled by just deploy once the Discogs import finished"
BASE_URL_MARKER = "# Written by just deploy: the public Explore origin used in email links"

# Every published host port: (variable, default, bind group in prod, bind group in the base
# stack, what it publishes). docs/configuration.md "Host ports and bind addresses".
PORTS = (
    ("GRAFANA_HOST_PORT", 3000, "grafana", "web", "Grafana"),
    ("API_HOST_PORT", 8004, "web", "web", "Catalog API"),
    ("API_HEALTH_HOST_PORT", 8005, "internal", "web", "Catalog API health"),
    ("DASHBOARD_HOST_PORT", 8003, "web", "web", "Operations console"),
    ("EXPLORE_HOST_PORT", 8006, "web", "web", "Graph Explorer"),
    ("EXPLORE_HEALTH_HOST_PORT", 8007, "internal", "web", "Graph Explorer health"),
    ("POSTGRES_HOST_PORT", 5433, "data", "data", "PostgreSQL"),
    ("NEO4J_HTTP_HOST_PORT", 7474, "data", "data", "Neo4j Browser"),
    ("NEO4J_BOLT_HOST_PORT", 7687, "data", "data", "Neo4j Bolt"),
    ("RABBITMQ_AMQP_HOST_PORT", 5672, "data", "data", "RabbitMQ AMQP"),
    ("RABBITMQ_MANAGEMENT_HOST_PORT", 15672, "data", "data", "RabbitMQ management"),
    ("RABBITMQ_METRICS_HOST_PORT", 15692, "internal", "internal", "RabbitMQ metrics"),
    ("VALKEY_HOST_PORT", 6379, "internal", "data", "Valkey"),
    ("VICTORIA_METRICS_HOST_PORT", 8428, "internal", "data", "VictoriaMetrics"),
    ("VICTORIA_TRACES_HOST_PORT", 10428, "internal", "data", "VictoriaTraces"),
)
BIND_ADDRESSES = {
    "web": ("WEB_BIND_ADDRESS", ""),
    "data": ("DATA_BIND_ADDRESS", ""),
    "internal": ("INTERNAL_BIND_ADDRESS", "127.0.0.1"),
    "grafana": ("GRAFANA_BIND_ADDRESS", "127.0.0.1"),
}
# docker-compose.prod.yml narrows these groups' defaults; the base stack publishes them on every interface.
PROD_BIND_DEFAULTS = {"data": "127.0.0.1"}
WILDCARDS = ("", "0.0.0.0", "::", "[::]")  # noqa: S104 - matching Compose's wildcard binds, not binding one

OVERRIDE_FILE = "docker-compose.override.yml"
# The services published on DATA_BIND_ADDRESS or INTERNAL_BIND_ADDRESS (the "data" and "internal"
# groups in PORTS, plus nothing else); only .env moves their ports.
DATA_TIER = ("postgres", "neo4j", "rabbitmq", "valkey", "victoria-metrics", "victoria-traces")
# What an override must leave alone on every service of the stack, and why.
OVERRIDE_FIXED = (
    ("image", "images come only from the reviewed digests in .env (`just env-init`), never a tag or `latest`"),
    ("build", "the stack runs the released images; it never builds them"),
    ("platform", "GrooveMap's images are multi-arch indexes: every engine pulls its native build, so nothing may pin a platform"),
    ("container_name", "just deploy finds the stack by its groovemap-* container names"),
    ("profiles", "only just deploy turns on the musicbrainz profile, once the Discogs import gate reports complete"),
)
OVERRIDE_DATA_TIER_FIXED = ("ports", "network_mode")
# Host-specific keys that would still expose the data tier: a reverse-proxy network, Traefik TCP
# router labels, or a hosts entry that redirects a peer. Data-tier services get none of them.
OVERRIDE_DATA_TIER_ISOLATED = (
    ("networks", "a data-tier service stays on the groovemap network only; never attach it to a reverse-proxy network"),
    ("labels", "reverse-proxy labels (Traefik TCP routers included) could publish the data tier; route only explore, dashboard and grafana"),
    ("extra_hosts", "hosts entries could redirect the data tier's peers"),
)
# How a service finds PostgreSQL and Valkey (the optional prefix covers EMBEDDING_PIPELINE_POSTGRES_*), including libpq's
# own PG* variables that the store check, the gate and the latch probe use, and the console's Valkey health address.
# POSTGRES_HOST_PORT and VALKEY_HOST_PORT publish a port on the host and are not matched.
STORE_CONNECTION = re.compile(
    r"^(?:[A-Z0-9]+_)*(?:POSTGRES_(?:HOST|PORT|DATABASE|USERNAME)|VALKEY_(?:HOST|PORT|HEALTH_ADDRESS)|PG(?:HOST|HOSTADDR|PORT|SERVICE))(?:_FILE)?$"
)
STORE_SECRET = re.compile(r"^(?:postgres|valkey)_")
EXTERNAL_STORES_EPIC = "gm-deployment-e1uh"
EXTERNAL_STORES_HINT = (
    "An existing PostgreSQL or Valkey is reached only through the supported external-stores mode (GROOVEMAP_POSTGRES=external or "
    "GROOVEMAP_VALKEY=external in .env, which adds docker-compose.external-*.yml), never through the override: the deploy gate and "
    "its probes follow that mode, so a service rewired here would leave the Discogs-before-MusicBrainz gate reading a database "
    f"nothing writes to. Remove it. See docs/homelab.md, Existing PostgreSQL and Valkey ({EXTERNAL_STORES_EPIC}). This rule has no opt-in."
)
# Services the override adds need a sha256 digest, and may publish ports or join groovemap only
# when named in this variable (in .env or the shell), comma-separated.
OVERRIDE_ALLOW_VARIABLE = "OVERRIDE_ALLOW_SERVICES"
DIGEST_PINNED = re.compile(r"@sha256:[0-9a-f]{64}$")
STACK_NETWORK = "groovemap"
# The only keys an override-only service may set without an OVERRIDE_ALLOW_SERVICES opt-in.
# ports, network_mode and build have their own rules (and their own messages) below.
OVERRIDE_NEW_SERVICE_KEYS = frozenset(
    {
        "image", "command", "entrypoint", "environment", "env_file", "labels", "networks", "restart", "healthcheck", "logging",
        "user", "working_dir", "read_only", "tmpfs", "init", "stop_grace_period", "deploy", "container_name", "depends_on", "volumes",
        "ports", "network_mode", "build",
    }
)  # fmt: skip
OVERRIDE_NEW_SERVICE_DEPLOY_KEYS = frozenset({"resources"})
# Keys that give a container more of the host than the base file does; adding or changing one
# on a service of the stack stops, with no opt-in.
OVERRIDE_HOST_ACCESS_KEYS = (
    "privileged", "cap_add", "devices", "security_opt", "pid", "ipc", "uts", "cgroup", "cgroup_parent", "userns_mode", "volumes_from",
    "device_cgroup_rules", "sysctls", "runtime", "isolation", "group_add",
)  # fmt: skip
# Host paths no override mount (or bind-backed named volume) may expose, with everything under
# them and everything above them (mounting /var/lib or /run reaches the sockets below).
OVERRIDE_SENSITIVE_PATHS = (
    "/var/run/docker.sock", "/run/docker.sock", "/var/run/podman", "/run/podman", "/var/run/containerd", "/run/containerd",
    "/var/lib/docker", "/var/lib/containerd", "/var/lib/podman", "/var/lib/containers", "/proc", "/sys", "/dev", "/etc", "/root", "/boot",
)  # fmt: skip
# Rootless engines keep their sockets under /run/user/<uid>.
ROOTLESS_SOCKET = re.compile(r"^/run/user/\d+/(docker|podman|containerd)")


@dataclass(frozen=True)
class DataVolume:
    """A volume the disk check places, and its share of the documented sizes, in GB."""

    name: str
    service: str
    target: str
    minimum_gb: int
    recommended_gb: int


# Where each large volume is mounted, and its share, from the measured first load on lux
# (2026-11-06/07, docs/homelab.md "Hardware and sizing"). Measured after Discogs and MusicBrainz:
# PostgreSQL 252 GB (43 GB of it the musicbrainz schema), Neo4j 59 GB store plus 2.1 GB
# transactions, musicbrainz_data 39.6 GB, discogs_data ~11.3 GB, RabbitMQ 0.25 GB. The minimums
# cover a Discogs-only install (PostgreSQL 252 - 43 = 209 GB, rounded up to 220; Neo4j's split
# between the two sources was not measured, so it keeps the full 65 GB). The recommended sizes
# are the measured totals plus about 15-25% headroom for dump growth, bloat and WAL.
DATA_VOLUMES = (
    DataVolume("postgres_data", "postgres", "/var/lib/postgresql/data", 220, 292),
    DataVolume("neo4j_data", "neo4j", "/data", 65, 80),
    DataVolume("discogs_data", "extractor-discogs", "/discogs-data", 12, 15),
    DataVolume("musicbrainz_data", "extractor-musicbrainz", "/musicbrainz-data", 0, 50),
    DataVolume("victoria_metrics_data", "victoria-metrics", "/victoria-metrics-data", 2, 2),
    DataVolume("rabbitmq_data", "rabbitmq", "/var/lib/rabbitmq", 2, 2),
)
# Always on Docker's data root: images (several GB), container layers, logs and the small volumes.
DOCKER_ROOT_SHARE = DataVolume("images and the small volumes", "", "", 9, 9)


# --- .env reading and writing ----------------------------------------------------------


# The one .env reader, shared with scripts/discogs_import_status.py through scripts/stores.py.
ASSIGNMENT: re.Pattern[str] = stores.ASSIGNMENT
parse_env: Callable[[str], dict[str, str]] = stores.parse_env
read_env: Callable[[Path], dict[str, str]] = stores.read_env


def effective(key: str, env_values: Mapping[str, str], environ: Mapping[str, str], default: str = "") -> str:
    """Compose's precedence: the shell environment, then .env; an empty value means the default."""
    value = environ.get(key, env_values.get(key, ""))
    return value or default


def set_env_values(text: str, values: Mapping[str, str], comment: str) -> str:
    """Replace every live assignment of each key in place, appending the keys that have none under `comment`."""
    remaining = dict(values)
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = None if line.lstrip().startswith("#") else ASSIGNMENT.match(line)
        if match and match["key"] in values:
            # Every live assignment, not just the first: Compose uses the last one of a duplicated key.
            lines[index] = f"{match['key']}={values[match['key']]}"
            remaining.pop(match["key"], None)
    if remaining:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(comment)
        lines.extend(f"{key}={value}" for key, value in remaining.items())
    return "\n".join(lines) + "\n"


# .env holds API keys and passwords, so a file this code creates is private; an existing one keeps its mode.
ENV_MODE = 0o600


def env_mode(path: Path) -> int:
    """The mode a rewrite of `path` keeps: the existing file's, or ENV_MODE for a new file."""
    return stat.S_IMODE(path.stat().st_mode) if path.exists() else ENV_MODE


def write_env_text(path: Path, text: str) -> None:
    """Replace `path` with `text` atomically: a same-directory temp file, its mode set explicitly (the umask does not apply), then os.replace."""
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        os.fchmod(fd, env_mode(path))
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        Path(temp).replace(path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def write_new_env_text(path: Path, text: str, mode: int) -> None:
    """Create `path` exclusively with `text` and exactly `mode`, for a backup that must not overwrite anything."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, ENV_MODE)
    with os.fdopen(fd, "w") as handle:
        os.fchmod(handle.fileno(), mode)
        handle.write(text)


# --- the image pins in an existing .env ----------------------------------------------------

# A .env deploy did not write can lack the image pins: the preflight's port hint ("set
# API_HOST_PORT to a free port in .env") leads a first-time operator to create one holding only
# that line, and `cp .env.example .env` copies the unfilled placeholders. Kept as it is, every
# Compose call fails on the missing pins, and the PostgreSQL data check reports a symptom of that
# instead. So deploy reads the pins before anything else: none set means the file is the
# operator's own values and nothing more, which env-init's in-place merge completes without
# touching a line already there; some set means an older .env, which only a deliberate upgrade
# (`just env-init`, which also moves every existing pin) may change.

# Exit status of `env-images` when .env holds no image pin at all, so deploy completes it with env-init.
ENV_IMAGES_NONE = 10
ENV_INIT_COMMAND = "`just env-init` (or `python3 scripts/env-init.py`)"
# The digest .env.example ships for every image, which env-init replaces with the reviewed one.
IMAGE_PLACEHOLDER_DIGEST = "@sha256:REPLACE_WITH_64_HEX_CHARACTERS"


def template_image_keys(template_text: str) -> list[str]:
    """The `*_IMAGE` keys .env.example assigns (not those in comments), in its order."""
    keys = []
    for line in template_text.splitlines():
        match = None if line.lstrip().startswith("#") else ASSIGNMENT.match(line)
        if match and match["key"].endswith("_IMAGE") and match["key"] not in keys:
            keys.append(match["key"])
    return keys


def unset_images(keys: Iterable[str], env_values: Mapping[str, str], environ: Mapping[str, str]) -> list[str]:
    """The image keys Compose would see empty or still holding the template's placeholder digest."""
    return [key for key in keys if not (value := effective(key, env_values, environ)) or value.endswith(IMAGE_PLACEHOLDER_DIGEST)]


def env_images_finding(keys: Sequence[str], env_values: Mapping[str, str], environ: Mapping[str, str]) -> Finding | None:
    """None when every image is pinned; a stop when only some are (an older .env); ENV_IMAGES_NONE's case is the caller's."""
    unset = unset_images(keys, env_values, environ)
    if not unset or len(unset) == len(keys):
        return None
    return Finding(
        "stop",
        f".env pins {len(keys) - len(unset)} of the {len(keys)} images .env.example lists; these have no reviewed digest: {', '.join(unset)}",
        f"Run {ENV_INIT_COMMAND}, which adds them and moves every image to the reviewed digests "
        "while keeping your other lines, then re-run. It keeps the previous file as .env.<timestamp>.bak.",
    )


# --- sizing (pure) ---------------------------------------------------------------------


@dataclass(frozen=True)
class Sizing:
    """Neo4j memory for the production overlay, in whole GB."""

    heap: int
    pagecache: int
    limit: int
    transaction: int

    def env(self) -> dict[str, str]:
        return {
            "NEO4J_HEAP_SIZE": f"{self.heap}g",
            "NEO4J_PAGECACHE_SIZE": f"{self.pagecache}g",
            "NEO4J_MEMORY_LIMIT": f"{self.limit}G",
            "NEO4J_TRANSACTION_MEMORY_MAX": f"{self.transaction}g",
        }


def nominal_gb(mem_bytes: int) -> int:
    """Memory as sold: firmware and the kernel keep some back, so round up to whole GB."""
    return max(1, math.ceil(mem_bytes / GIB))


def neo4j_sizing(total_gb: int) -> Sizing:
    """Size Neo4j from total memory T (GB).

    - Neo4j gets half of memory for heap + page cache, capped at the overlay's 24 GB.
    - A third of that is heap (at least 1, at most the overlay's 8), the rest page cache.
    - The container limit is twice heap + page cache (the overlay's 48G at the cap), but leaves
      4 GB of the host for everything else and always 1 GB above heap + page cache.
    - The transaction memory cap is `transaction_max_gb(heap)`.

    At 16 GB that is 2g / 6g / 12G / 1g, at 32 GB 5g / 11g / 28G / 3g, and from 64 GB the
    overlay's 8g / 16g / 48G with a 5g transaction cap.
    """
    neo4j = max(2, min(PROD_NEO4J_GB, total_gb // 2))
    heap = max(1, min(PROD_HEAP_GB, neo4j // 3))
    pagecache = neo4j - heap
    limit = max(neo4j + 1, min(2 * neo4j, total_gb - 4))
    return Sizing(heap, pagecache, limit, transaction_max_gb(heap))


def transaction_max_gb(heap_gb: float) -> int:
    """70% of the heap, rounded down to whole GB and at least 1 GB.

    That leaves the rest of the heap for Neo4j itself, so a large transaction is refused instead
    of exhausting the heap (the overlay exits the JVM on OutOfMemoryError). Only a heap of 1 GB
    or less, below the production minimum, gets a cap as large as the heap.
    """
    return max(1, math.floor(heap_gb * TRANSACTION_SHARE))


@dataclass(frozen=True)
class PostgresSizing:
    """PostgreSQL memory for the production overlay: shared buffers and cache hint in GB, maintenance memory in MB."""

    shared_buffers: int
    effective_cache: int
    maintenance_mb: int

    def env(self) -> dict[str, str]:
        maintenance = f"{self.maintenance_mb // 1024}GB" if self.maintenance_mb % 1024 == 0 else f"{self.maintenance_mb}MB"
        return {
            "POSTGRES_SHARED_BUFFERS": f"{self.shared_buffers}GB",
            "POSTGRES_EFFECTIVE_CACHE_SIZE": f"{self.effective_cache}GB",
            "POSTGRES_MAINTENANCE_WORK_MEM": maintenance,
        }


def postgres_sizing(total_gb: int) -> PostgresSizing:
    """Size PostgreSQL from total memory T (GB), beside the Neo4j that `neo4j_sizing(T)` gives.

    - shared_buffers = an eighth of T, at least 1 GB and at most the overlay's 6 GB.
    - maintenance_work_mem = 16 MB per GB of T (a 64th), at most the overlay's 1 GB. Each of
      autovacuum's workers may take this much, so it scales with the host too.
    - effective_cache_size is a planner hint, not an allocation: the memory nothing else claims,
      that is T less Neo4j's heap and page cache, the other services and the OS reserve. It is
      at least shared_buffers and at most the overlay's 18 GB.

    At 16 GB that is 2GB / 3GB / 256MB, at 32 GB 4GB / 11GB / 512MB, and from 64 GB the
    overlay's 6GB / 18GB / 1GB.
    """
    neo4j = neo4j_sizing(total_gb)
    shared_buffers = max(1, min(PROD_PG_SHARED_BUFFERS_GB, total_gb // 8))
    maintenance = max(64, min(PROD_PG_MAINTENANCE_MB, 16 * total_gb))
    unclaimed = total_gb - neo4j.heap - neo4j.pagecache - OTHER_SERVICES_GB - OS_RESERVE_GB
    effective_cache = max(shared_buffers, min(PROD_PG_CACHE_GB, unclaimed))
    return PostgresSizing(shared_buffers, effective_cache, maintenance)


@dataclass(frozen=True)
class MemoryBudget:
    """What the production stack allocates on a host of `total` GB, in GB, by the two sizing formulas."""

    total: int
    neo4j: int
    postgres: float
    other_services: int
    os_reserve: int

    @property
    def allocated(self) -> float:
        return self.neo4j + self.postgres + self.other_services + self.os_reserve

    @property
    def headroom(self) -> float:
        """What is left for PostgreSQL's per-query memory (work_mem), Neo4j's own overhead and the OS page cache."""
        return self.total - self.allocated


def memory_budget(total_gb: int) -> MemoryBudget:
    """Add up the stack's planned memory: Neo4j's heap and page cache, PostgreSQL's shared buffers
    and maintenance memory, the other services' measured peak, and the OS reserve."""
    neo4j = neo4j_sizing(total_gb)
    postgres = postgres_sizing(total_gb)
    return MemoryBudget(
        total_gb, neo4j.heap + neo4j.pagecache, postgres.shared_buffers + postgres.maintenance_mb / 1024, OTHER_SERVICES_GB, OS_RESERVE_GB
    )


MEMORY_UNITS = {"": 1, "k": 1024, "m": 1024**2, "g": GIB}
MEMORY_VALUE = re.compile(r"^(?P<amount>\d+(?:\.\d+)?)(?P<unit>[kKmMgG]?)$")


def memory_gb(value: str) -> float | None:
    """A Neo4j memory setting ("2G", "4096m", "8589934592") in GB, or None if unreadable."""
    match = MEMORY_VALUE.match(value.strip())
    if not match:
        return None
    return float(match["amount"]) * MEMORY_UNITS[match["unit"].lower()] / GIB


def plan_sizing(env_text: str, template_values: Mapping[str, str], sizing: Sizing) -> dict[str, str]:
    """Which sizing values deploy should write: only the ones nobody has chosen.

    A value counts as unset when it is absent or empty, and also when it is still exactly what
    `.env.example` ships (NEO4J_HEAP_SIZE=2G): that line is a base-stack-sized placeholder copied
    by `just env-init`, not a choice for this host, and left alone it would hold the production
    heap at 2 GB beside a 16 GB page cache. Once deploy has written its sizing (the marker comment
    is present) it never rewrites any of it, so an edit after the first run always sticks.

    The transaction cap follows the heap that will actually run: when the operator chose the
    heap, the cap is derived from their value rather than from the formula's.
    """
    if SIZING_MARKER in env_text:
        return {}
    current = parse_env(env_text)
    wanted = sizing.env()
    unset = [key for key in SIZING_KEYS if not current.get(key) or current[key] == template_values.get(key)]
    chosen_heap = memory_gb(current["NEO4J_HEAP_SIZE"]) if "NEO4J_HEAP_SIZE" not in unset else None
    if chosen_heap is not None:
        wanted["NEO4J_TRANSACTION_MEMORY_MAX"] = f"{transaction_max_gb(chosen_heap)}g"
    return {key: wanted[key] for key in unset}


def plan_postgres_sizing(env_text: str, template_values: Mapping[str, str], sizing: PostgresSizing) -> dict[str, str]:
    """Which PostgreSQL sizing values deploy should write: the same rule as `plan_sizing`.

    A value is written only when it is absent, empty or still exactly what `.env.example` ships,
    and never once deploy's own PostgreSQL marker is in .env. The marker is separate from
    Neo4j's, so a deployment sized before PostgreSQL was gets its PostgreSQL values on the next
    run without its Neo4j values being touched.
    """
    if PG_SIZING_MARKER in env_text:
        return {}
    current = parse_env(env_text)
    wanted = sizing.env()
    return {key: wanted[key] for key in PG_SIZING_KEYS if not current.get(key) or current[key] == template_values.get(key)}


def merge_profiles(value: str, profile: str = PROFILE) -> str:
    profiles = [item.strip() for item in value.split(",") if item.strip()]
    return ",".join(profiles if profile in profiles else [*profiles, profile])


def has_profile(value: str, profile: str = PROFILE) -> bool:
    return profile in (item.strip() for item in value.split(","))


def project_name(explicit: str | None, env_values: Mapping[str, str], environ: Mapping[str, str], root: Path = ROOT) -> str:
    """The Compose project name: -p, then COMPOSE_PROJECT_NAME, then the normalized directory name."""
    name = explicit or effective("COMPOSE_PROJECT_NAME", env_values, environ) or root.name
    return re.sub(r"^[^a-z0-9]+", "", re.sub(r"[^a-z0-9_-]", "", name.lower()))


# --- preflight (pure decisions) --------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    """One preflight result. `level` is ok, warn, confirm (a note to read) or stop."""

    level: str
    message: str
    hint: str = ""
    # A resource shortfall that --force may override; nothing else can be forced.
    forcible: bool = False


def check_engine(info: Mapping[str, Any] | None, error: str) -> Finding:
    if info is None:
        return Finding(
            "stop", f"Docker Engine is not reachable: {error}", "Install Docker Engine and start it; on Linux add yourself to the docker group."
        )
    desktop = " (Docker Desktop)" if "Docker Desktop" in str(info.get("OperatingSystem", "")) else ""
    return Finding("ok", f"Docker Engine {info.get('ServerVersion', '?')}{desktop}")


def check_compose(version: str | None) -> Finding:
    hint = "Install the Docker Compose v2 plugin: https://docs.docker.com/compose/install/"
    if version is None:
        return Finding("stop", "Docker Compose v2 (`docker compose`) is not installed", hint)
    match = re.match(r"v?(\d+)\.(\d+)", version.strip())
    if not match:
        return Finding("stop", f"could not read the Docker Compose version from {version.strip()!r}", hint)
    if int(match[1]) < COMPOSE_MIN_MAJOR:
        return Finding("stop", f"Docker Compose {version.strip()} is too old; GrooveMap needs v2 or newer", hint)
    return Finding("ok", f"Docker Compose {version.strip().removeprefix('v')}")


SUPPORTED_ARCHITECTURES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


def check_architecture(arch: str) -> Finding:
    """GrooveMap's images are multi-arch indexes (linux/amd64 and linux/arm64): both run natively."""
    if arch in SUPPORTED_ARCHITECTURES:
        return Finding("ok", f"CPU architecture {arch} (GrooveMap's images run natively)")
    return Finding(
        "stop",
        f"This Docker host is {arch or 'an unknown architecture'}, and GrooveMap's images are published for linux/amd64 and linux/arm64 only.",
        "Run it on an amd64 or arm64 Docker host.",
    )


def check_memory(mem_bytes: int, mode: str, desktop: bool, available_bytes: int | None = None, source: str = "", existing: bool = False) -> Finding:
    """Judge total memory, and available memory when `source` could read it. `existing`: GrooveMap already runs here."""
    refuse, recommended = RAM_MINIMUMS[mode]
    total = nominal_gb(mem_bytes)
    stack = "production stack" if mode == "prod" else "development stack"
    where = " Docker Desktop's VM has this much: raise it in Settings > Resources." if desktop else ""
    if total < refuse:
        return Finding(
            "stop",
            f"Docker has about {total} GB of memory (total, from docker info); the {stack} needs at least {refuse} GB ({recommended} GB recommended; the minimum has not been measured on a host that small).{where}",
            forcible=True,
        )
    if available_bytes is None:
        if total < recommended:
            return Finding("warn", f"Docker has about {total} GB of memory; {recommended} GB is recommended, so the import will be slower.{where}")
        return Finding(
            "ok", f"Memory: about {total} GB total (docker info); available memory cannot be read for this engine, so only the total was checked"
        )
    available = available_bytes / GIB
    figures = f"{total} GB total (docker info), {available:.1f} GiB available ({source})"
    if available < refuse:
        if existing:
            return Finding(
                "warn",
                f"Memory: {figures}, below the {refuse} GB minimum for the {stack}, but GrooveMap is already running here and holds part of it.",
            )
        return Finding(
            "stop",
            f"Memory: {figures}. The {stack} needs at least {refuse} GB available ({recommended} GB recommended); something else is using the rest.{where}",
            "Stop what else runs on this host, or free memory, then re-run.",
            forcible=True,
        )
    if total < recommended or available < recommended:
        return Finding("warn", f"Memory: {figures}; {recommended} GB is recommended, so the import will be slower.{where}")
    return Finding("ok", f"Memory: {figures}")


def check_free(free_bytes: int, label: str, volumes: Sequence[DataVolume], existing: bool) -> Finding:
    """Judge one filesystem against the summed shares of the data volumes that live on it."""
    free = free_bytes // 10**9
    need = sum(volume.minimum_gb for volume in volumes)
    recommended = sum(volume.recommended_gb for volume in volumes)
    names = ", ".join(volume.name for volume in volumes)
    if existing:
        if free < DISK_LOW_GB:
            return Finding("warn", f"Only {free} GB free under {label} ({names}); GrooveMap's data keeps growing, so free some space soon.")
        return Finding("ok", f"Disk: {free} GB free under {label} ({names})")
    if free < need:
        return Finding(
            "stop",
            f"Only {free} GB free under {label}, which holds {names}; they need about {need} GB ({recommended} GB recommended with MusicBrainz).",
            "Free space there, or move the large volumes to a bigger disk with docker-compose.override.yml (docs/homelab.md, Data on a large disk).",
            forcible=True,
        )
    if free < recommended:
        return Finding(
            "warn",
            f"{free} GB free under {label} ({names}): enough for the minimum of {need} GB, but {recommended} GB is recommended.",
        )
    return Finding("ok", f"Disk: {free} GB free under {label} ({names})")


def check_unmeasured(volumes: Sequence[DataVolume], reason: str) -> Finding:
    need = sum(volume.minimum_gb for volume in volumes)
    recommended = sum(volume.recommended_gb for volume in volumes)
    names = ", ".join(volume.name for volume in volumes)
    return Finding(
        "warn",
        f"Could not measure free disk space for {names} ({reason}); make sure there is about {need} GB free "
        f"for them and {recommended} GB with MusicBrainz.",
    )


@dataclass(frozen=True)
class Port:
    variable: str
    label: str
    address: str
    port: int


# The published port of each store; an external store's container never starts, so it publishes nothing.
STORE_PORTS = {"postgres": "POSTGRES_HOST_PORT", "valkey": "VALKEY_HOST_PORT"}
# The same for the monitoring services shared monitoring omits (node-exporter and cAdvisor publish none).
MONITORING_PORTS = ("GRAFANA_HOST_PORT", "VICTORIA_METRICS_HOST_PORT", "VICTORIA_TRACES_HOST_PORT")


def configured_ports(mode: str, env_values: Mapping[str, str], environ: Mapping[str, str], skip: Iterable[str] = ()) -> list[Port]:
    """The host ports this stack will publish, on the addresses it will bind, except the variables in `skip`."""
    ports = []
    skipped = set(skip)
    for variable, default, prod_group, dev_group, label in PORTS:
        if variable in skipped:
            continue
        bind_variable, bind_default = BIND_ADDRESSES[prod_group if mode == "prod" else dev_group]
        if mode == "prod":
            bind_default = PROD_BIND_DEFAULTS.get(prod_group, bind_default)
        value = effective(variable, env_values, environ, str(default))
        try:
            port = int(value)
        except ValueError:
            port = -1
        ports.append(Port(variable, label, effective(bind_variable, env_values, environ, bind_default), port))
    return ports


def omitted_service_ports(env_values: Mapping[str, str], environ: Mapping[str, str]) -> list[str]:
    """The *_HOST_PORT variables of the services an overlay omits: external stores, shared monitoring (none when unreadable)."""
    try:
        configured = stores.read_stores(env_values, environ)
    except stores.StoreConfigError:
        return []
    return [STORE_PORTS[store] for store in configured.external] + (list(MONITORING_PORTS) if configured.shared_monitoring else [])


def check_ports(ports: Iterable[Port], own: set[int], in_use: Callable[[str, int], bool]) -> list[Finding]:
    findings = []
    for port in ports:
        if not 0 < port.port < 65536:
            findings.append(Finding("stop", f"{port.variable} is not a valid port number"))
        elif port.port not in own and in_use(port.address, port.port):
            findings.append(
                Finding(
                    "stop",
                    f"Port {port.port} ({port.label}) is already in use on this host",
                    f"Stop whatever uses it, or set {port.variable} to a free port in .env and re-run "
                    "(with no .env yet, a file holding just that line is enough: deploy adds the rest).",
                )
            )
    if not findings:
        findings.append(Finding("ok", "All configured host ports are free"))
    return findings


def port_in_use(address: str, port: int) -> bool:
    """True if something already listens on, or holds, the address and port Compose will bind."""
    host = "127.0.0.1" if address in WILDCARDS else address.strip("[]")
    try:
        with socket.create_connection((host, port), timeout=0.3) as connection:
            # A loopback connect to a free port can pick that same port as its source and
            # connect to itself; that is no listener.
            if connection.getsockname() != connection.getpeername():
                return True
    except OSError:
        pass
    bind_host = "" if address in WILDCARDS else address.strip("[]")
    family = socket.AF_INET6 if ":" in bind_host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((bind_host, port))
        except OSError:
            return True
    return False


def parse_allowed_services(value: str) -> frozenset[str]:
    """The service names listed in OVERRIDE_ALLOW_SERVICES (comma- or space-separated)."""
    return frozenset(item for item in re.split(r"[,\s]+", value) if item)


def _joins_stack_network(service: Mapping[str, Any], networks: Mapping[str, Any]) -> bool:
    """True when the service is on the groovemap network, by key, by name or through a shared network_mode."""
    stack_names = {STACK_NETWORK, str((networks.get(STACK_NETWORK) or {}).get("name") or STACK_NETWORK)}
    for key in service.get("networks") or {}:
        if key in stack_names or str((networks.get(key) or {}).get("name") or key) in stack_names:
            return True
    # network_mode service:/container:/host shares another namespace; none and bridge stay apart.
    return service.get("network_mode") not in (None, "", "none", "bridge")


def canonical_host_path(path: str) -> str:
    """A host path in one spelling: leading slashes collapsed (POSIX keeps exactly two), then normalized."""
    return posixpath.normpath("/" + path.lstrip("/")) if path.startswith("/") else path


def host_path_forms(path: str, resolve: bool) -> frozenset[str]:
    """The canonical spelling of a host path and, for a local engine, where its symlinks lead.

    realpath resolves the path or its nearest existing parent. It is skipped for a remote
    DOCKER_HOST, whose host paths are not on this machine.
    """
    canonical = canonical_host_path(path)
    if resolve and canonical.startswith("/"):
        return frozenset({canonical, os.path.realpath(canonical)})
    return frozenset({canonical})


def _identity(path: str) -> tuple[int, int] | None:
    """(st_dev, st_ino) of a host path, following symlinks; None when it does not exist.

    Two spellings that name one directory share this identity, whatever their case on a
    case-insensitive filesystem (macOS's default), where realpath keeps the spelling it was given.
    """
    try:
        status = Path(path).stat()
    except OSError:
        return None
    return status.st_dev, status.st_ino


def _identities(path: str) -> list[tuple[int, int]]:
    """The identity of a host path, then of each existing parent up to `/`; nonexistent levels are skipped."""
    found = []
    current = canonical_host_path(path)
    while True:
        identity = _identity(current)
        if identity is not None:
            found.append(identity)
        parent = posixpath.dirname(current)
        if parent == current:
            return found
        current = parent


def _sensitive_identities() -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    """(the sensitive paths themselves, the directories that contain one) as stat identities, for this machine."""
    below: set[tuple[int, int]] = set()
    above: set[tuple[int, int]] = set()
    for bad in OVERRIDE_SENSITIVE_PATHS:
        if (own := _identity(bad)) is not None:
            below.add(own)  # `/` is never listed: every path has it as a parent, so it is only matched as `own`
        above.update(_identities(posixpath.dirname(canonical_host_path(bad))))
    return below, above


def _identity_sensitive(path: str) -> bool:
    """True when the path, or an existing parent of it, is a sensitive path's identity, or the path contains one."""
    below, above = _sensitive_identities()
    own = _identity(path)
    if own is not None and own in above:
        return True
    return any(identity in below for identity in _identities(path))


def _identity_overlap(first: str, second: str) -> bool:
    """True when one path is the other's identity or lies under it, judged by stat identity, whatever the case."""
    first_own, second_own = _identity(first), _identity(second)
    return (second_own is not None and second_own in _identities(first)) or (first_own is not None and first_own in _identities(second))


def sensitive_host_path(path: str, resolve: bool = False) -> bool:
    """True for `/`, a documented sensitive host path, anything under one, or a parent that contains one.

    Both the literal-canonical and the symlink-resolved forms are checked, against the list as
    written and as resolved (macOS keeps /etc under /private). A local engine (`resolve`) also
    compares stat identities, so `/ETC` on a case-insensitive filesystem is `/etc`.
    """
    if not path.startswith("/"):
        return False
    bad_paths = {*OVERRIDE_SENSITIVE_PATHS, *(os.path.realpath(bad) for bad in OVERRIDE_SENSITIVE_PATHS if resolve)}
    for normal in host_path_forms(path, resolve):
        if normal == "/" or ROOTLESS_SOCKET.match(normal) or re.match(r"^/run/user(/\d+)?$", normal):
            return True
        if any(normal == bad or normal.startswith(bad + "/") or bad.startswith(normal + "/") for bad in bad_paths):
            return True
    return resolve and _identity_sensitive(path)


def _mounts(service: Mapping[str, Any]) -> list[dict[str, Any]]:
    """A service's volumes as long-syntax mappings; short strings ("src:target[:mode]") are expanded."""
    mounts = []
    for entry in service.get("volumes") or []:
        if isinstance(entry, dict):
            mounts.append(dict(entry))
            continue
        parts = str(entry).split(":")
        if len(parts) == 1:
            mounts.append({"type": "volume", "target": parts[0]})
            continue
        source = parts[0]
        kind = "bind" if source.startswith(("/", ".", "~")) else "volume"
        mounts.append({"type": kind, "source": source, "target": parts[1]})
    return mounts


def _mount_id(mount: Mapping[str, Any]) -> tuple[str, str, str]:
    return (str(mount.get("type") or "volume"), str(mount.get("source") or ""), str(mount.get("target") or ""))


def _device_path(definition: Mapping[str, Any]) -> str:
    """The normalized host directory a bind-backed named volume (`driver_opts.device`) lives in, or ''."""
    device = str((definition.get("driver_opts") or {}).get("device") or "")
    return canonical_host_path(device) if device.startswith("/") else ""


def _engine_names(key: str, definitions: Mapping[str, Any], project: str) -> set[tuple[str, str]]:
    """What the engine calls a volume: its name (`<project>_<key>` unless named or external) and its device path."""
    definition = definitions.get(key) or {}
    if definition.get("external"):
        name = str(definition.get("name") or key)
    else:
        name = str(definition.get("name") or (f"{project}_{key}" if project else key))
    names = {("volume", name)}
    if _device_path(definition):
        names.add(("path", _device_path(definition)))
    return names


def _overlaps(first: str, second: str, resolve: bool = False) -> bool:
    """True when the paths are the same, or one contains the other, in any spelling: canonical, symlink-resolved,
    and (a local engine) by stat identity, so a case variant of an existing directory still overlaps it."""
    if any(
        one == two or one.startswith(two + "/") or two.startswith(one + "/")
        for one in host_path_forms(first, resolve)
        for two in host_path_forms(second, resolve)
    ):
        return True
    return resolve and first.startswith("/") and second.startswith("/") and _identity_overlap(first, second)


@dataclass
class Ownership:
    """Who owns which engine volume names and host paths, from the base render and the override's relocations."""

    names: dict[tuple[str, str], set[str]]
    paths: dict[tuple[str, str], set[str]]  # (host path, tag of the volume or mount that lives there) -> owners
    resolve: bool = False


def _ownership(before: Mapping[str, Any], after: Mapping[str, Any], resolve: bool = False) -> Ownership:
    project = str(before.get("name") or after.get("name") or "")
    base_definitions, definitions = before.get("volumes") or {}, after.get("volumes") or {}
    owned = Ownership({}, {}, resolve)
    for key in base_definitions:
        for ident in _engine_names(key, base_definitions, project):
            if ident[0] == "volume":
                owned.names.setdefault(ident, set())
    for name, service in (before.get("services") or {}).items():
        targets = set()
        for mount in _mounts(service):
            if mount.get("type", "volume") == "volume" and mount.get("source"):
                key = str(mount["source"])
                targets.add(str(mount.get("target") or ""))
                for ident in _engine_names(key, base_definitions, project):
                    if ident[0] == "volume":
                        owned.names.setdefault(ident, set()).add(name)
                for defs in (base_definitions, definitions):
                    path = _device_path(defs.get(key) or {})
                    if path:
                        owned.paths.setdefault((path, f"volume:{key}"), set()).add(name)
        for mount in _mounts((after.get("services") or {}).get(name) or {}):
            if mount.get("type") == "bind" and str(mount.get("target") or "") in targets and mount.get("source"):
                owned.paths.setdefault((canonical_host_path(str(mount["source"])), f"bind:{name}:{mount.get('target')}"), set()).add(name)
    return owned


def _check_path_collisions(owned: Ownership) -> list[Finding]:
    """Two different volumes (of different services) may not live in overlapping host directories."""
    findings = []
    entries = sorted(owned.paths.items())
    for index, ((first, first_tag), first_owners) in enumerate(entries):
        for (second, second_tag), second_owners in entries[index + 1 :]:
            if first_tag != second_tag and not first_owners & second_owners and _overlaps(first, second, owned.resolve):
                findings.append(
                    Finding(
                        "stop",
                        f"{OVERRIDE_FILE} puts the data of {', '.join(sorted(first_owners))} ({first}) "
                        f"and {', '.join(sorted(second_owners))} ({second}) in overlapping host paths",
                        "Give each service its own directory. This rule has no opt-in.",
                    )
                )
    return findings


def _check_volume_definitions(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[Finding]:
    """Stop name, external or driver changes on the stack's own top-level volumes; driver_opts may move them."""
    findings = []
    definitions = after.get("volumes") or {}
    for key, old in (before.get("volumes") or {}).items():
        new = definitions.get(key) or {}
        for field, normal in (("name", lambda v: v), ("external", bool), ("driver", lambda v: v or "local")):
            if normal(old.get(field) if old else None) != normal(new.get(field)):
                findings.append(
                    Finding(
                        "stop",
                        f"{OVERRIDE_FILE} changes {field} of the volume {key}",
                        "Remove it: re-pointing a stack volume at another engine volume could swap or expose its data. "
                        "Only driver_opts (the data's location) may change. This rule has no opt-in.",
                    )
                )
    return findings


def _check_mounts(
    name: str,
    service: Mapping[str, Any],
    previous: Mapping[str, Any],
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    owned: Ownership,
    new: bool,
) -> list[Finding]:
    """Stop mounts that reach the host or another service's data; a service's own volume may move."""
    findings = []
    known = {_mount_id(mount) for mount in _mounts(previous)}
    definitions, base_definitions = after.get("volumes") or {}, before.get("volumes") or {}
    project = str(before.get("name") or after.get("name") or "")
    who = f"{name} service" if new else name
    sensitive = "host paths such as the Docker socket, /etc, /proc or /"

    def path_owner(path: str) -> tuple[str, set[str]] | None:
        for (other, _tag), owners in sorted(owned.paths.items()):
            if _overlaps(path, other, owned.resolve) and name not in owners:
                return other, owners
        return None

    for mount in _mounts(service):
        kind, source, _ = _mount_id(mount)
        fresh = _mount_id(mount) not in known
        if kind == "bind":
            if fresh and sensitive_host_path(source, owned.resolve):
                findings.append(
                    Finding("stop", f"{OVERRIDE_FILE} mounts the sensitive host path {source} into {who}", _volume_hint(new, name, sensitive))
                )
            elif fresh and (clash := path_owner(source)):
                findings.append(
                    Finding(
                        "stop",
                        f"{OVERRIDE_FILE} mounts the host path {source}, where the data of {', '.join(sorted(clash[1]))} lives ({clash[0]}), into {who}",
                        _volume_hint(new, name, "another service's data directory"),
                    )
                )
        elif kind == "volume":
            definition = definitions.get(source) or {}
            if fresh or definition != (base_definitions.get(source) or {}):
                for ident in sorted(_engine_names(source, definitions, project)):
                    if ident[0] == "volume" and ident in owned.names and name not in owned.names[ident]:
                        holders = ", ".join(sorted(owned.names[ident])) or "no service"
                        alias = f" as {source}" if ident[1] not in (source, f"{project}_{source}") else ""
                        findings.append(
                            Finding(
                                "stop",
                                f"{OVERRIDE_FILE} mounts the stack volume {ident[1]}{alias} (used by {holders}) into {who}",
                                _volume_hint(new, name, "another service's data volume"),
                            )
                        )
                device = _device_path(definition)
                if device and sensitive_host_path(device, owned.resolve):
                    findings.append(
                        Finding(
                            "stop",
                            f"{OVERRIDE_FILE} backs the volume {source} of {who} with the sensitive host path {device}",
                            _volume_hint(new, name, sensitive),
                        )
                    )
                elif device and (clash := path_owner(device)):
                    findings.append(
                        Finding(
                            "stop",
                            f"{OVERRIDE_FILE} backs the volume {source} of {who} with {device}, "
                            f"where the data of {', '.join(sorted(clash[1]))} lives ({clash[0]})",
                            _volume_hint(new, name, "another service's data directory"),
                        )
                    )
        elif kind != "tmpfs":
            findings.append(
                Finding(
                    "stop",
                    f"{OVERRIDE_FILE} mounts a {kind} volume into {who}",
                    _volume_hint(new, name, "mount types other than volume, bind and tmpfs"),
                )
            )
    return findings


def _volume_hint(new: bool, name: str, what: str) -> str:
    if new:
        return f"An added service may not mount {what}. If {name} must (a backup sidecar, say), add it to {OVERRIDE_ALLOW_VARIABLE} in .env (comma-separated service names), then re-run."
    return f"An override may relocate a service's own data volume, but not mount {what}. This rule has no opt-in."


def _check_new_service(
    name: str, service: Mapping[str, Any], networks: Mapping[str, Any], allowed: frozenset[str], mounts: list[Finding] | None = None
) -> list[Finding]:
    optin = f"To allow it, add {name} to {OVERRIDE_ALLOW_VARIABLE} in .env (comma-separated service names), then re-run"
    findings = []
    image = str(service.get("image") or "")
    if not DIGEST_PINNED.search(image):
        findings.append(
            Finding(
                "stop",
                f"{OVERRIDE_FILE} adds the {name} service with an image that is not pinned by digest ({image or 'no image'})",
                "Pin it as repo@sha256:<64 hex digits>; a tag can change under the stack. This rule has no opt-in.",
            )
        )
    if service.get("build"):
        findings.append(Finding("stop", f"{OVERRIDE_FILE} adds the {name} service with a build section", "Use a prebuilt image pinned by digest."))
    if name not in allowed:
        if service.get("ports"):
            findings.append(Finding("stop", f"{OVERRIDE_FILE} adds the {name} service and publishes ports", f"{optin}."))
        if _joins_stack_network(service, networks):
            findings.append(
                Finding(
                    "stop",
                    f"{OVERRIDE_FILE} adds the {name} service on the {STACK_NETWORK} network",
                    f"{optin}. Without it, leave it on the default network (omit networks).",
                )
            )
        for key, value in service.items():
            if key not in OVERRIDE_NEW_SERVICE_KEYS and value:
                findings.append(
                    Finding("stop", f"{OVERRIDE_FILE} adds the {name} service with {key}, which an added service may not set", f"{optin}.")
                )
        extra = set(service.get("deploy") or {}) - OVERRIDE_NEW_SERVICE_DEPLOY_KEYS
        if extra:
            findings.append(
                Finding(
                    "stop", f"{OVERRIDE_FILE} adds the {name} service with deploy.{sorted(extra)[0]}, which an added service may not set", f"{optin}."
                )
            )
        findings += mounts or []
    return findings


def _check_data_tier_networks(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[Finding]:
    """Stop an override that redefines a network a data-tier service uses; only its ipam may change."""
    used = {
        key
        for render in (before, after)
        for name, service in (render.get("services") or {}).items()
        if name in DATA_TIER
        for key in service.get("networks") or {}
    }
    findings = []
    for key in sorted(used):
        new = (after.get("networks") or {}).get(key) or {}
        old = (before.get("networks") or {}).get(key) or {}
        changed = sorted(field for field in set(old) | set(new) if field != "ipam" and old.get(field) != new.get(field))
        if changed:
            findings.append(
                Finding(
                    "stop",
                    f"{OVERRIDE_FILE} changes {', '.join(changed)} of the {key} network used by the data tier",
                    "Remove it: redefining the network could move the data tier onto a proxy or external network. "
                    "Only its ipam (subnet) may change. This rule has no opt-in.",
                )
            )
    return findings


def _secret_sources(service: Mapping[str, Any]) -> dict[str, str]:
    """Secret target -> source name for a rendered service (short-form entries are their own target)."""
    mapping = {}
    for secret in service.get("secrets") or []:
        pair = secret if isinstance(secret, dict) else {"source": secret}
        source = str(pair.get("source") or "")
        mapping[str(pair.get("target") or source)] = source
    return mapping


def _check_external_stores(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[Finding]:
    """Stop an override that rewires a stack service's PostgreSQL or Valkey connection or credential secret.

    The render inlines env_file into environment, so comparing environment covers both routes.
    """
    findings = []
    rendered = after.get("services") or {}
    for name, service in (before.get("services") or {}).items():
        changed = rendered.get(name)
        if changed is None:
            continue
        old, new = service.get("environment") or {}, changed.get("environment") or {}
        for variable in sorted(v for v in old.keys() | new.keys() if STORE_CONNECTION.match(v) and old.get(v) != new.get(v)):
            findings.append(Finding("stop", f"{OVERRIDE_FILE} changes {variable} on {name}", EXTERNAL_STORES_HINT))
        old_secrets, new_secrets = _secret_sources(service), _secret_sources(changed)
        for target in sorted(old_secrets.keys() | new_secrets.keys()):
            sources = (old_secrets.get(target, ""), new_secrets.get(target, ""))
            if sources[0] != sources[1] and any(STORE_SECRET.match(source) for source in sources):
                findings.append(Finding("stop", f"{OVERRIDE_FILE} changes the {target} secret on {name}", EXTERNAL_STORES_HINT))
    old_top, new_top = before.get("secrets") or {}, after.get("secrets") or {}
    for secret in sorted(k for k in old_top.keys() | new_top.keys() if STORE_SECRET.match(k) and old_top.get(k) != new_top.get(k)):
        findings.append(Finding("stop", f"{OVERRIDE_FILE} changes the {secret} secret", EXTERNAL_STORES_HINT))
    return findings


def check_override(
    before: Mapping[str, Any], after: Mapping[str, Any], allowed: frozenset[str] = frozenset(), resolve: bool = False
) -> list[Finding]:
    """Compare the rendered stack without and with docker-compose.override.yml.

    The override is for host-specific settings: reverse-proxy labels and networks, data on
    another disk, restart policies, the network's subnet. Anything that would bypass the
    reviewed digests, the import gate or the data-tier bind addresses is a stop. Comparing
    Compose's own renders (`config --format json`) judges what the merge does, `!override` and
    `!reset` included, rather than how the file spells it.

    Services the override adds may set only OVERRIDE_NEW_SERVICE_KEYS and may mount only new named
    volumes or non-sensitive host paths unless named in `allowed`; existing services may not gain
    OVERRIDE_HOST_ACCESS_KEYS, sensitive mounts or another service's data volume.

    Services the override adds must be pinned by digest. One that publishes ports or joins the
    groovemap network (a forwarder into the data tier, say) must also be named in `allowed`.
    `resolve` (a local engine) also follows symlinks in every host path; a remote DOCKER_HOST's paths
    are not on this machine, so only the canonical spelling is compared.

    A new service that omits `networks` joins the project's default network, a separate network
    from groovemap, so it passes without an opt-in. That guarantees no route to the stack over
    groovemap only: it says nothing about what the service reaches on the host or the LAN, which
    the key, mount and image rules cover, and it does not hold if the override redefines
    networks (the data-tier network check covers groovemap itself).
    """
    findings = []
    rendered = after.get("services") or {}
    owners = _ownership(before, after, resolve)
    findings += _check_volume_definitions(before, after) + _check_path_collisions(owners)
    for name, service in (before.get("services") or {}).items():
        if name not in rendered:
            findings.append(Finding("stop", f"{OVERRIDE_FILE} removes the {name} service", "Leave the stack's services in place."))
            continue
        changed = rendered[name]
        for key, why in OVERRIDE_FIXED:
            if service.get(key) != changed.get(key):
                findings.append(Finding("stop", f"{OVERRIDE_FILE} changes {key} on {name}", f"Remove it: {why}."))
        if name in DATA_TIER:
            for key in OVERRIDE_DATA_TIER_FIXED:
                if service.get(key) != changed.get(key):
                    findings.append(
                        Finding(
                            "stop",
                            f"{OVERRIDE_FILE} changes {key} on {name}",
                            "Data-tier ports move only with DATA_BIND_ADDRESS, INTERNAL_BIND_ADDRESS and the *_HOST_PORT variables in .env, "
                            "so they stay off the LAN.",
                        )
                    )
            for key, why in OVERRIDE_DATA_TIER_ISOLATED:
                if service.get(key) != changed.get(key):
                    findings.append(Finding("stop", f"{OVERRIDE_FILE} changes {key} on {name}", f"Remove it: {why}."))
        if name not in DATA_TIER and service.get("network_mode") != changed.get("network_mode"):
            findings.append(
                Finding(
                    "stop",
                    f"{OVERRIDE_FILE} changes network_mode on {name}",
                    "Remove it: host, service: and container: modes share another network namespace. This rule has no opt-in.",
                )
            )
        for key in OVERRIDE_HOST_ACCESS_KEYS:
            if changed.get(key) and changed.get(key) != service.get(key):
                findings.append(
                    Finding(
                        "stop",
                        f"{OVERRIDE_FILE} adds {key} to {name}",
                        "Remove it: an override may not widen a stack service's access to the host. This rule has no opt-in.",
                    )
                )
        findings += _check_mounts(name, changed, service, before, after, owners, False)
    findings += _check_data_tier_networks(before, after) + _check_external_stores(before, after)
    for name, service in rendered.items():
        if name not in (before.get("services") or {}):
            mounts = [] if name in allowed else _check_mounts(name, service, {}, before, after, owners, True)
            findings += _check_new_service(name, service, after.get("networks") or {}, allowed, mounts)
    if not findings:
        findings.append(Finding("ok", f"{OVERRIDE_FILE} changes only host-specific settings"))
    return findings


# Docker collapses consecutive ports into a range ("127.0.0.1:8004-8005->8004-8005/tcp"), so a
# re-run would otherwise take the stack's own api and explore ports for someone else's.
PUBLISHED = re.compile(r":(\d+)(?:-(\d+))?->")


def published_ports(ports_column: str) -> set[int]:
    """Host ports out of `docker ps --format {{.Ports}}` ("0.0.0.0:5433->5432/tcp, 0.0.0.0:8004-8005->8004-8005/tcp, ...")."""
    ports: set[int] = set()
    for first, last in PUBLISHED.findall(ports_column):
        ports.update(range(int(first), int(last or first) + 1))
    return ports


# --- is there already a MusicBrainz deployment? ---------------------------------------

# The store-access layer's psql shell (scripts/stores.py), the one scripts/discogs_import_status.py uses too.
PSQL_SHELL: str = stores.PSQL_SHELL
MUSICBRAINZ_LATCH_SQL = "SELECT EXISTS (SELECT 1 FROM public.loader_extraction_latch WHERE loader = 'musicbrainz')"


# Named /logs volumes the MusicBrainz services mounted before /logs became a per-service tmpfs
# (gm-deployment-lvhq). The Compose file no longer declares them, but deploy never deletes volumes,
# so on a host upgraded from that layout they still say MusicBrainz ran here.
LEGACY_MUSICBRAINZ_LOG_VOLUMES = frozenset({"extractor_musicbrainz_logs", "brainzgraphinator_logs", "brainztableinator_logs"})


def musicbrainz_exclusive_volumes(config: Mapping[str, Any] | None) -> set[str] | None:
    """Compose volume keys that only the MusicBrainz profile mounts, from `config --format json --profile '*'`.

    Phase 1 already creates every volume a non-MusicBrainz service mounts (the API mounts
    musicbrainz_data read-only), so only a volume with no other mounting service says MusicBrainz
    ever ran, plus the legacy MusicBrainz log volumes an upgraded host may still carry. None when
    the render cannot tell (no services): the caller must not guess.
    """
    services = (config or {}).get("services")
    if not isinstance(services, dict) or not services:
        return None
    exclusive: set[str] = set()
    shared: set[str] = set()
    for service in services.values():
        only_musicbrainz = set(service.get("profiles") or []) == {PROFILE}
        for mount in _mounts(service):
            source = str(mount.get("source") or "")
            if mount.get("type", "volume") == "volume" and source:
                (exclusive if only_musicbrainz else shared).add(source)
    return (exclusive - shared) | LEGACY_MUSICBRAINZ_LOG_VOLUMES


def musicbrainz_latch(
    compose_argv: Sequence[str], runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run, configured: Any = None
) -> bool:
    """True when loader_extraction_latch has a row for loader 'musicbrainz'. Any failure counts as no evidence.

    The query goes wherever the stack's PostgreSQL lives (`stores.psql_argv`): the local container,
    or the external server through the store-check-postgres one-shot.
    """
    argv = stores.psql_argv(compose_argv, MUSICBRAINZ_LATCH_SQL, configured or stores.Stores())
    try:
        completed = runner(argv, capture_output=True, text=True, timeout=60, check=False, cwd=ROOT)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0 and completed.stdout.strip() == "t"


# --- can the PostgreSQL image open the data volume? ------------------------------------

# A PostgreSQL server cannot start on another major's data directory, and a reviewed image moves
# POSTGRES_IMAGE to a new major with `just env-init`. So before anything starts, deploy compares the
# major of the image Compose is about to run (the image's own PG_MAJOR) with the PG_VERSION of the
# data directory that render mounts (POSTGRES_DATA_VOLUME and docker-compose.override.yml applied).
POSTGRES_SERVICE = "postgres"
POSTGRES_DEFAULT_PGDATA = "/var/lib/postgresql/data/pgdata"
POSTGRES_UPGRADE_DOCS = "docs/postgres-upgrade.md"
# Long enough to pull the image first, which `up` would otherwise do a moment later.
PG_VERSION_TIMEOUT_SECONDS = 900
# $1 is the data directory inside the read-only mount. `ls` fails the probe when the directory cannot
# be read, so an unreadable one is never mistaken for an empty one.
PG_VERSION_SCRIPT = (
    'printf "image %s\\n" "${PG_MAJOR:-}"; if [ -e "$1" ]; then ls -A "$1" >/dev/null; fi; '
    'if [ -f "$1/PG_VERSION" ]; then printf "data %s\\n" "$(cat "$1/PG_VERSION")"; else echo "data none"; fi'
)
NO_SUCH_VOLUME = "no such volume"
NO_BIND_SOURCE = "bind source path does not exist"


@dataclass(frozen=True)
class PostgresData:
    """Where a render keeps PostgreSQL's data directory: a Docker volume or a host path, and the directory inside it."""

    kind: str  # "volume" or "bind"
    source: str  # the engine's volume name, or the host path
    directory: str  # PGDATA relative to the mount, "" for the mount itself
    definition: Mapping[str, Any]  # the volume's top-level definition ({} for a bind mount)


def postgres_data_location(config: Mapping[str, Any]) -> PostgresData | None:
    """The mount that holds the rendered postgres service's PGDATA, or None when no volume or bind mount does."""
    service = (config.get("services") or {}).get(POSTGRES_SERVICE) or {}
    pgdata = PurePosixPath(str((service.get("environment") or {}).get("PGDATA") or POSTGRES_DEFAULT_PGDATA))
    holding = [
        mount
        for mount in service.get("volumes") or []
        if isinstance(mount, dict) and mount.get("target") and pgdata.is_relative_to(str(mount["target"]))
    ]
    if not holding:
        return None
    mount = max(holding, key=lambda entry: len(PurePosixPath(str(entry["target"])).parts))
    kind, source = str(mount.get("type") or "volume"), str(mount.get("source") or "")
    if kind not in ("volume", "bind") or not source:
        return None
    parts = [str((mount.get("volume") or {}).get("subpath") or ""), str(pgdata.relative_to(str(mount["target"])))]
    directory = "/".join(part.strip("/") for part in parts if part.strip("/") not in ("", "."))
    if kind == "bind":
        return PostgresData(kind, source, directory, {})
    definition = (config.get("volumes") or {}).get(source) or {}
    return PostgresData(kind, str(definition.get("name") or source), directory, definition)


def _bind_device(definition: Mapping[str, Any]) -> str:
    """The host directory a local volume with `o: bind` driver_opts stands for, else ""."""
    options = definition.get("driver_opts") or {}
    if str(definition.get("driver") or "local") != "local" or "bind" not in str(options.get("o", "")).split(","):
        return ""
    return str(options.get("device") or "")


def _unverified(reason: str) -> Finding:
    return Finding(
        "stop",
        f"cannot tell which PostgreSQL major the data volume holds: {reason}",
        f"Nothing was started. See {POSTGRES_UPGRADE_DOCS}; fix the cause and re-run.",
    )


def _mismatch(data_major: str, image_major: str, where: str, mode: str) -> Finding:
    dev = " --dev" if mode == "dev" else ""
    if data_major.isdigit() and image_major.isdigit() and int(data_major) < int(image_major):
        way_out = (
            f"Upgrade the data first: {POSTGRES_UPGRADE_DOCS} (just pg-upgrade). To stay on PostgreSQL {data_major} for now, "
            f"`just pg-upgrade rollback{dev}` puts the PostgreSQL 18 volume and the v18.6.1 POSTGRES_IMAGE back in .env "
            "(`just env-init` moves the image forward again)."
        )
    else:
        way_out = (
            f"Follow {POSTGRES_UPGRADE_DOCS}: `just pg-upgrade cutover{dev}` selects the PostgreSQL 19 copy with the v19.0.3 image, "
            f"`just pg-upgrade rollback{dev}` the PostgreSQL 18 volume with v18.6.1. Both set POSTGRES_DATA_VOLUME and POSTGRES_IMAGE."
        )
    return Finding(
        "stop",
        f"{where} holds PostgreSQL {data_major} data, but POSTGRES_IMAGE is PostgreSQL {image_major}, which cannot start on it",
        way_out,
    )


def postgres_data_finding(config: Mapping[str, Any] | None, docker: Docker, mode: str) -> Finding:
    """Whether the render's postgres image can open its data directory. Reads only: the data is mounted read-only."""
    if config is None:
        return _unverified("docker compose could not render the stack (see above)")
    service = (config.get("services") or {}).get(POSTGRES_SERVICE)
    if not service:
        return Finding("ok", "the stack runs no PostgreSQL of its own")
    location = postgres_data_location(config)
    if location is None:
        return _unverified("no volume or bind mount in the rendered postgres service holds PGDATA")
    image = str(service.get("image") or "")
    if not image:
        return _unverified("the rendered postgres service names no image")

    kind, source = location.kind, location.source
    where = f"the directory {source}" if kind == "bind" else f"the volume {source}"
    if kind == "volume":
        inspected = docker.run("volume", "inspect", source)
        if inspected is None:
            return _unverified("docker volume inspect did not answer")
        if inspected.returncode != 0:
            if NO_SUCH_VOLUME not in inspected.stderr.lower():
                return _unverified(f"docker volume inspect {source} failed: {inspected.stderr.strip()[-500:]}")
            # Not created yet. A relocated volume's directory can already hold data (a removed volume, a restored disk).
            device = _bind_device(location.definition)
            if not device:
                return Finding("ok", f"there is no {source} volume yet: PostgreSQL initialises a new data directory")
            kind, source, where = "bind", device, f"the directory {device} (the volume {location.source})"

    options = "readonly,volume-nocopy" if kind == "volume" else "readonly"
    probed = docker.run(
        "run", "--rm", "--network", "none", "--user", "0",
        "--mount", f"type={kind},source={source},target=/data,{options}",
        "--entrypoint", "sh", image, "-euc", PG_VERSION_SCRIPT, "sh", f"/data/{location.directory}".rstrip("/"),
        timeout=PG_VERSION_TIMEOUT_SECONDS,
    )  # fmt: skip
    if probed is None:
        return _unverified(f"reading {where} did not finish")
    if probed.returncode != 0:
        if kind == "bind" and NO_BIND_SOURCE in probed.stderr:
            return Finding("ok", f"{where} does not exist yet: PostgreSQL initialises a new data directory")
        return _unverified(f"reading {where} failed: {probed.stderr.strip()[-500:]}")
    answers = dict(line.split(" ", 1) for line in probed.stdout.splitlines() if " " in line)
    image_major, data_major = answers.get("image", "").strip(), answers.get("data", "").strip()
    if not image_major.isdigit() or not data_major:
        return _unverified(f"the probe of {where} did not report the image's PG_MAJOR and the data's PG_VERSION")
    if data_major == "none":
        return Finding("ok", f"{where} holds no data directory yet: PostgreSQL {image_major} initialises one")
    if data_major != image_major:
        return _mismatch(data_major, image_major, where, mode)
    return Finding("ok", f"{where} holds PostgreSQL {data_major} data, the image's major")


# --- talking to Docker (impure) --------------------------------------------------------


# Image names known to carry a shell and `df`: the stack's PostgreSQL and Valkey, then the usual small bases.
DF_IMAGE_HINTS = ("postgres", "valkey", "alpine", "busybox", "debian", "ubuntu")


@dataclass
class Docker:
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run

    def run(self, *args: str, timeout: int = 60) -> subprocess.CompletedProcess[str] | None:
        try:
            return self.runner(["docker", *args], capture_output=True, text=True, check=False, timeout=timeout)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return None

    def info(self) -> tuple[dict[str, Any] | None, str]:
        completed = self.run("info", "--format", "{{json .}}")
        if completed is None:
            return None, "the docker command is not installed or not on PATH"
        try:
            info = json.loads(completed.stdout or "null")
        except json.JSONDecodeError:
            info = None
        if completed.returncode != 0 or not isinstance(info, dict) or info.get("ServerErrors") or not info.get("ServerVersion"):
            lines = (completed.stderr or "").strip().splitlines()
            return None, lines[-1] if lines else "no answer from the Docker daemon"
        return info, ""

    def compose_version(self) -> str | None:
        completed = self.run("compose", "version", "--short")
        return completed.stdout.strip() if completed is not None and completed.returncode == 0 and completed.stdout.strip() else None

    def lines(self, *args: str) -> list[str]:
        completed = self.run(*args)
        return [line for line in completed.stdout.splitlines() if line.strip()] if completed is not None and completed.returncode == 0 else []

    def vm_disk_free(self, attempts: int = 12) -> int | None:
        """Free bytes on the disk behind the engine's data root when the engine runs in a VM, else None.

        `df` in a throwaway container (no network, no pull) reads the VM disk that also holds
        /var/lib/docker. It needs an image already on the engine with a `df` in it; without one
        this returns None rather than pulling anything. The stack's own images that have a shell
        (PostgreSQL, Valkey) are tried first; distroless images have no `df`, so they come last.
        """
        images = [line for line in self.lines("image", "ls", "--format", "{{.Repository}}:{{.Tag}}") if "<none>" not in line]
        images.sort(key=lambda image: not any(name in image.lower() for name in DF_IMAGE_HINTS))  # stable: the rest keep their order
        for image in images[:attempts]:
            completed = self.run("run", "--rm", "--pull", "never", "--network", "none", "--entrypoint", "df", image, "-Pk", "/")
            if completed is None or completed.returncode != 0:
                continue
            rows = completed.stdout.strip().splitlines()[1:]
            fields = rows[-1].split() if rows else []
            if len(fields) >= 4 and fields[3].isdigit():
                return int(fields[3]) * 1024
        return None

    def groovemap_containers(self, all_states: bool) -> list[str]:
        return self.lines("ps", *(["-a"] if all_states else []), "--filter", f"name=^{CONTAINER_PREFIX}", "--format", "{{.Names}}\t{{.Ports}}")


MEMINFO = Path("/proc/meminfo")
SIZE_UNITS = {"b": 1, "kb": 1000, "mb": 1000**2, "gb": 1000**3, "kib": 1024, "mib": 1024**2, "gib": GIB, "tib": 1024**4}
SIZE_VALUE = re.compile(r"^\s*(?P<amount>\d+(?:\.\d+)?)\s*(?P<unit>[kmgt]?i?b)\s*$", re.IGNORECASE)


def linux_mem_available(meminfo: Path = MEMINFO) -> int | None:
    """MemAvailable in bytes from /proc/meminfo, or None where there is no such file or line."""
    try:
        text = meminfo.read_text()
    except OSError:
        return None
    match = re.search(r"^MemAvailable:\s+(\d+)\s*kB\s*$", text, re.MULTILINE)
    return int(match[1]) * 1024 if match else None


def parse_size(text: str) -> int | None:
    """`1.5GiB`, `512MiB`, `0B` (docker stats) in bytes; None for anything else."""
    match = SIZE_VALUE.match(text)
    return int(float(match["amount"]) * SIZE_UNITS[match["unit"].lower()]) if match else None


def containers_memory_used(docker: Docker) -> int | None:
    """What the running containers use, summed from `docker stats`; None when it cannot be read."""
    completed = docker.run("stats", "--no-stream", "--format", "{{.MemUsage}}")
    if completed is None or completed.returncode != 0:
        return None
    used = 0
    for line in completed.stdout.splitlines():
        if line.strip():
            size = parse_size(line.split("/", 1)[0])
            if size is None:
                return None
            used += size
    return used


def available_memory(
    total_bytes: int, docker: Docker, *, local: bool, desktop: bool, linux: bool, meminfo: Callable[[], int | None]
) -> tuple[int | None, str]:
    """(available bytes, which source said so), or (None, "") when this engine cannot tell."""
    if desktop:
        used = containers_memory_used(docker)
        if used is None:
            return None, ""
        return max(total_bytes - used, 0), "Docker Desktop VM total minus its running containers' use, from docker stats"
    if local and linux:
        free = meminfo()
        return (free, "the host's MemAvailable, /proc/meminfo") if free is not None else (None, "")
    return None, ""


def local_engine(environ: Mapping[str, str]) -> bool:
    host = environ.get("DOCKER_HOST", "")
    return not host or host.startswith(("unix://", "npipe://"))


@dataclass(frozen=True)
class Location:
    """Where a data volume's bytes land: a host path, or None with the reason it cannot be seen."""

    volume: DataVolume
    path: str | None
    reason: str = ""


VM_REASON = "the Docker engine keeps its data inside a VM disk image"


def resolve_locations(config: Mapping[str, Any] | None, root_dir: str, local: bool, desktop: bool) -> list[Location]:
    """Find each data volume's host path in `docker compose config --format json`.

    The render already merges docker-compose.override.yml, so a service-level bind mount has
    replaced the named volume at its target, and a named volume carries its `driver_opts`. A
    named volume on the default driver lives under the Docker data root. Without a render
    (None) every volume is assumed to be one of those.
    """
    services = (config or {}).get("services") or {}
    top_level = (config or {}).get("volumes") or {}
    locations = []
    skipped = omitted_volumes(config)
    for volume in DATA_VOLUMES:
        mount: Mapping[str, Any] = {"type": "volume", "source": volume.name}
        if volume in skipped:
            continue
        if config is not None:
            mounts = (services.get(volume.service) or {}).get("volumes") or []
            found = next((entry for entry in mounts if isinstance(entry, dict) and entry.get("target") == volume.target), None)
            if found is None:
                continue
            mount = found
        locations.append(_locate(volume, mount, top_level.get(mount.get("source")) or {}, root_dir, local, desktop))
    return locations


# The profiles an overlay moves a service it omits into, and what that makes the service.
OMITTED_PROFILES = {stores.LOCAL_STORES_PROFILE: "external", stores.LOCAL_MONITORING_PROFILE: "shared"}


def omitted_volumes(config: Mapping[str, Any] | None) -> list[DataVolume]:
    """Data volumes of a service this stack does not run: it sits in an overlay's local-stores or local-monitoring profile."""
    return [volume for volume in DATA_VOLUMES if _omitted_as(config, volume)]


def _omitted_as(config: Mapping[str, Any] | None, volume: DataVolume) -> str:
    """ "external" or "shared" when the volume's service is omitted by an overlay, else ""."""
    profiles = (((config or {}).get("services") or {}).get(volume.service) or {}).get("profiles") or []
    return next((what for profile, what in OMITTED_PROFILES.items() if profile in profiles), "")


def _locate(volume: DataVolume, mount: Mapping[str, Any], definition: Mapping[str, Any], root_dir: str, local: bool, desktop: bool) -> Location:
    if not local:
        return Location(volume, None, "the Docker engine is remote")
    if mount.get("type") == "bind":
        return Location(volume, str(mount.get("source", "")) or None, "" if mount.get("source") else "no source path")
    if definition.get("external"):
        return Location(volume, None, "it is an external volume")
    driver = str(definition.get("driver") or "local")
    options = definition.get("driver_opts") or {}
    if driver != "local":
        return Location(volume, None, f"it uses the {driver} volume driver")
    if options:
        if options.get("type", "none") != "none" or "bind" not in str(options.get("o", "")).split(","):
            return Location(volume, None, f"it is mounted as {options.get('type', 'none')} ({options.get('o', '')})")
        if desktop:
            return Location(volume, None, f"{VM_REASON}: {options.get('device')} is a path inside it")
        return Location(volume, str(options.get("device", "")) or None, "" if options.get("device") else "no device path")
    if desktop:
        return Location(volume, None, VM_REASON)
    if not root_dir:
        return Location(volume, None, "Docker did not report its data root")
    return Location(volume, root_dir)


def probe_path(path: str, walk_up: bool = True) -> tuple[int, int]:
    """(filesystem id, free bytes) for `path`, or for its nearest existing ancestor.

    A bind-mount target that is not created yet will be made on its parent's filesystem. The
    Docker data root is different: if it is not visible from here, nothing says where it is.
    """
    target = Path(path)
    while walk_up and not target.exists() and target != target.parent:
        target = target.parent
    return target.stat().st_dev, int(shutil.disk_usage(target).free)


VM_DISK = -1  # the placed-disk key for the VM disk image of an engine that runs in a VM


def check_volumes(
    locations: Sequence[Location],
    root_dir: str,
    local: bool,
    desktop: bool,
    existing: bool,
    probe: Callable[[str], tuple[int, int]],
    vm_free: int | None = None,
) -> list[Finding]:
    """One finding per filesystem holding data volumes, plus one for what cannot be measured.

    `desktop` means the engine keeps its data in a VM (Docker Desktop, Colima, OrbStack ...), where
    the data root is not a path on this host. `vm_free` is that VM disk's free space, when measured;
    without it those volumes cannot be measured, which stops the check (--force goes ahead).
    """
    placed: dict[int, tuple[str, int, list[DataVolume]]] = {}
    unmeasured: dict[str, list[DataVolume]] = {}

    def place(volume: DataVolume, path: str | None, reason: str) -> None:
        if path is None and vm_free is not None and reason.startswith(VM_REASON):
            placed.setdefault(VM_DISK, ("the engine's VM disk", vm_free, []))[2].append(volume)
            return
        if path is not None:
            try:
                device, free = probe(path)
            except OSError as error:
                path, reason = None, f"{path}: {error.strerror or error}"
            else:
                placed.setdefault(device, (path, free, []))[2].append(volume)
                return
        unmeasured.setdefault(reason, []).append(volume)

    for location in locations:
        place(location.volume, location.path, location.reason)
    if not local:
        place(DOCKER_ROOT_SHARE, None, "the Docker engine is remote")
    elif desktop:
        place(DOCKER_ROOT_SHARE, None, VM_REASON)
    else:
        place(DOCKER_ROOT_SHARE, root_dir or None, "Docker did not report its data root")
    findings = [check_free(free, path, volumes, existing) for path, free, volumes in placed.values()]
    for reason, volumes in unmeasured.items():
        finding = check_unmeasured(volumes, reason)
        if reason.startswith(VM_REASON):
            # A load this size started on a VM disk nobody measured fills it hours in (Docker Desktop's default is 64 GB).
            finding = Finding(
                "stop",
                finding.message,
                "Check the VM's disk size (Docker Desktop: Settings > Resources) and re-run with --force, or have one image"
                " on the engine so deploy can measure the disk itself.",
            )
        findings.append(finding)
    return findings


# --- external stores (scripts/stores.py) ------------------------------------------------


def decision_findings(env_values: Mapping[str, str], environ: Mapping[str, str]) -> list[Finding]:
    """The reuse decisions already recorded in .env (or the shell), reported so nobody is asked them again."""
    try:
        decisions = stores.recorded_decisions(env_values, environ)
    except stores.StoreConfigError:
        return []  # the store findings stop on the same setting, with the fix
    return [
        Finding("ok", f"Decision {name}: {value} ({where})" + ("; recorded, not asked again" if where != "default" else ""))
        for name, value, where in decisions
    ]


STORE_NAMES = {"postgres": "PostgreSQL", "valkey": "Valkey"}
STORES_DOCS = "docs/homelab.md, Existing PostgreSQL and Valkey"
MONITORING_DOCS = "docs/homelab.md, Shared monitoring"


def load_image_policy() -> Any:
    """scripts/check-images.py: the reviewed release set and the external-store capability floors."""
    return load_script("check_images", "check-images.py")


def describe_store(store: str, env_values: Mapping[str, str], environ: Mapping[str, str]) -> str:
    if store == "postgres":
        host = effective("EXTERNAL_POSTGRES_HOST", env_values, environ)
        return f"{host}:{effective('EXTERNAL_POSTGRES_PORT', env_values, environ, '5432')}/{effective('EXTERNAL_POSTGRES_DATABASE', env_values, environ, 'groovemap')}"
    host = effective("EXTERNAL_VALKEY_HOST", env_values, environ)
    port = effective("EXTERNAL_VALKEY_PORT", env_values, environ, "6379")
    return f"{host}:{port} database {effective('EXTERNAL_VALKEY_DB', env_values, environ, '0')}, keys under {effective('EXTERNAL_VALKEY_KEY_PREFIX', env_values, environ)}"


# What a store-check one-shot prints when its server host does not resolve or cannot be reached:
# libpq's and valkey-cli's / openssl's wording. Authentication, TLS and version failures are not
# here: attaching a network would not fix them.
UNREACHABLE_STORE = re.compile(
    r"could not translate host name|name or service not known|temporary failure in name resolution|nodename nor servname"
    r"|bad address|could not resolve|getaddrinfo|no such host|server misbehaving"
    r"|connection refused|connection timed out|timeout expired|no route to host|network is unreachable|could not connect|can't connect",
    re.IGNORECASE,
)


def service_networks(rendered: Mapping[str, Any], service: str) -> list[str]:
    """The Docker networks a rendered service is attached to, by the name Docker knows them by."""
    attached = (rendered.get("services", {}).get(service) or {}).get("networks") or {}
    names = attached if isinstance(attached, list) else list(attached)
    top = rendered.get("networks") or {}
    return sorted((top.get(name) or {}).get("name") or name for name in names)


def store_host(store: str, env_values: Mapping[str, str], environ: Mapping[str, str]) -> str:
    return effective(f"EXTERNAL_{store.upper()}_HOST", env_values, environ)


def store_check_failure(
    store: str, output: str, rendered: Mapping[str, Any], env_values: Mapping[str, str], environ: Mapping[str, str]
) -> str | None:
    """Explain a store-check failure caused by the check container not reaching the store's network.

    None when the output is not a resolve or connect failure (the check's own message stands).
    """
    if not UNREACHABLE_STORE.search(output):
        return None
    service = stores.STORE_CHECK_SERVICES[store]
    host = store_host(store, env_values, environ)
    networks = ", ".join(service_networks(rendered, service)) or "none"
    clients = ", ".join(stores.STORE_CLIENTS[store])
    return (
        f"{STORE_NAMES[store]} host {host} did not resolve or accept a connection from {service}, which is on the network(s): {networks}.\n"
        f"  If {host} is a container on another Docker network, attach {service} to that network in {OVERRIDE_FILE}: the check and "
        f"the gate's database probes run in it, and every other {STORE_NAMES[store]} client needs the same attachment ({clients}).\n"
        f"  Example: skills/groovemap-homelab/assets/override-external-store-network.yml. Otherwise check the host, port and firewall."
    )


def store_findings(
    mode: str,
    *,
    env_values: Mapping[str, str],
    environ: Mapping[str, str],
    secrets_dir: Path,
    image_policy: Any,
    local_volumes: Callable[[], Iterable[str]],
) -> list[Finding]:
    """What the store settings mean for this run. Any stop means nothing may start.

    An external store needs the production overlay, usable settings (TLS to a server off this
    machine, or its explicit ALLOW_PLAINTEXT opt-out), its credentials already in secrets/
    (written by the operator, never invented), the CA when it verifies its server, the capability
    floor of the images, and, for PostgreSQL, no local
    postgres_data volume (or postgres19_data, after `just pg-upgrade`) in this project: that would be a dedicated-store deployment whose data
    has not moved, and its gate would then read an empty database. In production, or with any
    overlay, COMPOSE_FILE must be deploy's own (compose_file_findings).
    """
    try:
        configured = stores.read_stores(env_values, environ)
    except stores.StoreConfigError as error:
        return [Finding("stop", str(error), f"Set it to one of the modes named in .env ({STORES_DOCS}; {MONITORING_DOCS}).")]
    findings = [
        Finding("ok", f"{STORE_NAMES[store]}: the stack's own {store} container") for store in stores.STORES if store not in configured.external
    ]
    findings += monitoring_findings(configured, env_values=env_values, environ=environ, image_policy=image_policy)
    if configured.external and mode != "prod":
        return [
            *findings,
            Finding(
                "stop",
                "External stores need the production overlay: their credentials are its Docker secrets",
                "Run without --dev, or set GROOVEMAP_POSTGRES and GROOVEMAP_VALKEY back to local.",
            ),
        ]
    findings += _external_store_findings(configured, env_values=env_values, environ=environ, secrets_dir=secrets_dir, image_policy=image_policy)
    findings += compose_file_findings(mode, configured, env_values, environ)
    if "postgres" in configured.external and (held := sorted({"postgres_data", "postgres19_data"} & set(local_volumes()))):
        findings.append(
            Finding(
                "stop",
                f"This project already has a {held[0]} volume: it ran the stack's own PostgreSQL, so its data is there, not on the external server",
                "Switching an existing deployment to an external PostgreSQL is a data migration this deploy does not do. Move the data first, "
                "or keep GROOVEMAP_POSTGRES=local.",
            )
        )
    if not any(finding.level == "stop" for finding in findings):
        findings += [
            Finding("ok", f"{STORE_NAMES[store]}: external, {describe_store(store, env_values, environ)} (verified next by store-check-{store})")
            for store in configured.external
        ]
    return findings


def _external_store_findings(
    configured: Any, *, env_values: Mapping[str, str], environ: Mapping[str, str], secrets_dir: Path, image_policy: Any
) -> list[Finding]:
    """Settings, capability floors, credentials and CA of each external store (empty when none is external)."""
    findings: list[Finding] = []
    if not configured.external:
        return findings
    for problem in stores.setting_problems(configured, env_values, environ):
        findings.append(Finding("stop", problem, f"Fix it in .env ({STORES_DOCS})."))
    for store in configured.external:
        name = STORE_NAMES[store]
        for problem in stores.floor_problems(
            store,
            image_policy.EXTERNAL_STORE_FLOORS,
            image_policy.RELEASED_IMAGE_VERSIONS,
            image_policy.RELEASED_IMAGE_DIGESTS,
            image_policy.IMAGE_OWNERS,
            env_values,
            environ,
        ):
            findings.append(
                Finding(
                    "stop",
                    f"External {name} is refused: {problem}",
                    f"Use the stack's own {store} ({stores.MODE_VARIABLES[store]}=local) until the reviewed release set supports it "
                    f"(EXTERNAL_STORE_FLOORS in scripts/check-images.py; {STORES_DOCS}).",
                )
            )
        for secret in stores.EXTERNAL_SECRETS[store]:
            path = secrets_dir / secret
            if not path.is_file() or not path.read_text().strip():
                findings.append(
                    Finding(
                        "stop",
                        f"External {name} needs secrets/{secret}, written by you before deploying",
                        f"Write the GrooveMap credential for the existing {name} there (from SOPS or your secret store). "
                        "create-secrets.sh would otherwise invent one the server does not know.",
                    )
                )
        ca = secrets_dir / stores.CA_SECRETS[store]
        if stores.verifies(store, env_values, environ) and (not ca.is_file() or not ca.read_text().strip()):
            findings.append(
                Finding(
                    "stop",
                    f"External {name} verifies its server's certificate and needs secrets/{stores.CA_SECRETS[store]}",
                    f"Write the PEM certificate of the CA that signed the {name} server's certificate there.",
                )
            )
    findings += [Finding("warn", warning) for warning in stores.transport_warnings(configured, env_values, environ)]
    return findings


def owns_compose_file(production: bool, configured: Any) -> bool:
    """Whether deploy keeps COMPOSE_FILE in .env: whenever it uses more than the base file a bare docker compose reads by itself.

    That is the production overlay (or a bare command starts the development stack and its fixed,
    public credentials) and any external-store or shared-monitoring overlay (or it starts the
    local stores or monitoring and points the services at them).
    """
    return production or bool(configured.overlays)


def compose_file_findings(mode: str, configured: Any, env_values: Mapping[str, str], environ: Mapping[str, str]) -> list[Finding]:
    """In production, or with any overlay, deploy must own COMPOSE_FILE in .env, so a bare docker compose uses its files."""
    variable = stores.COMPOSE_FILE_VARIABLE
    if not owns_compose_file(mode == "prod", configured):
        return []
    if variable in environ:
        return [
            Finding(
                "stop",
                f"{variable} is set in your shell; for the production stack (and any overlay) just deploy keeps it in .env so bare docker "
                "compose uses its files",
                f"Unset {variable} in the shell and re-run.",
            )
        ]
    if env_values.get(variable) and not compose_file_managed():
        return [
            Finding(
                "stop",
                f"{variable} in .env was not written by just deploy; for the production stack (and any overlay) deploy must own it, or a bare "
                "docker compose could start the development stack with its public credentials, or the local stores or monitoring",
                f"Remove {variable} from .env (an override belongs in docker-compose.override.yml, which deploy adds to it) and re-run.",
            )
        ]
    return []


def console_targets_floor(image_policy: Any, env_values: Mapping[str, str], environ: Mapping[str, str]) -> str | None:
    """Why the console in use ignores its configurable targets (None when it reads them)."""
    for variable, floor in image_policy.CONSOLE_TARGETS_FLOOR.items():
        repository = image_policy.IMAGE_OWNERS.get(variable, variable)
        needed, released = stores.version_tuple(floor), image_policy.RELEASED_IMAGE_VERSIONS.get(variable, "")
        have = stores.version_tuple(released)
        if needed is None or have is None or have < needed:
            return f"the reviewed {repository} (v{released or '?'}) predates its configurable Platform Health targets"
        pinned = effective(variable, env_values, environ).rpartition("@sha256:")[2]
        if pinned != image_policy.RELEASED_IMAGE_DIGESTS.get(variable):
            return f"{variable} in .env is not the reviewed {repository} v{released}, so it may predate its configurable Platform Health targets"
    return None


def _is_loopback_url(url: str) -> bool:
    """True when `url` names this container itself from inside one (localhost, ::1, 127.0.0.0/8); host.docker.internal is the host."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host in ("localhost", "::1") or bool(re.fullmatch(r"127(?:\.\d{1,3}){3}", host))


def monitoring_findings(configured: Any, *, env_values: Mapping[str, str], environ: Mapping[str, str], image_policy: Any) -> list[Finding]:
    """What the monitoring settings mean for this run: shared endpoints, the PostgreSQL exporter, and what the console will show."""
    findings = [
        Finding("stop", problem, f"Fix it in .env ({MONITORING_DOCS}).") for problem in stores.monitoring_problems(configured, env_values, environ)
    ]
    if findings:
        return findings
    omitted = []
    if configured.shared_monitoring:
        metrics = effective("SHARED_VICTORIA_METRICS_URL", env_values, environ)
        traces = effective("SHARED_VICTORIA_TRACES_URL", env_values, environ)
        grafana = effective(stores.SHARED_OPTIONAL_URL, env_values, environ) or effective("GRAFANA_URL", env_values, environ, "http://localhost:3000")
        findings.append(
            Finding("ok", f"Monitoring: shared; metrics to {metrics}, traces to {traces}, Grafana at {grafana} (this stack runs none of them)")
        )
        if not effective(stores.SHARED_OPTIONAL_URL, env_values, environ) and _is_loopback_url(grafana):
            findings.append(
                Finding(
                    "warn",
                    f"The console's server would reach the shared Grafana at {grafana}, but localhost inside its container is the console itself",
                    f"Set {stores.SHARED_OPTIONAL_URL} to the address the console's container reaches the shared Grafana at "
                    f"(for example http://grafana:3000 on the shared monitoring network). GRAFANA_URL stays the browser's address.",
                )
            )
        for variable, what in stores.SHARED_ADDRESSES.items():
            if not effective(variable, env_values, environ):
                findings.append(
                    Finding(
                        "warn",
                        f"{variable} is not set: nothing scrapes the {what} for GrooveMap, so its host series are missing from GrooveMap's "
                        "dashboards and the console lists it as shared but not configured",
                    )
                )
        omitted.append("Grafana, VictoriaMetrics, VictoriaTraces, node-exporter and cAdvisor")
    else:
        findings.append(Finding("ok", "Monitoring: the stack's own Grafana, VictoriaMetrics, VictoriaTraces, node-exporter and cAdvisor"))
    if configured.postgres == stores.EXTERNAL:
        exporter = effective(stores.POSTGRES_EXPORTER_ADDRESS, env_values, environ)
        findings.append(
            Finding("ok", f"PostgreSQL exporter: shared, {exporter} (scraped by the collector, probed by the console)")
            if exporter
            else Finding(
                "ok",
                f"PostgreSQL exporter: none ({stores.POSTGRES_EXPORTER_ADDRESS} is unset), so nothing scrapes it and the console shows it disabled",
            )
        )
        omitted.append("the PostgreSQL exporter")
    if configured.valkey == stores.EXTERNAL:
        omitted.append("the Valkey exporter")
    reason = console_targets_floor(image_policy, env_values, environ) if omitted else None
    if reason:
        findings.append(
            Finding(
                "warn",
                f"The console will report {', '.join(omitted)} as unreachable: {reason}, so it ignores the shared/disabled settings and "
                "keeps probing the local services this stack does not run",
                "Harmless (nothing else reads those settings); it goes away when the console release with configurable targets is promoted.",
            )
        )
    return findings


def compose_file_managed(env_path: Path | None = None) -> bool:
    """True when COMPOSE_FILE in .env carries deploy's marker, so deploy may rewrite or remove it."""
    path = env_path or ENV_FILE
    return path.exists() and stores.compose_file_marked(path.read_text())


def leave_ca_placeholders(env_values: Mapping[str, str], environ: Mapping[str, str], secrets_dir: Path) -> list[str]:
    """An external store that does not verify its server still has its CA file mounted: leave an empty one that nothing reads."""
    configured = stores.read_stores(env_values, environ)
    written = []
    for store in configured.external:
        path = secrets_dir / stores.CA_SECRETS[store]
        if not stores.verifies(store, env_values, environ) and not path.exists():
            secrets_dir.mkdir(mode=0o700, exist_ok=True)
            write_new_env_text(path, "", ENV_MODE)
            written.append(f"secrets/{stores.CA_SECRETS[store]}")
    return written


def sync_compose_file(env_path: Path, files: Sequence[str], owned: bool, separator: str = os.pathsep) -> str:
    """Keep COMPOSE_FILE in .env equal to deploy's files while deploy owns it, and absent otherwise.

    `owned` is owns_compose_file(): true for the production stack and with any overlay. Returns
    what changed ("" when nothing did). On the development stack with no overlay only a
    COMPOSE_FILE deploy wrote (its marker, any wording) is removed; store_findings stops before
    this on one the operator set while deploy owns it.
    """
    text = env_path.read_text() if env_path.exists() else ""
    managed = stores.compose_file_marked(text)
    current = parse_env(text).get(stores.COMPOSE_FILE_VARIABLE)
    value = separator.join(files)
    if (owned and managed and current == value and stores.COMPOSE_FILE_MARKER in text.splitlines()) or (not owned and not managed):
        return ""
    kept = [
        line
        for line in text.splitlines()
        if line not in stores.COMPOSE_FILE_MARKERS and not ((match := ASSIGNMENT.match(line)) and match["key"] == stores.COMPOSE_FILE_VARIABLE)
    ]
    text = "\n".join(kept).rstrip("\n") + "\n" if kept else ""
    if not owned:
        write_env_text(env_path, text)
        return "Removed COMPOSE_FILE from .env: the development stack has no overlay, so a bare docker compose uses its defaults."
    write_env_text(env_path, set_env_values(text, {stores.COMPOSE_FILE_VARIABLE: value}, stores.COMPOSE_FILE_MARKER))
    return f"Set COMPOSE_FILE={value} in .env, so a bare docker compose uses the same files as this deploy."


def project_volumes(docker: Docker, project: str) -> list[str]:
    """The Compose volume keys (postgres_data, ...) the engine holds for this project."""
    return docker.lines(
        "volume", "ls", "--filter", f"label=com.docker.compose.project={project}", "--format", '{{.Label "com.docker.compose.volume"}}'
    )


# --- commands --------------------------------------------------------------------------


MARKS = {"ok": "ok  ", "warn": "warn", "confirm": "note", "stop": "stop"}


def show(finding: Finding) -> None:
    print(f"    [{MARKS[finding.level]}] {finding.message}")
    if finding.hint:
        print(f"           {finding.hint}")


def preflight(
    mode: str,
    *,
    force: bool,
    docker: Docker,
    environ: Mapping[str, str],
    env_values: Mapping[str, str],
    in_use: Callable[[str, int], bool] = port_in_use,
    meminfo: Callable[[], int | None] = linux_mem_available,
    linux: bool | None = None,
) -> int:
    """Print every finding; return 0 to go ahead or 3 to stop before anything changes."""
    info, error = docker.info()
    show(check_engine(info, error))
    compose = check_compose(docker.compose_version())
    show(compose)
    if info is None or compose.level == "stop":
        print("\nDocker has to be working before GrooveMap can be installed: fix the above and re-run.")
        return 3

    desktop = "Docker Desktop" in str(info.get("OperatingSystem", ""))
    local = local_engine(environ)
    total = int(info.get("MemTotal") or 0)
    available, source = available_memory(
        total, docker, local=local, desktop=desktop, linux=platform.system() == "Linux" if linux is None else linux, meminfo=meminfo
    )
    running = bool(docker.groovemap_containers(all_states=False))
    findings = [
        check_architecture(str(info.get("Architecture", ""))),
        check_memory(total, mode, desktop, available, source, existing=running),
        *decision_findings(env_values, environ),
    ]
    if local:
        # A re-run finds the stack's own containers holding its ports; those are not conflicts.
        own = {port for line in docker.groovemap_containers(all_states=False) for port in published_ports(line)}
        findings += check_ports(configured_ports(mode, env_values, environ, omitted_service_ports(env_values, environ)), own, in_use)
    else:
        findings.append(Finding("warn", "The Docker engine is remote (DOCKER_HOST), so its ports were not checked from here"))
    for finding in findings:
        show(finding)

    stops = [finding for finding in findings if finding.level == "stop"]
    if stops and (not force or not all(finding.forcible for finding in stops)):
        forcible = " (or add --force to go ahead below the minimums anyway)" if all(finding.forcible for finding in stops) else ""
        print(f"\nStopping before anything changes: fix the item(s) marked [stop] and re-run{forcible}.")
        return 3
    if stops:
        print("\n--force given: going ahead below the minimums. Expect it to be slow, and it may run out of memory or disk.")

    return 0


def disk_check(
    config: Mapping[str, Any] | None,
    *,
    force: bool,
    docker: Docker,
    environ: Mapping[str, str],
    probe: Callable[[str], tuple[int, int]] | None = None,
    linux: bool | None = None,
) -> int:
    """Check free space behind every data volume of the rendered stack; 0 to go ahead, 3 to stop."""
    info, error = docker.info()
    if info is None:
        print(f"error: Docker Engine is not reachable: {error}", file=sys.stderr)
        return 1
    local = local_engine(environ)
    # On a Mac (or Windows) a local engine runs in a VM: DockerRootDir names a path inside it, not on this host.
    on_linux = platform.system() == "Linux" if linux is None else linux
    desktop = "Docker Desktop" in str(info.get("OperatingSystem", "")) or (local and not on_linux)
    root_dir = str(info.get("DockerRootDir", ""))
    existing = bool(docker.groovemap_containers(all_states=True))
    probe = probe or (lambda path: probe_path(path, walk_up=path != root_dir))
    locations = resolve_locations(config, root_dir, local, desktop)
    vm_free = docker.vm_disk_free() if local and desktop else None
    findings = check_volumes(locations, root_dir, local, desktop, existing, probe, vm_free)
    findings += [
        Finding(
            "ok", f"{volume.name} is not checked: {volume.service} is {_omitted_as(config, volume)}, so its disk is the operator's responsibility"
        )
        for volume in omitted_volumes(config)
    ]
    for finding in findings:
        show(finding)
    stops = [finding for finding in findings if finding.level == "stop"]
    if stops and not force:
        print("\nStopping before the stack starts: free space on the disk(s) marked [stop], or add --force to go ahead below the minimums anyway.")
        return 3
    if stops:
        print("\n--force given: going ahead below the disk minimums. The import may run out of disk.")
    return 0


SIMILAR_ARTISTS_THREADS_MARKER = "# Written by just deploy: the similar-artists job's thread and CPU limit, capped at this host's core count"
SIMILAR_ARTISTS_MAX_THREADS = 8


def configure(
    env_path: Path,
    template_path: Path,
    mem_bytes: int,
    hostname: str,
    environ: Mapping[str, str],
    cpus: int = 0,
    secrets_dir: Path | None = None,
) -> list[str]:
    """Fill the production overlay's host-specific settings in .env; return what was done."""
    text = env_path.read_text()
    messages = []
    total = nominal_gb(mem_bytes)
    template = read_env(template_path)
    sizing = neo4j_sizing(total)
    wanted = plan_sizing(text, template, sizing)
    if wanted:
        comment = f"{SIZING_MARKER} for about {total} GB of memory (docs/configuration.md). Edit freely; deploy will not rewrite it."
        text = set_env_values(text, wanted, comment)
        messages.append("Sized Neo4j for this host: " + ", ".join(f"{key}={value}" for key, value in wanted.items()))
    else:
        current = parse_env(text)
        messages.append(
            "Keeping the Neo4j sizing already in .env: " + ", ".join(f"{key}={current.get(key) or '(overlay default)'}" for key in SIZING_KEYS)
        )

    if stores.read_stores(parse_env(text), environ).postgres == stores.EXTERNAL:
        messages.append("PostgreSQL is external: its memory is that server's to size, so no PostgreSQL sizing is written")
    else:
        wanted = plan_postgres_sizing(text, template, postgres_sizing(total))
        if wanted:
            comment = f"{PG_SIZING_MARKER} for about {total} GB of memory (docs/configuration.md). Edit freely; deploy will not rewrite it."
            text = set_env_values(text, wanted, comment)
            messages.append("Sized PostgreSQL for this host: " + ", ".join(f"{key}={value}" for key, value in wanted.items()))
        else:
            current = parse_env(text)
            messages.append(
                "Keeping the PostgreSQL sizing already in .env: "
                + ", ".join(f"{key}={current.get(key) or '(overlay default)'}" for key in PG_SIZING_KEYS)
            )

    values = parse_env(text)
    if not effective("APP_BASE_URL", values, environ):
        address = effective("WEB_BIND_ADDRESS", values, environ)
        url = f"http://{url_host(address, hostname)}:{effective('EXPLORE_HOST_PORT', values, environ, '8006')}"
        text = set_env_values(text, {"APP_BASE_URL": url}, BASE_URL_MARKER)
        messages.append(f"Set APP_BASE_URL={url} (used in password-reset email links; change it in .env if you reach GrooveMap by another name)")
    if cpus > 0 and not effective("SIMILAR_ARTISTS_THREADS", values, environ):
        # Docker refuses to create a container whose CPU limit exceeds the host's cores, so the default of 8
        # would make `just similar-artists-run` fail on a smaller host.
        threads = str(min(SIMILAR_ARTISTS_MAX_THREADS, cpus))
        text = set_env_values(text, {"SIMILAR_ARTISTS_THREADS": threads}, SIMILAR_ARTISTS_THREADS_MARKER)
        messages.append(f"Set SIMILAR_ARTISTS_THREADS={threads} for this host's {cpus} CPU(s) (the nightly similar-artists job)")
    mail_key = (secrets_dir or SECRETS_DIR) / "resend_api_key.txt"
    if not effective("RESEND_SENDER_EMAIL", values, environ) and mail_key.is_file() and mail_key.read_text().strip():
        messages.append(
            "Email is on (secrets/resend_api_key.txt has a key) but RESEND_SENDER_EMAIL is unset, so mail is sent from "
            "noreply@groovemap.music, a domain you do not own: set RESEND_SENDER_EMAIL in .env to an address your mail provider has verified"
        )
    write_env_text(env_path, text)
    return messages


APP_SECRETS_MARKER = "# Generated by just deploy: this stack's own API signing secret and encryption key. Keep and back them up; never commit them."
# Signing secrets this repository has published, matched exactly (the base file's old value at c23c614, the
# configuration guide's example, the catalog-api documentation's two examples):
# anyone can forge a login with them, so deploy replaces them.
PUBLISHED_JWT_SECRETS = frozenset(
    {
        "dev-secret-change-in-production-use-a-256-bit-random-key",
        "dev-secret-key-not-for-production",
        "your-secret-key-here",
        "replace-with-at-least-32-random-bytes",
    }
)
# Placeholders this repository shipped for the encryption key, matched exactly (no pattern). Nothing can be
# encrypted under them in a current catalog-api (they are not valid keys), so deploy treats them as unset;
# any other invalid value stops deploy and names the setting.
PLACEHOLDER_ENCRYPTION_KEYS = frozenset(
    {
        "your-master-key-here",  # docs/configuration.md, the environment example
        "your-base64-master-key-here",  # catalog-api api/README.md, the configuration example
    }
)


def encryption_key_valid(value: str) -> bool:
    """catalog-api wants URL-safe base64 of exactly 32 bytes and stops the start on anything else."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", value):
        return False
    try:
        return len(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))) == 32
    except ValueError:
        return False


@dataclass(frozen=True)
class AppSecretsPlan:
    """What ensure_app_secrets would write, and what stops it. Holds names and messages, never values."""

    generate: tuple[str, ...] = ()
    replaced_published: bool = False
    replaced_placeholders: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()


def plan_app_secrets(env_values: Mapping[str, str], environ: Mapping[str, str], template_values: Mapping[str, str] | None = None) -> AppSecretsPlan:
    """Generate only what is missing or empty; replace only a published or unedited-placeholder value; stop on anything else.

    A value equal to the template's own (non-empty) value for the same setting is an unedited copy of the
    placeholder, so it counts as unset. A value exported in the shell outranks .env in Compose, so a bad
    one there is never "fixed" by writing .env: it stops and says to unset it. Neither value is ever printed.
    """
    template_values = template_values or {}
    generate: list[str] = []
    problems: list[str] = []
    placeholders: list[str] = []
    replaced = False

    for name in ("JWT_SECRET_KEY", "ENCRYPTION_MASTER_KEY"):
        shell = name in environ
        value = environ[name] if shell else env_values.get(name, "")
        placeholder = bool(value) and (
            value in (PUBLISHED_JWT_SECRETS if name == "JWT_SECRET_KEY" else PLACEHOLDER_ENCRYPTION_KEYS) or value == template_values.get(name, "")
        )
        if name == "JWT_SECRET_KEY":
            usable = len(value.encode()) >= 32 and not placeholder
            invalid = "is shorter than 32 bytes, which catalog-api refuses"
            hint = "Set a random 64-character value yourself, or empty it to have one generated"
        else:
            usable = encryption_key_valid(value) and not placeholder
            invalid = "is set but is not URL-safe base64 of 32 bytes, so catalog-api will not start"
            hint = "It was not changed: stored Discogs tokens and two-factor secrets may depend on it. Correct it yourself (docs/configuration.md)"
        if usable:
            continue
        if shell:
            problems.append(
                f"{name} is exported in your shell and {'is empty or a published value or placeholder' if not value or placeholder else invalid}. "
                "The shell outranks .env, so writing .env would change nothing: unset it (or export a good value) and run this again"
            )
        elif not value:
            generate.append(name)
        elif placeholder:
            generate.append(name)
            placeholders.append(name)
            replaced = replaced or name == "JWT_SECRET_KEY"
        else:
            problems.append(f"{name} {invalid}. {hint}")
    return AppSecretsPlan(tuple(generate), replaced, tuple(placeholders), tuple(problems))


def ensure_app_secrets(env_path: Path, environ: Mapping[str, str], template_path: Path | None = None) -> AppSecretsPlan:
    """Give the base stack its own JWT_SECRET_KEY and ENCRYPTION_MASTER_KEY in .env, per plan_app_secrets.

    Nothing is written when a problem stops it. A value that is already usable is never touched, so a
    re-run changes nothing. Every live assignment of a key is rewritten (Compose uses the last), the other
    lines and the file's mode are kept, the replacement is atomic, and a new file is 0600. Values are never
    printed or put in arguments. The written text is read back the way Compose reads it before it is saved.
    """
    text = env_path.read_text() if env_path.exists() else ""
    template = template_path if template_path is not None else TEMPLATE
    plan = plan_app_secrets(parse_env(text), environ, read_env(template) if template.exists() else None)
    if plan.problems or not plan.generate:
        return plan
    wanted = {
        name: secrets.token_hex(32) if name == "JWT_SECRET_KEY" else base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
        for name in plan.generate
    }
    updated = set_env_values(text, wanted, APP_SECRETS_MARKER)
    if any(parse_env(updated).get(name) != value for name, value in wanted.items()):
        raise RuntimeError("the generated values did not read back from .env as written; .env was not changed")
    write_env_text(env_path, updated)
    return plan


def rendered_app_secret_problems(rendered: Mapping[str, Any]) -> list[str]:
    """Judge the api's environment from `docker compose config --format json`: what Compose will really hand it.

    Names only, never values. A production render (secret files) has nothing to judge here.
    """
    environment = (rendered.get("services", {}).get("api") or {}).get("environment") or {}
    if "JWT_SECRET_KEY_FILE" in environment:
        return []
    problems = []
    jwt = environment.get("JWT_SECRET_KEY") or ""
    if len(jwt.encode()) < 32 or jwt in PUBLISHED_JWT_SECRETS:
        problems.append("JWT_SECRET_KEY: Compose would give the api an empty, short or published signing secret")
    if not encryption_key_valid(environment.get("ENCRYPTION_MASTER_KEY") or ""):
        problems.append("ENCRYPTION_MASTER_KEY: Compose would give the api no valid encryption key")
    return problems


def render_api(docker: Docker) -> dict[str, Any] | None:
    """The development stack's render, or None when Compose cannot render it here (nothing to compare)."""
    # No -f: Compose picks the files the stack will really start from (COMPOSE_FILE, .env, docker-compose.override.yml).
    completed = docker.run("compose", "--profile", "*", "config", "--format", "json")
    if completed is None or completed.returncode != 0:
        return None
    try:
        rendered = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(rendered, dict) or not (rendered.get("services") or {}).get("api"):
        return None
    return rendered


def app_secrets_command(env_path: Path, environ: Mapping[str, str], template_path: Path | None = None, docker: Docker | None = None) -> int:
    """`deploy_helpers.py app-secrets`: exit 0 when the api will get usable values, 3 when it stops on a bad one."""
    try:
        plan = ensure_app_secrets(env_path, environ, template_path)
    except RuntimeError as failure:
        print(f"error: {failure}", file=sys.stderr)
        return 1
    for problem in plan.problems:
        print(f"error: {problem}", file=sys.stderr)
    if plan.problems:
        print("\nStopping before anything starts: .env was not changed.", file=sys.stderr)
        return 3
    if not plan.generate:
        print("    JWT_SECRET_KEY and ENCRYPTION_MASTER_KEY are already set in .env; keeping them.")
    else:
        print(f"    Wrote {' and '.join(plan.generate)} to .env (new random values, not shown).")
        for name in plan.replaced_placeholders:
            if name != "JWT_SECRET_KEY":
                print(f"    {name} held a placeholder from the documentation, not a key; it was replaced.")
        if plan.replaced_published:
            print(
                "    The old JWT_SECRET_KEY was a value published in this repository. Everyone, administrators included, is signed out and must sign in again."
            )
        if "ENCRYPTION_MASTER_KEY" in plan.generate:
            print("    ENCRYPTION_MASTER_KEY: back it up with .env from now on. A catalog-api release after v0.21.0 encrypts any Discogs")
            print("    credentials already stored the first time it starts with this key, and they cannot be read again without it.")
    rendered = render_api(docker or Docker())
    if rendered is None:
        print("    Compose could not render the stack here, so the values the api will receive were not compared.")
        return 0
    stale = rendered_app_secret_problems(rendered)
    for problem in stale:
        print(f"error: {problem}", file=sys.stderr)
    if stale:
        print(
            "\nStopping before anything starts: .env says one thing and Compose renders another (a duplicate, an override file or the shell).",
            file=sys.stderr,
        )
        return 3
    print("    Compose renders a usable JWT_SECRET_KEY and ENCRYPTION_MASTER_KEY for the api.")
    return 0


def url_host(address: str, hostname: str) -> str:
    if address in WILDCARDS:
        return hostname
    address = address.strip("[]")
    return f"[{address}]" if ":" in address else address


def endpoints(mode: str, env_values: Mapping[str, str], environ: Mapping[str, str], hostname: str) -> list[tuple[str, str, str]]:
    """(what, URL, how to sign in) for every browser-facing port, on the address it is bound to."""
    prod = mode == "prod"
    notes = {
        "DASHBOARD_HOST_PORT": "sign in with your admin account",
        "GRAFANA_HOST_PORT": "user admin, password in secrets/grafana_admin_password.txt" if prod else "user admin, password groovemap",
        "NEO4J_HTTP_HOST_PORT": "user neo4j, password in secrets/neo4j_password.txt" if prod else "user neo4j, password groovemap",
        "RABBITMQ_MANAGEMENT_HOST_PORT": "credentials in secrets/rabbitmq_username.txt and secrets/rabbitmq_password.txt"
        if prod
        else "user groovemap, password groovemap",
    }
    shown = (
        "DASHBOARD_HOST_PORT",
        "EXPLORE_HOST_PORT",
        "API_HOST_PORT",
        "GRAFANA_HOST_PORT",
        "NEO4J_HTTP_HOST_PORT",
        "RABBITMQ_MANAGEMENT_HOST_PORT",
    )
    by_variable = {port.variable: port for port in configured_ports(mode, env_values, environ)}
    rows = [
        (
            by_variable[variable].label,
            f"http://{url_host(by_variable[variable].address, hostname)}:{by_variable[variable].port}",
            notes.get(variable, ""),
        )
        for variable in shown
    ]
    try:
        shared = stores.read_stores(env_values, environ).shared_monitoring
    except stores.StoreConfigError:
        shared = False
    if not shared:
        return rows
    # This stack runs no Grafana, so there is no local port and no local admin password to point at.
    grafana = ("Grafana (shared)", effective("GRAFANA_URL", env_values, environ, "http://localhost:3000"), "your own sign-in on the shared Grafana")
    return [grafana if label == "Grafana" else (label, url, note) for label, url, note in rows]


def render_endpoints(rows: Sequence[tuple[str, str, str]]) -> str:
    width = max(len(label) for label, _, _ in rows)
    return "\n".join(f"    {label.ljust(width)}  {url}" + (f"  ({note})" if note else "") for label, url, note in rows)


def short_hostname() -> str:
    return socket.gethostname().split(".")[0] or "localhost"


# --- console sign-in without TLS ---------------------------------------------------------

INSECURE_CONSOLE_VARIABLE = "GROOVEMAP_ALLOW_INSECURE_CONSOLE"
INSECURE_CONSOLE_MARKER = "# Written by just deploy at your request: the console's session cookie is not Secure (plain-http LAN)"
# Exit status of `console-http` when it changed .env and `dashboard` must be recreated to read it.
CONSOLE_RECREATE = 10
PROXY_DOCS = "skills/groovemap-homelab/references/reverse-proxy.md and docs/homelab.md"


def is_plain_http_remote(url: str) -> bool:
    """True for an http:// URL whose host is not this machine (localhost or a loopback address)."""
    scheme, separator, rest = url.strip().partition("://")
    if not separator or scheme.lower() != "http":
        return False
    host = rest.split("/", 1)[0].rsplit("@", 1)[-1]
    host = host[1:].split("]", 1)[0] if host.startswith("[") else host.split(":", 1)[0]
    if not host or host.lower() == "localhost" or host.lower().endswith(".localhost"):
        return False
    try:
        return not ipaddress.ip_address(host).is_loopback
    except ValueError:
        return True


def insecure_console_allowed(env_values: Mapping[str, str], environ: Mapping[str, str]) -> bool:
    """The opt-in as docker-compose.prod.yml reads it: only the exact value `true` counts."""
    return effective(INSECURE_CONSOLE_VARIABLE, env_values, environ) == "true"


def console_needs_https(mode: str, env_values: Mapping[str, str], environ: Mapping[str, str], hostname: str) -> tuple[str, str] | None:
    """(console URL, APP_BASE_URL) when the console's Secure cookie will be dropped, else None.

    Either the configured public origin (APP_BASE_URL) or the console's own published URL
    being plain http on a non-loopback host triggers it, unless the opt-in is set. The console
    URL is the one the endpoints block prints.
    """
    if mode != "prod" or insecure_console_allowed(env_values, environ):
        return None
    console = next(url for what, url, _ in endpoints(mode, env_values, environ, hostname) if what == "Operations console")
    base_url = effective("APP_BASE_URL", env_values, environ)
    if is_plain_http_remote(base_url) or is_plain_http_remote(console):
        return console, base_url
    return None


def console_https_notice(console: str, base_url: str, command: str) -> str:
    if is_plain_http_remote(base_url):
        reason = f"GrooveMap is configured for plain http (APP_BASE_URL={base_url}), so the console at {console}"
    else:
        reason = f"The console at {console} is published over plain http, so it"
    return "\n".join(
        [
            f"    {reason}",
            "    is reached without TLS. Its session cookie is Secure, and a browser drops a Secure",
            "    cookie on http away from localhost, so signing in will silently return to the login form.",
            "",
            "    Pick one:",
            "      1. Recommended: put a TLS reverse proxy in front of the console and set APP_BASE_URL to",
            f"         its https:// address. See {PROXY_DOCS}.",
            f"      2. On a trusted LAN only: set {INSECURE_CONSOLE_VARIABLE}=true in .env, which turns",
            f"         the Secure attribute off for the console. Then recreate it: {command}",
            "         The session cookie then travels unencrypted, so anyone on the network path can read it.",
        ]
    )


def console_http(
    mode: str,
    *,
    env_path: Path,
    environ: Mapping[str, str],
    hostname: str,
    recreate_command: str,
    interactive: bool,
    ask: Callable[[str], str] = input,
) -> int:
    """Explain the sign-in limitation; interactively offer the opt-in (default no).

    Returns CONSOLE_RECREATE when .env was changed and `dashboard` has to be recreated, else 0.
    """
    env_values = read_env(env_path)
    found = console_needs_https(mode, env_values, environ, hostname)
    if found is None:
        return 0
    print("\n==> Console sign-in")
    print(console_https_notice(*found, recreate_command))
    if not interactive:
        return 0
    if INSECURE_CONSOLE_VARIABLE in environ:
        print(
            f"\n    {INSECURE_CONSOLE_VARIABLE} is set to {environ[INSECURE_CONSOLE_VARIABLE]!r} in your shell, which outranks .env; unset it to change this."
        )
        return 0
    if ask(f"\n    Set {INSECURE_CONSOLE_VARIABLE}=true now and recreate the console? [y/N] ").strip().lower() not in ("y", "yes"):
        print("    Left as it is. The console's sign-in needs HTTPS.")
        return 0
    text = env_path.read_text() if env_path.exists() else ""
    write_env_text(env_path, set_env_values(text, {INSECURE_CONSOLE_VARIABLE: "true"}, INSECURE_CONSOLE_MARKER))
    print(f"    Set {INSECURE_CONSOLE_VARIABLE}=true in .env.")
    return CONSOLE_RECREATE


# --- command line ----------------------------------------------------------------------


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="deploy_helpers", description="Helpers for scripts/deploy.sh (`just deploy`).")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("preflight", help="check Docker, architecture, memory and ports; exit 0 to go ahead, 3 to stop")
    check.add_argument("--mode", choices=("prod", "dev"), default="prod")
    check.add_argument("--yes", action="store_true", help="accepted for compatibility; deploy no longer asks anything on arm64")
    check.add_argument("--force", action="store_true", help="go ahead below the memory minimum")
    disk = commands.add_parser("disk-check", help="check free space on the filesystem behind each data volume; exit 0 to go ahead, 3 to stop")
    disk.add_argument(
        "rendered", nargs="?", type=Path, help="`docker compose config --format json`; without it every volume is assumed to be on Docker's data root"
    )
    disk.add_argument("--force", action="store_true", help="go ahead below the disk minimums")
    data = commands.add_parser(
        "postgres-data-check",
        help="check the postgres image's major against the PG_VERSION of the data volume it would mount; exit 0 to go ahead, 3 to stop",
    )
    data.add_argument("rendered", nargs="?", type=Path, help="`docker compose --profile '*' config --format json`; without it the check stops")
    data.add_argument("--mode", choices=("prod", "dev"), default="prod")
    sizing = commands.add_parser(
        "configure", help="write Neo4j and PostgreSQL sizing and APP_BASE_URL into .env where they are unset (production overlay)"
    )
    sizing.add_argument("--mode", choices=("prod", "dev"), default="prod")
    commands.add_parser(
        "env-images",
        help=f"check the image pins in an existing .env against .env.example; exit 0 when all are set, {ENV_IMAGES_NONE} when none are "
        "(env-init completes the file), 3 to stop when only some are",
    )
    commands.add_parser(
        "app-secrets", help="give the development stack its own JWT_SECRET_KEY and ENCRYPTION_MASTER_KEY in .env; exit 3 on a bad value"
    )
    commands.add_parser("profile-enabled", help=f"exit 0 if COMPOSE_PROFILES (shell or .env) includes {PROFILE}, else 1")
    commands.add_parser("enable-profile", help=f"add {PROFILE} to COMPOSE_PROFILES in .env")
    evidence = commands.add_parser(
        "musicbrainz-volumes", help="print the Compose volumes only the musicbrainz profile mounts; exit 1 if the render cannot tell"
    )
    evidence.add_argument("rendered", type=Path, help="`docker compose --profile '*' config --format json`")
    latch = commands.add_parser(
        "musicbrainz-latch", help="exit 0 if loader_extraction_latch has a musicbrainz row; give the compose command after --"
    )
    latch.add_argument("compose", nargs=argparse.REMAINDER)
    store_check = commands.add_parser(
        "stores",
        help="check the GROOVEMAP_POSTGRES / GROOVEMAP_VALKEY / GROOVEMAP_MONITORING settings; exit 0 to go ahead, 3 to stop before anything changes",
    )
    store_check.add_argument("--mode", choices=("prod", "dev"), default="prod")
    store_check.add_argument("--project-name")
    failure = commands.add_parser(
        "store-check-failure", help="explain a failed store-check one-shot that could not resolve or reach its server; exit 0 if it did, 1 if not"
    )
    failure.add_argument("store", choices=stores.STORES)
    failure.add_argument("output", type=Path, help="what the store-check one-shot printed")
    failure.add_argument("rendered", type=Path, help="`docker compose --profile '*' config --format json`")
    commands.add_parser(
        "store-files",
        help="print each overlay to add after the production overlay, one per line: an external store's with its store-check service, "
        "then the shared-monitoring overlay alone",
    )
    commands.add_parser("stack-container", help="print the container whose presence says the stack has been started")
    compose_file = commands.add_parser(
        "compose-file",
        help="for the production stack (the files include docker-compose.prod.yml) or with an external store or shared monitoring, keep "
        "COMPOSE_FILE in .env equal to the given files; otherwise remove deploy's",
    )
    compose_file.add_argument("files", nargs="+", help="the Compose files deploy uses, in order")
    name = commands.add_parser("project-name", help="print the Compose project name")
    name.add_argument("--project-name")
    urls = commands.add_parser("endpoints", help="print the configured browser-facing endpoints")
    urls.add_argument("--mode", choices=("prod", "dev"), default="prod")
    console = commands.add_parser("console-http", help="explain (and offer to fix) console sign-in on a plain-http host; exit 10 if .env changed")
    console.add_argument("--mode", choices=("prod", "dev"), default="prod")
    console.add_argument("--recreate-command", default="docker compose up -d --no-deps dashboard")
    override = commands.add_parser(
        "override-check", help=f"compare `docker compose config --format json` without and with {OVERRIDE_FILE}; exit 0 to go ahead, 3 to stop"
    )
    override.add_argument("before", type=Path, help="the render without the override")
    override.add_argument("after", type=Path, help="the render with the override")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None, docker: Docker | None = None, environ: Mapping[str, str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    docker = docker or Docker()
    environ = os.environ if environ is None else environ
    env_values = read_env(ENV_FILE)
    if args.command == "preflight":
        return preflight(args.mode, force=args.force, docker=docker, environ=environ, env_values=env_values)
    if args.command == "disk-check":
        try:
            config = json.loads(args.rendered.read_text()) if args.rendered else None
        except (OSError, json.JSONDecodeError) as problem:
            print(f"error: could not read the rendered stack: {problem}", file=sys.stderr)
            return 1
        return disk_check(config, force=args.force, docker=docker, environ=environ)
    if args.command == "postgres-data-check":
        try:
            configured = stores.read_stores(env_values, environ)
        except stores.StoreConfigError as invalid:
            print(f"error: {invalid}", file=sys.stderr)
            return 3
        if configured.postgres == stores.EXTERNAL:
            show(Finding("ok", "PostgreSQL is external: its data directory belongs to that server"))
            return 0
        try:
            config = json.loads(args.rendered.read_text()) if args.rendered else None
        except (OSError, json.JSONDecodeError) as problem:
            print(f"error: could not read the rendered stack: {problem}", file=sys.stderr)
            return 1
        finding = postgres_data_finding(config, docker, args.mode)
        show(finding)
        if finding.level == "stop":
            print("\nStopping before PostgreSQL starts: no container was started and no data was changed.")
            return 3
        return 0
    if args.command == "configure":
        if args.mode == "dev":
            print(
                "    The development stack fixes its own Neo4j sizing and URLs in docker-compose.yml and runs PostgreSQL on its defaults; nothing to write."
            )
            return 0
        info, error = docker.info()
        if info is None:
            print(f"error: Docker Engine is not reachable: {error}", file=sys.stderr)
            return 1
        try:
            messages = configure(ENV_FILE, TEMPLATE, int(info.get("MemTotal") or 0), short_hostname(), environ, int(info.get("NCPU") or 0))
        except stores.StoreConfigError as invalid:
            print(f"error: {invalid}", file=sys.stderr)
            return 3
        for message in messages:
            print(f"    {message}")
        return 0
    if args.command == "env-images":
        keys = template_image_keys(TEMPLATE.read_text())
        if keys and len(unset_images(keys, env_values, environ)) == len(keys):
            return ENV_IMAGES_NONE
        partial = env_images_finding(keys, env_values, environ)
        if partial is None:
            return 0
        show(partial)
        print("\nStopping before anything changes: .env needs the reviewed image digests.")
        return 3
    if args.command == "app-secrets":
        return app_secrets_command(ENV_FILE, environ, docker=docker)
    if args.command == "profile-enabled":
        return 0 if has_profile(effective("COMPOSE_PROFILES", env_values, environ)) else 1
    if args.command == "enable-profile":
        merged = merge_profiles(env_values.get("COMPOSE_PROFILES", ""))
        write_env_text(ENV_FILE, set_env_values(ENV_FILE.read_text(), {"COMPOSE_PROFILES": merged}, PROFILE_MARKER))
        print(f"    Set COMPOSE_PROFILES={merged} in .env, so every later `docker compose up` keeps MusicBrainz running.")
        return 0
    if args.command == "musicbrainz-volumes":
        try:
            volumes = musicbrainz_exclusive_volumes(json.loads(args.rendered.read_text()))
        except (OSError, json.JSONDecodeError):
            volumes = None
        if volumes is None:
            return 1
        for key in sorted(volumes):
            print(key)
        return 0
    if args.command == "musicbrainz-latch":
        compose_argv = [word for word in args.compose if word != "--"]
        try:
            configured = stores.read_stores(env_values, environ)
        except stores.StoreConfigError:
            return 1
        return 0 if compose_argv and musicbrainz_latch(compose_argv, configured=configured) else 1
    if args.command == "stores":
        project = project_name(args.project_name, env_values, environ)
        findings = store_findings(
            args.mode,
            env_values=env_values,
            environ=environ,
            secrets_dir=SECRETS_DIR,
            image_policy=load_image_policy(),
            local_volumes=lambda: project_volumes(docker, project),
        )
        for finding in findings:
            show(finding)
        if any(finding.level == "stop" for finding in findings):
            print("\nStopping before anything changes: fix the store settings marked [stop] and re-run.")
            return 3
        for placeholder in leave_ca_placeholders(env_values, environ, SECRETS_DIR):
            print(f"    Left an empty {placeholder}: the overlay mounts it, and nothing reads it while that store does not verify its server.")
        return 0
    if args.command == "compose-file":
        try:
            configured = stores.read_stores(env_values, environ)
        except stores.StoreConfigError as error:
            print(f"error: {error}", file=sys.stderr)
            return 3
        change = sync_compose_file(ENV_FILE, args.files, owns_compose_file(stores.PROD_OVERLAY in args.files, configured))
        if change:
            print(f"    {change}")
        return 0
    if args.command in ("store-files", "stack-container"):
        try:
            configured = stores.read_stores(env_values, environ)
        except stores.StoreConfigError as error:
            print(f"error: {error}", file=sys.stderr)
            return 3
        if args.command == "stack-container":
            print(configured.stack_container)
        for store in configured.external if args.command == "store-files" else ():
            print(f"{stores.OVERLAYS[store]} {stores.STORE_CHECK_SERVICES[store]}")
        if args.command == "store-files" and configured.shared_monitoring:
            print(stores.MONITORING_OVERLAY)  # no check one-shot: the collector's healthcheck validates its endpoints
        return 0
    if args.command == "store-check-failure":
        try:
            output = args.output.read_text(errors="replace")
        except OSError:
            return 1
        try:
            rendered = json.loads(args.rendered.read_text())
        except (OSError, json.JSONDecodeError):
            rendered = {}
        explanation = store_check_failure(args.store, output, rendered, env_values, environ)
        if explanation is None:
            return 1
        print(f"deploy: {explanation}", file=sys.stderr)
        return 0
    if args.command == "project-name":
        print(project_name(args.project_name, env_values, environ))
        return 0
    if args.command == "console-http":
        return console_http(
            args.mode,
            env_path=ENV_FILE,
            environ=environ,
            hostname=short_hostname(),
            recreate_command=args.recreate_command,
            interactive=sys.stdin.isatty() and sys.stdout.isatty(),
        )
    if args.command == "override-check":
        try:
            findings = check_override(
                json.loads(args.before.read_text()),
                json.loads(args.after.read_text()),
                parse_allowed_services(effective(OVERRIDE_ALLOW_VARIABLE, env_values, environ)),
                local_engine(environ),
            )
        except (OSError, json.JSONDecodeError) as error:
            print(f"error: could not read the rendered stack: {error}", file=sys.stderr)
            return 1
        for finding in findings:
            show(finding)
        if any(finding.level == "stop" for finding in findings):
            print(f"\nStopping before the stack starts: fix {OVERRIDE_FILE} and re-run.")
            return 3
        return 0
    print(render_endpoints(endpoints(args.mode, env_values, environ, short_hostname())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
