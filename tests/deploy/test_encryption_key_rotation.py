"""scripts/migrate-encryption-key.sh against a throwaway PostgreSQL, with catalog-api's own key derivation.

The script runs a Python program inside the API container. Here a `docker` shim on PATH answers
`docker exec -i <container> python3 -c <program>` by running that program with a local interpreter against a
throwaway PostgreSQL container (`postgres:19-alpine` locally, an image already on the machine: this test never pulls one). The shim also
records every argument it was given, which proves no key reaches a process list.

The interpreter needs psycopg and cryptography, as the API image has. Set GROOVEMAP_ROTATION_TEST_PYTHON to one that
does (for example a catalog-api virtualenv); without one these tests skip.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

import pytest


if TYPE_CHECKING:
    from collections.abc import Iterator


REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "migrate-encryption-key.sh"
DOCKER = shutil.which("docker") or "docker"
BASH = shutil.which("bash") or "bash"
# CI points this at the stack's reviewed PostgreSQL image and sets the switch that turns a missing image (or Python) into a
# failure; locally a missing image skips and nothing is ever pulled.
IMAGE = os.environ.get("GROOVEMAP_TEST_POSTGRES_IMAGE", "postgres:19-alpine")
REQUIRED = bool(os.environ.get("GROOVEMAP_REQUIRE_CONTAINER_TESTS"))
PG_PASSWORD = "throwaway-pg-password"


def _python_with_modules() -> str | None:
    for candidate in (os.environ.get("GROOVEMAP_ROTATION_TEST_PYTHON"), sys.executable, shutil.which("python3")):
        if candidate and subprocess.run([candidate, "-c", "import psycopg, cryptography"], capture_output=True, check=False).returncode == 0:
            return candidate
    return None


def _docker_has_image() -> bool:
    docker = shutil.which("docker")
    return docker is not None and subprocess.run([docker, "image", "inspect", IMAGE], capture_output=True, check=False).returncode == 0


PYTHON = _python_with_modules()
# The Python with psycopg and cryptography is a dev dependency (pyproject.toml), so in CI its absence is a failure, not a skip.
# The image is treated as in the other container tests here: used when it is already on the machine, never pulled.
pytestmark = pytest.mark.skipif(not REQUIRED and not _docker_has_image(), reason=f"no local {IMAGE} image; this test never pulls one")

DDL = """
CREATE TABLE users (id UUID PRIMARY KEY DEFAULT gen_random_uuid(), email VARCHAR(255) UNIQUE NOT NULL, totp_secret VARCHAR,
  totp_enabled BOOLEAN NOT NULL DEFAULT FALSE, totp_recovery_codes JSONB, totp_failed_attempts INTEGER NOT NULL DEFAULT 0,
  totp_locked_until TIMESTAMPTZ, updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW());
CREATE TABLE oauth_tokens (id UUID PRIMARY KEY DEFAULT gen_random_uuid(), user_id UUID NOT NULL REFERENCES users(id),
  provider VARCHAR(50) NOT NULL DEFAULT 'discogs', access_token TEXT NOT NULL, access_secret TEXT NOT NULL, UNIQUE(user_id, provider));
CREATE TABLE app_config (key VARCHAR(255) PRIMARY KEY, value TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW());
"""

# Mirrors api.auth: HKDF-SHA256 of the master key, info 'oauth-tokens' / 'totp-secrets', used as a Fernet key.
HELPERS = """
import base64, json, os, sys
import psycopg
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

def fernet(master, info):
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(base64.urlsafe_b64decode(master))
    return Fernet(base64.urlsafe_b64encode(key))

def conn():
    return psycopg.connect(host="127.0.0.1", port=os.environ["POSTGRES_PORT"], dbname="groovemap", user="groovemap", password=os.environ["POSTGRES_PASSWORD"], autocommit=True)
"""


def _master() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


class Stack(NamedTuple):
    root: Path
    env: dict[str, str]
    old: str
    log: Path


def _py(env: dict[str, str], code: str, *args: str) -> subprocess.CompletedProcess[str]:
    assert PYTHON
    return subprocess.run([PYTHON, "-c", HELPERS + code, *args], env=env, capture_output=True, text=True, check=False, timeout=120)


def seed(stack: Stack, *, bad_user: bool = False, master: str | None = None) -> None:
    """Two users with two-factor, one linked Discogs token each, the app's consumer key and secret, one value in clear."""
    code = """
master = sys.argv[1]
oauth, totp = fernet(master, b"oauth-tokens"), fernet(master, b"totp-secrets")
with conn() as c:
    for n in (1, 2):
        uid = c.execute("INSERT INTO users (email, totp_secret, totp_enabled, totp_recovery_codes) VALUES (%s, %s, TRUE, '[\\"h\\"]') RETURNING id",
            (f"user{n}@example.test", totp.encrypt(f"TOTPSECRET{n}".encode()).decode())).fetchone()[0]
        c.execute("INSERT INTO oauth_tokens (user_id, access_token, access_secret) VALUES (%s, %s, %s)",
            (uid, oauth.encrypt(f"token{n}".encode()).decode(), oauth.encrypt(f"secret{n}".encode()).decode()))
    c.execute("INSERT INTO app_config (key, value) VALUES ('discogs_consumer_key', %s), ('discogs_consumer_secret', %s), ('discogs_consumer_clear', 'x')",
        (oauth.encrypt(b"consumerkey").decode(), oauth.encrypt(b"consumersecret").decode()))
"""
    assert _py(stack.env, code, master or stack.old).returncode == 0
    if bad_user:
        # user2's two-factor secret was written under some other key, as after an unsupported key change.
        bad = """
other = fernet(sys.argv[1], b"totp-secrets")
with conn() as c:
    c.execute("UPDATE users SET totp_secret = %s WHERE email = 'user2@example.test'", (other.encrypt(b"LOST").decode(),))
"""
        assert _py(stack.env, bad, _master()).returncode == 0


def dump(stack: Stack) -> str:
    code = """
with conn() as c:
    rows = [c.execute(q).fetchall() for q in (
        "SELECT email, totp_secret, totp_enabled, totp_recovery_codes FROM users ORDER BY email",
        "SELECT access_token, access_secret FROM oauth_tokens ORDER BY access_token",
        "SELECT key, value FROM app_config ORDER BY key")]
print(json.dumps(rows, default=str))
"""
    result = _py(stack.env, code)
    assert result.returncode == 0, result.stderr
    return result.stdout


def read_plain(stack: Stack, master: str) -> dict[str, list[str]]:
    code = """
oauth, totp = fernet(sys.argv[1], b"oauth-tokens"), fernet(sys.argv[1], b"totp-secrets")
out = {}
with conn() as c:
    out["totp"] = sorted(totp.decrypt(r[0].encode()).decode() for r in c.execute("SELECT totp_secret FROM users WHERE totp_secret IS NOT NULL"))
    out["oauth"] = sorted(oauth.decrypt(x.encode()).decode() for r in c.execute("SELECT access_token, access_secret FROM oauth_tokens") for x in r)
    out["app"] = sorted(oauth.decrypt(r[0].encode()).decode() for r in c.execute("SELECT value FROM app_config WHERE key LIKE 'discogs_consumer_%key' OR key = 'discogs_consumer_secret'"))
print(json.dumps(out))
"""
    result = _py(stack.env, code, master)
    assert result.returncode == 0, result.stderr
    plain: dict[str, list[str]] = json.loads(result.stdout)
    return plain


def run(stack: Stack, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([BASH, str(SCRIPT), *args], cwd=stack.root, env=stack.env, capture_output=True, text=True, check=False, timeout=240)


@pytest.fixture
def stack() -> Iterator[Stack]:
    name = f"gm-keyrot-{uuid.uuid4().hex[:8]}"
    root = Path(tempfile.mkdtemp(prefix="keyrot-"))
    bindir = root / "bin"
    bindir.mkdir()
    log = root / "docker-args.log"
    if PYTHON is None:
        message = "no Python with psycopg and cryptography (they are dev dependencies: run `uv sync`)"
        if REQUIRED or os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(message)
    run_pg = subprocess.run(
        [DOCKER, "run", "-d", "--pull", "never", "--name", name, "-p", "127.0.0.1::5432", "-e", "POSTGRES_USER=groovemap", "-e", f"POSTGRES_PASSWORD={PG_PASSWORD}",
         "-e", "POSTGRES_DB=groovemap", "--label", "gm.test=keyrot", IMAGE],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    try:
        assert run_pg.returncode == 0, run_pg.stderr
        port = ""
        for _ in range(60):
            out = subprocess.run([DOCKER, "port", name, "5432/tcp"], capture_output=True, text=True, check=False).stdout.strip()
            ready = subprocess.run(
                [DOCKER, "exec", name, "pg_isready", "-h", "127.0.0.1", "-U", "groovemap", "-d", "groovemap"], capture_output=True, check=False
            )
            if out and ready.returncode == 0:
                port = out.splitlines()[0].rsplit(":", 1)[1]
                break
            time.sleep(1)
        assert port, "postgres did not start"
        # The shim: `docker exec -i <container> python3 -c <program>` runs the program here, against the throwaway server.
        (bindir / "docker").write_text(
            '#!/usr/bin/env bash\nprintf \'%s\\n\' "$@" >>"$DOCKER_ARGS_LOG"\n'
            'if [ "$1" = compose ]; then\n'
            '  case "$2" in\n'
            "    ps) echo groovemap-api; exit 0 ;;\n"
            '    up) touch "$DOCKER_ARGS_LOG.up-called"; cp .env "$DOCKER_ARGS_LOG.env-at-up" 2>/dev/null; cp secrets/encryption_master_key.txt "$DOCKER_ARGS_LOG.file-at-up" 2>/dev/null; exit 0 ;;\n'
            "  esac\n"
            "fi\n"
            '[ "$1" = exec ] && [ "$2" = -i ] && [ "$4" = python3 ] && [ "$5" = -c ] || { echo "unexpected docker call" >&2; exit 125; }\n'
            '[ -z "$SHIM_LOSE_BEFORE" ] || { echo "unexpected EOF" >&2; exit 1; }\n'
            '[ -n "$SHIM_LOSE_CONNECTION" ] || exec "$REAL_PYTHON" -c "$6"\n'
            '"$REAL_PYTHON" -c "$6" >/dev/null 2>&1; echo "unexpected EOF" >&2; exit 1\n'
        )
        (bindir / "docker").chmod(0o755)
        env = {
            **os.environ,
            "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
            "DOCKER_ARGS_LOG": str(log),
            "REAL_PYTHON": PYTHON,
            "POSTGRES_HOST": "127.0.0.1",
            "POSTGRES_PORT": port,
            "POSTGRES_USERNAME": "groovemap",
            "POSTGRES_PASSWORD": PG_PASSWORD,
        }
        env.pop("POSTGRES_PASSWORD_FILE", None)
        env.pop("POSTGRES_USERNAME_FILE", None)
        st = Stack(root, env, _master(), log)
        setup = subprocess.run(
            [DOCKER, "exec", "-i", name, "psql", "-q", "-U", "groovemap", "-d", "groovemap", "-v", "ON_ERROR_STOP=1"],
            input=DDL,
            capture_output=True,
            text=True,
            check=False,
        )
        assert setup.returncode == 0, setup.stderr
        (root / "secrets").mkdir()
        (root / "secrets" / "old.txt").write_text(st.old)
        (root / "secrets" / "old.txt").chmod(0o600)
        (root / "secrets" / "encryption_master_key.txt").write_text(st.old)
        yield st
    finally:
        subprocess.run([DOCKER, "rm", "-f", "-v", name], capture_output=True, check=False)
        shutil.rmtree(root, ignore_errors=True)


def key_args(*extra: str) -> list[str]:
    return ["--old-master-key", "secrets/old.txt", "--new-key-file", "secrets/encryption_master_key.txt", *extra, "groovemap-api"]


def test_rotation_reencrypts_tokens_app_keys_and_two_factor_secrets_and_saves_the_new_key(stack: Stack) -> None:
    seed(stack)
    before = read_plain(stack, stack.old)
    result = run(stack, *key_args())

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Re-encrypted: 2 OAuth token row(s), 2 Discogs app key(s), 2 two-factor secret(s)" in result.stdout
    new = (stack.root / "secrets" / "encryption_master_key.txt").read_text()
    assert new != stack.old
    assert read_plain(stack, new) == before
    assert (stack.root / "secrets" / "encryption_master_key.txt.previous").read_text() == stack.old
    assert not (stack.root / "secrets" / "encryption_master_key.txt.new").exists()
    assert oct((stack.root / "secrets" / "encryption_master_key.txt").stat().st_mode & 0o777) == "0o600"
    assert read_plain(stack, new)["totp"] == ["TOTPSECRET1", "TOTPSECRET2"]
    assert (
        _py(
            stack.env,
            "read = fernet(sys.argv[1], b'oauth-tokens')\nwith conn() as c:\n    read.decrypt(c.execute('SELECT access_token FROM oauth_tokens').fetchone()[0].encode())",
            stack.old,
        ).returncode
        != 0
    )


def test_no_key_reaches_a_command_line(stack: Stack) -> None:
    seed(stack)
    result = run(stack, *key_args())
    assert result.returncode == 0, result.stdout + result.stderr
    new = (stack.root / "secrets" / "encryption_master_key.txt").read_text()
    recorded = stack.log.read_text()
    assert stack.old not in recorded
    assert new not in recorded
    assert "-c" in recorded  # the shim saw the program, and nothing else carried a secret


def test_a_key_that_is_not_the_one_the_values_were_written_with_changes_nothing(stack: Stack) -> None:
    seed(stack)
    wrong = stack.root / "secrets" / "wrong.txt"
    wrong.write_text(_master())
    snapshot = dump(stack)

    result = run(stack, "--old-master-key", "secrets/wrong.txt", "--new-key-file", "secrets/encryption_master_key.txt", "groovemap-api")

    assert result.returncode == 2, result.stdout + result.stderr
    assert "cannot read" in result.stderr
    assert dump(stack) == snapshot
    assert (stack.root / "secrets" / "encryption_master_key.txt").read_text() == stack.old
    assert not (stack.root / "secrets" / "encryption_master_key.txt.new").exists()
    assert "Done." not in result.stdout


def test_a_master_key_given_as_the_legacy_single_key_changes_nothing(stack: Stack) -> None:
    """The mistake the old script let through: a master key as --old-key reads no token, yet it reported success."""
    seed(stack)
    snapshot = dump(stack)
    result = run(stack, "--old-key", "secrets/old.txt", "--new-key-file", "secrets/encryption_master_key.txt", "groovemap-api")
    assert result.returncode == 2, result.stdout + result.stderr
    assert dump(stack) == snapshot
    assert (stack.root / "secrets" / "encryption_master_key.txt").read_text() == stack.old


def test_a_value_that_is_not_a_key_at_all_is_refused_before_the_database(stack: Stack) -> None:
    seed(stack)
    snapshot = dump(stack)
    (stack.root / "secrets" / "junk.txt").write_text("@@@@")
    result = run(stack, "--old-master-key", "secrets/junk.txt", "--new-key-file", "secrets/encryption_master_key.txt", "groovemap-api")
    assert result.returncode == 2, result.stdout + result.stderr
    assert "32 bytes" in result.stderr
    assert dump(stack) == snapshot
    assert (stack.root / "secrets" / "encryption_master_key.txt").read_text() == stack.old


def test_the_old_placeholder_key_is_read_the_way_v0_21_0_read_it_and_replaced(stack: Stack) -> None:
    """catalog-api v0.21.0 derived from urlsafe_b64decode(key) with no length check; `your-master-key-here` is 15 bytes."""
    placeholder = "your-master-key-here"
    seed(stack, master=placeholder)
    (stack.root / "secrets" / "encryption_master_key.txt").write_text(placeholder)
    (stack.root / "secrets" / "old.txt").write_text(placeholder)
    result = run(stack, *key_args())
    assert result.returncode == 0, result.stdout + result.stderr
    assert "not 32 bytes" in result.stderr
    new = (stack.root / "secrets" / "encryption_master_key.txt").read_text()
    assert len(base64.urlsafe_b64decode(new)) == 32
    assert read_plain(stack, new)["totp"] == ["TOTPSECRET1", "TOTPSECRET2"]


def test_the_new_key_is_kept_when_docker_fails_after_the_program_committed(stack: Stack) -> None:
    """docker exits 1 when it loses the daemon, which can be after the commit: that is not 'the database is unchanged'."""
    seed(stack)
    lost = Stack(stack.root, {**stack.env, "SHIM_LOSE_CONNECTION": "1"}, stack.old, stack.log)
    result = run(lost, *key_args())
    assert result.returncode == 3, result.stdout + result.stderr
    assert "outcome is unknown" in result.stderr
    assert "left as it was" not in result.stderr
    kept = (stack.root / "secrets" / "encryption_master_key.txt.new").read_text()
    assert (stack.root / "secrets" / "encryption_master_key.txt").read_text() == stack.old
    assert read_plain(stack, kept)["totp"] == ["TOTPSECRET1", "TOTPSECRET2"]  # the kept file reads the committed data
    # The advice the script prints works: a dry run with the kept file as the old key reads everything (it was committed).
    assert "--dry-run" in result.stderr
    assert "WAS committed" in result.stderr
    follow = run(
        stack,
        "--old-master-key",
        "secrets/encryption_master_key.txt.new",
        "--new-key-file",
        "secrets/encryption_master_key.txt",
        "--dry-run",
        "groovemap-api",
    )
    assert follow.returncode == 0, follow.stdout + follow.stderr
    assert "Re-encrypted: 2 OAuth token row(s), 2 Discogs app key(s), 2 two-factor secret(s)" in follow.stdout


def test_the_advice_after_an_unknown_outcome_says_not_committed_when_it_was_not(stack: Stack) -> None:
    """docker failed before the program ran: the kept key reads nothing, and that answer means the old key is still live."""
    seed(stack)
    snapshot = dump(stack)
    lost = Stack(stack.root, {**stack.env, "SHIM_LOSE_BEFORE": "1"}, stack.old, stack.log)
    result = run(lost, *key_args())
    assert result.returncode == 3, result.stdout + result.stderr
    assert "was NOT committed" in result.stderr
    assert dump(stack) == snapshot
    follow = run(
        stack,
        "--old-master-key",
        "secrets/encryption_master_key.txt.new",
        "--new-key-file",
        "secrets/encryption_master_key.txt",
        "--dry-run",
        "groovemap-api",
    )
    assert follow.returncode == 2, follow.stdout + follow.stderr
    assert "cannot read" in follow.stderr


def test_discard_unreadable_is_refused_when_the_only_readable_rows_are_in_clear(stack: Stack) -> None:
    """A row stored in clear proves nothing about the key: with the wrong key, nothing may be discarded."""
    seed(stack)
    code = """
with conn() as c:
    c.execute("DELETE FROM oauth_tokens")
    uid = c.execute("SELECT id FROM users ORDER BY email LIMIT 1").fetchone()[0]
    c.execute("INSERT INTO oauth_tokens (user_id, access_token, access_secret) VALUES (%s, 'cleartoken', 'clearsecret')", (uid,))
"""
    assert _py(stack.env, code).returncode == 0
    snapshot = dump(stack)
    (stack.root / "secrets" / "wrong.txt").write_text(_master())
    result = run(
        stack, "--old-master-key", "secrets/wrong.txt", "--new-key-file", "secrets/encryption_master_key.txt", "--discard-unreadable", "groovemap-api"
    )
    assert result.returncode == 2, result.stdout + result.stderr
    assert "almost certainly the wrong key" in result.stderr
    assert dump(stack) == snapshot


def test_the_rotation_copies_are_not_tracked_by_git() -> None:
    git = shutil.which("git") or "git"
    for name in (".env.before-rotation", ".env.tmp", "secrets/encryption_master_key.txt.previous", "secrets/encryption_master_key.txt.new"):
        ignored = subprocess.run([git, "check-ignore", "-q", name], cwd=REPO_ROOT, check=False)
        assert ignored.returncode == 0, f"{name} is not ignored by git"


def test_a_database_that_cannot_be_reached_is_a_known_failure_and_leaves_no_key_file(stack: Stack) -> None:
    seed(stack)
    down = Stack(stack.root, {**stack.env, "POSTGRES_PORT": "1"}, stack.old, stack.log)
    result = run(down, *key_args())
    assert result.returncode == 2, result.stdout + result.stderr
    assert "Could not connect" in result.stderr
    assert not (stack.root / "secrets" / "encryption_master_key.txt.new").exists()


def test_a_missing_key_directory_stops_before_the_database_changes(stack: Stack) -> None:
    seed(stack)
    snapshot = dump(stack)
    result = run(stack, "--old-master-key", "secrets/old.txt", "--new-key-file", "nope/key.txt", "groovemap-api")
    assert result.returncode == 1
    assert "does not exist" in result.stderr
    assert dump(stack) == snapshot
    assert not stack.log.exists()  # the container was never called


def test_a_key_given_on_the_command_line_is_refused(stack: Stack) -> None:
    result = run(stack, "--old-master-key", stack.old, "--new-key-file", "secrets/encryption_master_key.txt", "groovemap-api")
    assert result.returncode == 1
    assert "process list" in result.stderr


def test_one_unreadable_secret_aborts_the_whole_rotation(stack: Stack) -> None:
    seed(stack, bad_user=True)
    snapshot = dump(stack)
    result = run(stack, *key_args())
    assert result.returncode == 2, result.stdout + result.stderr
    assert "user2" not in result.stderr  # ids, never addresses or values
    assert "two-factor secret" in result.stderr
    assert dump(stack) == snapshot


def test_discard_unreadable_migrates_the_rest_and_switches_off_two_factor_for_the_lost_one(stack: Stack) -> None:
    seed(stack, bad_user=True)
    result = run(stack, *key_args("--discard-unreadable"))
    assert result.returncode == 0, result.stdout + result.stderr
    new = (stack.root / "secrets" / "encryption_master_key.txt").read_text()
    plain = read_plain(stack, new)
    assert plain["totp"] == ["TOTPSECRET1"]
    assert len(plain["oauth"]) == 4
    rows = json.loads(dump(stack))[0]
    assert [(r[0], r[1] is not None, r[2]) for r in rows] == [("user1@example.test", True, True), ("user2@example.test", False, False)]
    assert rows[1][3] is None


def test_dry_run_reports_and_changes_nothing(stack: Stack) -> None:
    seed(stack)
    snapshot = dump(stack)
    result = run(stack, *key_args("--dry-run"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "DRY RUN" in result.stdout
    assert dump(stack) == snapshot
    assert (stack.root / "secrets" / "encryption_master_key.txt").read_text() == stack.old
    assert not (stack.root / "secrets" / "encryption_master_key.txt.new").exists()


def test_the_legacy_single_key_still_migrates_oauth_tokens(stack: Stack) -> None:
    legacy = legacy_key()
    code = """
f = Fernet(sys.argv[1].encode())
with conn() as c:
    uid = c.execute("INSERT INTO users (email) VALUES ('legacy@example.test') RETURNING id").fetchone()[0]
    c.execute("INSERT INTO oauth_tokens (user_id, access_token, access_secret) VALUES (%s, %s, %s)", (uid, f.encrypt(b"tok").decode(), f.encrypt(b"sec").decode()))
"""
    assert _py(stack.env, code, legacy).returncode == 0
    (stack.root / "secrets" / "legacy.txt").write_text(legacy)
    result = run(stack, "--old-key", "secrets/legacy.txt", "--new-key-file", "secrets/encryption_master_key.txt", "groovemap-api")
    assert result.returncode == 0, result.stdout + result.stderr
    new = (stack.root / "secrets" / "encryption_master_key.txt").read_text()
    assert read_plain(stack, new)["oauth"] == ["sec", "tok"]


def legacy_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


def test_reset_two_factor_switches_it_off_for_one_user_only(stack: Stack) -> None:
    seed(stack, bad_user=True)
    result = run(stack, "--reset-two-factor", "  User2@Example.test ", "groovemap-api")
    assert result.returncode == 0, result.stdout + result.stderr
    rows = json.loads(dump(stack))
    users = {r[0]: r for r in rows[0]}
    assert users["user2@example.test"][1:] == [None, False, None]
    assert users["user1@example.test"][1] is not None
    assert users["user1@example.test"][2] is True
    assert len(rows[1]) == 2  # no token touched


def test_reset_two_factor_for_an_unknown_address_changes_nothing(stack: Stack) -> None:
    seed(stack)
    snapshot = dump(stack)
    result = run(stack, "--reset-two-factor", "nobody@example.test", "groovemap-api")
    assert result.returncode != 0
    assert dump(stack) == snapshot


def test_discard_unreadable_is_refused_when_the_old_key_reads_nothing(stack: Stack) -> None:
    seed(stack)
    snapshot = dump(stack)
    (stack.root / "secrets" / "wrong.txt").write_text(_master())
    result = run(
        stack, "--old-master-key", "secrets/wrong.txt", "--new-key-file", "secrets/encryption_master_key.txt", "--discard-unreadable", "groovemap-api"
    )
    assert result.returncode == 2, result.stdout + result.stderr
    assert "almost certainly the wrong key" in result.stderr
    assert dump(stack) == snapshot


def test_discard_unreadable_with_the_legacy_key_is_refused_while_two_factor_secrets_exist(stack: Stack) -> None:
    seed(stack)
    snapshot = dump(stack)
    (stack.root / "secrets" / "legacy.txt").write_text(legacy_key())
    result = run(
        stack, "--old-key", "secrets/legacy.txt", "--new-key-file", "secrets/encryption_master_key.txt", "--discard-unreadable", "groovemap-api"
    )
    assert result.returncode == 2, result.stdout + result.stderr
    assert "never protected two-factor" in result.stderr
    assert dump(stack) == snapshot


def test_dry_run_with_discard_unreadable_reports_what_would_go_and_changes_nothing(stack: Stack) -> None:
    seed(stack, bad_user=True)
    snapshot = dump(stack)
    result = run(stack, *key_args("--dry-run", "--discard-unreadable"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Would discard" in result.stdout
    assert "users id" in result.stdout
    assert dump(stack) == snapshot


def _doc_block(marker: str) -> str:
    text = (REPO_ROOT / "docs" / "maintenance.md").read_text()
    section = text[text.index("### Replacing the key") :]
    start = section.index(marker)
    match = re.search(r"```bash\n(.*?)\n```", section[start:], re.DOTALL)
    assert match, marker
    return match.group(1)


def test_the_documented_homelab_block_moves_the_key_through_env_before_the_recreate(stack: Stack) -> None:
    """A made-up .env: the block reads the old key out of it, rotates, and writes the new one before `compose up`."""
    seed(stack)
    (stack.root / "scripts").symlink_to(REPO_ROOT / "scripts")
    (stack.root / "secrets" / "encryption_master_key.txt").unlink()
    env_file = stack.root / ".env"
    env_file.write_text(f'FIRST=1\nENCRYPTION_MASTER_KEY="{stack.old}"\nLAST=2\n')

    result = subprocess.run(
        [BASH, "-c", _doc_block("**Homelab layout**")], cwd=stack.root, env=stack.env, capture_output=True, text=True, check=False, timeout=240
    )

    assert result.returncode == 0, result.stdout + result.stderr
    lines = env_file.read_text().splitlines()
    assert lines[0] == "FIRST=1"
    assert lines[2] == "LAST=2"
    new = lines[1].removeprefix("ENCRYPTION_MASTER_KEY=")
    assert new != stack.old
    assert read_plain(stack, new)["totp"] == ["TOTPSECRET1", "TOTPSECRET2"]
    assert oct(env_file.stat().st_mode & 0o777) == "0o600"
    # The recreate saw the new key already in .env, and the old .env is kept.
    assert Path(f"{stack.log}.env-at-up").read_text() == env_file.read_text()
    assert stack.old in (stack.root / ".env.before-rotation").read_text()
    assert new not in result.stdout + result.stderr  # nothing printed the key
    assert stack.old not in result.stdout + result.stderr


def test_the_documented_production_block_has_the_new_key_in_the_secret_file_before_the_recreate(stack: Stack) -> None:
    seed(stack)
    (stack.root / "scripts").symlink_to(REPO_ROOT / "scripts")
    block = _doc_block("**Production layout**")

    result = subprocess.run([BASH, "-c", block], cwd=stack.root, env=stack.env, capture_output=True, text=True, check=False, timeout=240)

    assert result.returncode == 0, result.stdout + result.stderr
    new = (stack.root / "secrets" / "encryption_master_key.txt").read_text()
    assert new != stack.old
    assert Path(f"{stack.log}.file-at-up").read_text() == new
    assert read_plain(stack, new)["totp"] == ["TOTPSECRET1", "TOTPSECRET2"]


def test_a_failed_copy_of_the_previous_key_stops_before_the_new_key_is_moved_into_place(stack: Stack) -> None:
    seed(stack)
    secrets = stack.root / "secrets"
    (secrets / "encryption_master_key.txt.previous").symlink_to(secrets / "nowhere" / "x")  # a copy to it fails
    result = run(stack, *key_args())
    assert result.returncode == 3, result.stdout + result.stderr
    assert (secrets / "encryption_master_key.txt").read_text() == stack.old
    assert read_plain(stack, (secrets / "encryption_master_key.txt.new").read_text())["totp"] == ["TOTPSECRET1", "TOTPSECRET2"]


def test_a_failed_rotation_never_reaches_the_recreate_in_either_documented_block(stack: Stack) -> None:
    """Both blocks, exactly as printed: a rotation that fails must stop them before `compose up`."""
    seed(stack)
    (stack.root / "scripts").symlink_to(REPO_ROOT / "scripts")
    # The key file and .env hold a key that is not the one the values were written with.
    wrong = _master()
    (stack.root / "secrets" / "encryption_master_key.txt").write_text(wrong)
    env_text = f"ENCRYPTION_MASTER_KEY={wrong}\n"
    (stack.root / ".env").write_text(env_text)
    snapshot = dump(stack)
    for marker in ("**Production layout**", "**Homelab layout**"):
        result = subprocess.run(
            [BASH, "-c", _doc_block(marker)], cwd=stack.root, env=stack.env, capture_output=True, text=True, check=False, timeout=240
        )
        assert result.returncode != 0, marker + result.stdout + result.stderr
        assert not Path(f"{stack.log}.up-called").exists(), marker
        assert dump(stack) == snapshot
    assert (stack.root / "secrets" / "encryption_master_key.txt").read_text() == wrong
    assert (stack.root / ".env").read_text() == env_text
