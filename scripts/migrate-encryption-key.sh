#!/usr/bin/env bash
# Replace ENCRYPTION_MASTER_KEY, re-encrypting everything catalog-api keeps under it, in one transaction.
#
# What is re-encrypted (all of it, or nothing):
#   oauth_tokens.access_token / access_secret          Discogs tokens     (key derived with HKDF, info 'oauth-tokens')
#   app_config discogs_consumer_key / _secret          Discogs app keys   (same derived key)
#   users.totp_secret                                  two-factor secrets (key derived with HKDF, info 'totp-secrets')
# Values catalog-api still holds in clear are left alone (it encrypts them itself at its next start).
#
# Secrets never appear in a process list: the old key is read from a FILE, and both keys travel to the API container
# on standard input of `docker exec -i`. The new key is written to <new-key-file>.new first, the database commits
# next, and only then does the file take its place (the previous file is kept as <new-key-file>.previous).
#
# Usage:
#   ./scripts/migrate-encryption-key.sh (--old-master-key <file> | --old-key <file>) --new-key-file <path> \
#       [--dry-run] [--discard-unreadable] <api-container>
#   ./scripts/migrate-encryption-key.sh --reset-two-factor <email> <api-container>
#
#   --old-master-key <file>  File holding the ENCRYPTION_MASTER_KEY that wrote the stored values (the normal case).
#   --old-key <file>         File holding a legacy OAUTH_ENCRYPTION_KEY: one Fernet key that protected the OAuth
#                            tokens only (the layout before ENCRYPTION_MASTER_KEY existed).
#   --new-key-file <path>    Where the generated new master key goes (its directory must already exist).
#   --dry-run                Decrypt and re-encrypt everything in a transaction, report, and roll back.
#   --discard-unreadable     Values the old key cannot read are useless: delete those OAuth tokens and Discogs app
#                            keys (users link again, an administrator re-runs catalog-setup) and switch two-factor
#                            sign-in off for those users. Without this flag one unreadable value stops everything.
#   --reset-two-factor <email>
#                            Switch two-factor sign-in off for one user, without a code: the statement
#                            /api/auth/2fa/disable runs after it has checked one. For a user whose secret can no
#                            longer be decrypted, who therefore cannot use that route. Touches nothing else.
#
# The <api-container> is the API service container (e.g. groovemap-api): it has Python, psycopg and cryptography, and
# reads PostgreSQL credentials from its own environment (POSTGRES_USERNAME / POSTGRES_PASSWORD or the _FILE variants).
# Do NOT use the postgres container.
#
# Exit status: 0 done; 1 bad usage or a problem before the database was touched; 2 the database was left unchanged
# (rolled back); 3 the outcome is unknown, look at the database and <new-key-file>.new before anything else.

set -euo pipefail

PROGRAM=$(
  cat <<'PY'
import base64, json, os, sys
from pathlib import Path

import psycopg
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# Exit codes the shell acts on. 40 and 41 are said only when the program knows the database did not change, and
# each comes with a NOT-COMMITTED line. Anything else that is not a confirmed success (a Python error after the
# commit, a lost connection, docker's own exit 1) is "unknown" to the caller and keeps the new key file.
PRE_DATABASE = 40
ROLLED_BACK = 41
COMMIT_UNSURE = 42
APP_KEYS = ("discogs_consumer_key", "discogs_consumer_secret")
RESET_2FA = """UPDATE users SET totp_secret = NULL, totp_enabled = FALSE, totp_recovery_codes = NULL,
               totp_failed_attempts = 0, totp_locked_until = NULL, updated_at = NOW()"""


def fail(message, code=ROLLED_BACK):
    print(message, file=sys.stderr)
    if code in (PRE_DATABASE, ROLLED_BACK):
        print("NOT-COMMITTED", flush=True)
    sys.exit(code)


def get_secret(name):
    path = os.environ.get(name + "_FILE")
    return Path(path).read_text().strip() if path else os.environ[name]


def master_bytes(master, label, lenient):
    """The bytes behind a master key. The current API needs exactly 32; catalog-api v0.21.0 and earlier used
    whatever base64.urlsafe_b64decode gave, so an OLD key is read the way that release read it."""
    try:
        raw = base64.urlsafe_b64decode(master.strip().encode("ascii"))
    except Exception:
        raw = b""
    if lenient and raw:
        if len(raw) != 32:
            print("Warning: " + label + " is not 32 bytes; reading it the way catalog-api v0.21.0 and earlier did.", file=sys.stderr)
        return raw
    if len(raw) != 32:
        fail(label + " must be url-safe base64 of exactly 32 bytes (generate one with: python3 -c 'import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())')", PRE_DATABASE)
    return raw


def derived(master, info, label, lenient=False):
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(master_bytes(master, label, lenient))
    return Fernet(base64.urlsafe_b64encode(key))


def encrypted_shape(value):
    # The test catalog-api uses (api.auth.is_encrypted_token): a Fernet token, rather than a value stored in clear.
    if not value:
        return False
    try:
        raw = base64.urlsafe_b64decode(value.encode("ascii"))
    except Exception:
        return False
    return len(raw) >= 73 and raw[0] == 0x80


def connect():
    try:
        return psycopg.connect(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            port=os.environ.get("POSTGRES_PORT", "5432"),
            dbname=os.environ.get("POSTGRES_DATABASE", "groovemap"),
            user=get_secret("POSTGRES_USERNAME"),
            password=get_secret("POSTGRES_PASSWORD"),
        )
    except Exception as exc:
        fail("Could not connect to PostgreSQL (" + type(exc).__name__ + "); nothing was changed.", PRE_DATABASE)


def reset_two_factor(request):
    email = request["email"].strip().lower()
    with connect() as conn:
        cur = conn.cursor()
        cur.execute(RESET_2FA + " WHERE lower(email) = %s", (email,))
        if cur.rowcount != 1:
            conn.rollback()
            fail("no user has that email address; nothing was changed")
    print("Two-factor sign-in is off for that user; they sign in with their password alone and can set it up again.")


def rotate(request):
    dry = request["dry_run"]
    discard = request["discard_unreadable"]
    old_oauth = old_totp = None
    if request.get("old_master_key"):
        old_oauth = derived(request["old_master_key"], b"oauth-tokens", "the old master key", lenient=True)
        old_totp = derived(request["old_master_key"], b"totp-secrets", "the old master key", lenient=True)
    else:
        try:
            old_oauth = Fernet(request["old_legacy_key"].strip().encode("ascii"))
        except Exception:
            fail("the --old-key file does not hold a Fernet key (url-safe base64 of 32 bytes)", PRE_DATABASE)
    new_master = request["new_master_key"]
    new_oauth = derived(new_master, b"oauth-tokens", "the new master key")
    new_totp = derived(new_master, b"totp-secrets", "the new master key")

    def recrypt(old, new, value):
        """New token for a value the old key reads; None when it cannot."""
        if old is None:
            return None
        try:
            plain = old.decrypt(value.encode("ascii"))
        except (InvalidToken, ValueError):
            return None
        decrypted[0] += 1
        token = new.encrypt(plain).decode("ascii")
        if new.decrypt(token.encode("ascii")) != plain:
            fail("internal check failed: a value did not round-trip under the new key")
        return token

    unreadable = []
    decrypted = [0]  # values the old key really read (clear values do not count: they prove nothing about the key)
    done = {"oauth_tokens": 0, "app_config": 0, "totp": 0, "clear": 0}
    discarded = {"oauth_tokens": 0, "app_config": 0, "totp": 0}
    conn = connect()
    try:
        cur = conn.cursor()
        # Writers wait while this transaction runs; readers do not. This does NOT cover the time between the commit and the
        # API's recreate with the new key: the running API still writes under the old key then (docs/maintenance.md).
        cur.execute("LOCK TABLE oauth_tokens, app_config, users IN EXCLUSIVE MODE")
        if discard and old_totp is None:
            cur.execute("SELECT count(*) FROM users WHERE totp_secret IS NOT NULL")
            if cur.fetchone()[0]:
                conn.rollback()
                fail("--discard-unreadable with --old-key is refused: that legacy key never protected two-factor secrets, so \"unreadable\" "
                     "says nothing about them. Give --old-master-key, or reset single users with --reset-two-factor.")

        cur.execute("SELECT id, access_token, access_secret FROM oauth_tokens ORDER BY id")
        for row_id, token, secret in cur.fetchall():
            parts = []
            for value in (token, secret):
                if not encrypted_shape(value):
                    parts.append(value)
                    done["clear"] += 1
                    continue
                new = recrypt(old_oauth, new_oauth, value)
                if new is None:
                    parts = None
                    break
                parts.append(new)
            if parts is None:
                unreadable.append("oauth_tokens id " + str(row_id))
                if discard:
                    cur.execute("DELETE FROM oauth_tokens WHERE id = %s", (row_id,))
                    discarded["oauth_tokens"] += 1
                continue
            cur.execute("UPDATE oauth_tokens SET access_token = %s, access_secret = %s WHERE id = %s", (parts[0], parts[1], row_id))
            done["oauth_tokens"] += 1

        cur.execute("SELECT key, value FROM app_config WHERE key = ANY(%s) ORDER BY key", (list(APP_KEYS),))
        for key, value in cur.fetchall():
            if not encrypted_shape(value):
                done["clear"] += 1
                continue
            new = recrypt(old_oauth, new_oauth, value)
            if new is None:
                unreadable.append("app_config " + key)
                if discard:
                    cur.execute("DELETE FROM app_config WHERE key = %s", (key,))
                    discarded["app_config"] += 1
                continue
            cur.execute("UPDATE app_config SET value = %s, updated_at = NOW() WHERE key = %s", (new, key))
            done["app_config"] += 1

        cur.execute("SELECT id, email, totp_secret FROM users WHERE totp_secret IS NOT NULL ORDER BY id")
        for user_id, email, secret in cur.fetchall():
            new = recrypt(old_totp, new_totp, secret)
            if new is None:
                unreadable.append("users id " + str(user_id) + " (two-factor secret)")
                if discard:
                    cur.execute(RESET_2FA + " WHERE id = %s", (user_id,))
                    discarded["totp"] += 1
                continue
            cur.execute("UPDATE users SET totp_secret = %s, updated_at = NOW() WHERE id = %s", (new, user_id))
            done["totp"] += 1

        if unreadable and discard and decrypted[0] == 0:
            conn.rollback()
            fail("--discard-unreadable is refused: the old key reads none of the " + str(len(unreadable)) + " encrypted value(s), which means it is "
                 "almost certainly the wrong key, and discarding would delete every Discogs link and switch off everyone's two-factor sign-in. "
                 "Nothing was changed.")
        if unreadable and not discard:
            conn.rollback()
            lines = "\n  ".join(unreadable)
            fail(
                "The old key cannot read " + str(len(unreadable)) + " stored value(s):\n  " + lines + "\n"
                "Nothing was changed. This is the wrong old key, or the values were written under another one. "
                "Check it, or run again with --discard-unreadable to drop them (users link Discogs again, "
                "an administrator re-runs catalog-setup, two-factor sign-in goes off for those users)."
            )

        # Read everything back under the new key before committing.
        cur.execute("SELECT access_token, access_secret FROM oauth_tokens")
        for token, secret in cur.fetchall():
            for value in (token, secret):
                if encrypted_shape(value):
                    new_oauth.decrypt(value.encode("ascii"))
        cur.execute("SELECT value FROM app_config WHERE key = ANY(%s)", (list(APP_KEYS),))
        for (value,) in cur.fetchall():
            if encrypted_shape(value):
                new_oauth.decrypt(value.encode("ascii"))
        cur.execute("SELECT totp_secret FROM users WHERE totp_secret IS NOT NULL")
        for (value,) in cur.fetchall():
            new_totp.decrypt(value.encode("ascii"))

        if dry:
            conn.rollback()
    except SystemExit:
        raise
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        fail("Nothing was changed; the database refused: " + type(exc).__name__ + ": " + str(exc).splitlines()[0][:200])

    if not dry:
        try:
            conn.commit()
        except Exception as exc:
            fail("The commit did not confirm (" + type(exc).__name__ + "): the database may or may not have changed.", COMMIT_UNSURE)
        # From here the change is in. Nothing below may turn into a "rolled back" answer.
        try:
            print("COMMITTED", flush=True)
        except Exception:
            pass
    try:
        conn.close()
    except Exception:
        pass

    print("Re-encrypted: {oauth_tokens} OAuth token row(s), {app_config} Discogs app key(s), {totp} two-factor secret(s); {clear} value(s) left in clear.".format(**done))
    if unreadable:
        verb = "Would discard" if dry else "Discarded"
        print(verb + " (unreadable under the old key): {oauth_tokens} OAuth token row(s), {app_config} Discogs app key(s), {totp} user(s)' two-factor sign-in reset.".format(**discarded))
        for item in unreadable:
            print("  " + item)
    if dry:
        print("DRY RUN: rolled back, nothing was changed.")


request = json.load(sys.stdin)
if request["mode"] == "reset-2fa":
    reset_two_factor(request)
else:
    rotate(request)
PY
)

die() {
  echo "Error: $*" >&2
  exit 1
}

usage() {
  sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//' >&2
  exit 1
}

OLD_MASTER_FILE=""
OLD_LEGACY_FILE=""
NEW_KEY_FILE=""
RESET_EMAIL=""
DRY_RUN=false
DISCARD=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --old-master-key | --old-key | --new-key-file | --reset-two-factor)
      [[ $# -ge 2 ]] || die "$1 needs a value"
      case "$1" in
        --old-master-key) OLD_MASTER_FILE="$2" ;;
        --old-key) OLD_LEGACY_FILE="$2" ;;
        --new-key-file) NEW_KEY_FILE="$2" ;;
        --reset-two-factor) RESET_EMAIL="$2" ;;
      esac
      shift 2
      ;;
    --dry-run)
      DRY_RUN=true
      shift
      ;;
    --discard-unreadable)
      DISCARD=true
      shift
      ;;
    -h | --help) usage ;;
    -*) die "Unknown option: $1" ;;
    *) break ;;
  esac
done

[[ $# -eq 1 ]] || usage
CONTAINER="$1"

# Run the Python program in the API container; the request (which may hold keys) goes in on standard input.
run_in_container() {
  docker exec -i "${CONTAINER}" python3 -c "${PROGRAM}"
}

if [[ -n "${RESET_EMAIL}" ]]; then
  [[ -z "${OLD_MASTER_FILE}${OLD_LEGACY_FILE}${NEW_KEY_FILE}" ]] || die "--reset-two-factor takes no key options"
  python3 -c 'import json,sys; print(json.dumps({"mode": "reset-2fa", "email": sys.argv[1]}))' "${RESET_EMAIL}" | run_in_container || die "Could not reset two-factor sign-in."
  exit 0
fi

[[ -n "${NEW_KEY_FILE}" ]] || usage
[[ -n "${OLD_MASTER_FILE}" || -n "${OLD_LEGACY_FILE}" ]] || usage
[[ -z "${OLD_MASTER_FILE}" || -z "${OLD_LEGACY_FILE}" ]] || die "give --old-master-key or --old-key, not both"

# Everything that can be checked without touching the database is checked first.
OLD_FILE="${OLD_MASTER_FILE:-${OLD_LEGACY_FILE}}"
[[ -f "${OLD_FILE}" ]] || die "${OLD_FILE} is not a file. Put the old key in a file (mode 600): a key given on the command line shows in the process list."
OLD_VALUE="$(tr -d '[:space:]' <"${OLD_FILE}")"
[[ -n "${OLD_VALUE}" ]] || die "${OLD_FILE} is empty"
NEW_KEY_DIR="$(dirname "${NEW_KEY_FILE}")"
[[ -d "${NEW_KEY_DIR}" && -w "${NEW_KEY_DIR}" ]] || die "The directory for the new key file does not exist or is not writable: ${NEW_KEY_DIR}"
[[ ! -d "${NEW_KEY_FILE}" ]] || die "${NEW_KEY_FILE} is a directory"
NEW_TMP="${NEW_KEY_FILE}.new"
# A dry run writes no file, so it may run while a .new exists: that is how the advice after exit 3 is followed.
[[ "${DRY_RUN}" == true || ! -e "${NEW_TMP}" ]] || die "${NEW_TMP} exists: a previous run may have stopped after committing. Its content may be the only copy of the live key; look at it before deleting it."

NEW_MASTER_KEY="$(python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"), end="")')"

# The new key is on disk before the database changes.
if [[ "${DRY_RUN}" == false ]]; then
  (
    umask 077
    printf '%s' "${NEW_MASTER_KEY}" >"${NEW_TMP}"
  ) || die "Could not write ${NEW_TMP}"
  chmod 600 "${NEW_TMP}"
fi

REQUEST="$(
  OLD_MASTER_FILE="${OLD_MASTER_FILE}" OLD_VALUE="${OLD_VALUE}" NEW_MASTER_KEY="${NEW_MASTER_KEY}" DRY_RUN="${DRY_RUN}" DISCARD="${DISCARD}" \
    python3 -c '
import json, os
e = os.environ
req = {"mode": "rotate", "new_master_key": e["NEW_MASTER_KEY"], "dry_run": e["DRY_RUN"] == "true", "discard_unreadable": e["DISCARD"] == "true"}
req["old_master_key" if e["OLD_MASTER_FILE"] else "old_legacy_key"] = e["OLD_VALUE"]
print(json.dumps(req))'
)"
unset OLD_VALUE NEW_MASTER_KEY

echo "Re-encrypting the stored Discogs credentials and two-factor secrets under a new master key..."
set +e
OUTPUT="$(printf '%s\n' "${REQUEST}" | run_in_container)"
RC=$?
set -e
unset REQUEST
printf '%s\n' "${OUTPUT}"

# Only the program's own, explicit answers count. Exit 40/41 with its NOT-COMMITTED line: the database did not
# change, the new key file is not needed. Exit 0 with the COMMITTED line (or DRY RUN): done. Every other outcome
# (docker's own exit 1 after a lost connection, a Python error after the commit, a kill) may follow a commit, so
# the new key file stays.
has_line() { grep -qx "$1" <<<"${OUTPUT}"; }

if [[ "${RC}" -eq 0 && "${DRY_RUN}" == true ]] && has_line "DRY RUN: rolled back, nothing was changed."; then
  echo "Dry run: the old key reads everything it was asked to. Run again without --dry-run to rotate."
  exit 0
elif [[ "${RC}" -eq 0 && "${DRY_RUN}" == false ]] && has_line "COMMITTED"; then
  :
elif [[ "${RC}" -eq 40 || "${RC}" -eq 41 ]] && has_line "NOT-COMMITTED"; then
  rm -f "${NEW_TMP}"
  echo "" >&2
  echo "The database was left as it was and ${NEW_KEY_FILE} was not touched." >&2
  exit 2
else
  echo "" >&2
  echo "The outcome is unknown (exit ${RC}, no confirmation from the program). The database may or may not have changed." >&2
  if [[ "${DRY_RUN}" == false ]]; then
    echo "Do not delete ${NEW_TMP}: it holds the new key. Find out which side you are on with a dry run that uses it:" >&2
    echo "  $0 --old-master-key ${NEW_TMP} --new-key-file ${NEW_KEY_FILE} --dry-run ${CONTAINER}" >&2
    echo "  - It reports the values re-encrypted and ends with DRY RUN: the change WAS committed. ${NEW_TMP} is the live key:" >&2
    echo "    move it to ${NEW_KEY_FILE} (keep the old one), put it where the API reads it, and recreate." >&2
    echo "  - It says the old key cannot read the stored values: the change was NOT committed. The old key is still the live" >&2
    echo "    one; delete ${NEW_TMP} and run the rotation again." >&2
  fi
  exit 3
fi

# Committed. Keep the previous key file beside the new one until the operator has checked the stack.
if [[ -f "${NEW_KEY_FILE}" ]]; then
  if ! cp -p "${NEW_KEY_FILE}" "${NEW_KEY_FILE}.previous"; then
    echo "The database IS re-encrypted, but the old key file could not be copied to ${NEW_KEY_FILE}.previous, so ${NEW_KEY_FILE}" >&2
    echo "was left alone. The new key is in ${NEW_TMP}: keep the old one safe, then move ${NEW_TMP} into place yourself." >&2
    exit 3
  fi
  chmod 600 "${NEW_KEY_FILE}.previous"
fi
mv "${NEW_TMP}" "${NEW_KEY_FILE}" || {
  echo "The database IS re-encrypted, but the new key could not be moved into place. It is in ${NEW_TMP}: move it to ${NEW_KEY_FILE} yourself." >&2
  exit 3
}
chmod 600 "${NEW_KEY_FILE}"
echo "Wrote the new master key to ${NEW_KEY_FILE} (mode 600)."
[[ ! -f "${NEW_KEY_FILE}.previous" ]] || echo "The previous key file is ${NEW_KEY_FILE}.previous. Keep the old key safe for as long as you keep a database backup made before today."
echo ""
echo "The API must now run with the NEW key, or Discogs and two-factor sign-in fail. It reads the key from:"
echo "  - docker-compose.prod.yml (production): secrets/encryption_master_key.txt. If that is ${NEW_KEY_FILE}, it is done."
echo "  - docker-compose.yml (homelab): ENCRYPTION_MASTER_KEY in .env. Put the content of ${NEW_KEY_FILE} there"
echo "    (docs/maintenance.md#replacing-the-key shows how without printing it)."
echo "Then recreate: docker compose up -d --force-recreate --wait </dev/null"
echo "Until then the running API still writes under the OLD key: a Discogs link or two-factor setup made now is lost."
echo "Done."
