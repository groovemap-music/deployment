"""Exercise repository validation scripts in-process so their behavior is covered."""

from __future__ import annotations

import json
import os
import re
import runpy
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import yaml


if TYPE_CHECKING:
    from typing import Any


ROOT = Path(__file__).resolve().parents[2]


def image_policy() -> dict[str, Any]:
    return runpy.run_path(str(ROOT / "scripts/check-images.py"), run_name="check_images")


def test_image_policy_script() -> None:
    runpy.run_path(str(ROOT / "scripts/check-images.py"), run_name="__main__")


def test_image_policy_refuses_a_placeholder_release_digest() -> None:
    """A release recorded before publication cannot pass the gate, so it cannot be merged unpinned."""
    policy = image_policy()
    check = policy["check_declarations"]
    globals_ = check.__globals__
    original = dict(globals_["RELEASED_IMAGE_DIGESTS"])
    try:
        globals_["RELEASED_IMAGE_DIGESTS"].update(dict.fromkeys(original, "a" * 64))
        check()
        globals_["RELEASED_IMAGE_DIGESTS"]["CATALOG_API_IMAGE"] = policy["UNPUBLISHED_DIGEST"]
        with pytest.raises(AssertionError, match=r"placeholder digest .* CATALOG_API_IMAGE"):
            check()
    finally:
        globals_["RELEASED_IMAGE_DIGESTS"].clear()
        globals_["RELEASED_IMAGE_DIGESTS"].update(original)


def test_image_policy_rejects_a_mutable_compose_reference() -> None:
    policy = image_policy()
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    compose["services"]["valkey"]["image"] = "valkey/valkey:latest"
    env_names = (".env.example", "config/validation.env")

    with pytest.raises(AssertionError, match="valkey image is not digest-pinned"):
        policy["check_compose"](
            yaml.safe_dump(compose),
            {name: (ROOT / name).read_text() for name in env_names},
        )


D1 = "@sha256:" + "a" * 64
D2 = "@sha256:" + "b" * 64


@pytest.mark.parametrize(
    ("service", "image"),
    [
        ("grafana", f"grafana/grafana:99.0.1{D2}"),  # routine version + digest bump
        ("neo4j", f"neo4j:2026.08.1-community{D2}"),  # tag format change
        ("otel-collector", f"otel/opentelemetry-collector-contrib:0.162.0{D2}"),  # routine version + digest bump
        ("valkey", f"valkey/valkey:9.1.2-alpine{D2}"),  # variant suffix, not a platform
        ("cadvisor", f"gcr.io/cadvisor/cadvisor:v1.0.0{D2}"),  # registry host is part of the repository
    ],
)
def test_third_party_policy_accepts_any_version_of_a_reviewed_repository(service: str, image: str) -> None:
    image_policy()["check_third_party_reference"](service, image)


@pytest.mark.parametrize(
    ("service", "image", "message"),
    [
        ("grafana", "grafana/grafana:13.2.3", "not digest-pinned"),
        ("grafana", f"grafana/grafana{D1}", "versioned tag"),
        ("grafana", f"grafana/grafana:latest{D1}", "versioned tag"),
        ("grafana", f"evilcorp/grafana:13.2.3{D1}", "not the reviewed grafana/grafana"),
        ("grafana", f"docker.io/grafana/grafana:13.2.3{D1}", "not the reviewed grafana/grafana"),
        ("grafana", f"ghcr.io/grafana/grafana:13.2.3{D1}", "not the reviewed grafana/grafana"),
        ("valkey", f"valkey-evil/valkey:9{D1}", "not the reviewed valkey/valkey"),
        ("cadvisor", f"cadvisor/cadvisor:v1.0.0{D1}", "not the reviewed gcr.io/cadvisor/cadvisor"),
        # Single-platform tags resolve to one architecture's manifest, not the index.
        ("otel-collector", f"otel/opentelemetry-collector-contrib:0.162.0-386{D1}", "names a single platform"),
        ("grafana", f"grafana/grafana:13.2.4-amd64{D1}", "names a single platform"),
        ("valkey-exporter", f"oliver006/redis_exporter:v1.94.0-arm64{D1}", "names a single platform"),
    ],
)
def test_third_party_policy_rejects_unpinned_or_foreign_references(service: str, image: str, message: str) -> None:
    with pytest.raises(AssertionError, match=message):
        image_policy()["check_third_party_reference"](service, image)


def test_image_policy_rejects_a_swapped_compose_repository() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    compose["services"]["valkey"]["image"] = f"evilcache:8{D1}"
    env_names = (".env.example", "config/validation.env")

    with pytest.raises(AssertionError, match="valkey runs repository evilcache"):
        image_policy()["check_compose"](yaml.safe_dump(compose), {name: (ROOT / name).read_text() for name in env_names})


def test_provenance_policy_rejects_modified_promoted_content() -> None:
    policy = image_policy()
    provenance = json.loads((ROOT / "config/provenance.json").read_text())
    promoted = {relative_path: (ROOT / "config" / relative_path).read_bytes() for relative_path in provenance}
    promoted["extraction-rules.yaml"] += b"\n# drift"

    with pytest.raises(AssertionError, match=r"extraction-rules\.yaml drifted"):
        policy["check_provenance"](provenance, promoted)


def test_license_policy_script() -> None:
    runpy.run_path(str(ROOT / "scripts/check-licenses.py"), run_name="__main__")


def test_compose_checker_only_expands_supported_configurations(tmp_path: Path) -> None:
    docker = tmp_path / "docker"
    log = tmp_path / "docker.log"
    # `config --services` answers like Compose: the MusicBrainz path only appears with its profile.
    # `config --format json` renders an empty stack, which passes the override check.
    docker.write_text(
        r"""#!/usr/bin/env bash
printf '%s\n' "$*" >>"$DOCKER_LOG"
if [[ "$*" == *"--profile musicbrainz"* && "$*" == *"config --services"* ]]; then
  printf '%s\n' extractor-musicbrainz brainzgraphinator brainztableinator
fi
# check_discogs_oauth and check_release_passthrough render JSON with and without their variables in
# the environment: unset leaves each key null, set passes it through. The development render (no
# production overlay) carries schema-init's default-password flag, which the production one drops.
# check_withdrawal_settings reads brainzgraphinator's three settings, which every render carries with
# Compose's own ${NAME:-default} rule: the default when the variable is unset or empty.
if [[ "$*" == *"config --format json"* ]]; then
  bg="\"brainzgraphinator\": {\"environment\": {\"MB_WITHDRAWAL\": \"${MB_WITHDRAWAL:-true}\", \"MB_WITHDRAWAL_MAX_SHARE\": \"${MB_WITHDRAWAL_MAX_SHARE:-0.05}\", \"MB_WITHDRAWAL_SHARE_FLOOR\": \"${MB_WITHDRAWAL_SHARE_FLOOR:-100}\"}}, "
  if [[ -n "${DISCOGS_USER_AGENT:-}" ]]; then
    printf '{"services": {%s"api": {"environment": {"DISCOGS_OAUTH_CALLBACK_URL": "http://validation.invalid:8006/oauth-discogs-callback.html", "DISCOGS_USER_AGENT": "GrooveMap-validation/1.0"}}}}\n' "$bg"
  elif [[ -n "${NLQ_MODEL:-}" ]]; then
    printf '{"services": {%s"api": {"environment": {' "$bg"
    for name in NLQ_MODEL REGISTRATION_ENABLED DISCOGS_MAX_MALFORMED_RECORDS MUSICBRAINZ_MAX_SKIPPED_LINES MUSICBRAINZ_MAX_RECORD_DROP_PERCENT; do printf '"%s": "validation-%s", ' "$name" "$name"; done
    printf '"MUSICBRAINZ_ACCEPT_RECORD_COUNTS": "validation-MUSICBRAINZ_ACCEPT_RECORD_COUNTS"}}}}\n'
  elif [[ "$*" != *"docker-compose.prod.yml"* ]]; then
    printf '{"services": {%s"schema-init": {"environment": {"GROOVEMAP_ALLOW_DEFAULT_PASSWORDS": "1"}}}}\n' "$bg"
  else
    printf '{"services": {%s"api": {"environment": {"DISCOGS_OAUTH_CALLBACK_URL": null, "DISCOGS_USER_AGENT": null, "NLQ_MODEL": null, "REGISTRATION_ENABLED": null, "DISCOGS_MAX_MALFORMED_RECORDS": null, "MUSICBRAINZ_MAX_SKIPPED_LINES": null, "MUSICBRAINZ_MAX_RECORD_DROP_PERCENT": null, "MUSICBRAINZ_ACCEPT_RECORD_COUNTS": null}}}}\n' "$bg"
  fi
fi
"""
    )
    docker.chmod(0o755)

    subprocess.run(
        ["/bin/bash", str(ROOT / "scripts/check-compose.sh")],
        cwd=ROOT,
        check=True,
        env=os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}", "DOCKER_LOG": str(log)},
    )

    validation = "compose --profile musicbrainz --env-file config/validation.env"
    external = "compose --profile * --env-file config/validation.env -f docker-compose.yml -f docker-compose.prod.yml"
    assert log.read_text().splitlines() == [
        f"{validation} config --quiet",
        f"{validation} -f docker-compose.yml -f docker-compose.prod.yml config --quiet",
        # check_discogs_oauth: unset, then set.
        f"{validation} -f docker-compose.yml -f docker-compose.prod.yml config --format json",
        f"{validation} -f docker-compose.yml -f docker-compose.prod.yml config --format json",
        # check_release_passthrough: production unset, production set, then the development stack.
        f"{validation} -f docker-compose.yml -f docker-compose.prod.yml config --format json",
        f"{validation} -f docker-compose.yml -f docker-compose.prod.yml config --format json",
        f"{validation} -f docker-compose.yml config --format json",
        # check_withdrawal_settings: unset, empty, set on the development stack, then the same on production.
        *[f"{validation} -f docker-compose.yml config --format json"] * 3,
        *[f"{validation} -f docker-compose.yml -f docker-compose.prod.yml config --format json"] * 3,
        f"{validation} -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.cache-isolation.yml config --quiet",
        f"{validation} -f docker-compose.yml -f docker-compose.smoke.yml config --quiet",
        f"{validation} -f docker-compose.yml -f docker-compose.smoke.yml -f docker-compose.pg-upgrade-smoke.yml config --quiet",
        f"{validation} -f docker-compose.yml -f docker-compose.media-smoke.yml config --quiet",
        f"{validation} -f docker-compose.yml -f docker-compose.released-fixture-smoke.yml config --quiet",
        f"{validation} -f docker-compose.yml -f docker-compose.erasure-smoke.yml config --quiet",
        "compose --project-name validation -f config/homelab-smoke/compose.yml config --quiet",
        f"{external} -f docker-compose.external-postgres.yml config --quiet",
        f"{external} -f docker-compose.external-valkey.yml config --quiet",
        f"{external} -f docker-compose.external-postgres.yml -f docker-compose.external-valkey.yml config --quiet",
        f"{external} -f docker-compose.shared-monitoring.yml config --quiet",
        f"{external} -f docker-compose.external-postgres.yml -f docker-compose.shared-monitoring.yml config --quiet",
        f"{external} -f docker-compose.external-postgres.yml -f docker-compose.external-valkey.yml -f docker-compose.shared-monitoring.yml config --quiet",
        "compose --env-file config/validation.env -f docker-compose.yml config --services",
        "compose --env-file config/validation.env -f docker-compose.yml --profile musicbrainz config --services",
        "compose --env-file config/validation.env -f docker-compose.yml -f docker-compose.prod.yml config --services",
        "compose --env-file config/validation.env -f docker-compose.yml -f docker-compose.prod.yml --profile musicbrainz config --services",
    ] + [
        call
        for example in sorted((ROOT / "skills" / "groovemap-homelab" / "assets").glob("override-*.yml"))
        for call in _example_calls(example, validation)
    ]


def _example_calls(example: Path, validation: str) -> list[str]:
    """Plain examples render on the production stack; override-external-* ones on top of both store overlays, override-shared-* on the monitoring one."""
    path = example.relative_to(ROOT)
    prod = "compose --profile * --env-file config/validation.env -f docker-compose.yml -f docker-compose.prod.yml"
    if example.name.startswith("override-external-"):
        stack = f"{prod} -f docker-compose.external-postgres.yml -f docker-compose.external-valkey.yml"
        return [f"{stack} -f {path} config --quiet", f"{stack} config --format json", f"{stack} -f {path} config --format json"]
    if example.name.startswith("override-shared-"):
        stack = f"{prod} -f docker-compose.shared-monitoring.yml"
        return [f"{stack} -f {path} config --quiet", f"{stack} config --format json", f"{stack} -f {path} config --format json"]
    return [
        f"{validation} -f docker-compose.yml -f docker-compose.prod.yml -f {path} config --quiet",
        f"{prod} config --format json",
        f"{prod} -f {path} config --format json",
    ]


def test_secret_scanner_exclusions_are_commit_exact() -> None:
    config = tomllib.loads((ROOT / ".gitleaks.toml").read_text())
    allowlists = config["allowlists"]
    assert len(allowlists) == 1
    assert set(allowlists[0]) == {"description", "commits"}
    assert all(len(commit) == 40 for commit in allowlists[0]["commits"])
    assert "secrets/" in (ROOT / ".gitignore").read_text().splitlines()


def test_resilience_rehearsal_retains_recovery_and_stays_operator_only() -> None:
    script = (ROOT / "scripts/test-database-resilience.sh").read_text()
    outage = script[script.index("simulate_outage()") : script.index("monitor_logs()")]
    assert outage.index('docker compose stop "$service"') < outage.index('docker compose start "$service"')
    for service in ("neo4j", "postgres", "rabbitmq"):
        assert f'simulate_outage "{service}"' in script

    justfile = (ROOT / "Justfile").read_text()
    check_line = next(line for line in justfile.splitlines() if line.startswith("check:"))
    assert "resilience" not in check_line
    for workflow in (ROOT / ".github/workflows").glob("*.yml"):
        assert "test-database-resilience" not in workflow.read_text()


def _index(*platforms: str) -> dict[str, Any]:
    """The JSON of an OCI image index listing `platforms`, plus the attestation entry buildx adds."""
    entries = [{"platform": {"os": p.split("/")[0], "architecture": p.split("/")[1]}} for p in platforms]
    return {
        "mediaType": "application/vnd.oci.image.index.v1+json",
        "manifests": [*entries, {"platform": {"os": "unknown", "architecture": "unknown"}}],
    }


def test_every_reviewed_pin_is_recorded_as_a_multi_arch_index() -> None:
    policy = image_policy()
    assert set(policy["RELEASED_IMAGE_PLATFORMS"]) == set(policy["RELEASED_IMAGE_DIGESTS"])
    for variable, platforms in policy["RELEASED_IMAGE_PLATFORMS"].items():
        assert {"linux/amd64", "linux/arm64"} <= set(platforms), variable


@pytest.mark.parametrize("recorded", [("linux/amd64",), ("linux/arm64",), (), ("linux/amd64", "linux/386")])
def test_image_policy_refuses_a_pin_whose_index_lacks_a_required_platform(recorded: tuple[str, ...]) -> None:
    policy = image_policy()
    check = policy["check_declarations"]
    platforms = check.__globals__["RELEASED_IMAGE_PLATFORMS"]
    original = dict(platforms)
    try:
        platforms["CATALOG_API_IMAGE"] = recorded
        with pytest.raises(AssertionError, match=r"CATALOG_API_IMAGE pin is not a multi-arch index"):
            check()
        del platforms["CATALOG_API_IMAGE"]
        with pytest.raises(AssertionError, match="recorded index platforms"):
            check()
    finally:
        platforms.clear()
        platforms.update(original)


def test_index_platforms_accepts_only_an_index_with_amd64_and_arm64() -> None:
    index_platforms = image_policy()["index_platforms"]
    assert index_platforms(_index("linux/amd64", "linux/arm64")) == ["linux/amd64", "linux/arm64"]
    with pytest.raises(AssertionError, match="single-platform manifest"):
        index_platforms({"schemaVersion": 2, "config": {}, "layers": []})
    with pytest.raises(AssertionError, match="lacks linux/arm64"):
        index_platforms(_index("linux/amd64"))
    with pytest.raises(AssertionError, match="lacks linux/amd64"):
        index_platforms(_index("linux/arm64"))
    with pytest.raises(AssertionError, match="lacks linux/arm64"):
        index_platforms(_index("linux/amd64", "linux/386"))
    with pytest.raises(AssertionError, match="no platform"):
        index_platforms({"manifests": [{"digest": "sha256:" + "0" * 64}]})


def test_index_platforms_cli_reads_a_raw_index_from_stdin() -> None:
    script = str(ROOT / "scripts/check-images.py")
    good = subprocess.run(
        [sys.executable, script, "--index-platforms"],
        input=json.dumps(_index("linux/amd64", "linux/arm64")),
        capture_output=True,
        text=True,
        check=False,
    )
    assert good.returncode == 0 and good.stdout.split() == ["linux/amd64", "linux/arm64"]
    bad = subprocess.run(
        [sys.executable, script, "--index-platforms"], input=json.dumps(_index("linux/amd64")), capture_output=True, text=True, check=False
    )
    assert bad.returncode != 0


def test_no_smoke_overlay_pins_or_defaults_a_platform() -> None:
    """Every image is a multi-arch index, so a smoke runs natively; only the PostgreSQL 18 -> 19 rehearsal keeps its source's platform."""
    overlays = sorted(ROOT.glob("docker-compose.*smoke*.yml"))
    assert overlays
    for overlay in overlays:
        text = overlay.read_text()
        assert "SERVICE_PLATFORM" not in text, overlay.name
        pinned = re.findall(r"^\s+platform:\s*(\S+)", text, flags=re.MULTILINE)
        assert pinned == (["linux/amd64"] if overlay.name == "docker-compose.pg-upgrade-smoke.yml" else []), overlay.name
