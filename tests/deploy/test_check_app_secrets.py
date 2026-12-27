"""scripts/check_app_secrets.py: would catalog-api v0.22.0 start with these secrets, judged without printing them."""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("check_app_secrets", ROOT / "scripts" / "check_app_secrets.py")
assert spec is not None and spec.loader is not None
checker = importlib.util.module_from_spec(spec)
sys.modules["check_app_secrets"] = checker
spec.loader.exec_module(checker)

GOOD_JWT = "a1" * 32
GOOD_KEY = base64.urlsafe_b64encode(bytes(range(32))).decode()


def render(jwt: str, key: str) -> dict:
    return {"services": {"api": {"environment": {"JWT_SECRET_KEY": jwt, "ENCRYPTION_MASTER_KEY": key}}}}


def test_a_generated_pair_is_usable() -> None:
    assert checker.rendered_problems(render(GOOD_JWT, GOOD_KEY)) == []


@pytest.mark.parametrize(
    "jwt", ["", "tooSmall", "x" * 31, "replace-with-at-least-32-random-bytes", "dev-secret-change-in-production-use-a-256-bit-random-key"]
)
def test_a_bad_signing_secret_is_named_and_never_printed(jwt: str) -> None:
    problems = checker.rendered_problems(render(jwt, GOOD_KEY))
    assert len(problems) == 1 and problems[0].startswith("JWT_SECRET_KEY")
    assert not jwt or jwt not in problems[0]


@pytest.mark.parametrize(
    "key", ["", "your-master-key-here", base64.urlsafe_b64encode(b"x" * 31).decode(), base64.urlsafe_b64encode(b"x" * 33).decode(), "!" * 44]
)
def test_a_bad_encryption_key_is_named_and_never_printed(key: str) -> None:
    problems = checker.rendered_problems(render(GOOD_JWT, key))
    assert len(problems) == 1 and problems[0].startswith("ENCRYPTION_MASTER_KEY")
    assert not key or key not in problems[0]


def test_a_render_that_reads_files_is_sent_to_the_files_check() -> None:
    rendered = {"services": {"api": {"environment": {"JWT_SECRET_KEY_FILE": "/run/secrets/jwt_secret_key"}}}}
    assert "files" in checker.rendered_problems(rendered)[0]


def test_production_secret_files_are_judged_with_their_trailing_newline_ignored(tmp_path: Path) -> None:
    (tmp_path / checker.JWT_FILE).write_text(GOOD_JWT + "\n")
    (tmp_path / checker.KEY_FILE).write_text(GOOD_KEY)
    assert checker.file_problems(tmp_path) == []
    (tmp_path / checker.JWT_FILE).write_text("tooSmall")
    assert checker.file_problems(tmp_path)[0].startswith("JWT_SECRET_KEY")
    (tmp_path / checker.KEY_FILE).unlink()
    assert "encryption_master_key.txt cannot be read" in checker.file_problems(tmp_path)[0]


def test_the_command_exits_3_on_a_problem_and_prints_no_value(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(render("tooSmall", GOOD_KEY))))
    assert checker.main(["rendered"]) == 3
    captured = capsys.readouterr()
    assert "tooSmall" not in captured.out + captured.err and GOOD_KEY not in captured.out + captured.err
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(render(GOOD_JWT, GOOD_KEY))))
    assert checker.main(["rendered"]) == 0
    monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
    assert checker.main(["rendered"]) == 2


def test_the_published_secrets_example_files_are_refused(tmp_path: Path) -> None:
    """The copy of secrets.example/ that was never edited holds public placeholders, whatever their length."""
    for name in (checker.JWT_FILE, checker.KEY_FILE):
        (tmp_path / name).write_text((ROOT / "secrets.example" / name).read_text())
    problems = checker.file_problems(tmp_path)
    assert [p.split(" ")[0] for p in problems] == ["JWT_SECRET_KEY", "ENCRYPTION_MASTER_KEY"]


def _stub_docker(tmp_path: Path, jwt: str) -> dict[str, str]:
    render = json.dumps({"services": {"api": {"environment": {"JWT_SECRET_KEY": jwt, "ENCRYPTION_MASTER_KEY": GOOD_KEY}}}})
    docker = tmp_path / "docker"
    docker.write_text(
        f'#!/usr/bin/env bash\nprintf \'%s\\n\' "$*" >>"$DOCKER_LOG"\ncase " $* " in *" config "*) printf \'%s\' \'{render}\'; exit 0;; esac\nexit 1\n'
    )
    docker.chmod(0o755)
    env_file = tmp_path / "smoke.env"
    env_file.write_text("CATALOG_API_IMAGE=ghcr.io/groovemap-music/catalog-api@sha256:" + "a" * 64 + "\n")
    return {"PATH": f"{tmp_path}:{os.environ['PATH']}", "DOCKER_LOG": str(tmp_path / "docker.log"), "ENV_FILE": str(env_file)}


@pytest.mark.parametrize(("script", "variable"), [("smoke-erasure.sh", "SMOKE_ERASURE_ENV_FILE"), ("smoke-media.sh", "SMOKE_MEDIA_ENV_FILE")])
def test_the_smoke_runs_that_start_the_api_stop_before_up_on_a_weak_signing_secret(tmp_path: Path, script: str, variable: str) -> None:
    stub = _stub_docker(tmp_path, "tooSmall")
    result = subprocess.run(
        ["/bin/bash", str(ROOT / "scripts" / script)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=os.environ | {"PATH": stub["PATH"], "DOCKER_LOG": stub["DOCKER_LOG"], variable: stub["ENV_FILE"]},
    )
    assert result.returncode != 0
    assert "JWT_SECRET_KEY" in result.stderr and "tooSmall" not in result.stderr
    log = Path(stub["DOCKER_LOG"]).read_text()
    assert " up " not in f" {log} " and "up -d" not in log
