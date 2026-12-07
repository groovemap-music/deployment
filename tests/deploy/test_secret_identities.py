"""Every service that reads a file secret can read it: runtime identity vs the secrets' owner.

scripts/create-secrets.sh writes each secret mode 0600 for the user who runs it, which
docker-compose.yml names `${UID:-1000}:${GID:-1000}`. A process running as any other non-root
UID gets "permission denied" (redis_exporter, UID 59000, crash-looped on exactly this). Compose
secret uid/gid remapping, world-readable modes and added capabilities are not the fix; the
service runs as the files' owner, or starts as root and reads the file before dropping
privileges (root bypasses mode bits while CAP_DAC_OVERRIDE is kept).

INVENTORY records, per third-party image, the user read from the pinned image's config blob
(registry API, linux/amd64; no image pulled) and the entrypoint behaviour that decides which
identity opens the secret. A new pin or a new secret-reading service fails here until its
identity is recorded and verified. The GrooveMap images' own USER is irrelevant: Compose sets
`user:` explicitly and this test requires it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest


ROOT = Path(__file__).resolve().parents[2]
OWNER = "1000:1000"  # ${UID:-1000}:${GID:-1000}, what an unset UID/GID resolves to
GROOVEMAP_POSTGRES = "ghcr.io/groovemap-music/postgres@sha256:" + "1" * 64  # config/validation.env

# service -> (image reference without the registry digest check, image config User, how it opens secrets)
#   "owner": runs as the secrets' owner via an explicit compose `user:`
#   "root":  image config has no USER; the entrypoint (or the wrapper in scripts/) reads the
#            secret as root, then drops privileges. Needs root and CAP_DAC_OVERRIDE.
INVENTORY: dict[str, dict[str, str]] = {
    # Linux/amd64 config sha256:a9f7f54e0003e765d8f78f74681a6e37af63104e1c8d1b2e17a0ee72d5035238:
    # User 472, entrypoint /run.sh; Compose still runs it as the secret owner.
    "grafana": {
        "image": "grafana/grafana:13.3.2@sha256:81556409ba48b2b922e0adb69a2511337d8ba7578f11962eefa6149a2d815101",
        "image_user": "472",
        "reads_as": "owner",
    },
    "postgres-exporter": {
        "image": "prometheuscommunity/postgres-exporter:v0.21.1@sha256:3b8e05a84282cd1199ad2fb6c66f362738bf4c68c1547d8f4226a34a7dd6d8d7",
        "image_user": "nobody",
        "reads_as": "owner",
    },
    # Linux/amd64 config sha256:99c18bb74f4ab0ede598ff3862927480c0622f0d98fbcc6ba91c9a3922c46890:
    # User 59000:59000, entrypoint /redis_exporter; Compose runs it as the secret owner.
    "valkey-exporter": {
        "image": "oliver006/redis_exporter:v1.99.0@sha256:2c0cdc2452096b5af460d870e72fa6ee2ebb971780f443a616885685d2c0ebad",
        "image_user": "59000:59000",
        "reads_as": "owner",
    },
    # groovemap-music/postgres is the official postgres:19-alpine plus pgvector; it adds no USER and
    # keeps the base's entrypoint, so it opens secrets exactly as the base does. Compose renders it
    # from config/validation.env here, so the recorded reference is that syntax-only value.
    "postgres": {
        "image": GROOVEMAP_POSTGRES,
        "image_user": "",
        "reads_as": "root",  # docker-entrypoint.sh file_env, before gosu postgres
    },
    # Linux/amd64 config sha256:c73ee95db013437c4bd8018973a4db683bcb6f6d2d39c3c35ee7983aa9e640b3:
    # No USER; docker-entrypoint.sh still starts as root.
    "rabbitmq": {
        "image": "rabbitmq:4-management@sha256:d74949457982b2e9d353f8c983f6b490b3b19b83c75209761c338df4c886fc52",
        "image_user": "",
        "reads_as": "root",  # scripts/rabbitmq-entrypoint.sh, before docker-entrypoint.sh drops
    },
    "rabbitmq-dlq-policy-init": {
        "image": "rabbitmq:4-management@sha256:d74949457982b2e9d353f8c983f6b490b3b19b83c75209761c338df4c886fc52",
        "image_user": "",
        "reads_as": "root",  # runs as the image default (root); scripts/rabbitmq-dlq-policy-init.sh
    },
    "data-volume-init": {
        "image": "rabbitmq:4-management@sha256:d74949457982b2e9d353f8c983f6b490b3b19b83c75209761c338df4c886fc52",
        "image_user": "",
        "reads_as": "root",  # user 0:0 with CHOWN + DAC_READ_SEARCH only; scripts/data-volume-init.sh reads no secret
    },
    # Linux/amd64 config sha256:29afe44c60addad2304cbdb79a93c90bd49bceb44aa8d5a31a3466f63a585279:
    # No USER; the tini entrypoint still runs /startup/docker-entrypoint.sh.
    "neo4j": {
        "image": "neo4j:2026.10.2-community@sha256:b7e43b361ed07269cd64dc00bfc8127f61606062dcf42fbbf12527071419bcd7",
        "image_user": "",
        "reads_as": "root",  # scripts/neo4j-entrypoint.sh, before /startup/docker-entrypoint.sh drops
    },
    # Linux/amd64 config sha256:27dc577c8425bf24f1b7815f3233ab765a087e3d0cdc25f9629307b9c242b9c2:
    # No USER; tini delegates to docker-entrypoint.sh after our wrapper reads the secret.
    "valkey": {
        "image": "valkey/valkey:9.2.1-alpine@sha256:3ad5a213cb1bc2fd4a113c89b6248a88655a6bf1dda69519d04e03cd3e3d2742",
        "image_user": "",
        "reads_as": "root",  # scripts/valkey-entrypoint.sh, before docker-entrypoint.sh drops
    },
    # The same pinned images, run as one-shot store checks under the owner (external overlays).
    "store-check-postgres": {
        "image": GROOVEMAP_POSTGRES,
        "image_user": "",
        "reads_as": "owner",
    },
    "store-check-valkey": {
        "image": "valkey/valkey:9.2.1-alpine@sha256:3ad5a213cb1bc2fd4a113c89b6248a88655a6bf1dda69519d04e03cd3e3d2742",
        "image_user": "",
        "reads_as": "owner",
    },
}
# GrooveMap-built services: they must run under the explicit owner identity.
OWNER_SERVICES = {
    "api", "brainzgraphinator", "brainztableinator", "dashboard", "embeddings", "extractor-discogs",
    "extractor-musicbrainz", "graphinator", "insights", "schema-init", "similar-artists", "tableinator",
}  # fmt: skip

STACKS = {
    "prod": ["docker-compose.yml", "docker-compose.prod.yml"],
    "external": [
        "docker-compose.yml", "docker-compose.prod.yml",
        "docker-compose.external-postgres.yml", "docker-compose.external-valkey.yml",
    ],
}  # fmt: skip
EXTERNAL_ENV = {"EXTERNAL_POSTGRES_HOST": "db.invalid", "EXTERNAL_VALKEY_HOST": "cache.invalid", "EXTERNAL_VALKEY_KEY_PREFIX": "g:"}


def _render(files: list[str]) -> dict[str, Any]:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("no docker binary to render the Compose files")
    command = [docker, "compose", "--profile", "*", "--env-file", "config/validation.env"]
    for name in files:
        command += ["-f", name]
    env = {"PATH": str(Path(docker).parent), "HOME": str(Path.home()), **EXTERNAL_ENV}
    completed = subprocess.run(
        [*command, "config", "--format", "json"], cwd=ROOT, capture_output=True, text=True, check=False, timeout=60, env=env
    )  # fmt: skip
    assert completed.returncode == 0, completed.stderr
    rendered: dict[str, Any] = json.loads(completed.stdout)
    return rendered


def _secret_readers(rendered: dict[str, Any]) -> dict[str, dict[str, Any]]:
    file_secrets = {name for name, spec in rendered.get("secrets", {}).items() if "file" in spec}
    readers = {}
    for name, service in rendered["services"].items():
        mounted = {secret if isinstance(secret, str) else secret["source"] for secret in service.get("secrets", [])}
        if mounted & file_secrets:
            readers[name] = service
    return readers


@pytest.mark.parametrize("stack", sorted(STACKS))
def test_every_secret_reading_service_is_inventoried_and_can_read_the_secrets(stack: str) -> None:
    readers = _secret_readers(_render(STACKS[stack]))
    assert readers, "the production stack reads file secrets"
    for name, service in readers.items():
        if name in OWNER_SERVICES:
            assert service.get("user") == OWNER, f"{name} must run as the secrets' owner {OWNER}"
            continue
        assert name in INVENTORY, f"{name} reads file secrets but its image's user is not recorded in INVENTORY"
        recorded = INVENTORY[name]
        assert service["image"] == recorded["image"], f"{name}: the pin changed; re-read the image config User and update INVENTORY"
        if recorded["reads_as"] == "owner":
            assert service.get("user") == OWNER, f"{name} (image user {recorded['image_user'] or 'root'}) must run as {OWNER}"
        else:
            assert recorded["image_user"] == "", f"{name}: a non-root image user cannot open 0600 files owned by {OWNER}"
            assert "user" not in service, f"{name} starts as root to read its secret before dropping privileges"
            assert "ALL" not in service.get("cap_drop", []), f"{name} needs CAP_DAC_OVERRIDE to read the secret as root"
            assert "DAC_OVERRIDE" not in service.get("cap_add", [])


@pytest.mark.parametrize("stack", sorted(STACKS))
def test_no_secret_is_remapped_or_made_readable_to_others(stack: str) -> None:
    rendered = _render(STACKS[stack])
    for name, service in rendered["services"].items():
        for secret in service.get("secrets", []):
            if not isinstance(secret, str):
                for key in ("uid", "gid", "mode"):
                    assert key not in secret, f"{name}: secret {secret['source']} sets {key}; run as the owner instead"
        # data-volume-init is the one other exception: root with exactly CHOWN + DAC_READ_SEARCH to re-own the
        # extractor data volumes, mounting no secret (docs/docker-security.md).
        volume_init = name == "data-volume-init" and set(service.get("cap_add", [])) == {"CHOWN", "DAC_READ_SEARCH"} and not service.get("secrets")
        assert not {"DAC_OVERRIDE", "DAC_READ_SEARCH"} & set(service.get("cap_add", [])) or name == "cadvisor" or volume_init
    script = (ROOT / "scripts" / "create-secrets.sh").read_text()
    assert "chmod 644" not in script
    assert "chmod 666" not in script
