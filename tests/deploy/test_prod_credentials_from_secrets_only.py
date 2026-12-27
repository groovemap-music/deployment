"""Production containers carry credentials only as secret files, never as development values.

The base docker-compose.yml sets plain development credentials (``POSTGRES_PASSWORD=groovemap``,
``JWT_SECRET_KEY=dev-secret-...``, ``NEO4J_AUTH=neo4j/groovemap`` and so on). The production
overlay supplies each credential from a secret file, either as ``<VAR>_FILE`` or through a wrapper
entrypoint that reads ``/run/secrets``. Two things must hold:

- the rendered production stack keeps none of the base file's plain values next to their secret
  files, so ``docker inspect`` on a production host shows no development credential, and nothing
  from the deploying shell's environment flows in through an empty ``VAR:`` entry either;
- the neo4j, valkey and rabbitmq wrappers refuse to start when their secret file is missing or
  empty, instead of falling back to the development value (or, for valkey, to no password or
  ``--requirepass ""``).

The renders are skipped without docker. The wrapper tests run each script under every POSIX shell
found on the host, with ``/run/secrets`` rewritten to a temporary directory and the image's real
entrypoint replaced by a stub that prints what it was handed.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path
from typing import Any

import pytest


ROOT = Path(__file__).resolve().parents[2]
PROD = ["docker-compose.yml", "docker-compose.prod.yml"]
EXTERNAL_ENV = {
    "EXTERNAL_POSTGRES_HOST": "db.invalid",
    "EXTERNAL_VALKEY_HOST": "cache.invalid",
    "EXTERNAL_VALKEY_KEY_PREFIX": "g:",
    "SHARED_VICTORIA_METRICS_URL": "http://metrics.invalid:8428",
    "SHARED_VICTORIA_TRACES_URL": "http://traces.invalid:10428",
}
# Every production stack shape check-compose.sh renders on top of the production overlay.
PROD_SHAPES = {
    "prod": PROD,
    "cache-isolation": [*PROD, "docker-compose.cache-isolation.yml"],
    "external-stores": [*PROD, "docker-compose.external-postgres.yml", "docker-compose.external-valkey.yml"],
    "shared-monitoring": [
        *PROD,
        "docker-compose.external-postgres.yml",
        "docker-compose.external-valkey.yml",
        "docker-compose.shared-monitoring.yml",
    ],
}
# Credentials a wrapper entrypoint sets from /run/secrets; the overlay must remove the base value.
WRAPPER_FED = {
    "neo4j": {"NEO4J_AUTH"},
    "rabbitmq": {"RABBITMQ_DEFAULT_USER", "RABBITMQ_DEFAULT_PASS"},
    "rabbitmq-dlq-policy-init": {"RABBITMQADMIN_USERNAME", "RABBITMQADMIN_PASSWORD"},
}
HOST_PROBE = "probe-from-the-deploying-shell"


def _render(files: list[str], extra_env: dict[str, str]) -> dict[str, Any]:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("no docker binary to render the Compose files")
    command = [docker, "compose", "--profile", "*", "--env-file", "config/validation.env"]
    for name in files:
        command += ["-f", name]
    env = {"PATH": str(Path(docker).parent), "HOME": str(Path.home()), **EXTERNAL_ENV, **extra_env}
    completed = subprocess.run(
        [*command, "config", "--format", "json"], cwd=ROOT, capture_output=True, text=True, check=False, timeout=60, env=env
    )  # fmt: skip
    assert completed.returncode == 0, completed.stderr
    rendered: dict[str, Any] = json.loads(completed.stdout)
    return rendered


def _plain_twins(env: dict[str, Any]) -> set[str]:
    """Plain variables the service also receives as a secret file (``VAR_FILE`` or Grafana's ``VAR__FILE``)."""
    names = {name.removesuffix("__FILE").removesuffix("_FILE") for name in env if name.endswith("_FILE")}
    return {name for name in names if name in env}


@pytest.fixture(scope="module")
def base_credentials() -> dict[str, set[str]]:
    """Per service, the plain credential names the base file sets next to a production secret file."""
    prod = _render(PROD, {})
    base = _render(["docker-compose.yml"], {})
    found: dict[str, set[str]] = {}
    for name, service in prod["services"].items():
        prod_env = service.get("environment") or {}
        base_env = (base["services"].get(name) or {}).get("environment") or {}
        secret_backed = {n.removesuffix("__FILE").removesuffix("_FILE") for n in prod_env if n.endswith("_FILE")}
        names = {n for n in secret_backed if n in base_env} | {n for n in WRAPPER_FED.get(name, set()) if n in base_env}
        if names:
            found[name] = names
    return found


def test_the_base_file_does_set_development_credentials(base_credentials: dict[str, set[str]]) -> None:
    """Guard the guard: the checks below only mean something while the base file sets these values."""
    assert {"NEO4J_AUTH"} <= base_credentials["neo4j"]
    assert {"RABBITMQ_DEFAULT_USER", "RABBITMQ_DEFAULT_PASS"} <= base_credentials["rabbitmq"]
    assert {"JWT_SECRET_KEY", "ENCRYPTION_MASTER_KEY", "INSIGHTS_INTERNAL_SECRET", "POSTGRES_PASSWORD", "NEO4J_PASSWORD"} <= base_credentials["api"]
    assert {"INSIGHTS_INTERNAL_SECRET", "POSTGRES_PASSWORD"} <= base_credentials["insights"]


@pytest.mark.parametrize("shape", sorted(PROD_SHAPES))
def test_no_production_container_keeps_a_plain_credential(shape: str, base_credentials: dict[str, set[str]]) -> None:
    """No credential set beside its secret file, even with every such name exported in the deploying shell."""
    exported = {name: HOST_PROBE for names in base_credentials.values() for name in names}
    rendered = _render(PROD_SHAPES[shape], exported)
    leaks: dict[str, list[str]] = {}
    for name, service in rendered["services"].items():
        env = service.get("environment") or {}
        kept = _plain_twins(env) | {n for n in WRAPPER_FED.get(name, set()) if n in env}
        kept |= {n for n in base_credentials.get(name, set()) if n in env}
        if kept:
            leaks[name] = sorted(kept)
    assert leaks == {}, f"{shape}: plain credentials still in the container environment: {leaks}"


@pytest.mark.parametrize("shape", sorted(PROD_SHAPES))
def test_no_development_credential_value_reaches_production(shape: str) -> None:
    development_values = {
        "dev-secret-change-in-production-use-a-256-bit-random-key",
        "dev-internal-insights-secret-change-in-production",
        "neo4j/groovemap",
    }
    rendered = _render(PROD_SHAPES[shape], {})
    found = {
        f"{name}.{var}"
        for name, service in rendered["services"].items()
        for var, value in (service.get("environment") or {}).items()
        if value in development_values or (value == "groovemap" and any(w in var for w in ("PASS", "SECRET", "AUTH")))
    }
    assert found == set(), f"{shape}: development credentials in the production render: {sorted(found)}"


# --- wrapper entrypoints -------------------------------------------------------------------------

SHELLS = sorted({p for p in (shutil.which("sh"), shutil.which("dash"), shutil.which("busybox")) if p})


def _shell_command(shell: str, script: Path) -> list[str]:
    return [shell, "sh", str(script)] if Path(shell).name == "busybox" else [shell, str(script)]


def _stub(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        textwrap.dedent(
            """\
            #!/bin/sh
            echo "ARGS:$*"
            echo "NEO4J_AUTH=${NEO4J_AUTH-<unset>}"
            echo "RABBITMQ_DEFAULT_USER=${RABBITMQ_DEFAULT_USER-<unset>}"
            echo "RABBITMQ_DEFAULT_PASS=${RABBITMQ_DEFAULT_PASS-<unset>}"
            """
        )
    )
    path.chmod(0o755)


def _run_wrapper(
    tmp_path: Path, shell: str, wrapper: str, secrets: dict[str, str], args: list[str], env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run scripts/<wrapper> with /run/secrets pointed at tmp_path and the image entrypoint stubbed."""
    secrets_dir = tmp_path / "run_secrets"
    secrets_dir.mkdir()
    for name, value in secrets.items():
        (secrets_dir / name).write_text(value)
    stub_dir = tmp_path / "bin"
    _stub(stub_dir / "docker-entrypoint.sh")
    neo4j_entrypoint = tmp_path / "startup" / "docker-entrypoint.sh"
    _stub(neo4j_entrypoint)
    source = (ROOT / "scripts" / wrapper).read_text()
    patched = source.replace("/run/secrets", str(secrets_dir)).replace("/startup/docker-entrypoint.sh", str(neo4j_entrypoint))
    script = tmp_path / wrapper
    script.write_text(patched)
    script.chmod(0o755)
    run_env = {"PATH": f"{stub_dir}:{os.environ['PATH']}", **(env or {})}
    return subprocess.run(
        [*_shell_command(shell, script), *args], capture_output=True, text=True, check=False, timeout=10, env=run_env
    )  # fmt: skip


WRAPPERS = {
    # wrapper: (the secret files it needs, the arguments the overlay passes)
    "neo4j-entrypoint.sh": (["neo4j_password"], ["neo4j"]),
    "valkey-entrypoint.sh": (["valkey_password"], ["valkey-server", "--appendonly", "yes"]),
    "rabbitmq-entrypoint.sh": (["rabbitmq_username", "rabbitmq_password"], ["rabbitmq-server"]),
}
# The base file's development values, as they would sit in the environment without the overlay's reset.
DEV_ENV = {"NEO4J_AUTH": "neo4j/groovemap", "RABBITMQ_DEFAULT_USER": "groovemap", "RABBITMQ_DEFAULT_PASS": "groovemap"}


@pytest.mark.parametrize("shell", SHELLS)
def test_neo4j_wrapper_sets_auth_from_the_secret(tmp_path: Path, shell: str) -> None:
    result = _run_wrapper(tmp_path, shell, "neo4j-entrypoint.sh", {"neo4j_password": "s3cr3t\n"}, ["neo4j"], DEV_ENV)
    assert result.returncode == 0, result.stderr
    assert "ARGS:neo4j\n" in result.stdout
    assert "NEO4J_AUTH=neo4j/s3cr3t\n" in result.stdout


@pytest.mark.parametrize("shell", SHELLS)
def test_valkey_wrapper_appends_requirepass_from_the_secret(tmp_path: Path, shell: str) -> None:
    result = _run_wrapper(tmp_path, shell, "valkey-entrypoint.sh", {"valkey_password": "s3cr3t\n"}, ["valkey-server"])
    assert result.returncode == 0, result.stderr
    assert "ARGS:valkey-server --requirepass s3cr3t\n" in result.stdout


@pytest.mark.parametrize("shell", SHELLS)
def test_rabbitmq_wrapper_sets_the_default_user_from_the_secrets(tmp_path: Path, shell: str) -> None:
    secrets = {"rabbitmq_username": "svc\n", "rabbitmq_password": "s3cr3t\n"}
    result = _run_wrapper(tmp_path, shell, "rabbitmq-entrypoint.sh", secrets, ["rabbitmq-server"], DEV_ENV)
    assert result.returncode == 0, result.stderr
    assert "ARGS:rabbitmq-server\n" in result.stdout
    assert "RABBITMQ_DEFAULT_USER=svc\n" in result.stdout
    assert "RABBITMQ_DEFAULT_PASS=s3cr3t\n" in result.stdout


def _refusal_cases() -> list[tuple[str, str, str]]:
    cases = []
    for wrapper, (needed, _args) in WRAPPERS.items():
        for name in needed:
            cases += [(wrapper, name, "missing"), (wrapper, name, "empty"), (wrapper, name, "blank")]
    return cases


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize(("wrapper", "secret", "state"), _refusal_cases())
def test_wrapper_refuses_to_start_without_its_secret(tmp_path: Path, shell: str, wrapper: str, secret: str, state: str) -> None:
    """A missing, empty or whitespace-only secret stops the container; the image entrypoint never runs."""
    needed, args = WRAPPERS[wrapper]
    secrets = dict.fromkeys(needed, "s3cr3t\n")
    if state == "missing":
        del secrets[secret]
    else:
        secrets[secret] = "" if state == "empty" else " \n\n"
    result = _run_wrapper(tmp_path, shell, wrapper, secrets, args, DEV_ENV)
    assert result.returncode != 0, f"{wrapper} started with {secret} {state}: {result.stdout}"
    assert "ARGS:" not in result.stdout, "the image entrypoint must not run"
    assert secret in result.stderr, "the refusal names the secret file"
