"""Which stores and monitoring services the stack runs itself, and the one way the deploy gate and its probes reach PostgreSQL.

`GROOVEMAP_POSTGRES` and `GROOVEMAP_VALKEY` (the shell, then .env, as Compose reads them) are
`local`, the default, or `external`. A local store is the stack's own container, addressed exactly
as before. An external store adds its overlay (`docker-compose.external-<store>.yml`) after the
production overlay: that overlay moves the local store into the `local-stores` profile, adds a
`store-check-<store>` one-shot from the same pinned image, and rewires the services to the
external server. Without either variable set to `external` no overlay is added, so the rendered
stack is byte for byte what it was before external stores existed.

`GROOVEMAP_MONITORING` is `local`, the default, or `shared`. Shared monitoring adds
`docker-compose.shared-monitoring.yml` after the store overlays: it moves Grafana, VictoriaMetrics,
VictoriaTraces, node-exporter and cAdvisor into the `local-monitoring` profile and points the
collector's exporters and the console's probes at the operator's shared services (SHARED_* in
.env). PostgreSQL's exporter follows the PostgreSQL mode instead: the external-postgres overlay
omits the local one and probes and scrapes EXTERNAL_POSTGRES_EXPORTER_ADDRESS when it is set.

Every PostgreSQL query of the deploy gate (scripts/discogs_import_status.py) and of deploy's
MusicBrainz latch probe (scripts/deploy_helpers.py) goes through `psql_argv`:

- local: `docker compose exec -T postgres`, psql over the container's trusted local socket;
- external: `docker compose run --rm --no-deps -T store-check-postgres`, psql from the pinned
  postgres image on the stack network, with the role and password read from the Docker secret
  files inside the container. No credential is ever on a command line.

Either way a failure is the caller's "cannot determine", never a guess. Stdlib only and Python
3.10, like the scripts that load it by path (tests/deploy/test_python310_compat.py).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path


LOCAL = "local"
EXTERNAL = "external"
MODES = (LOCAL, EXTERNAL)
STORES = ("postgres", "valkey")
MODE_VARIABLES = {"postgres": "GROOVEMAP_POSTGRES", "valkey": "GROOVEMAP_VALKEY"}
OVERLAYS = {"postgres": "docker-compose.external-postgres.yml", "valkey": "docker-compose.external-valkey.yml"}
STORE_CHECK_SERVICES = {"postgres": "store-check-postgres", "valkey": "store-check-valkey"}
# Every service that connects to each external store, in the overlay that rewires it. This is the one
# place the list lives: the homelab skill's override example and references are tested against it,
# and the overlays are tested to render exactly this set. A service on a different Docker network
# from the store cannot resolve its host, so an operator who attaches the store to an existing
# network must attach all of them. store-check-<store> is the deploy-time check, and
# store-check-postgres is also where the gate's and the latch probe's psql run (`psql_argv`).
STORE_CLIENTS = {
    "postgres": (
        "api",
        "brainztableinator",
        "dashboard",
        "embeddings",
        "insights",
        "schema-init",
        "similar-artists",
        "store-check-postgres",
        "tableinator",
    ),
    "valkey": ("api", "dashboard", "insights", "store-check-valkey"),
}
# The profile an overlay moves a local store (and its exporter) into; nothing ever enables it.
LOCAL_STORES_PROFILE = "local-stores"
LOCAL_STORE_SERVICES = {"postgres": ("postgres", "postgres-exporter"), "valkey": ("valkey", "valkey-exporter")}
# The container whose presence says this stack has been started: its own postgres, or, with an
# external PostgreSQL, neo4j (which the gate needs as well).
STACK_CONTAINERS = {LOCAL: "groovemap-postgres", EXTERNAL: "groovemap-neo4j"}

# Shared monitoring. The overlay is added after the store overlays; its profile, like local-stores,
# is never enabled, so the services are omitted rather than removed (the override check forbids
# removing a service). The collector and the console stay local and are the only services that
# reach a shared monitoring endpoint (or an external PostgreSQL exporter): an operator whose shared
# services are containers on another Docker network attaches exactly these to it.
SHARED = "shared"
MONITORING_MODES = (LOCAL, SHARED)
MONITORING_VARIABLE = "GROOVEMAP_MONITORING"
MONITORING_OVERLAY = "docker-compose.shared-monitoring.yml"
LOCAL_MONITORING_PROFILE = "local-monitoring"
SHARED_MONITORING_SERVICES = ("cadvisor", "grafana", "node-exporter", "victoria-metrics", "victoria-traces")
MONITORING_CLIENTS = ("dashboard", "otel-collector")
# Base URLs: the collector appends its write paths, the console its probe paths. Required.
SHARED_URLS = {
    "SHARED_VICTORIA_METRICS_URL": "VictoriaMetrics (the collector remote-writes to <url>/api/v1/write; the console reads history from it)",
    "SHARED_VICTORIA_TRACES_URL": "VictoriaTraces (the collector pushes spans to <url>/insert/opentelemetry/v1/traces)",
}
# Optional. SHARED_GRAFANA_URL is the console server's address for the shared Grafana (alerts and its
# health row); unset, it is GRAFANA_URL, the browser's. The exporters are host:port scrape targets:
# set, the collector scrapes them and the console probes http://<address>; unset, nothing scrapes
# them and the console shows them as shared but not configured.
SHARED_OPTIONAL_URL = "SHARED_GRAFANA_URL"
SHARED_ADDRESSES = {"SHARED_NODE_EXPORTER_ADDRESS": "shared node-exporter", "SHARED_CADVISOR_ADDRESS": "shared cAdvisor"}
POSTGRES_EXPORTER_ADDRESS = "EXTERNAL_POSTGRES_EXPORTER_ADDRESS"
URL = re.compile(r"\Ahttps?://[A-Za-z0-9_.\-]+(?::\d{1,5})?(?:/[A-Za-z0-9_.~\-/]*)?\Z")
ADDRESS = re.compile(r"\A[A-Za-z0-9_.\-]+:\d{1,5}\Z")

# The credentials each external store reads from secrets/, written by the operator (create-secrets.sh
# would otherwise invent a random one that the server does not know).
EXTERNAL_SECRETS = {"postgres": ("postgres_username.txt", "postgres_password.txt"), "valkey": ("valkey_password.txt",)}
# The CA that signs each external server's certificate, mounted at /run/secrets/<name> as PGSSLROOTCERT
# or VALKEY_TLS_CA_FILE. Needed only when that store verifies its server; otherwise the overlay still
# mounts the file, so deploy leaves an empty placeholder that nothing reads.
CA_SECRETS = {"postgres": "postgres_ca.crt", "valkey": "valkey_ca.crt"}

# Transport security. libpq's sslmode: the verify modes check the server against the CA, `require`
# encrypts without checking who answers, and disable/allow/prefer may send everything, password
# included, in the clear.
SSLMODES = ("disable", "allow", "prefer", "require", "verify-ca", "verify-full")
VERIFYING_SSLMODES = ("verify-ca", "verify-full")
PLAINTEXT_SSLMODES = ("disable", "allow", "prefer")
DEFAULT_SSLMODE = "verify-full"
ALLOW_PLAINTEXT = {"postgres": "EXTERNAL_POSTGRES_ALLOW_PLAINTEXT", "valkey": "EXTERNAL_VALKEY_ALLOW_PLAINTEXT"}
PLAINTEXT_RISK = (
    "anyone on the network path between this host and {host} can read the {what} password and every query and answer, and can impersonate the server"
)
# Hosts whose traffic never leaves this machine: loopback, and the Docker host itself as the overlays
# map it (host.docker.internal -> host-gateway). A container name on a shared Docker network is not
# recognized: nothing here can tell that network from one that spans hosts.
LOCAL_HOSTS = frozenset({"host.docker.internal", "localhost", "::1", "[::1]"})
STRICT_TRUE = frozenset({"true", "1", "yes", "on"})
STRICT_FALSE = frozenset({"false", "0", "no", "off"})

# Bare-Compose safety: whenever deploy uses more than the base file (the production overlay, an
# external store or shared monitoring), it writes COMPOSE_FILE (Compose reads it from .env) so
# `docker compose up/ps/logs/exec` with no -f uses exactly deploy's files. Without it a bare command
# on a production host would start the development stack with its fixed, public credentials, or the
# local stores or monitoring with the services pointed at them. The marker says deploy owns it; the
# older wordings are still recognized.
COMPOSE_FILE_VARIABLE = "COMPOSE_FILE"
COMPOSE_FILE_MARKER = (
    "# COMPOSE_FILE is written by just deploy for the production stack and any overlay, so bare docker compose uses its files. Do not edit."
)
PROD_OVERLAY = "docker-compose.prod.yml"
COMPOSE_FILE_MARKERS = (
    COMPOSE_FILE_MARKER,
    "# COMPOSE_FILE is written by just deploy while an overlay is in use, so bare docker compose uses its files. Do not edit.",
    "# COMPOSE_FILE is written by just deploy while a store is external, so bare docker compose uses its files. Do not edit.",
)
# Databases GrooveMap never uses on a shared server: the maintenance database and the templates.
RESERVED_DATABASES = frozenset({"postgres", "template0", "template1"})
DATABASE_NAME = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]{0,62}\Z")
HOST_NAME = re.compile(r"\A[A-Za-z0-9_.:\[\]-]+\Z")
# python-libraries' valkey_key_prefix rule: letters, digits and _-.:, and more than colons.
KEY_PREFIX = re.compile(r"\A[A-Za-z0-9_.:-]+\Z")
VALKEY_MAX_DB = 255

# Run inside the postgres container (local) or the store-check-postgres one-shot (external). The
# production overlay unsets POSTGRES_USER and mounts the username as a secret file; the base file
# sets it directly. Locally psql connects over the socket the official image trusts, so no
# password is involved. The one-shot sets PGHOST, so psql connects over the network and reads the
# password from the secret file into PGPASSWORD. The query is `$1`.
PSQL_SHELL = (
    'u="${POSTGRES_USER:-}"; '
    'if [ -z "$u" ] && [ -n "${POSTGRES_USER_FILE:-}" ]; then u="$(cat "$POSTGRES_USER_FILE")"; fi; '
    'if [ -z "$u" ]; then echo "no PostgreSQL user: neither POSTGRES_USER nor POSTGRES_USER_FILE is set" >&2; exit 2; fi; '
    'if [ -n "${PGHOST:-}" ] && [ -n "${POSTGRES_PASSWORD_FILE:-}" ]; then PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")"; export PGPASSWORD; fi; '
    'exec psql -X -U "$u" -d "${POSTGRES_DB:-groovemap}" -v ON_ERROR_STOP=1 -tAq -c "$1"'
)


ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*=(?P<value>.*)$")


def _unquote(raw: str) -> str:
    value = raw.strip()
    if value[:1] in ("'", '"') and value[0] in value[1:]:
        # Quoted: the text up to the matching closing quote; anything after it (a comment) is ignored, as in Compose.
        return value[1 : value.index(value[0], 1)]
    # Compose's dotenv reader drops an unquoted inline comment that follows whitespace.
    return re.split(r"\s+#", value, maxsplit=1)[0].strip()


def parse_env(text: str) -> dict[str, str]:
    """Read KEY=VALUE assignments the way Compose's .env reader does, ignoring comments."""
    values = {}
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        match = ASSIGNMENT.match(line)
        if match:
            values[match["key"]] = _unquote(match["value"])
    return values


def read_env(path: Path) -> dict[str, str]:
    return parse_env(path.read_text()) if path.exists() else {}


def compose_file_marked(text: str) -> bool:
    """True when .env text carries deploy's COMPOSE_FILE marker (any wording), so deploy owns that COMPOSE_FILE."""
    return any(marker in text.splitlines() for marker in COMPOSE_FILE_MARKERS)


class StoreConfigError(ValueError):
    """The store settings are not ones this deployment can run with."""


@dataclass(frozen=True)
class Stores:
    """Where each store lives, LOCAL (the stack's own container) or EXTERNAL, and whether monitoring is LOCAL or SHARED."""

    postgres: str = LOCAL
    valkey: str = LOCAL
    monitoring: str = LOCAL

    def mode(self, store: str) -> str:
        return self.postgres if store == "postgres" else self.valkey

    @property
    def external(self) -> tuple[str, ...]:
        return tuple(store for store in STORES if self.mode(store) == EXTERNAL)

    @property
    def overlays(self) -> list[str]:
        """The overlay files to add, in order, after the production overlay and before the operator's override."""
        return [OVERLAYS[store] for store in self.external] + ([MONITORING_OVERLAY] if self.shared_monitoring else [])

    @property
    def shared_monitoring(self) -> bool:
        return self.monitoring == SHARED

    @property
    def stack_container(self) -> str:
        return STACK_CONTAINERS[self.postgres]


def _source(key: str, env_values: Mapping[str, str], environ: Mapping[str, str]) -> tuple[str, str]:
    """Return the Compose-precedence value and its source (shell, then .env)."""
    if key in environ:
        # Compose gives a shell variable precedence even when it is empty. `${VAR:-default}`
        # then chooses its default; it does not fall through to the value in .env.
        return environ[key].strip(), "the shell"
    recorded = env_values.get(key, "").strip()
    if recorded:
        return recorded, ".env"
    return "", "default"


def _effective(key: str, env_values: Mapping[str, str], environ: Mapping[str, str]) -> str:
    return _source(key, env_values, environ)[0]


def read_stores(env_values: Mapping[str, str], environ: Mapping[str, str]) -> Stores:
    """The configured modes; an empty or missing variable is LOCAL. Anything else is refused, never guessed."""
    modes = {}
    for store, variable in MODE_VARIABLES.items():
        value = _effective(variable, env_values, environ) or LOCAL
        if value not in MODES:
            raise StoreConfigError(f"{variable}={value!r} is not a store mode; use local (the stack's own {store}) or external")
        modes[store] = value
    monitoring = _effective(MONITORING_VARIABLE, env_values, environ) or LOCAL
    if monitoring not in MONITORING_MODES:
        raise StoreConfigError(
            f"{MONITORING_VARIABLE}={monitoring!r} is not a monitoring mode; use local (the stack's own Grafana, VictoriaMetrics, "
            "VictoriaTraces, node-exporter and cAdvisor) or shared"
        )
    return Stores(**modes, monitoring=monitoring)


def recorded_decisions(env_values: Mapping[str, str], environ: Mapping[str, str]) -> list[tuple[str, str, str]]:
    """(decision, value, where it was recorded) for each reuse decision: PostgreSQL, Valkey and monitoring.

    The value is the one read_stores validated, so a setting it refuses raises StoreConfigError here
    too instead of being displayed. `where` is ".env", "the shell", or "default" when nothing records
    it (the stack then runs its own container(s)). Anything recorded, including `local`, is an
    answer the operator already gave.
    """
    configured = read_stores(env_values, environ)
    names = {"postgres": "PostgreSQL", "valkey": "Valkey"}
    variables = [(names[store], MODE_VARIABLES[store], configured.mode(store)) for store in STORES]
    variables.append(("Monitoring", MONITORING_VARIABLE, configured.monitoring))
    return [(name, value, _source(variable, env_values, environ)[1]) for name, variable, value in variables]


def is_local_host(host: str) -> bool:
    """True when traffic to `host` from a stack container never leaves this machine (LOCAL_HOSTS or 127.0.0.0/8)."""
    host = host.strip().lower()
    return host in LOCAL_HOSTS or bool(re.fullmatch(r"127(?:\.\d{1,3}){3}", host))


def strict_flag(key: str, env_values: Mapping[str, str], environ: Mapping[str, str], default: bool) -> bool | None:
    """A security flag read strictly (python-libraries' rule): true/1/yes/on, false/0/no/off, unset is `default`, anything else None."""
    value = _effective(key, env_values, environ).lower()
    if not value:
        return default
    return True if value in STRICT_TRUE else False if value in STRICT_FALSE else None


def sslmode(env_values: Mapping[str, str], environ: Mapping[str, str]) -> str:
    return _effective("EXTERNAL_POSTGRES_SSLMODE", env_values, environ) or DEFAULT_SSLMODE


def encrypts(store: str, env_values: Mapping[str, str], environ: Mapping[str, str]) -> bool:
    """Whether the connection to the external `store` is encrypted at all."""
    if store == "postgres":
        return sslmode(env_values, environ) not in PLAINTEXT_SSLMODES
    return strict_flag("EXTERNAL_VALKEY_TLS", env_values, environ, default=True) is True


def verifies(store: str, env_values: Mapping[str, str], environ: Mapping[str, str]) -> bool:
    """Whether the external `store`'s certificate is checked against the CA in CA_SECRETS."""
    if store == "postgres":
        return sslmode(env_values, environ) in VERIFYING_SSLMODES
    return encrypts(store, env_values, environ)


def transport_problems(stores: Stores, env_values: Mapping[str, str], environ: Mapping[str, str]) -> list[str]:
    """Refuse a cleartext connection to a server off this machine unless its ALLOW_PLAINTEXT opt-out is set."""
    problems = []
    if "postgres" in stores.external:
        mode = sslmode(env_values, environ)
        if mode not in SSLMODES:
            problems.append(f"EXTERNAL_POSTGRES_SSLMODE={mode!r} is not a libpq sslmode ({', '.join(SSLMODES)})")
    if "valkey" in stores.external:
        for flag in ("EXTERNAL_VALKEY_TLS", "EXTERNAL_VALKEY_TLS_VERIFY_HOSTNAME"):
            if strict_flag(flag, env_values, environ, default=True) is None:
                problems.append(f"{flag}={_effective(flag, env_values, environ)!r} must be true or false (also 1/0, yes/no, on/off)")
    if problems:
        return problems  # the cleartext rule below needs readable settings
    for store in stores.external:
        flag = ALLOW_PLAINTEXT[store]
        allowed = strict_flag(flag, env_values, environ, default=False)
        if allowed is None:
            problems.append(f"{flag}={_effective(flag, env_values, environ)!r} must be true or false")
            continue
        host = _effective(f"EXTERNAL_{store.upper()}_HOST", env_values, environ)
        if host and not encrypts(store, env_values, environ) and not is_local_host(host) and not allowed:
            what = "PostgreSQL role's" if store == "postgres" else "Valkey"
            setting = f"EXTERNAL_POSTGRES_SSLMODE={sslmode(env_values, environ)}" if store == "postgres" else "EXTERNAL_VALKEY_TLS=false"
            problems.append(
                f"{setting} sends credentials and data to {host} in the clear: {PLAINTEXT_RISK.format(host=host, what=what)}. "
                f"Turn TLS on, or set {flag}=true to accept that risk"
            )
    return problems


def transport_warnings(stores: Stores, env_values: Mapping[str, str], environ: Mapping[str, str]) -> list[str]:
    """What the operator accepted about transport security, said out loud on every run."""
    warnings = []
    for store in stores.external:
        host = _effective(f"EXTERNAL_{store.upper()}_HOST", env_values, environ)
        name = "PostgreSQL" if store == "postgres" else "Valkey"
        if not encrypts(store, env_values, environ) and not is_local_host(host):
            # Without the opt-out this is a stop (transport_problems), which says so itself.
            if not strict_flag(ALLOW_PLAINTEXT[store], env_values, environ, default=False):
                continue
            what = "PostgreSQL role's" if store == "postgres" else "Valkey"
            warnings.append(
                f"{name} at {host} is reached in the clear ({ALLOW_PLAINTEXT[store]}=true): {PLAINTEXT_RISK.format(host=host, what=what)}"
            )
        elif store == "postgres" and sslmode(env_values, environ) == "require":
            warnings.append(
                f"PostgreSQL at {host} is encrypted but not verified (EXTERNAL_POSTGRES_SSLMODE=require): a server that impersonates it is not detected"
            )
        elif (
            store == "valkey"
            and encrypts(store, env_values, environ)
            and strict_flag("EXTERNAL_VALKEY_TLS_VERIFY_HOSTNAME", env_values, environ, default=True) is False
        ):
            warnings.append(f"Valkey at {host}: the certificate chain is verified but not the host name (EXTERNAL_VALKEY_TLS_VERIFY_HOSTNAME=false)")
    return warnings


def setting_problems(stores: Stores, env_values: Mapping[str, str], environ: Mapping[str, str]) -> list[str]:
    """What is wrong with the operator's settings for each external store (empty when they are usable)."""
    problems = []

    def get(key: str) -> str:
        return _effective(key, env_values, environ)

    def port(key: str) -> None:
        value = get(key)
        if value and not (value.isdigit() and 0 < int(value) < 65536):
            problems.append(f"{key}={value!r} is not a port number")

    def host(key: str, store: str) -> None:
        value = get(key)
        if not value:
            problems.append(f"{key} is not set; name the host of the existing {store} server")
        elif not HOST_NAME.match(value):
            problems.append(f"{key}={value!r} is not a host name or address")

    if "postgres" in stores.external:
        host("EXTERNAL_POSTGRES_HOST", "PostgreSQL")
        port("EXTERNAL_POSTGRES_PORT")
        database = get("EXTERNAL_POSTGRES_DATABASE") or "groovemap"
        if not DATABASE_NAME.match(database):
            problems.append(f"EXTERNAL_POSTGRES_DATABASE={database!r} is not a plain database name (letters, digits and _)")
        elif database in RESERVED_DATABASES:
            problems.append(f"EXTERNAL_POSTGRES_DATABASE={database!r} is a server database; GrooveMap needs a database of its own")
    if "valkey" in stores.external:
        host("EXTERNAL_VALKEY_HOST", "Valkey")
        port("EXTERNAL_VALKEY_PORT")
        db = get("EXTERNAL_VALKEY_DB") or "0"
        if not (db.isdigit() and int(db) <= VALKEY_MAX_DB):
            problems.append(f"EXTERNAL_VALKEY_DB={db!r} is not a Valkey database number (0-{VALKEY_MAX_DB})")
        prefix = get("EXTERNAL_VALKEY_KEY_PREFIX")
        if not prefix:
            problems.append(
                "EXTERNAL_VALKEY_KEY_PREFIX is not set; every GrooveMap key on a shared Valkey needs a prefix of its own, such as groovemap:"
            )
        elif not KEY_PREFIX.match(prefix) or not prefix.strip(":"):
            problems.append(f"EXTERNAL_VALKEY_KEY_PREFIX={prefix!r} may only use letters, digits and _-.: and must be more than colons")
    return problems + transport_problems(stores, env_values, environ)


def monitoring_problems(stores: Stores, env_values: Mapping[str, str], environ: Mapping[str, str]) -> list[str]:
    """What is wrong with the shared-monitoring and external PostgreSQL exporter settings (empty when they are usable).

    The overlays put these values into the collector's configuration and the console's probes, so
    each one is checked for shape here: a URL that would build a broken write path, or an address
    the collector would read as YAML, stops deploy instead of a collector that never turns healthy.
    """
    problems = []

    def get(key: str) -> str:
        return _effective(key, env_values, environ)

    def url(key: str, required: bool) -> None:
        value = get(key)
        if not value:
            if required:
                problems.append(f"{key} is not set; name the base URL of the shared {SHARED_URLS[key]}")
        elif not URL.match(value) or value.endswith("/"):
            problems.append(f"{key}={value!r} is not a base URL: http:// or https://, a host, an optional port and path, and no trailing /")

    def address(key: str, what: str) -> None:
        value = get(key)
        if value and not (ADDRESS.match(value) and 0 < int(value.rpartition(":")[2]) < 65536):
            problems.append(f"{key}={value!r} is not the host:port of the {what} (no scheme or path)")

    if stores.shared_monitoring:
        for key in SHARED_URLS:
            url(key, required=True)
        url(SHARED_OPTIONAL_URL, required=False)
        for key, what in SHARED_ADDRESSES.items():
            address(key, what)
    if stores.postgres == EXTERNAL:
        address(POSTGRES_EXPORTER_ADDRESS, "PostgreSQL exporter")
    elif get(POSTGRES_EXPORTER_ADDRESS):
        problems.append(
            f"{POSTGRES_EXPORTER_ADDRESS} is set but PostgreSQL is the stack's own (GROOVEMAP_POSTGRES=local), whose exporter runs here; "
            "remove it, or set GROOVEMAP_POSTGRES=external"
        )
    return problems


def version_tuple(version: str) -> tuple[int, ...] | None:
    """`0.5.0` or `v0.5.0` as (0, 5, 0); None for anything else, `unreleased` included."""
    match = re.fullmatch(r"v?(\d+(?:\.\d+)*)", version.strip())
    return tuple(int(part) for part in match[1].split(".")) if match else None


def floor_problems(
    store: str,
    floors: Mapping[str, Mapping[str, str]],
    released_versions: Mapping[str, str],
    released_digests: Mapping[str, str],
    owners: Mapping[str, str],
    env_values: Mapping[str, str],
    environ: Mapping[str, str],
) -> list[str]:
    """Why an external `store` cannot run on this deployment's images yet (empty when the floor is met).

    A floor is met when the reviewed release set (RELEASED_IMAGE_DIGESTS and the versions beside
    it) pins, for every image the floor names, a version at or above it, and the operator's .env
    runs exactly that reviewed digest. A floor that is not a version (UNRELEASED) is never met.
    """
    problems = []
    for variable, floor in floors.get(store, {}).items():
        repository = owners.get(variable, variable)
        needed = version_tuple(floor)
        released = released_versions.get(variable, "")
        have = version_tuple(released)
        if needed is None:
            problems.append(f"{repository} has no release with external-{store} support yet (capability floor: {floor})")
            continue
        if have is None or have < needed:
            problems.append(
                f"the reviewed release set pins {repository} {released or 'with no version'}, below v{floor}, the first with external-{store} support"
            )
            continue
        pinned = _effective(variable, env_values, environ).rpartition("@sha256:")[2]
        if pinned != released_digests.get(variable):
            problems.append(
                f"{variable} in .env is not the reviewed {repository} v{released}; run `just env-init` to move .env to the reviewed digests"
            )
    return problems


def psql_argv(compose_argv: Sequence[str], sql: str, stores: Stores) -> list[str]:
    """The command that runs one read-only query against the stack's PostgreSQL, wherever it lives."""
    if stores.postgres == EXTERNAL:
        return [*compose_argv, "run", "--rm", "--no-deps", "-T", STORE_CHECK_SERVICES["postgres"], "sh", "-c", PSQL_SHELL, "sh", sql]
    return [*compose_argv, "exec", "-T", "postgres", "sh", "-c", PSQL_SHELL, "sh", sql]
