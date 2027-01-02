"""Deploy-config regression tests for a batch of P3 config/deploy bug-hunt beads.

Covers:

- The extractor image never honored STARTUP_DELAY (no start.sh shim, raw
  ENTRYPOINT), so the dead ``STARTUP_DELAY: "30"`` knob must not remain on
  extractor-discogs/extractor-musicbrainz — it silently did nothing and misled
  operators into believing a startup stagger existed.
- The api and insights images (catalog-api, analytics-engine) use a direct
  ENTRYPOINT with no start.sh shim and never read ``STARTUP_DELAY``; their startup
  ordering comes from ``depends_on`` health conditions. The remaining consumer
  images run a PID-1 shell (``/app/start.sh``) that sleeps ``STARTUP_DELAY``
  seconds before ``exec``-ing python. A non-interactive shell installs no SIGTERM
  handler, so without an init process forwarding signals, a stop/restart landing
  in that window is silently ignored until Docker's SIGKILL grace period.
  ``init: true`` (tini as PID 1) fixes this uniformly and also gives every Python
  service signal forwarding and zombie reaping.
- Operator helpers that invoke the API container must match the
  Compose ``container_name:`` the API service actually runs under.

These tests parse the compose YAML directly (no ``docker`` binary required), mirroring
the pattern in test_docker_compose_prod.py.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from tests.deploy.test_compose_one_shots_and_collector import _render
from tests.deploy.test_docker_compose_prod import _prod_compose


REPO_ROOT = Path(__file__).resolve().parents[2]

# Python services that must run under tini (init: true). The consumer images
# (graphinator, tableinator, ...) build a /app/start.sh shim that sleeps
# STARTUP_DELAY before `exec`-ing python (a real PID-1 shell). api and insights
# have a direct ENTRYPOINT and no shim; they keep init: true for signal
# forwarding and zombie reaping, and are ordered by depends_on, not a delay.
# schema-init execs python directly and extractor-* runs the raw Rust binary,
# so neither needs init: true.
PYTHON_START_SH_SERVICES = [
    "api",
    "graphinator",
    "brainzgraphinator",
    "tableinator",
    "brainztableinator",
    "dashboard",
    "explore",
    "insights",
]

EXTRACTOR_SERVICES = ["extractor-discogs", "extractor-musicbrainz"]


def _load_compose(path: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(path.read_text())
    return loaded


def _base_compose() -> dict[str, Any]:
    return _load_compose(REPO_ROOT / "docker-compose.yml")


class TestExtractorStartupDelayRemoved:
    """STARTUP_DELAY was dead on both per-source extractor images."""

    def test_extractor_services_have_no_startup_delay_env(self) -> None:
        compose = _base_compose()
        for name in EXTRACTOR_SERVICES:
            env = compose["services"][name].get("environment", {}) or {}
            assert "STARTUP_DELAY" not in env, f"{name} still sets the dead STARTUP_DELAY knob"

    def test_extractor_services_consume_their_source_owned_images(self) -> None:
        """gm-deployment-989.1: the combined image was split per source (ADR 0005),
        so the two extractors no longer share one released image."""
        compose = _base_compose()
        images = {compose["services"][name]["image"] for name in EXTRACTOR_SERVICES}
        assert len(images) == 2
        assert compose["services"]["extractor-discogs"]["image"].startswith("${DISCOGS_INGESTION_IMAGE:?")
        assert compose["services"]["extractor-musicbrainz"]["image"].startswith("${MUSICBRAINZ_INGESTION_IMAGE:?")


class TestPythonServicesForwardSignalsDuringStartupDelay:
    """Use init so signals reach each Python service's real process (and the start.sh shell where one exists)."""

    def test_start_sh_python_services_have_init_true(self) -> None:
        compose = _base_compose()
        for name in PYTHON_START_SH_SERVICES:
            assert compose["services"][name].get("init") is True, f"{name} is missing init: true"

    def test_extractor_services_do_not_need_init_true(self) -> None:
        """extractor-* run the raw binary directly (no shell/sleep at PID 1), so
        init: true is not required there — its absence is intentional, not an
        oversight of the fix-one-fix-all sweep."""
        compose = _base_compose()
        for name in EXTRACTOR_SERVICES:
            assert compose["services"][name].get("init") is not True

    def test_schema_init_does_not_need_init(self) -> None:
        """The deployment consumes the schema repository's released image."""
        compose = _base_compose()
        assert compose["services"]["schema-init"].get("init") is not True
        assert "build" not in compose["services"]["schema-init"]
        assert compose["services"]["schema-init"]["image"].startswith("${DATABASE_SCHEMA_IMAGE:?")


class TestRepositoryBoundary:
    def test_no_service_uses_a_sibling_build_context(self) -> None:
        compose = _base_compose()
        assert all("build" not in service for service in compose["services"].values())


class TestOperatorHelperServiceBoundary:
    """Operator helpers address Compose services, not fixed container names."""

    def test_reset_password_uses_compose_services(self) -> None:
        script = (REPO_ROOT / "scripts" / "reset-password.sh").read_text()
        assert "docker exec" not in script
        assert 'exec -T -e "RESET_PW=${GM_NEW_PASSWORD}" api python3' in script
        assert 'exec -T -e "PGPASSWORD=${GM_POSTGRES_PASSWORD}" postgres' in script


class TestBatchProcessingDeploymentContract:
    """Stack defaults retain the proven throughput and drain thresholds."""

    def test_neo4j_consumers_use_optimized_batch_settings(self) -> None:
        services = _base_compose()["services"]
        for name in ("graphinator", "brainzgraphinator"):
            environment = services[name]["environment"]
            assert int(environment["NEO4J_BATCH_SIZE"]) >= 500
            assert float(environment["NEO4J_BATCH_FLUSH_INTERVAL"]) <= 2.0

    def test_postgres_consumers_use_optimized_batch_settings(self) -> None:
        services = _base_compose()["services"]
        for name in ("tableinator", "brainztableinator"):
            environment = services[name]["environment"]
            assert int(environment["POSTGRES_BATCH_SIZE"]) >= 500
            assert float(environment["POSTGRES_BATCH_FLUSH_INTERVAL"]) <= 2.0


def test_musicbrainz_path_is_profile_gated_and_undepended_on() -> None:
    services = _load_compose(Path(__file__).resolve().parents[2] / "docker-compose.yml")["services"]
    gated = {"extractor-musicbrainz", "brainzgraphinator", "brainztableinator"}
    assert {name for name, service in services.items() if "musicbrainz" in service.get("profiles", [])} == gated
    for name, service in services.items():
        assert gated.isdisjoint(service.get("depends_on", {})), f"{name} depends on a profile-gated service"


class TestNeo4jStartupSettings:
    """Neo4j 2026.10.2 starts without removed-setting or X-Forward warnings (gm-deployment-dfu6)."""

    @staticmethod
    def _environment(compose: dict[str, Any]) -> dict[str, Any]:
        environment: dict[str, Any] = compose["services"]["neo4j"].get("environment") or {}
        return environment

    def test_no_removed_debug_level_setting(self) -> None:
        """dbms.logs.debug.level was removed; the debug log level now lives in server-logs.xml."""
        for compose in (_base_compose(), _prod_compose()):
            assert "NEO4J_dbms_logs_debug_level" not in self._environment(compose)

    def test_forwarded_headers_are_refused_unless_proxy_hosts_are_configured(self) -> None:
        """Unset, no source may send X-Forwarded headers; set, only the named hosts are honoured.

        Neo4j logs a security warning when either list is empty and then trusts any
        source or any hostname, so neither may ever render empty. allow_proxies can only
        usefully hold 127.0.0.1: Neo4j 2026.10.2 sees every HTTP client as that address.
        """
        environment = self._environment(_base_compose())
        hosts = environment["NEO4J_server_http_x__forward_allow__hosts"]
        proxies = environment["NEO4J_server_http_x__forward_allow__proxies"]
        assert "NEO4J_server_http_x__forward_enabled" not in environment
        for variable, rendered_hosts, rendered_proxies in (
            (None, "none", "none"),
            ("neo4j.lab", "neo4j.lab", "127.0.0.1,none"),
            ("neo4j.lab,graph.lab", "neo4j.lab,graph.lab", "127.0.0.1,none"),
        ):
            assert _interpolate(hosts, variable) == rendered_hosts, variable
            assert _interpolate(proxies, variable) == rendered_proxies, variable
        prod = self._environment(_prod_compose())
        assert not [key for key in prod if key.startswith("NEO4J_server_http_x__forward")], "prod inherits the base trust"

    def test_private_ip_forwarded_hosts_need_both_variables(self) -> None:
        """private_ips_enabled is true only with a host allow-list and the opt-in (gm-deployment-i7bs).

        Neo4j resolves each X-Forwarded-Host and refuses it when the address is private,
        so a LAN proxy name needs the opt-in. Without a host allow-list the opt-in must not
        take effect: the value renders empty, which the image's entrypoint skips, leaving
        Neo4j's default (false).
        """
        environment = self._environment(_base_compose())
        private_ips = environment["NEO4J_server_http_x__forward_private__ips__enabled"]
        for allow_hosts, allow_private, rendered in (
            (None, None, ""),
            (None, "true", ""),
            ("neo4j.lab", None, "false"),
            ("neo4j.lab", "false", "false"),
            ("neo4j.lab", "true", "true"),
        ):
            assert _interpolate(private_ips, allow_hosts, allow_private) == rendered, (allow_hosts, allow_private)
        prod = self._environment(_prod_compose())
        assert "NEO4J_server_http_x__forward_private__ips__enabled" not in prod, "prod inherits the base setting"

    def test_private_ip_setting_renders_through_compose(self) -> None:
        """The real `docker compose config` render agrees with the table above (skipped without docker)."""
        key = "NEO4J_server_http_x__forward_private__ips__enabled"
        for extra_env, rendered in (
            ({}, ""),
            ({"NEO4J_X_FORWARD_ALLOW_PRIVATE_IPS": "true"}, ""),
            ({"NEO4J_X_FORWARD_ALLOW_HOSTS": "neo4j.lab"}, "false"),
            ({"NEO4J_X_FORWARD_ALLOW_HOSTS": "neo4j.lab", "NEO4J_X_FORWARD_ALLOW_PRIVATE_IPS": "true"}, "true"),
        ):
            for files in (["docker-compose.yml"], ["docker-compose.yml", "docker-compose.prod.yml"]):
                environment = _render(files, extra_env=extra_env)["services"]["neo4j"]["environment"]
                assert (environment.get(key) or "") == rendered, (files, extra_env, environment.get(key))


def _interpolate(value: str, allow_hosts: str | None, allow_private_ips: str | None = None) -> str:
    """Expand the Compose forms the X-Forward settings use, for NEO4J_X_FORWARD_ALLOW_HOSTS/_PRIVATE_IPS."""
    nested = "${NEO4J_X_FORWARD_ALLOW_HOSTS:+${NEO4J_X_FORWARD_ALLOW_PRIVATE_IPS:-false}}"
    value = value.replace(nested, (allow_private_ips or "false") if allow_hosts else "")
    value = value.replace("${NEO4J_X_FORWARD_ALLOW_HOSTS:-none}", allow_hosts or "none")
    value = value.replace("${NEO4J_X_FORWARD_ALLOW_HOSTS:+127.0.0.1,}", "127.0.0.1," if allow_hosts else "")
    assert "${" not in value, value
    return value


# The only variables the rabbitmq image/server reads from the environment that this stack sets
# (rabbitmq.com/docs/configure, "Supported Environment Variables"): the seeded user, password and
# vhost, and extra Erlang arguments for node settings that have no variable of their own.
# default_queue_type is a rabbitmq.conf or per-vhost setting; RABBITMQ_DEFAULT_QUEUE_TYPE is not read
# (gm-deployment-lm0v: checked on RabbitMQ 4.4.0, a tagless declaration still came up classic).
RABBITMQ_READ_ENVIRONMENT = {
    "RABBITMQ_DEFAULT_USER",
    "RABBITMQ_DEFAULT_PASS",
    "RABBITMQ_DEFAULT_VHOST",
    "RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS",
}


class _ComposeTagLoader(yaml.SafeLoader):
    """SafeLoader that reads Compose's merge tags (!reset, !override) as plain values."""


_ComposeTagLoader.add_multi_constructor("!", lambda _loader, _suffix, _node: None)


class TestRabbitmqEnvironmentIsRead:
    """A RABBITMQ_* variable the broker ignores promises behaviour that does not happen."""

    def test_broker_sets_only_variables_the_server_reads(self) -> None:
        env = _base_compose()["services"]["rabbitmq"]["environment"]
        unread = {key for key in env if key.startswith("RABBITMQ_")} - RABBITMQ_READ_ENVIRONMENT
        assert not unread, f"the rabbitmq service sets variables the server does not read: {sorted(unread)}"

    def test_no_compose_file_sets_the_unread_default_queue_type(self) -> None:
        for path in REPO_ROOT.glob("docker-compose*.yml"):
            # Overlays use Compose-only tags such as !reset, which yaml.safe_load rejects.
            compose = yaml.load(path.read_text(), Loader=_ComposeTagLoader)  # noqa: S506 - SafeLoader subclass
            for name, service in (compose.get("services") or {}).items():
                env = service.get("environment") or {}
                assert "RABBITMQ_DEFAULT_QUEUE_TYPE" not in env, f"{path.name}:{name} sets a variable RabbitMQ does not read"
