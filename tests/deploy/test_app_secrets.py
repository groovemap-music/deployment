"""The base stack gets its own API signing secret and encryption key, never a published one.

Every write goes to a pytest tmp_path, never the repository's own .env.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest


ROOT = Path(__file__).resolve().parents[2]
PUBLISHED = "dev-secret-change-in-production-use-a-256-bit-random-key"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("deploy_helpers", ROOT / "scripts" / "deploy_helpers.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


helpers = _load()
GOOD_KEY = base64.urlsafe_b64encode(bytes(range(32))).decode()
GOOD_JWT = "a1" * 32


def _values(env: Path) -> dict[str, str]:
    parsed: dict[str, str] = helpers.parse_env(env.read_text())
    return parsed


def test_a_new_env_gets_both_values_with_mode_0600(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    plan = helpers.ensure_app_secrets(env, {})
    values = _values(env)
    assert plan.generate == ("JWT_SECRET_KEY", "ENCRYPTION_MASTER_KEY")
    assert len(values["JWT_SECRET_KEY"]) == 64
    assert helpers.encryption_key_valid(values["ENCRYPTION_MASTER_KEY"])
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_keeps_every_other_line_and_the_mode_and_a_second_run_changes_nothing(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("# mine\nAPI_HOST_PORT=9004\nJWT_SECRET_KEY=\n\n# tail\n")
    env.chmod(0o640)
    helpers.ensure_app_secrets(env, {})
    lines = env.read_text().splitlines()
    assert lines[0] == "# mine" and lines[1] == "API_HOST_PORT=9004" and "# tail" in lines
    assert stat.S_IMODE(env.stat().st_mode) == 0o640
    first = env.read_text()
    plan = helpers.ensure_app_secrets(env, {})
    assert plan.generate == () and env.read_text() == first


def test_a_usable_value_is_never_replaced(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(f"JWT_SECRET_KEY={GOOD_JWT}\nENCRYPTION_MASTER_KEY={GOOD_KEY}\n")
    helpers.ensure_app_secrets(env, {})
    assert env.read_text() == f"JWT_SECRET_KEY={GOOD_JWT}\nENCRYPTION_MASTER_KEY={GOOD_KEY}\n"


def test_a_value_exported_in_the_shell_counts(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    plan = helpers.ensure_app_secrets(env, {"JWT_SECRET_KEY": GOOD_JWT, "ENCRYPTION_MASTER_KEY": GOOD_KEY})
    assert plan.generate == () and not env.exists()


def test_the_published_signing_secret_is_replaced_and_reported(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(f"JWT_SECRET_KEY={PUBLISHED}\nENCRYPTION_MASTER_KEY={GOOD_KEY}\n")
    plan = helpers.ensure_app_secrets(env, {})
    assert plan.replaced_published and plan.generate == ("JWT_SECRET_KEY",)
    values = _values(env)
    assert values["JWT_SECRET_KEY"] != PUBLISHED and len(values["JWT_SECRET_KEY"]) == 64
    assert values["ENCRYPTION_MASTER_KEY"] == GOOD_KEY


@pytest.mark.parametrize(
    ("text", "name"),
    [("JWT_SECRET_KEY=tooshort\n", "JWT_SECRET_KEY"), ("ENCRYPTION_MASTER_KEY=not-a-key\n", "ENCRYPTION_MASTER_KEY")],
)
def test_a_bad_value_stops_and_changes_nothing(tmp_path: Path, text: str, name: str) -> None:
    env = tmp_path / ".env"
    env.write_text(text)
    plan = helpers.ensure_app_secrets(env, {})
    assert len(plan.problems) == 1 and name in plan.problems[0]
    assert env.read_text() == text


def test_the_command_never_prints_a_value_and_exits_3_on_a_bad_one(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = tmp_path / ".env"
    assert helpers.app_secrets_command(env, {}) == 0
    shown = capsys.readouterr()
    for value in _values(env).values():
        assert value not in shown.out + shown.err
    assert "back it up" in shown.out
    env.write_text("ENCRYPTION_MASTER_KEY=bad-value-xyz\n")
    assert helpers.app_secrets_command(env, {}) == 3
    shown = capsys.readouterr()
    assert "ENCRYPTION_MASTER_KEY" in shown.err and "bad-value-xyz" not in shown.err + shown.out


def test_the_command_says_everyone_is_signed_out_when_it_replaces_the_published_secret(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = tmp_path / ".env"
    env.write_text(f"JWT_SECRET_KEY={PUBLISHED}\nENCRYPTION_MASTER_KEY={GOOD_KEY}\n")
    assert helpers.app_secrets_command(env, {}) == 0
    assert "signed out" in capsys.readouterr().out


def _render(files: list[str]) -> dict[str, Any]:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("no docker binary to render the Compose files")
    command = [docker, "compose", "--profile", "*", "--env-file", "config/validation.env"]
    for name in files:
        command += ["-f", name]
    env = {"PATH": str(Path(docker).parent), "HOME": str(Path.home())}
    done = subprocess.run([*command, "config", "--format", "json"], cwd=ROOT, capture_output=True, text=True, check=False, timeout=60, env=env)
    assert done.returncode == 0, done.stderr
    rendered: dict[str, Any] = json.loads(done.stdout)
    return rendered


def test_the_base_stack_ships_no_signing_secret_and_passes_both_from_env() -> None:
    text = (ROOT / "docker-compose.yml").read_text()
    assert PUBLISHED not in text
    environment = _render(["docker-compose.yml"])["services"]["api"]["environment"]
    assert environment.get("JWT_SECRET_KEY") is None and "JWT_SECRET_KEY" in environment
    assert environment.get("ENCRYPTION_MASTER_KEY") is None and "ENCRYPTION_MASTER_KEY" in environment


def test_the_base_stack_hands_both_values_from_the_env_file_to_the_api_alone(tmp_path: Path) -> None:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("no docker binary to render the Compose files")
    env = tmp_path / "stack.env"
    env.write_text((ROOT / "config" / "validation.env").read_text() + f"JWT_SECRET_KEY={GOOD_JWT}\nENCRYPTION_MASTER_KEY={GOOD_KEY}\n")
    done = subprocess.run(
        [docker, "compose", "--profile", "*", "--env-file", str(env), "-f", "docker-compose.yml", "config", "--format", "json"],
        cwd=ROOT, capture_output=True, text=True, check=False, timeout=60, env={"PATH": str(Path(docker).parent), "HOME": str(Path.home())},
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    services = json.loads(done.stdout)["services"]
    holders = {name for name, s in services.items() if {"JWT_SECRET_KEY", "ENCRYPTION_MASTER_KEY"} & set(s.get("environment") or {})}
    assert holders == {"api"}
    assert services["api"]["environment"]["JWT_SECRET_KEY"] == GOOD_JWT


def test_production_takes_both_only_from_secret_files() -> None:
    environment = _render(["docker-compose.yml", "docker-compose.prod.yml"])["services"]["api"]["environment"]
    assert "JWT_SECRET_KEY" not in environment and "ENCRYPTION_MASTER_KEY" not in environment
    assert environment["JWT_SECRET_KEY_FILE"] == "/run/secrets/jwt_secret_key"
    assert environment["ENCRYPTION_MASTER_KEY_FILE"] == "/run/secrets/encryption_master_key"


def _template(tmp_path: Path, text: str = "ENCRYPTION_MASTER_KEY=made-up-placeholder-zz\nJWT_SECRET_KEY=\n") -> Path:
    template = tmp_path / "template.env"
    template.write_text(text)
    return template


def test_a_value_equal_to_the_templates_own_is_an_unedited_placeholder(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = tmp_path / ".env"
    env.write_text("ENCRYPTION_MASTER_KEY=made-up-placeholder-zz\nOTHER=1\n")
    assert helpers.app_secrets_command(env, {}, _template(tmp_path)) == 0
    shown = capsys.readouterr()
    assert "made-up-placeholder-zz" not in shown.out + shown.err
    assert "ENCRYPTION_MASTER_KEY held a placeholder" in shown.out
    values = _values(env)
    assert helpers.encryption_key_valid(values["ENCRYPTION_MASTER_KEY"]) and values["OTHER"] == "1"


def test_a_different_invalid_value_still_stops_when_a_template_is_present(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("ENCRYPTION_MASTER_KEY=something-else\n")
    plan = helpers.ensure_app_secrets(env, {}, _template(tmp_path))
    assert len(plan.problems) == 1 and "ENCRYPTION_MASTER_KEY" in plan.problems[0]
    assert env.read_text() == "ENCRYPTION_MASTER_KEY=something-else\n"


def test_an_empty_template_value_matches_nothing_and_a_missing_template_skips_the_rule(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("JWT_SECRET_KEY=shortvalue\n")
    assert helpers.ensure_app_secrets(env, {}, _template(tmp_path)).problems
    env.write_text("ENCRYPTION_MASTER_KEY=made-up-placeholder-zz\n")
    assert helpers.ensure_app_secrets(env, {}, tmp_path / "absent.env").problems


@pytest.mark.parametrize("literal", ["your-master-key-here", "your-base64-master-key-here"])
def test_the_documented_literals_count_as_unset(tmp_path: Path, literal: str) -> None:
    env = tmp_path / ".env"
    env.write_text(f"ENCRYPTION_MASTER_KEY={literal}\n")
    plan = helpers.ensure_app_secrets(env, {}, tmp_path / "absent.env")
    assert not plan.problems and "ENCRYPTION_MASTER_KEY" in plan.generate


def test_a_bad_value_exported_in_the_shell_stops_and_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = tmp_path / ".env"
    env.write_text("OTHER=1\n")
    for exported in (PUBLISHED, "", "short"):
        assert helpers.app_secrets_command(env, {"JWT_SECRET_KEY": exported}, tmp_path / "absent.env") == 3
        shown = capsys.readouterr()
        assert "JWT_SECRET_KEY is exported in your shell" in shown.err and "unset it" in shown.err
        assert PUBLISHED not in shown.out + shown.err
        assert env.read_text() == "OTHER=1\n"
    assert helpers.app_secrets_command(env, {"ENCRYPTION_MASTER_KEY": "nope"}, tmp_path / "absent.env") == 3
    assert "ENCRYPTION_MASTER_KEY is exported" in capsys.readouterr().err


def test_every_live_assignment_of_a_duplicated_key_is_rewritten(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(f"JWT_SECRET_KEY={PUBLISHED}\nOTHER=1\nJWT_SECRET_KEY={PUBLISHED}\n# JWT_SECRET_KEY=keep\n")
    helpers.ensure_app_secrets(env, {}, tmp_path / "absent.env")
    lines = env.read_text().splitlines()
    assert lines[0] == lines[2] and lines[0] != f"JWT_SECRET_KEY={PUBLISHED}" and lines[1] == "OTHER=1" and "# JWT_SECRET_KEY=keep" in lines
    assert PUBLISHED not in env.read_text()


def test_set_env_values_rewrites_duplicates_for_every_caller() -> None:
    text = "A=1\nB=2\nA=3\n"
    assert helpers.set_env_values(text, {"A": "9"}, "# c") == "A=9\nB=2\nA=9\n"
    assert helpers.set_env_values(text, {"C": "9"}, "# c") == "A=1\nB=2\nA=3\n\n# c\nC=9\n"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('"abc" # note', "abc"),
        ("'abc'   # note", "abc"),
        ('"a # b"', "a # b"),
        ("abc # note", "abc"),
        ('"abc', '"abc'),
        ("", ""),
    ],
)
def test_values_are_read_the_way_compose_reads_them(raw: str, expected: str) -> None:
    assert helpers.parse_env(f"K={raw}\n")["K"] == expected


def test_a_quoted_published_secret_with_a_comment_is_still_published(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(f'JWT_SECRET_KEY="{PUBLISHED}" # my secret\nENCRYPTION_MASTER_KEY="{GOOD_KEY}"  # keep\n')
    plan = helpers.ensure_app_secrets(env, {}, tmp_path / "absent.env")
    assert plan.generate == ("JWT_SECRET_KEY",) and plan.replaced_published
    assert PUBLISHED not in env.read_text() and f'ENCRYPTION_MASTER_KEY="{GOOD_KEY}"  # keep' in env.read_text()


class _FakeCompose:
    """Stands in for Docker: returns the api environment a render would hold."""

    def __init__(self, environment: dict[str, str | None]) -> None:
        self.environment = environment

    def run(self, *args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
        del timeout
        rendered = json.dumps({"services": {"api": {"environment": self.environment}}})
        return subprocess.CompletedProcess(args, 0, rendered, "")


def test_the_final_check_judges_what_compose_renders_not_what_was_written(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = tmp_path / ".env"
    template = tmp_path / "absent.env"
    good: Any = _FakeCompose({"JWT_SECRET_KEY": GOOD_JWT, "ENCRYPTION_MASTER_KEY": GOOD_KEY})
    assert helpers.app_secrets_command(env, {}, template, good) == 0
    assert "Compose renders a usable" in capsys.readouterr().out
    stale: Any = _FakeCompose({"JWT_SECRET_KEY": PUBLISHED, "ENCRYPTION_MASTER_KEY": GOOD_KEY})
    assert helpers.app_secrets_command(env, {}, template, stale) == 3
    shown = capsys.readouterr()
    assert "JWT_SECRET_KEY: Compose would give" in shown.err and PUBLISHED not in shown.out + shown.err
    production: Any = _FakeCompose({"JWT_SECRET_KEY_FILE": "/run/secrets/jwt_secret_key"})
    assert helpers.app_secrets_command(env, {}, template, production) == 0
