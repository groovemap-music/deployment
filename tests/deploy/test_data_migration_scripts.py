from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = (
    "cleanup-implausible-years.sh",
    "compute-label-stats.sh",
    "migrate-master-year-to-int.sh",
)


@pytest.fixture
def fake_docker(tmp_path: Path) -> tuple[Path, Path]:
    binary = tmp_path / "docker"
    log = tmp_path / "docker.log"
    binary.write_text(
        "#!/usr/bin/env bash\n"
        'printf \'%s\\n\' "$*" >>"$DOCKER_LOG"\n'
        "if [[ \"${1:-}\" == inspect ]]; then printf 'true\\n'; else printf '%s\\n' \"${FAKE_DOCKER_RESULT:-0}\"; fi\n"
    )
    binary.chmod(0o755)
    return binary, log


@pytest.mark.parametrize("script_name", SCRIPTS)
def test_migrations_default_to_non_mutating_dry_run(
    script_name: str,
    fake_docker: tuple[Path, Path],
) -> None:
    binary, log = fake_docker
    env = os.environ | {
        "PATH": f"{binary.parent}:{os.environ['PATH']}",
        "DOCKER_LOG": str(log),
        "NEO4J_PASSWORD": "not-printed-test-value",
        "FAKE_DOCKER_RESULT": "1",
    }
    result = subprocess.run(
        ["/bin/bash", str(ROOT / "scripts" / script_name)],
        check=True,
        capture_output=True,
        env=env,
        text=True,
    )
    commands = log.read_text()
    assert "DRY RUN" in result.stdout
    assert "not-printed-test-value" not in commands
    assert " SET " not in commands
    assert "UPDATE " not in commands


@pytest.mark.parametrize("script_name", SCRIPTS)
def test_migrations_reject_unknown_arguments(script_name: str) -> None:
    result = subprocess.run(
        ["/bin/bash", str(ROOT / "scripts" / script_name), "--unexpected"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "usage:" in result.stderr


@pytest.mark.parametrize("script_name", SCRIPTS)
def test_migrations_support_password_files(script_name: str) -> None:
    source = (ROOT / "scripts" / script_name).read_text()
    assert "NEO4J_PASSWORD_FILE" in source
    assert "--apply" in source


# `docker exec ... sh -c` faked so the exec'd command really runs (psql calls just answer): only the variables named by `--env NAME`
# reach it (as Docker copies them from the client's environment), and a fake cypher-shell records
# its argv and NEO4J_PASSWORD.
CONTAINER_DOCKER = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >>"$DOCKER_LOG"
if [[ "${1:-}" == inspect ]]; then printf 'true\n'; exit 0; fi
if [[ "${1:-}" == exec && " $* " == *" sh -c "* ]]; then
  shift
  forwarded=()
  while [[ "${1:-}" == --env ]]; do forwarded+=("$2=${!2}"); shift 2; done
  shift
  exec env -i "PATH=$FAKE_BIN:/usr/bin:/bin" "CYPHER_LOG=$CYPHER_LOG" "FAKE_DOCKER_RESULT=$FAKE_DOCKER_RESULT" "${forwarded[@]}" "$@"
fi
printf '%s\n' "${FAKE_DOCKER_RESULT:-0}"
"""
FAKE_CYPHER_SHELL = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["CYPHER_LOG"], "a") as log:
    log.write(json.dumps({"argv": sys.argv, "password": os.environ.get("NEO4J_PASSWORD")}) + "\\n")
print("count")
print(os.environ.get("FAKE_DOCKER_RESULT", "0"))
"""


@pytest.mark.parametrize("from_file", [False, True])
@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("script_name", SCRIPTS)
def test_migrations_keep_the_password_off_every_command_line(script_name: str, apply: bool, from_file: bool, tmp_path: Path) -> None:
    """cypher-shell gets the password in NEO4J_PASSWORD: `ps` shows every user each argv, not environments."""
    secret = "cypherSecretValue0123456789abcdefABCDEF"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("docker", CONTAINER_DOCKER), ("cypher-shell", FAKE_CYPHER_SHELL)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    docker_log, cypher_log = tmp_path / "docker.log", tmp_path / "cypher.jsonl"
    env = os.environ | {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_BIN": str(bin_dir),
        "DOCKER_LOG": str(docker_log),
        "CYPHER_LOG": str(cypher_log),
        "FAKE_DOCKER_RESULT": "0",
    }
    env.pop("NEO4J_PASSWORD_FILE", None)
    if from_file:
        (tmp_path / "neo4j_password.txt").write_text(secret + "\n")
        env["NEO4J_PASSWORD_FILE"] = str(tmp_path / "neo4j_password.txt")
        env.pop("NEO4J_PASSWORD", None)
    else:
        env["NEO4J_PASSWORD"] = secret
    argv = ["/bin/bash", str(ROOT / "scripts" / script_name), *(["--apply"] if apply else [])]
    result = subprocess.run(argv, check=True, capture_output=True, env=env, text=True)

    calls = [json.loads(line) for line in cypher_log.read_text().splitlines()]
    assert calls, "cypher-shell was never run"
    for call in calls:
        assert not [arg for arg in call["argv"] if secret in arg], f"password on cypher-shell's command line: {call['argv']}"
        assert call["password"] == secret, "cypher-shell must read the password from NEO4J_PASSWORD"
    assert secret not in docker_log.read_text()
    assert secret not in result.stdout + result.stderr
