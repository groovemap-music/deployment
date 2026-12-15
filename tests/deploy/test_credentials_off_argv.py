"""Store passwords reach their clients through the environment, never the command line.

On Linux a process's arguments are readable by every local user (``/proc/<pid>/cmdline``,
``ps``), and container processes show up on the host. Its environment is readable only by its
owner and root. The production healthchecks used to run ``cypher-shell -p "$(cat ...)"`` every
15 seconds and ``valkey-cli -a "$(cat ...)" --no-auth-warning`` every 10, which put both
passwords on a command line around the clock; the Neo4j maintenance scripts and the catalog
reset did the same with ``-p``.

These tests run each probe and helper for real, under ``sh``, with fake ``cypher-shell`` and
``valkey-cli`` binaries that record what they were given, and assert the password arrived in
``NEO4J_PASSWORD`` / ``VALKEYCLI_AUTH`` and in no argument. The old forms fail them.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.deploy.test_docker_compose_prod import _load_compose


ROOT = Path(__file__).resolve().parents[2]
GIT = shutil.which("git") or "git"
SECRETS_DIR = "/run/secrets/"
SECRET_VALUES = {
    "neo4j_password": "neo4jSecretValue0123456789abcdefABCDEF",
    "valkey_password": "valkeySecretValue0123456789abcdefABCDE",
}
# Every client a healthcheck in this repository runs. Each fake records its argv and environment.
CLIENTS = ("cypher-shell", "valkey-cli", "redis-cli", "psql", "pg_isready", "rabbitmq-diagnostics", "curl", "wget")
FAKE_CLIENT = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_CLIENT_LOG"], "a") as log:
    log.write(json.dumps({"argv": sys.argv, "env": dict(os.environ)}) + "\\n")
print("PONG")
"""


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, module)
    spec.loader.exec_module(module)
    return module


def _fake_clients(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in CLIENTS:
        fake = bin_dir / name
        fake.write_text(FAKE_CLIENT)
        fake.chmod(0o755)
    return bin_dir


def _run_in_container(tmp_path: Path, script: str, *args: str) -> list[dict[str, Any]]:
    """Run `script` as a container would (`sh -c`), with /run/secrets/ and the clients faked.

    Returns one record per client invocation: its argv and its environment.
    """
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    for name, value in SECRET_VALUES.items():
        (secrets / name).write_text(value)
    log = tmp_path / "clients.jsonl"
    env = {"PATH": f"{_fake_clients(tmp_path)}:/usr/bin:/bin", "FAKE_CLIENT_LOG": str(log)}
    rewritten = script.replace(SECRETS_DIR, f"{secrets}/")
    result = subprocess.run(["/bin/sh", "-c", rewritten, "sh", *args], env=env, capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    # The shell's own argv is the script text: it must name the secret file, never hold its value.
    assert not [value for value in SECRET_VALUES.values() if value in script]
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _assert_password_only_in_env(calls: list[dict[str, Any]], client: str, variable: str, secret: str) -> None:
    mine = [call for call in calls if Path(call["argv"][0]).name == client]
    assert mine, f"{client} was never run"
    for call in mine:
        leaked = [arg for arg in call["argv"] if SECRET_VALUES[secret] in arg]
        assert not leaked, f"{client} got the {secret} on its command line: {call['argv']}"
        assert call["env"].get(variable) == SECRET_VALUES[secret], f"{client} must read the {secret} from {variable}"


def _compose_shell(test: list[str]) -> str:
    """The shell text Docker runs for a CMD-SHELL healthcheck, after Compose's `$$` -> `$`."""
    assert test[0] == "CMD-SHELL", test
    return test[1].replace("$$", "$")


# --- healthchecks ----------------------------------------------------------------------------

PROBES = [
    ("docker-compose.prod.yml", "neo4j", "cypher-shell", "NEO4J_PASSWORD", "neo4j_password"),
    ("docker-compose.prod.yml", "valkey", "valkey-cli", "VALKEYCLI_AUTH", "valkey_password"),
    ("docker-compose.cache-isolation.yml", "valkey-cache", "valkey-cli", "VALKEYCLI_AUTH", "valkey_password"),
]


@pytest.mark.parametrize(("compose_file", "service", "client", "variable", "secret"), PROBES)
def test_healthcheck_passes_the_password_in_the_environment(
    tmp_path: Path, compose_file: str, service: str, client: str, variable: str, secret: str
) -> None:
    test = _load_compose(ROOT / compose_file)["services"][service]["healthcheck"]["test"]
    calls = _run_in_container(tmp_path, _compose_shell(test))
    _assert_password_only_in_env(calls, client, variable, secret)


def _secret_reading_healthchecks() -> list[tuple[str, str, list[str]]]:
    found = []
    for path in sorted(ROOT.glob("docker-compose*.yml")):
        for name, service in (_load_compose(path).get("services") or {}).items():
            test = ((service or {}).get("healthcheck") or {}).get("test")
            if test and SECRETS_DIR in " ".join(test):
                found.append((path.name, name, test))
    return found


def test_every_secret_reading_healthcheck_is_covered() -> None:
    """A new probe that reads a secret must be added to PROBES, so its client is checked too."""
    assert {(file, service) for file, service, _ in _secret_reading_healthchecks()} == {(file, service) for file, service, *_ in PROBES}


@pytest.mark.parametrize(("compose_file", "service", "test"), _secret_reading_healthchecks())
def test_no_secret_reading_healthcheck_puts_a_secret_on_any_command_line(tmp_path: Path, compose_file: str, service: str, test: list[str]) -> None:
    calls = _run_in_container(tmp_path, _compose_shell(test))
    assert calls, f"{compose_file} {service}: the probe ran no client"
    for call in calls:
        assert not [arg for arg in call["argv"] for value in SECRET_VALUES.values() if value in arg], f"{compose_file} {service}: {call['argv']}"


@pytest.mark.parametrize(("compose_file", "service"), [(file, service) for file, service, *_ in PROBES])
def test_healthcheck_does_not_silence_valkey_clis_password_warning(compose_file: str, service: str) -> None:
    """`--no-auth-warning` only ever existed to hide `-a`; with the password in the environment it has no use."""
    text = " ".join(_load_compose(ROOT / compose_file)["services"][service]["healthcheck"]["test"])
    assert "--no-auth-warning" not in text
    assert not re.search(r"\s-a\s", text)
    assert not re.search(r"\s(-p|--password)\s", text)


# --- operator helpers that exec a client in the container ------------------------------------


def test_catalog_reset_cypher_shell_passes_the_password_in_the_environment(tmp_path: Path) -> None:
    calls = _run_in_container(tmp_path, _load("catalog_reset").CYPHER_SHELL, "MATCH (n) RETURN count(n)")
    _assert_password_only_in_env(calls, "cypher-shell", "NEO4J_PASSWORD", "neo4j_password")
    assert calls[0]["argv"][-1] == "MATCH (n) RETURN count(n)"


def test_catalog_reset_valkey_auth_passes_the_password_in_the_environment(tmp_path: Path) -> None:
    calls = _run_in_container(tmp_path, _load("catalog_reset").VALKEY_AUTH + "exec valkey-cli --no-auth-warning --scan")
    _assert_password_only_in_env(calls, "valkey-cli", "VALKEYCLI_AUTH", "valkey_password")


def test_catalog_reset_rehearsal_cypher_shell_passes_the_password_in_the_environment(tmp_path: Path) -> None:
    calls = _run_in_container(tmp_path, _load("rehearse_catalog_reset").CYPHER_SHELL, "RETURN 1")
    _assert_password_only_in_env(calls, "cypher-shell", "NEO4J_PASSWORD", "neo4j_password")


# --- a sweep over everything tracked ----------------------------------------------------------

# The shell forms that put a store password on a command line. `valkey-cli -p` is the port, so only
# `-a`/`--pass` count for it. The base file's exec-form dev probe (`"-p", "groovemap"`) holds the
# public dev default that its own NEO4J_AUTH sets, and is a list, not one of these strings.
ARGV_PASSWORD = re.compile(r"cypher-shell\b.*?\s(-p|--password)[\s=]|(valkey|redis)-cli\b.*?\s(-a|--pass)\s")


def test_no_tracked_command_passes_a_store_password_as_an_argument() -> None:
    tracked = subprocess.run([GIT, "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\0")
    offenders = []
    for name in tracked:
        path = ROOT / name
        if not name or name.startswith("tests/") or path.suffix not in {".yml", ".yaml", ".sh", ".py", ".md", ""} or not path.is_file():
            continue
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            continue
        offenders += [f"{name}:{number}: {line.strip()}" for number, line in enumerate(text.splitlines(), 1) if ARGV_PASSWORD.search(line)]
    assert not offenders, "pass the password in NEO4J_PASSWORD / VALKEYCLI_AUTH instead:\n" + "\n".join(offenders)


def test_the_sweep_catches_the_old_forms() -> None:
    for old in (
        """cypher-shell -u neo4j -p "$(cat /run/secrets/neo4j_password)" 'RETURN 1 AS health'""",
        """valkey-cli -a "$(cat /run/secrets/valkey_password)" --no-auth-warning ping""",
        """sh -c 'exec cypher-shell -u "$NEO4J_USER" -p "$NEO4J_PASSWORD" "$@"' cypher-shell "$@\"""",
    ):
        assert ARGV_PASSWORD.search(old), old
    assert not ARGV_PASSWORD.search('valkey-cli -h "$VALKEY_HOST" -p "$port" -n "$db" --no-auth-warning "$@"')


def test_runbook_probe_examples_keep_the_password_off_the_command_line() -> None:
    text = (ROOT / "docs" / "monitoring.md").read_text()
    assert 'cypher-shell -u neo4j -p "$NEO4J_PASSWORD"' not in text
    assert "export NEO4J_PASSWORD; exec cypher-shell" in text
    assert "export VALKEYCLI_AUTH; exec valkey-cli ping" in text
