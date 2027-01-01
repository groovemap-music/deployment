"""The PostgreSQL rotation block in docs/maintenance.md#secrets, run as written against a throwaway server.

The guide used to say "replace the file and restart", which locks the stack out: PostgreSQL reads its password
file only when its volume is created. This test takes the documented block out of the guide, runs it against a
`postgres:19-alpine` container from an image that is already on the machine (it never pulls one), and proves the new
password works, the old one is refused and a recreate on the same volume still works. It also proves a failing
block leaves secrets/ as it was. The Compose project is its own and is removed with its volume on every exit.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest


if TYPE_CHECKING:
    from collections.abc import Iterator


REPO_ROOT = Path(__file__).resolve().parents[2]
# CI points this at the stack's reviewed PostgreSQL image (already pulled by the homelab smoke) and turns a missing image
# into a failure; locally the test uses an image that is already present and never pulls one.
IMAGE = os.environ.get("GROOVEMAP_TEST_POSTGRES_IMAGE", "postgres:19-alpine")
REQUIRED = bool(os.environ.get("GROOVEMAP_REQUIRE_CONTAINER_TESTS"))
OLD = "OldPasswordOldPasswordOldPassword00"
NEW = "NewPasswordNewPasswordNewPassword11"

COMPOSE = """\
services:
  postgres:
    image: {image}
    pull_policy: never
    environment:
      POSTGRES_USER_FILE: /run/secrets/postgres_username
      POSTGRES_PASSWORD_FILE: /run/secrets/postgres_password
      POSTGRES_DB: groovemap
    secrets: [postgres_username, postgres_password]
    volumes: ["pgdata:/var/lib/postgresql"]
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U groovemap -d groovemap"]
      interval: 2s
      timeout: 5s
      retries: 30
volumes:
  pgdata:
secrets:
  postgres_username:
    file: ./secrets/postgres_username.txt
  postgres_password:
    file: ./secrets/postgres_password.txt
"""


def _docker_has_image() -> bool:
    docker = shutil.which("docker")
    if docker is None:
        return False
    return subprocess.run([docker, "image", "inspect", IMAGE], capture_output=True, check=False).returncode == 0


def _postgres_block() -> str:
    text = (REPO_ROOT / "docs" / "maintenance.md").read_text()
    section = text[text.index("**PostgreSQL** (`postgres_password.txt`") :]
    match = re.search(r"```bash\n(bash -euo pipefail <<'SH'\n.*?\nSH)\n```", section, re.DOTALL)
    assert match, "the PostgreSQL block is missing from docs/maintenance.md#secrets"
    return match.group(1)


def _run(args: list[str], cwd: Path, env: dict[str, str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=cwd, env=env, input=stdin, capture_output=True, text=True, check=False, timeout=240)


@pytest.fixture
def stack() -> Iterator[tuple[Path, dict[str, str]]]:
    project = f"gm-rotate-{uuid.uuid4().hex[:8]}"
    # Inside the checkout, not the system temp folder: Docker Desktop shares the user's folders, not /var/folders.
    tmp_path = Path(tempfile.mkdtemp(prefix=".rotation-test-", dir=REPO_ROOT))

    env = {**os.environ, "COMPOSE_PROJECT_NAME": project, "COMPOSE_FILE": "docker-compose.yml"}
    env.pop("NEW", None)
    (tmp_path / "docker-compose.yml").write_text(COMPOSE.replace("{image}", IMAGE))
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "postgres_username.txt").write_text("groovemap")
    (secrets / "postgres_password.txt").write_text(OLD)
    try:
        up = _run(["docker", "compose", "up", "-d", "--wait"], tmp_path, env)
        assert up.returncode == 0, up.stdout + up.stderr
        yield tmp_path, env
    finally:
        _run(["docker", "compose", "down", "-v", "--remove-orphans", "-t", "2"], tmp_path, env)
        shutil.rmtree(tmp_path, ignore_errors=True)


def _can_login(root: Path, env: dict[str, str], password: str) -> bool:
    result = _run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "-e",
            "PW",
            "postgres",
            "sh",
            "-c",
            'PGPASSWORD="$PW" psql -h "$(hostname)" -U groovemap -d groovemap -tAc "SELECT 1"',
        ],
        root,
        {**env, "PW": password},
    )
    return result.returncode == 0 and result.stdout.strip() == "1"


@pytest.mark.skipif(not REQUIRED and not _docker_has_image(), reason=f"no local {IMAGE} image; this test never pulls one")
def test_the_documented_block_rotates_the_password_and_survives_a_recreate(stack: tuple[Path, dict[str, str]]) -> None:
    root, env = stack
    assert _can_login(root, env, OLD)

    result = _run(["bash", "-c", _postgres_block()], root, {**env, "NEW": NEW})

    assert result.returncode == 0, result.stdout + result.stderr
    assert (root / "secrets" / "postgres_password.txt").read_text() == NEW, result.stdout + result.stderr
    assert not (root / "secrets" / "postgres_password.txt.new").exists()
    assert _can_login(root, env, NEW)
    assert not _can_login(root, env, OLD)
    # The files on disk are what a recreate reads: a second recreate on the same volume still starts and accepts NEW.
    again = _run(["docker", "compose", "up", "-d", "--force-recreate", "--wait"], root, env)
    assert again.returncode == 0, again.stdout + again.stderr
    assert _can_login(root, env, NEW)


@pytest.mark.skipif(not REQUIRED and not _docker_has_image(), reason=f"no local {IMAGE} image; this test never pulls one")
@pytest.mark.parametrize("failure", ["empty", "short", "server_down"])
def test_a_failing_block_leaves_the_secret_file_and_the_server_as_they_were(stack: tuple[Path, dict[str, str]], failure: str) -> None:
    root, env = stack
    new = {"empty": "", "short": "abc", "server_down": NEW}[failure]
    if failure == "server_down":
        stopped = _run(["docker", "compose", "stop", "postgres", "-t", "2"], root, env)
        assert stopped.returncode == 0, stopped.stderr

    result = _run(["bash", "-c", _postgres_block()], root, {**env, "NEW": new})

    assert result.returncode != 0
    assert (root / "secrets" / "postgres_password.txt").read_text() == OLD
    assert not (root / "secrets" / "postgres_password.txt.new").exists()
    if failure != "server_down":
        assert _can_login(root, env, OLD)
