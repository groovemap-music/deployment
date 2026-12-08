"""Regression tests for service and infrastructure telemetry wiring (gm-deployment-gxr.2).

A service only exports if compose hands it the standard OTEL env triple, and
infrastructure metrics only appear if the collector is told to scrape them.
Both halves are silent when they break — a missing env var produces no error,
just an absent dashboard — so they are pinned here:

- every internal-image service gets the endpoint, its own service name, the
  shared resource attributes, and the trace sampler pair, with the environment
  tag flipped to ``prod`` and the sampling rate cut to 0.1 by the production
  overlay;
- every internal-image service depends on the collector with
  ``service_started`` and never ``service_healthy``, so telemetry can never
  block an application from booting;
- RabbitMQ enables ``rabbitmq_prometheus``, and the two exporters exist,
  digest pinned, unpublished, and credentialed the same way the app services
  are;
- the collector scrapes every infrastructure target under a job name that
  matches the compose service key, with cadvisor and node-exporter on a 30s
  interval because those two dominate the sample count;
- cadvisor and node-exporter observe the host itself, with every mount and the
  container root filesystem read-only; cadvisor takes two capabilities and a
  read-only /dev/kmsg instead of the upstream recipe's blanket privilege, and
  node-exporter needs no capability at all.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from tests.deploy import collector_config
from tests.deploy.test_docker_compose_prod import _load_compose, default_port


REPO_ROOT = Path(__file__).resolve().parents[2]
COLLECTOR_CONFIG = REPO_ROOT / "config" / "otel-collector.yaml"
ENABLED_PLUGINS = REPO_ROOT / "config" / "rabbitmq-enabled-plugins"

OTLP_ENDPOINT = "http://otel-collector:4318"
DEV_RESOURCE_ATTRIBUTES = "service.namespace=groovemap,deployment.environment.name=dev"
PROD_RESOURCE_ATTRIBUTES = "service.namespace=groovemap,deployment.environment.name=prod"

# Head sampling is parent-based so a decision taken at the edge of a request is
# honoured by every downstream service and a trace is never half-recorded.
TRACES_SAMPLER = "parentbased_traceidratio"
DEV_SAMPLER_ARG = "1.0"
PROD_SAMPLER_ARG = "0.1"

# Every service running an internally released GrooveMap image. These are the
# services that carry an OTEL SDK and therefore must be wired for export.
INSTRUMENTED_SERVICES = (
    "schema-init",
    "api",
    "extractor-discogs",
    "extractor-musicbrainz",
    "graphinator",
    "brainzgraphinator",
    "tableinator",
    "brainztableinator",
    "dashboard",
    "explore",
    "insights",
    "embeddings",
)

EXPORTERS = ("postgres-exporter", "valkey-exporter")

# The two exporters that observe the host rather than a stack service. They are
# not in EXPORTERS because neither takes a credential and neither is scraped on
# the 15s interval the service exporters use.
HOST_EXPORTERS = ("cadvisor", "node-exporter")

# job_name -> scrape target. Job names match the compose service keys because
# that is what the dashboards filter on.
EXPECTED_SCRAPE_JOBS = {
    "rabbitmq": "rabbitmq:15692",
    "rabbitmq-detailed": "rabbitmq:15692",
    "postgres-exporter": "postgres-exporter:9187",
    "valkey-exporter": "valkey-exporter:9121",
    "otel-collector": "otel-collector:8888",
    "cadvisor": "cadvisor:8080",
    "node-exporter": "node-exporter:9100",
}

# The two host exporters emit a series per container per device and per CPU per
# mode respectively, so they are scraped half as often as the rest.
HOST_SCRAPE_JOBS = ("cadvisor", "node-exporter")
HOST_SCRAPE_INTERVAL = "30s"


def _base_compose() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    return loaded


def _prod_compose() -> dict[str, Any]:
    return _load_compose(REPO_ROOT / "docker-compose.prod.yml")


def _collector_config() -> dict[str, Any]:
    """The effective configuration of the local stack: every `${env:COLLECTOR_*:-default}` at its default."""
    return collector_config.effective()


def _scrape_configs() -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = _collector_config()["receivers"]["prometheus"]["config"]["scrape_configs"]
    return jobs


class TestEveryInstrumentedServiceExports:
    """The env triple is the whole contract — there are no GrooveMap-specific knobs."""

    def test_endpoint_is_the_collector(self) -> None:
        services = _base_compose()["services"]
        for name in INSTRUMENTED_SERVICES:
            assert services[name]["environment"]["OTEL_EXPORTER_OTLP_ENDPOINT"] == OTLP_ENDPOINT, name

    def test_service_name_is_the_compose_key(self) -> None:
        services = _base_compose()["services"]
        for name in INSTRUMENTED_SERVICES:
            assert services[name]["environment"]["OTEL_SERVICE_NAME"] == name

    def test_resource_attributes_tag_namespace_and_dev_environment(self) -> None:
        services = _base_compose()["services"]
        for name in INSTRUMENTED_SERVICES:
            assert services[name]["environment"]["OTEL_RESOURCE_ATTRIBUTES"] == DEV_RESOURCE_ATTRIBUTES, name

    def test_every_service_gets_the_trace_sampler_pair(self) -> None:
        """Traces share the metrics endpoint; only the sampler is extra."""
        services = _base_compose()["services"]
        for name in INSTRUMENTED_SERVICES:
            environment = services[name]["environment"]
            assert environment["OTEL_TRACES_SAMPLER"] == TRACES_SAMPLER, name
            assert str(environment["OTEL_TRACES_SAMPLER_ARG"]) == DEV_SAMPLER_ARG, name

    def test_dev_keeps_every_span(self) -> None:
        """Dev volumes are small and a dropped span is a debugging dead end."""
        assert float(DEV_SAMPLER_ARG) == 1.0

    def test_no_groovemap_specific_telemetry_variables(self) -> None:
        """Only the SDK's own variables are allowed to configure telemetry."""
        allowed = {
            "OTEL_EXPORTER_OTLP_ENDPOINT",
            "OTEL_SERVICE_NAME",
            "OTEL_RESOURCE_ATTRIBUTES",
            "OTEL_METRICS_EXPORTER",
            "OTEL_METRIC_EXPORT_INTERVAL",
            "OTEL_TRACES_EXPORTER",
            "OTEL_TRACES_SAMPLER",
            "OTEL_TRACES_SAMPLER_ARG",
        }
        services = _base_compose()["services"]
        for name in INSTRUMENTED_SERVICES:
            telemetry_keys = {key for key in services[name]["environment"] if key.startswith("OTEL_")}
            assert telemetry_keys <= allowed, (name, sorted(telemetry_keys - allowed))

    def test_third_party_services_are_not_wired_for_otlp(self) -> None:
        """rabbitmq/postgres/neo4j/valkey, the exporters, and the telemetry
        backends themselves carry no OTEL SDK."""
        services = _base_compose()["services"]
        for name in ("rabbitmq", "postgres", "neo4j", "valkey", "victoria-metrics", "victoria-traces", *EXPORTERS):
            environment = services[name].get("environment", {}) or {}
            assert not [key for key in environment if key.startswith("OTEL_")], name


class TestTelemetryNeverBlocksStartup:
    def test_every_instrumented_service_depends_on_the_collector(self) -> None:
        services = _base_compose()["services"]
        for name in INSTRUMENTED_SERVICES:
            assert "otel-collector" in services[name]["depends_on"], name

    def test_the_dependency_is_service_started_not_service_healthy(self) -> None:
        services = _base_compose()["services"]
        for name in INSTRUMENTED_SERVICES:
            condition = services[name]["depends_on"]["otel-collector"]["condition"]
            assert condition == "service_started", f"{name} would let a sick collector block the app: {condition}"


class TestProdOverlayRetagsTheEnvironment:
    def test_prod_flips_the_environment_attribute(self) -> None:
        services = _prod_compose()["services"]
        for name in INSTRUMENTED_SERVICES:
            assert services[name]["environment"]["OTEL_RESOURCE_ATTRIBUTES"] == PROD_RESOURCE_ATTRIBUTES, name

    def test_prod_does_not_re_declare_the_endpoint_or_service_name(self) -> None:
        """The base values carry over; re-stating them invites drift."""
        services = _prod_compose()["services"]
        for name in INSTRUMENTED_SERVICES:
            environment = services[name]["environment"]
            assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in environment, name
            assert "OTEL_SERVICE_NAME" not in environment, name

    def test_prod_cuts_the_sampling_rate(self) -> None:
        services = _prod_compose()["services"]
        for name in INSTRUMENTED_SERVICES:
            assert str(services[name]["environment"]["OTEL_TRACES_SAMPLER_ARG"]) == PROD_SAMPLER_ARG, name

    def test_prod_leaves_the_sampler_itself_alone(self) -> None:
        """Only the head rate changes between environments; changing the
        sampler would change whether a trace stays whole across services."""
        services = _prod_compose()["services"]
        for name in INSTRUMENTED_SERVICES:
            assert "OTEL_TRACES_SAMPLER" not in services[name]["environment"], name


class TestRabbitMqPrometheusPlugin:
    def test_enabled_plugins_file_lists_the_prometheus_plugin(self) -> None:
        plugins = ENABLED_PLUGINS.read_text()
        assert "rabbitmq_prometheus" in plugins
        assert "rabbitmq_management" in plugins, "the management plugin must survive for the operator UI"

    def test_disk_free_limit_is_above_the_default_without_alarming_small_disks(self) -> None:
        """RabbitMQ's default 50 MB only trips with the shared host nearly full."""
        erl_args = _base_compose()["services"]["rabbitmq"]["environment"]["RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS"]
        assert "-rabbit disk_free_limit ${RABBITMQ_DISK_FREE_LIMIT_BYTES:-2147483648}" in erl_args

    def test_extractor_publish_pacing_is_passed_through(self) -> None:
        env = _base_compose()["services"]["extractor-discogs"]["environment"]
        assert env["PUBLISH_MAX_RECORDS_PER_SEC"] == "${PUBLISH_MAX_RECORDS_PER_SEC:-1500}"

    def test_backlog_alert_is_scoped_to_a_stalled_drain_not_to_growth(self) -> None:
        rules = (REPO_ROOT / "config/grafana/provisioning/alerting/groovemap.yaml").read_text()
        block = rules[rules.index("uid: groovemap-queue-backlog-growing") : rules.index("uid: groovemap-consumers-absent")]
        assert "rabbitmq_detailed_queue_messages_acked_total" in block
        assert "unless on (queue)" in block, "a deep queue that never acked has no ack series and must still fire"
        assert "delta(" not in block, "a paced load grows for hours; growth alone must not page"
        assert "params: [50000]" in block

    def test_enabled_plugins_file_is_mounted_read_only(self) -> None:
        volumes = _base_compose()["services"]["rabbitmq"]["volumes"]
        assert "./config/rabbitmq-enabled-plugins:/etc/rabbitmq/enabled_plugins:ro" in volumes

    def test_per_object_metrics_are_enabled(self) -> None:
        """Without this the plugin emits node aggregates only, and the per-queue
        depth and consumer-count panels have nothing to plot."""
        erl_args = _base_compose()["services"]["rabbitmq"]["environment"]["RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS"]
        assert "-rabbitmq_prometheus return_per_object_metrics true" in erl_args

    def test_management_metrics_collector_is_disabled_without_the_legacy_override(self) -> None:
        """Queue stats come from rabbitmq_prometheus (ADR 0017); the management
        plugin's own collector is off and nothing re-enables its stats."""
        erl_args = _base_compose()["services"]["rabbitmq"]["environment"]["RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS"]
        assert "-rabbitmq_management_agent disable_metrics_collector true" in erl_args
        assert "disable_management_stats" not in (REPO_ROOT / "docker-compose.yml").read_text()

    def test_consumers_read_queue_metrics_from_prometheus(self) -> None:
        for compose in (_base_compose(), _prod_compose()):
            dashboard = compose["services"]["dashboard"]["environment"]
            assert not {"RABBITMQ_HOST", "RABBITMQ_USERNAME", "RABBITMQ_PASSWORD"} & set(dashboard)
            assert not {"RABBITMQ_USERNAME_FILE", "RABBITMQ_PASSWORD_FILE"} & set(dashboard)
        assert _base_compose()["services"]["dashboard"]["environment"]["RABBITMQ_PROMETHEUS_URL"] == "http://rabbitmq:15692"
        assert "RABBITMQ_PROMETHEUS_URL" not in _base_compose()["services"]["api"]["environment"]

    def test_dashboard_mounts_no_rabbitmq_secrets_in_prod(self) -> None:
        secrets = _prod_compose()["services"]["dashboard"]["secrets"]
        assert not {"rabbitmq_username", "rabbitmq_password"} & set(secrets)

    def test_api_keeps_amqp_credentials_for_dlq_purge(self) -> None:
        base_env = _base_compose()["services"]["api"]["environment"]
        assert {"RABBITMQ_HOST", "RABBITMQ_USERNAME", "RABBITMQ_PASSWORD"} <= set(base_env)
        prod_env = _prod_compose()["services"]["api"]["environment"]
        assert {"RABBITMQ_USERNAME_FILE", "RABBITMQ_PASSWORD_FILE"} <= set(prod_env)

    def test_prometheus_port_is_published_on_loopback_only(self) -> None:
        """Host-side operator tools read /metrics/detailed; nothing public may."""
        for name, compose in (("base", _base_compose()), ("prod", _prod_compose())):
            ports = [default_port(port) for port in compose["services"]["rabbitmq"]["ports"] if "15692" in str(port)]
            assert ports == ["127.0.0.1:15692:15692"], f"{name}: 15692 must be bound to loopback only, got {ports}"


class TestInfrastructureExporters:
    def test_both_exporters_exist(self) -> None:
        services = _base_compose()["services"]
        for name in EXPORTERS:
            assert name in services, f"docker-compose.yml is missing {name}"

    def test_exporters_are_digest_pinned(self) -> None:
        services = _base_compose()["services"]
        for name in EXPORTERS:
            image = services[name]["image"]
            digest = image.partition("@sha256:")[2]
            assert len(digest) == 64, f"{name} is not digest pinned: {image}"

    def test_exporters_publish_no_host_ports(self) -> None:
        services = _base_compose()["services"]
        for name in EXPORTERS:
            assert "ports" not in services[name], f"{name} exposes server internals and must stay internal"

    def test_exporters_wait_for_their_backing_service(self) -> None:
        services = _base_compose()["services"]
        assert services["postgres-exporter"]["depends_on"]["postgres"]["condition"] == "service_healthy"
        assert services["valkey-exporter"]["depends_on"]["valkey"]["condition"] == "service_healthy"

    def test_exporters_are_hardened(self) -> None:
        services = _base_compose()["services"]
        for name in EXPORTERS:
            spec = services[name]
            assert "no-new-privileges:true" in spec["security_opt"], name
            assert spec["cap_drop"] == ["ALL"], name
            assert spec["read_only"] is True, name

    def test_postgres_exporter_targets_the_stack_database(self) -> None:
        environment = _base_compose()["services"]["postgres-exporter"]["environment"]
        assert environment["DATA_SOURCE_URI"] == "postgres:5432/groovemap?sslmode=disable"
        assert environment["DATA_SOURCE_USER"] == "groovemap"

    def test_valkey_exporter_targets_the_stack_cache(self) -> None:
        environment = _base_compose()["services"]["valkey-exporter"]["environment"]
        assert environment["REDIS_ADDR"] == "redis://valkey:6379"


class TestExporterCredentialsInProd:
    """The exporters must follow the same _FILE secret pattern as the app services."""

    def test_postgres_exporter_reads_file_backed_credentials(self) -> None:
        exporter = _prod_compose()["services"]["postgres-exporter"]
        assert exporter["environment"]["DATA_SOURCE_USER_FILE"] == "/run/secrets/postgres_username"
        assert exporter["environment"]["DATA_SOURCE_PASS_FILE"] == "/run/secrets/postgres_password"
        assert exporter["environment"]["DATA_SOURCE_USER"] is None, "the dev value must be unset so the file wins"
        assert exporter["environment"]["DATA_SOURCE_PASS"] is None
        assert set(exporter["secrets"]) == {"postgres_username", "postgres_password"}

    def test_valkey_exporter_reads_the_file_backed_password_map(self) -> None:
        # redis_exporter's --redis.password-file is a JSON map of URI to password
        # (derived from valkey_password by scripts/create-secrets.sh), not the plain secret.
        exporter = _prod_compose()["services"]["valkey-exporter"]
        assert exporter["environment"]["REDIS_PASSWORD_FILE"] == "/run/secrets/valkey_exporter_passwords"
        assert "valkey_exporter_passwords" in exporter["secrets"]


class TestCollectorScrapesInfrastructure:
    def test_the_prometheus_receiver_is_in_the_metrics_pipeline(self) -> None:
        pipeline = _collector_config()["service"]["pipelines"]["metrics"]
        assert "prometheus" in pipeline["receivers"]
        assert "otlp" in pipeline["receivers"], "application push must keep working alongside the scrape"

    def test_every_expected_target_is_scraped(self) -> None:
        actual = {job["job_name"]: job["static_configs"][0]["targets"] for job in _scrape_configs()}
        assert set(actual) == set(EXPECTED_SCRAPE_JOBS), sorted(actual)
        for job_name, target in EXPECTED_SCRAPE_JOBS.items():
            assert actual[job_name] == [target], job_name

    def test_rabbitmq_detailed_job_scrapes_the_per_queue_families(self) -> None:
        jobs = {job["job_name"]: job for job in _scrape_configs()}
        job = jobs["rabbitmq-detailed"]
        assert job["metrics_path"] == "/metrics/detailed"
        assert job["params"] == {"family": ["queue_delivery_metrics", "queue_exchange_metrics"]}
        assert job["scrape_interval"] == "15s"
        assert "metrics_path" not in jobs["rabbitmq"], "the plain rabbitmq job must stay on /metrics"
        assert "params" not in jobs["rabbitmq"]

    def test_the_detailed_queue_counters_are_catalogued(self) -> None:
        text = (REPO_ROOT / "docs" / "observability.md").read_text()
        for metric in (
            "rabbitmq_detailed_queue_messages_acked_total",
            "rabbitmq_detailed_queue_exchange_messages_published_total",
        ):
            assert f"| `{metric}` | `{metric}` | counter |" in text

    def test_valkey_series_are_renamed_from_the_exporters_redis_names(self) -> None:
        """oliver006/redis_exporter emits redis_*; only valkey_* may be stored.

        The rename runs in the transform/valkey_names processor of the metrics
        pipeline, scoped to the valkey-exporter job, so each metric keeps the type,
        unit and description the receiver gave it.
        """
        config = _collector_config()
        assert "transform/valkey_names" in config["service"]["pipelines"]["metrics"]["processors"]
        (group,) = config["processors"]["transform/valkey_names"]["metric_statements"]
        assert group["context"] == "metric"
        assert group["conditions"] == ['resource.attributes["service.name"] == "valkey-exporter"']
        (statement,) = group["statements"]
        call = re.fullmatch(r'replace_pattern\(metric\.name, "(.+)", "(.+)"\)', statement)
        assert call, statement
        # The collector turns `$$` into a literal `$`; Go's regexp expands `$1` in the replacement.
        pattern = re.compile(call.group(1).replace("$$", "$"))
        replacement = re.sub(r"\$(\d)", r"\\\1", call.group(2).replace("$$", "$"))
        for exported, stored in {
            "redis_up": "valkey_up",
            "redis_memory_used_bytes": "valkey_memory_used_bytes",
            "redis_commands_processed_total": "valkey_commands_processed_total",
        }.items():
            match = pattern.fullmatch(exported)
            assert match, exported
            assert match.expand(replacement) == stored
        assert not pattern.fullmatch("valkey_up")

    def test_no_scrape_job_renames_a_metric(self) -> None:
        """A __name__ rewrite in metric_relabel_configs leaves the metric unknown-typed.

        otelcol-contrib 0.166.0 warns about it at startup and drops the metric's
        type, unit and description, so metric renames belong in a processor.
        """
        for job in _scrape_configs():
            for rule in job.get("metric_relabel_configs", []):
                assert rule.get("target_label") != "__name__", job["job_name"]

    def test_valkey_info_labels_are_relabelled_from_the_exporters_redis_names(self) -> None:
        """valkey_instance_info copies redis_* label names from INFO; none may be stored.

        redis_mode and redis_build_id become valkey_*. redis_version is the Redis
        compatibility level, not the server version (that is valkey_version), so it
        is dropped instead of being mapped onto valkey_version and overwriting it.
        """
        job = next(job for job in _scrape_configs() if job["job_name"] == "valkey-exporter")
        labelmap, labeldrop = job["metric_relabel_configs"]
        assert labelmap["action"] == "labelmap"
        assert labeldrop["action"] == "labeldrop"
        mapped = re.compile(labelmap["regex"])
        replacement = re.sub(r"\$(\d)", r"\\\1", labelmap["replacement"].replace("$$", "$"))
        dropped = re.compile(labeldrop["regex"])
        exported = {"redis_mode", "redis_build_id", "redis_version", "valkey_version", "maxmemory_policy"}
        # labelmap copies a matching label under its new name and keeps the original;
        # labeldrop then removes every original.
        after_map = exported | {match.expand(replacement) for name in exported if (match := mapped.fullmatch(name))}
        stored = {name for name in after_map if not dropped.fullmatch(name)}
        assert stored == {"valkey_mode", "valkey_build_id", "valkey_version", "maxmemory_policy"}

    def test_only_the_valkey_exporter_job_relabels_metrics(self) -> None:
        relabelled = {job["job_name"] for job in _scrape_configs() if "metric_relabel_configs" in job}
        assert relabelled == {"valkey-exporter"}

    def test_job_names_match_compose_service_keys(self) -> None:
        services = _base_compose()["services"]
        for job in _scrape_configs():
            if job["job_name"] == "rabbitmq-detailed":
                continue  # second scrape of the rabbitmq service, on /metrics/detailed
            assert job["job_name"] in services, f"job {job['job_name']} matches no compose service"

    def test_every_job_sets_a_scrape_interval(self) -> None:
        for job in _scrape_configs():
            assert job["scrape_interval"], job["job_name"]

    def test_the_host_exporters_are_scraped_every_30s(self) -> None:
        """Container and host saturation move over minutes. These two jobs
        dominate the sample count, so they run at half the rate of the rest."""
        intervals = {job["job_name"]: job["scrape_interval"] for job in _scrape_configs()}
        for job_name in HOST_SCRAPE_JOBS:
            assert intervals[job_name] == HOST_SCRAPE_INTERVAL, job_name

    def test_no_application_service_is_scraped(self) -> None:
        """Applications push; scraping one would double-count and duplicate labels."""
        scraped = {job["job_name"] for job in _scrape_configs()}
        assert scraped.isdisjoint(INSTRUMENTED_SERVICES)


class TestHostExporters:
    """cAdvisor and node-exporter answer the two questions the application
    metrics cannot: which container is eating the box, and is the box full."""

    def test_both_host_exporters_exist(self) -> None:
        services = _base_compose()["services"]
        for name in HOST_EXPORTERS:
            assert name in services, f"docker-compose.yml is missing {name}"

    def test_host_exporters_are_digest_pinned(self) -> None:
        services = _base_compose()["services"]
        expected = {"cadvisor": "gcr.io/cadvisor/cadvisor", "node-exporter": "prom/node-exporter"}
        for name, repository in expected.items():
            image = services[name]["image"]
            assert image.startswith(f"{repository}:"), image
            digest = image.partition("@sha256:")[2]
            assert len(digest) == 64, f"{name} is not digest pinned: {image}"

    def test_host_exporters_publish_no_host_ports(self) -> None:
        """cAdvisor serves an unauthenticated UI listing every container on the
        host; node-exporter exposes the host's own saturation."""
        services = _base_compose()["services"]
        for name in HOST_EXPORTERS:
            assert "ports" not in services[name], name

    def test_host_exporters_restart_in_prod(self) -> None:
        services = _prod_compose()["services"]
        for name in HOST_EXPORTERS:
            assert services[name]["restart"] == "always", name

    def test_cadvisor_mounts_are_all_read_only(self) -> None:
        """cAdvisor observes; it never writes. No mount it holds is writable."""
        volumes = _base_compose()["services"]["cadvisor"]["volumes"]
        assert set(volumes) == {
            "/:/rootfs:ro",
            "/var/run:/var/run:ro",
            "/sys:/sys:ro",
            "/var/lib/docker/:/var/lib/docker:ro",
        }
        for volume in volumes:
            assert volume.endswith(":ro"), volume

    def test_cadvisor_is_not_privileged(self) -> None:
        """The upstream recipe runs privileged. Measured against a privileged
        run on the same engine, the two capabilities below produce an identical
        series set, so the privilege is not required and is not taken."""
        cadvisor = _base_compose()["services"]["cadvisor"]
        assert "privileged" not in cadvisor
        assert "no-new-privileges:true" in cadvisor["security_opt"]
        assert cadvisor["cap_drop"] == ["ALL"]
        assert cadvisor["read_only"] is True

    def test_cadvisor_takes_exactly_the_two_capabilities_it_needs(self) -> None:
        """DAC_READ_SEARCH walks the per-container directories under
        /var/lib/docker whose modes exclude it. SYSLOG opens /dev/kmsg."""
        assert _base_compose()["services"]["cadvisor"]["cap_add"] == ["DAC_READ_SEARCH", "SYSLOG"]

    def test_cadvisor_can_read_kernel_oom_messages(self) -> None:
        """/dev/kmsg is the only source of OOM kill messages. Without it
        cAdvisor disables OOM detection with a warning and
        container_oom_events_total never leaves zero — which, for a stack that
        scrapes cAdvisor precisely to catch OOM kills, is the worst failure
        mode available. The bind is read-only."""
        assert _base_compose()["services"]["cadvisor"]["devices"] == ["/dev/kmsg:/dev/kmsg:r"]

    def test_cadvisor_converts_only_the_two_compose_labels(self) -> None:
        """Storing every container label turns every image's labels into
        Prometheus labels. The dashboard filters on the compose service key."""
        command = _base_compose()["services"]["cadvisor"]["command"]
        assert "--store_container_labels=false" in command
        assert "--whitelisted_container_labels=com.docker.compose.project,com.docker.compose.service" in command

    def test_cadvisor_keeps_the_metric_families_the_dashboard_plots(self) -> None:
        """--disable_metrics replaces the upstream default wholesale, so the
        families behind the panels must survive it."""
        disabled = next(flag for flag in _base_compose()["services"]["cadvisor"]["command"] if flag.startswith("--disable_metrics="))
        disabled_sets = set(disabled.partition("=")[2].split(","))
        for required in ("cpu", "memory", "network", "diskIO", "oom_event"):
            assert required not in disabled_sets, required

    def test_node_exporter_reads_the_host_read_only(self) -> None:
        service = _base_compose()["services"]["node-exporter"]
        assert set(service["volumes"]) == {"/proc:/host/proc:ro", "/sys:/host/sys:ro", "/:/rootfs:ro"}
        for flag in ("--path.procfs=/host/proc", "--path.sysfs=/host/sys", "--path.rootfs=/rootfs"):
            assert flag in service["command"], flag

    def test_node_exporter_excludes_the_container_overlay_mounts(self) -> None:
        """Without this every container's overlay is a separate filesystem and
        the host filesystem panel is unreadable."""
        command = _base_compose()["services"]["node-exporter"]["command"]
        exclusion = next(flag for flag in command if flag.startswith("--collector.filesystem.mount-points-exclude="))
        assert "var/lib/docker" in exclusion

    def test_node_exporter_is_hardened(self) -> None:
        """It needs no capability at all: three read-only bind mounts are
        enough, so unlike cAdvisor it keeps an empty capability set."""
        service = _base_compose()["services"]["node-exporter"]
        assert "privileged" not in service
        assert "cap_add" not in service
        assert "devices" not in service
        assert "no-new-privileges:true" in service["security_opt"]
        assert service["cap_drop"] == ["ALL"]
        assert service["read_only"] is True

    def test_both_host_exporters_have_healthchecks(self) -> None:
        """Both images ship a shell and busybox wget, so unlike valkey-exporter
        they can probe themselves."""
        services = _base_compose()["services"]
        assert services["cadvisor"]["healthcheck"]["test"] == ["CMD", "wget", "--spider", "-q", "http://127.0.0.1:8080/healthz"]
        assert services["node-exporter"]["healthcheck"]["test"] == ["CMD", "wget", "--spider", "-q", "http://127.0.0.1:9100/"]

    def test_neither_host_exporter_is_wired_for_otlp(self) -> None:
        services = _base_compose()["services"]
        for name in HOST_EXPORTERS:
            environment = services[name].get("environment", {}) or {}
            assert not [key for key in environment if key.startswith("OTEL_")], name

    def test_the_docker_desktop_caveat_is_documented(self) -> None:
        """On macOS and Windows node-exporter reports the engine's Linux VM,
        not the laptop. An operator who does not know that reads the wrong box."""
        doc = (REPO_ROOT / "docs" / "observability.md").read_text()
        assert "Docker Desktop" in doc
        assert "Linux VM" in doc


class TestCollectorTracesPipeline:
    """Spans ride the same receiver as metrics and take their own pipeline."""

    def test_the_traces_pipeline_exists_and_reuses_the_otlp_receiver(self) -> None:
        pipeline = _collector_config()["service"]["pipelines"]["traces"]
        assert pipeline["receivers"] == ["otlp"]

    def test_spans_reach_victoria_traces(self) -> None:
        pipeline = _collector_config()["service"]["pipelines"]["traces"]
        assert "otlp_http/victoria_traces" in pipeline["exporters"]
        exporter = _collector_config()["exporters"]["otlp_http/victoria_traces"]
        assert exporter["traces_endpoint"].startswith("http://victoria-traces:10428/")

    def test_span_metrics_rejoin_the_metrics_pipeline(self) -> None:
        pipelines = _collector_config()["service"]["pipelines"]
        assert "span_metrics" in pipelines["traces"]["exporters"]
        assert "span_metrics" in pipelines["metrics"]["receivers"]

    def test_no_application_service_is_scraped_for_spans(self) -> None:
        """Spans are pushed, exactly like metrics; nothing pulls them."""
        assert "traces" not in _collector_config()["receivers"]["prometheus"]["config"]


class TestWiringDocumentation:
    def test_metric_export_interval_uses_the_sdk_default_unless_overridden(self) -> None:
        services = _base_compose()["services"]
        for name in INSTRUMENTED_SERVICES:
            assert "OTEL_METRIC_EXPORT_INTERVAL" not in services[name]["environment"], name

        doc = (REPO_ROOT / "docs" / "observability.md").read_text()
        assert "`OTEL_METRICS_EXPORTER` and `OTEL_METRIC_EXPORT_INTERVAL` are left unset by\nCompose" in doc
        assert "`OTEL_METRIC_EXPORT_INTERVAL` (default 60000 ms)" in doc
        assert "15000 ms" not in doc

    def test_env_var_table_and_exporter_inventory_are_documented(self) -> None:
        doc = (REPO_ROOT / "docs" / "observability.md").read_text()
        for token in (
            "OTEL_SERVICE_NAME",
            "OTEL_RESOURCE_ATTRIBUTES",
            "OTEL_TRACES_SAMPLER",
            "OTEL_TRACES_SAMPLER_ARG",
            "postgres-exporter",
            "valkey-exporter",
            "cadvisor",
            "node-exporter",
            "15692",
            "8080",
            "9100",
        ):
            assert token in doc, f"docs/observability.md does not document {token}"

    def test_every_instrumented_service_appears_in_the_env_table(self) -> None:
        doc = (REPO_ROOT / "docs" / "observability.md").read_text()
        for name in INSTRUMENTED_SERVICES:
            assert f"`{name}`" in doc, f"docs/observability.md does not list {name}"
