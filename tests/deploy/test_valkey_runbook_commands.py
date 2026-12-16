"""The documented Valkey commands work on the stack the documentation installs.

A plain ``docker compose`` follows ``COMPOSE_FILE``, which ``just deploy`` sets to the production
overlays, and production Valkey requires a password (``scripts/valkey-entrypoint.sh`` appends
``--requirepass``). The troubleshooting guide used to say ``docker compose exec valkey valkey-cli
ping`` (and ``info memory``, ``info errorstats``, ``--bigkeys``), which production answers with
``NOAUTH Authentication required``.

Every ``docker compose exec valkey`` line in a fenced ``bash`` block of a tracked Markdown file
must read the password from the mounted secret and hand it to ``valkey-cli`` in
``VALKEYCLI_AUTH``. The commands are run under ``sh`` with a fake ``valkey-cli`` and, when Docker
is available, against a real password-protected Valkey started from the stack's pinned image and
the production entrypoint. The old forms fail both.
"""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import yaml

from tests.deploy.test_credentials_off_argv import _assert_password_only_in_env, _run_in_container


if TYPE_CHECKING:
    from collections.abc import Iterator


ROOT = Path(__file__).resolve().parents[2]
GIT = shutil.which("git") or "git"
DOCKER = shutil.which("docker")
BASE = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
EXEC_VALKEY = re.compile(r"^docker compose exec (?:-\S+ )*valkey ")
FENCE = re.compile(r"^```bash\n(.*?)^```", re.MULTILINE | re.DOTALL)
SECRET = "/run/secrets/valkey_password"
# What each documented valkey-cli invocation prints when it is authenticated.
EXPECTED = {
    ("ping",): "PONG",
    ("info", "memory"): "maxmemory_policy:noeviction",
    ("info", "errorstats"): "# Errorstats",
    ("--bigkeys",): "Scanning the entire keyspace",
}
# The server's refusal, as valkey-cli prints it (not the `errorstat_NOAUTH` counter in INFO).
REFUSED = re.compile(r"^(?:\(error\) )?(?:NOAUTH|WRONGPASS)\b|AUTH failed", re.MULTILINE)


def _documented_valkey_commands() -> list[tuple[str, int, str]]:
    """(file, line number, command) for every `docker compose exec valkey` line in a bash fence."""
    tracked = subprocess.run([GIT, "ls-files", "-z", "*.md"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\0")
    found = []
    for name in sorted(name for name in tracked if name and not name.startswith("tests/")):
        text = (ROOT / name).read_text()
        for fence in FENCE.finditer(text):
            first = text.count("\n", 0, fence.start(1)) + 1
            found += [
                (name, first + offset, line.strip()) for offset, line in enumerate(fence.group(1).splitlines()) if EXEC_VALKEY.match(line.strip())
            ]
    return found


def _container_command(command: str) -> list[str]:
    """The argv `docker compose exec valkey` runs in the container (the host pipeline cut off)."""
    tokens = shlex.split(command)
    if "|" in tokens:
        tokens = tokens[: tokens.index("|")]
    rest = tokens[3:]
    while rest[0].startswith("-"):
        rest = rest[1:]
    assert rest[0] == "valkey", command
    return rest[1:]


def _authenticated_script(command: str) -> str:
    argv = _container_command(command)
    assert argv[:2] == ["sh", "-c"] and len(argv) == 3, (
        f"production Valkey requires a password; run valkey-cli as "
        f"""sh -c 'VALKEYCLI_AUTH="$(cat {SECRET})"; export VALKEYCLI_AUTH; exec valkey-cli ...': {command}"""
    )
    return argv[2]


def _cli_args(script: str) -> tuple[str, ...]:
    """The arguments the script passes to `exec valkey-cli`."""
    match = re.search(r"\bexec valkey-cli\b(.*)$", script)
    assert match, script
    return tuple(shlex.split(match.group(1)))


DOCUMENTED = _documented_valkey_commands()


def test_the_troubleshooting_guide_valkey_commands_are_found() -> None:
    """Guards the sweep below against passing on an empty list."""
    troubleshooting = {_cli_args(_authenticated_script(command)) for name, _, command in DOCUMENTED if name == "docs/troubleshooting.md"}
    assert troubleshooting == set(EXPECTED)


@pytest.mark.parametrize(("name", "number", "command"), DOCUMENTED, ids=[f"{name}:{number}" for name, number, _ in DOCUMENTED])
def test_documented_valkey_command_authenticates_from_the_secret(tmp_path: Path, name: str, number: int, command: str) -> None:
    script = _authenticated_script(command)
    assert SECRET in script, f"{name}:{number} must read the password from {SECRET}"
    calls = _run_in_container(tmp_path, script)
    _assert_password_only_in_env(calls, "valkey-cli", "VALKEYCLI_AUTH", "valkey_password")
    assert tuple(calls[0]["argv"][1:]) == _cli_args(script)


def test_the_check_rejects_the_old_unauthenticated_form() -> None:
    with pytest.raises(AssertionError, match="production Valkey requires a password"):
        _authenticated_script("docker compose exec valkey valkey-cli ping")
    with pytest.raises(AssertionError, match="production Valkey requires a password"):
        _authenticated_script("docker compose exec valkey valkey-cli info memory | grep -E 'used_memory_human'")


def test_the_guide_says_which_stack_its_commands_address() -> None:
    text = (ROOT / "docs" / "troubleshooting.md").read_text()
    intro = text[: text.index("## 1. Validate the repository")]
    assert "production stack" in intro
    assert "COMPOSE_FILE" in intro
    assert "just deploy --dev" in intro
    # The development form is given next to the production one.
    assert "`docker compose exec valkey valkey-cli ping`" in text
    assert "`docker compose exec valkey valkey-cli info memory`" in text


# ---- real Valkey -----------------------------------------------------------------------------------


def _docker(*args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run([DOCKER or "docker", *args], capture_output=True, text=True, timeout=timeout, check=False)


@pytest.fixture
def production_valkey(tmp_path: Path) -> Iterator[str]:
    """Valkey from the pinned image, started by the production entrypoint with a password secret."""
    name = f"gm-pj2e-{uuid.uuid4().hex[:8]}"
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "valkey_password").write_text(f"runbook{uuid.uuid4().hex}")
    command = shlex.split(BASE["services"]["valkey"]["command"].replace("--appendonly yes", "--appendonly no"))
    try:
        created = _docker(
            "create",
            "--name",
            name,
            "--memory",
            "128m",
            "--entrypoint",
            "/usr/local/bin/gm-valkey-entrypoint.sh",
            BASE["services"]["valkey"]["image"],
            *command,
        )
        assert created.returncode == 0, created.stderr
        for source, target in ((secrets, "/run/secrets"), (ROOT / "scripts" / "valkey-entrypoint.sh", "/usr/local/bin/gm-valkey-entrypoint.sh")):
            copied = _docker("cp", str(source), f"{name}:{target}")
            assert copied.returncode == 0, copied.stderr
        started = _docker("start", name)
        assert started.returncode == 0, started.stderr
        for _ in range(50):
            # Unauthenticated: the server answers NOAUTH once it is up, which is also the old docs' result.
            if REFUSED.search(_docker("exec", name, "valkey-cli", "ping").stdout):
                break
            _docker("exec", name, "sleep", "0.2")
        else:
            raise AssertionError(f"{name} did not become ready: {_docker('logs', name).stderr}")
        yield name
    finally:
        _docker("rm", "--force", "--volumes", name)


@pytest.mark.skipif(DOCKER is None, reason="docker is required")
@pytest.mark.integration
@pytest.mark.timeout(120)
def test_documented_valkey_commands_answer_on_production_valkey(production_valkey: str) -> None:
    old = _docker("exec", production_valkey, "valkey-cli", "ping").stdout
    assert REFUSED.search(old), f"the old unauthenticated form should be refused by production Valkey: {old!r}"
    seen = set()
    for name, number, command in DOCUMENTED:
        args = _cli_args(_authenticated_script(command))
        host = EXEC_VALKEY.sub(f"docker exec {production_valkey} ", command)
        result = subprocess.run(["/bin/sh", "-c", host], capture_output=True, text=True, timeout=60, check=False)
        output = result.stdout + result.stderr
        assert result.returncode == 0, f"{name}:{number}: {output}"
        assert not REFUSED.search(output), f"{name}:{number}: {output}"
        assert EXPECTED[args] in output, f"{name}:{number}: {output}"
        seen.add(args)
    assert seen == set(EXPECTED)
