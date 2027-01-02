# Maintenance guide

Maintenance in this repository means promoting immutable service images,
updating Compose topology and pinned infrastructure images, rotating runtime
configuration, and preserving recoverability. Service source and Dockerfiles
remain in their owning repositories.

## Current recommended set

The images to run are the digests in `RELEASED_IMAGE_DIGESTS` in `scripts/check-images.py`; `just env-init`
writes them into `.env`. What changed in each promotion, its rollback digests and any manual step are in
[Release records](release-records.md); the newest is
[the 2027-01-01 release set](release-records.md#promotion-of-the-2027-01-01-release-set-2027-01-01).
The one step that cannot be undone is the pgvector update that arrives with `postgres` `v19.0.5`: read
[pgvector 0.8.7 to 1.0.0 cannot be downgraded](release-records.md#postgres-v1905-pgvector-087-to-100-cannot-be-downgraded)
and take the backup it asks for before moving that image.

Where to look, in the order an operator usually needs it:

- [Secrets](#secrets), [Replacing the key](#replacing-the-key) and the [Recovery bundle](#recovery-bundle);
- [Backups and restore drills](#backups-and-restore-drills);
- [Update an infrastructure image](#update-an-infrastructure-image) and the
  [PostgreSQL 18 to 19 upgrade](postgres-upgrade.md);
- [Promote a service release](#promote-a-service-release);
- every dated record, in [Release records](release-records.md).

## Routine repository maintenance

Before review, run the credential-free gate:

```bash
mise install
just setup
just check
```

Dependabot proposes dependency and workflow updates. Review lockfile changes,
upstream release notes, license changes, and the complete Compose render before
merging.

## Promote a service release

1. Confirm that the owning source repository released the intended `v*` tag.
2. Resolve the **multi-arch index digest** the release tag points to, never a per-platform manifest
   digest, and confirm the index lists `linux/amd64` and `linux/arm64`:
   `docker buildx imagetools inspect --raw ghcr.io/groovemap-music/<image>:<tag> | python3 scripts/check-images.py --index-platforms`
   prints the platforms and exits non-zero for a single-platform manifest or an index that lacks one.
   Record the platforms in `RELEASED_IMAGE_PLATFORMS` beside the digest; `just check` refuses a pin
   whose recorded platforms miss either.
3. Change the image's digest in `RELEASED_IMAGE_DIGESTS` in `scripts/check-images.py`, with its release tag and
   platforms, and run `just check`. Do not edit the `*_IMAGE` line in `.env` by hand: `just env-init` moves
   every `*_IMAGE` line back to that table, so a hand promotion is undone by the next upgrade, and `just deploy`
   refuses digests that are not the reviewed ones for external stores.
4. Run `just env-init` to write the reviewed digest into the environment's untracked `.env`, then `just config`
   and, for production, `just config-prod`.
5. Review the rendered diff and rollback digest.
6. Obtain approval for the target environment.
7. Apply the reviewed Compose change (`just deploy`) and verify health.

Never replace a digest with `latest` or a tag-only reference. Do not add a
sibling build context to this repository.

The October 2026 console, broker-stats, trigger-source and health-port releases
are coupled and have their own ordering constraints; release and roll them out
with [the October 2026 operations console rollout](rollout-2026-10-operations-console.md).

### Paired release floors

`PAIRED_IMAGE_FLOORS` in `scripts/check-images.py` ties releases that only work together, and
`just check` refuses a reviewed set that breaks a pair. One row is `discogs-sql-loader` `0.5.0`, the first
release that writes `purge_vetoed` (`gm-discogs-sql-loader-gna2`), with `database-schema` `0.8.0`, the first
that has the column. The other is `musicbrainz-sql-loader` `0.6.0` with `database-schema` `0.9.0`: that loader
writes `purge_vetoed` and its hash `ON CONFLICT` target is the only key from `v0.9.0`. Without that schema the loader declines the latch and reports degraded. Filling in
only one of the two is refused; `UNRELEASED` on both leaves a pair inert.

## Secrets

`just secrets-bootstrap` creates missing local files but deliberately does not
overwrite existing values. It sets every file in `secrets/` to `0600`, and stops
before writing anything while a file still holds a `secrets.example/` placeholder
(`your-...-here`), which is public.

Never commit `.env`, `secrets/`, Docker authentication, or copied production
configuration.

### Which placeholder files you can delete

If the stack **never ran** with the file (nothing was started), delete it and run
`just secrets-bootstrap`: it writes a random value and nothing depends on it.

If the stack **already ran** with it, the value is in use. Deleting the file is safe only for the first
row below; the other rows need their procedure **before** the file is replaced.

| File | On a stack that already ran |
| --- | --- |
| `jwt_secret_key.txt`, `insights_internal_secret.txt`, `discogs_trigger_token.txt`, `musicbrainz_trigger_token.txt`, `valkey_password.txt` (and the derived `valkey_exporter_passwords.json`) | Safe to delete and regenerate: no store remembers the value. [Files that only services read](#files-that-only-services-read). |
| `postgres_password.txt`, `neo4j_password.txt`, `rabbitmq_password.txt`, `embedding_pipeline_password.txt`, `grafana_admin_password.txt` | **Do not just replace.** The store took the password when its volume was first created and keeps it. Change it inside the store first: [store passwords](#store-passwords). |
| `encryption_master_key.txt` | **Do not delete** while Discogs is linked or anyone uses two-factor sign-in: [the encryption key](#the-encryption-key). |
| `resend_api_key.txt`, `nlq_api_key.txt`, `grafana_viewer_token.txt` | Issued elsewhere: write a real value from the provider, or leave it empty to switch the feature off. |

### Why "replace the file and restart" is not a rotation

PostgreSQL, Neo4j and RabbitMQ read their password file **only when their data volume is
created**. Replacing `secrets/<name>.txt` and restarting makes every other service send a
password the store never learned, and the stack stops authenticating. Compose also does not
notice a changed secret file: a container keeps the contents it started with until it is
recreated (`docker compose up -d --force-recreate`).

So rotate a store password in this order: change it **inside the store** while the old file is
still in place, **prove the new password logs in**, only then write the new file, then recreate
the services. Each block below does that as one command (`bash -euo pipefail`): it stops at the
first failure and leaves `secrets/` as it was, and if the new password does not log in it puts
the old one back inside the store. The PostgreSQL logins connect to the container's own address, not `127.0.0.1`: the image trusts every connection from loopback, so a login there would succeed with any password and prove nothing. Paste a whole block at once. (Every `docker` call that is not fed by its own here-document has `</dev/null`: without it `docker exec` would read the rest of the block from standard input and the block would end early, exit 0, with the file unchanged.) Run it from the checkout with the
stack up (`COMPOSE_FILE` in `.env` selects the production overlay), when no import is running,
because the services that use the credential restart. The new value goes in through standard
input or the environment, never as an argument on the host. Use this generator, because a quote
or `$` in a password breaks the blocks; an empty or short `NEW` stops them:

```bash
umask 077
NEW="$(python3 -c 'import secrets, string; a = string.ascii_letters + string.digits; print("".join(secrets.choice(a) for _ in range(36)))')"
export NEW
```

The old value is kept in the block's own shell, not in a `secrets/*.old` file: the placeholder scan reads
every file in `secrets/`, so a leftover copy of a placeholder would refuse the next `just secrets-bootstrap`.

### Store passwords

**PostgreSQL** (`postgres_password.txt`; the role is named in `postgres_username.txt`):

```bash
bash -euo pipefail <<'SH'
: "${NEW:?generate NEW first}"
[ "${#NEW}" -ge 20 ] || { echo "NEW is too short"; exit 1; }
user="$(cat secrets/postgres_username.txt)"
OLD="$(cat secrets/postgres_password.txt)"
setpw() {
  PW="$1" docker compose exec -T -e PW postgres psql -U "$user" -d groovemap -v ON_ERROR_STOP=1 -v "user=$user" <<'SQL'
\getenv pw PW
ALTER ROLE :"user" PASSWORD :'pw';
SQL
}
login() {
  PW="$1" docker compose exec -T -e PW postgres sh -c 'PGPASSWORD="$PW" psql -h "$(hostname)" -U "$(cat /run/secrets/postgres_username)" -d groovemap -tAc "SELECT 1"' </dev/null >/dev/null
}
setpw "$NEW"
if ! login "$NEW"; then
  setpw "$OLD"
  echo "the new password does not log in; the old one is back and secrets/ is unchanged" >&2
  exit 1
fi
printf '%s' "$NEW" > secrets/postgres_password.txt.new
mv secrets/postgres_password.txt.new secrets/postgres_password.txt
docker compose up -d --force-recreate --wait </dev/null
SH
```

**The embedding pipeline login** (`embedding_pipeline_password.txt`, the role named in `embedding_pipeline_username.txt`).
It is changed by the administrator role, and `scripts/provision-embedding-pipeline-login.sh` leaves an existing
login's password alone, so it does not do this:

```bash
bash -euo pipefail <<'SH'
: "${NEW:?generate NEW first}"
[ "${#NEW}" -ge 20 ] || { echo "NEW is too short"; exit 1; }
admin="$(cat secrets/postgres_username.txt)"
login_role="$(cat secrets/embedding_pipeline_username.txt)"
OLD="$(cat secrets/embedding_pipeline_password.txt)"
setpw() {
  PW="$1" docker compose exec -T -e PW postgres psql -U "$admin" -d groovemap -v ON_ERROR_STOP=1 -v "user=$login_role" <<'SQL'
\getenv pw PW
ALTER ROLE :"user" PASSWORD :'pw';
SQL
}
login() {
  PW="$1" docker compose exec -T -e PW -e ROLE="$login_role" postgres sh -c 'PGPASSWORD="$PW" psql -h "$(hostname)" -U "$ROLE" -d groovemap -tAc "SELECT 1"' </dev/null >/dev/null
}
setpw "$NEW"
if ! login "$NEW"; then
  setpw "$OLD"
  echo "the new password does not log in; the old one is back and secrets/ is unchanged" >&2
  exit 1
fi
printf '%s' "$NEW" > secrets/embedding_pipeline_password.txt.new
mv secrets/embedding_pipeline_password.txt.new secrets/embedding_pipeline_password.txt
docker compose up -d --force-recreate --wait </dev/null
SH
```

While `pg_stat_statements.track_utility` is on, the `ALTER ROLE` text is stored with the password in it (see the
[shared PostgreSQL checklist](#shared-postgresql-checklist)).

**Neo4j** (`neo4j_password.txt`). `NEO4J_AUTH` only takes effect on an empty `neo4j_data` volume, so change the
password in Neo4j, authenticating with the current one from the file
(`ALTER CURRENT USER SET PASSWORD FROM ... TO ...` is the documented form for the logged-in user). The Neo4j
operations manual (2026.11.0) uses `cypher-shell -d system` for administration commands, so the block does too:

```bash
bash -euo pipefail <<'SH'
: "${NEW:?generate NEW first}"
[ "${#NEW}" -ge 20 ] || { echo "NEW is too short"; exit 1; }
OLD="$(cat secrets/neo4j_password.txt)"
alter() {
  CUR="$1" docker compose exec -T -e CUR neo4j sh -c 'NEO4J_PASSWORD="$CUR" cypher-shell -u neo4j -d system' <<CYPHER
ALTER CURRENT USER SET PASSWORD FROM '$1' TO '$2';
CYPHER
}
alter "$OLD" "$NEW"
if ! NEO4J_PASSWORD="$NEW" docker compose exec -T -e NEO4J_PASSWORD neo4j cypher-shell -u neo4j 'RETURN 1' </dev/null >/dev/null; then
  alter "$NEW" "$OLD"
  echo "the new password does not log in; the old one is back and secrets/ is unchanged" >&2
  exit 1
fi
printf '%s' "$NEW" > secrets/neo4j_password.txt.new
mv secrets/neo4j_password.txt.new secrets/neo4j_password.txt
docker compose up -d --force-recreate --wait </dev/null
SH
```

**RabbitMQ** (`rabbitmq_password.txt`). `RABBITMQ_DEFAULT_PASS` only creates the user on an empty volume.
`rabbitmqctl change_password` and `authenticate_user` read the password from standard input when it is left off
(checked on RabbitMQ 4.4.0), so it is never an argument. The block uses `docker exec -i` on the container, because
`docker compose exec -T` does not pass a pipe through to `rabbitmqctl` (it answers with its usage text):

```bash
bash -euo pipefail <<'SH'
: "${NEW:?generate NEW first}"
[ "${#NEW}" -ge 20 ] || { echo "NEW is too short"; exit 1; }
user="$(cat secrets/rabbitmq_username.txt)"
OLD="$(cat secrets/rabbitmq_password.txt)"
rmq="$(docker compose ps -q rabbitmq)"
[ -n "$rmq" ] || { echo "the rabbitmq container is not running"; exit 1; }
setpw() { printf '%s\n' "$1" | docker exec -i "$rmq" rabbitmqctl change_password "$user"; }
login() { printf '%s\n' "$1" | docker exec -i "$rmq" rabbitmqctl authenticate_user "$user" >/dev/null; }
setpw "$NEW"
if ! login "$NEW"; then
  setpw "$OLD"
  echo "the new password does not log in; the old one is back and secrets/ is unchanged" >&2
  exit 1
fi
printf '%s' "$NEW" > secrets/rabbitmq_password.txt.new
mv secrets/rabbitmq_password.txt.new secrets/rabbitmq_password.txt
docker compose up -d --force-recreate --wait </dev/null
SH
```

**Grafana** (`grafana_admin_password.txt`): Grafana keeps the admin password in its own database after the
first start. `grafana cli admin reset-admin-password` takes the password as an argument, so use the page: sign in,
open Profile > Change password, then write the same value into the file.

The Neo4j and Grafana steps have not been run yet; `gm-deployment-oxn8` will run the Neo4j block.

Afterwards run `docker compose ps` and check every service is healthy, then `unset NEW`.

### Files that only services read

Delete the file, run `just secrets-bootstrap` (it writes a random value and rebuilds
`valkey_exporter_passwords.json` from `valkey_password.txt`), then
`docker compose up -d --force-recreate --wait`. Valkey's wrapper reads its password file at every start.
`insights_internal_secret.txt` and the two trigger tokens are one file mounted into both the service that checks it
and the one that presents it, so one recreate of the stack changes both sides. A new `jwt_secret_key.txt` signs
every user out.

### The encryption key

`encryption_master_key.txt` derives the keys that protect stored Discogs tokens and two-factor secrets. A new
value cannot read what the old one wrote, so **replacing or deleting the file makes every linked Discogs account
and every two-factor setup unreadable**. Back it up with `.env`, and replace it only with the script below.

What is stored under the key (read from `catalog-api`, `api/auth.py` and `api/credential_encryption.py`; not run here):

| Stored in | What | Derived key |
| --- | --- | --- |
| `oauth_tokens.access_token`, `access_secret` | each user's Discogs link | HKDF of the master key, info `oauth-tokens` |
| `app_config` `discogs_consumer_key`, `discogs_consumer_secret` | the application's Discogs credentials | same |
| `users.totp_secret` | two-factor secrets (also ones not yet confirmed) | HKDF, info `totp-secrets` |

### Replacing the key

`scripts/migrate-encryption-key.sh` re-encrypts all of that under a new master key **in one transaction**: every value
is read with the old key and written with the new one, then read back, and only then does it commit. If any value
cannot be read with the old key, nothing changes. It writes the new key to `<file>.new` before the database changes
and moves it into place only after the script has seen the program confirm the commit (the previous file stays as
`<file>.previous`). Keys are read from files and sent to the API container on standard input, so none appears in a
process list. Any outcome the script cannot confirm (exit `3`) keeps `<file>.new`: it may be the only copy of the live key.

**Where the API reads the key depends on the layout.** Production (`docker-compose.prod.yml`) reads
`secrets/encryption_master_key.txt`. The homelab layout (`docker-compose.yml`) reads `ENCRYPTION_MASTER_KEY` from `.env`.
Re-encrypting the database and then recreating the API with the old key locks everything, so finish the layout's step
before the recreate.

**Production layout** (`secrets/encryption_master_key.txt`):

```bash
bash -euo pipefail <<'SH'
old="$(umask 077; mktemp)"; cp secrets/encryption_master_key.txt "$old"   # the old key, in a file only you can read
./scripts/migrate-encryption-key.sh --old-master-key "$old" \
    --new-key-file secrets/encryption_master_key.txt --dry-run "$(docker compose ps -q api)"
./scripts/migrate-encryption-key.sh --old-master-key "$old" \
    --new-key-file secrets/encryption_master_key.txt "$(docker compose ps -q api)"
docker compose up -d --force-recreate --wait </dev/null
echo "old key: $old (keep it until you have checked the stack)"
SH
```

**Homelab layout** (`ENCRYPTION_MASTER_KEY` in `.env`). Nothing below prints the key:

```bash
bash -euo pipefail <<'SH'
umask 077
dir="$(mktemp -d)"; old="$dir/old.txt"; new="$dir/new.txt"
# The old key, out of .env into a file (quotes and a trailing carriage return removed).
python3 - "$old" <<'PY'
import re, sys
text = open(".env").read()
match = re.search(r"(?m)^ENCRYPTION_MASTER_KEY=(.*)$", text)
if not match:
    sys.exit("ENCRYPTION_MASTER_KEY is not in .env")
open(sys.argv[1], "w").write(match.group(1).strip().strip("\"'"))
PY
cp -p .env .env.before-rotation      # the old .env; it holds the old key, see "keep the old key" below
./scripts/migrate-encryption-key.sh --old-master-key "$old" --new-key-file "$new" --dry-run "$(docker compose ps -q api)"
./scripts/migrate-encryption-key.sh --old-master-key "$old" --new-key-file "$new" "$(docker compose ps -q api)"
# The new key into .env, before the recreate (written beside it, then moved over it).
python3 - "$new" <<'PY'
import os, re, sys
key = open(sys.argv[1]).read().strip()
text = open(".env").read()
text, count = re.subn(r"(?m)^ENCRYPTION_MASTER_KEY=.*$", lambda m: "ENCRYPTION_MASTER_KEY=" + key, text)
if count != 1:
    sys.exit("expected one ENCRYPTION_MASTER_KEY line in .env; the new key is still in " + sys.argv[1])
fd = os.open(".env.tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, text.encode())
os.close(fd)
os.replace(".env.tmp", ".env")
PY
docker compose up -d --force-recreate --wait </dev/null
echo "old key: $old   new key: $new   (keep both until you have checked the stack)"
SH
```

If the script stops after committing (exit `3`, or the `.env` step fails), the database is already under the new key:
the new key is in `<new-key-file>` or its `.new`; put it into the layout's place by hand and recreate. Do not start
the API again with the old key. After exit `3` the script prints the dry run that tells you which side you are on:
run it with `<file>.new` as `--old-master-key`; if it reads everything the change was committed and `.new` is the live
key, if it says the key cannot read the values the change was not committed and you delete `.new` and start over. Both blocks stop at the first failure and never reach the recreate after one, and
every message says where the new key is.

**The window.** Writers to the three tables wait while the script runs, but from its commit until the recreate the
running API still has the **old** key and still **writes** under it. A Discogs link or a two-factor setup made in
those moments is stored under the old key and is unreadable afterwards: keep the window short (run the recreate
straight after), and afterwards ask anyone who linked Discogs or enabled two-factor in that time to do it again (or
reset them with `--reset-two-factor`, below). Every read in the window (sign-in with two-factor, Discogs calls) fails.

**Keep the old key.** A database backup made before the rotation holds values under the old key, and a restore needs
it. Keep the old key (and `.env.before-rotation` or `<file>.previous`) somewhere safe for as long as you keep such a
backup, and delete the copies beside the stack only when you accept losing those backups' Discogs and two-factor
data. If the old key leaked, delete the copies once every backup that needs them is gone or re-taken.

`--old-key <file>` is for the legacy layout instead: one Fernet key `OAUTH_ENCRYPTION_KEY` that protected OAuth
tokens only. Do not give a master key to it (or the reverse): the tokens cannot be read, and the script stops with
nothing changed. The exit status is `0` done, `1` a problem before the database was touched, `2` the database was
left unchanged, `3` the outcome is unknown: read `<file>.new` before anything else.

**An old key that is not a proper key.** catalog-api v0.21.0 and earlier derived its keys from whatever
`urlsafe_b64decode(ENCRYPTION_MASTER_KEY)` returned, with no length check, so a value such as the placeholder
`your-master-key-here` (15 bytes) encrypted real data. The script reads an **old** key that way too (it warns that it
is not 32 bytes) and the values stay readable; the new key is always 32 random bytes. So a stack that ran on the
placeholder rotates with `--old-master-key` given a file holding that placeholder, like any other.

**If the old key cannot read some values** (it was replaced without this script, or the file is the wrong one): the
script names the tables and ids and changes nothing. First check you have the right old key. Only when some values
are lost for good, use `--discard-unreadable`: it deletes the unreadable Discogs tokens (those users link again),
deletes unreadable app keys (an administrator re-runs `catalog-setup`) and switches two-factor sign-in off for those
users; everything else is re-encrypted. Run it with `--dry-run` first: it lists what would go. It refuses to run when
the old key reads none of the encrypted values (that is the wrong key, and it would delete every link), and with
`--old-key` while two-factor secrets exist (that key never protected them).

### After a key change that was not done with the script

`catalog-api` (read from `api/auth.py`, `api/totp_lockout.py`, `api/routers/auth.py`, `api/api.py`):

- **Discogs links.** A token or the app's consumer key that cannot be decrypted raises an error. Linking answers 503
  ("Discogs app credentials could not be decrypted ... re-run catalog-setup"), so an administrator must re-run
  `catalog-setup` on the API container first. A user can unlink with `DELETE /api/oauth/revoke/discogs`, which deletes
  the stored token without decrypting it, then link again.
- **Two-factor sign-in.** The login check, `/api/auth/2fa/disable` and `/api/auth/2fa/confirm` decrypt the secret
  without handling the error, and `/2fa/setup` refuses while it is on. A recovery code still signs a user in, but
  **a user with two-factor sign-in on is otherwise stuck**, and an administrator with it on cannot sign in to the
  console. Use the supported reset:

  ```bash
  ./scripts/migrate-encryption-key.sh --reset-two-factor person@example.org "$(docker compose ps -q api)"
  ```

  It runs the statement `/api/auth/2fa/disable` runs after it has verified a code (clears the secret, the recovery
  codes and the lockout, leaves two-factor off) for that one address, without a code, and touches nothing else. It
  needs the database password, which the API container has, so it is an operator action; the user then signs in
  with the password and sets two-factor up again.

If the stack has **never** linked Discogs or enabled two-factor sign-in, the key protects nothing yet: delete
`encryption_master_key.txt`, run `just secrets-bootstrap`, and recreate the stack.

### Everything else

Credentials issued elsewhere (an API key, a Grafana viewer token): create the new one at the provider, write it into
the file, recreate the service that mounts it, then revoke the old one.

## Grafana Viewer token for the console

The operations console shows firing Grafana alerts in its attention bar only when it
holds a read token. It is optional: with no token the console shows the problems it
derives from its live feed and says nothing about Grafana; its deep links into Grafana
and its Grafana health row need no token. The console reads the token server-side from
a file, so it never reaches the browser.

Create the token on the Grafana that evaluates GrooveMap's alert rules: this stack's own
Grafana, or the shared one when `GROOVEMAP_MONITORING=shared` (below).

1. In that Grafana, open Administration > Users and access > Service accounts and add a
   service account (for example `operations-console`) with the **Viewer** role.
2. Add a token to it. Choose an expiry you will remember to rotate; Grafana shows the
   token once.
3. Write it to `secrets/grafana_viewer_token.txt` without a trailing newline or shell
   history (`pbpaste > secrets/grafana_viewer_token.txt` on macOS, `xclip -selection clipboard -o > secrets/grafana_viewer_token.txt` on Linux, or an editor), mode 600.
   `just secrets-bootstrap` creates this file empty when it is missing and never
   overwrites it.
4. Set `GRAFANA_URL` in the production environment to the Grafana address operators'
   browsers can reach (the console builds its deep links on it). `TRACES_URL` defaults to
   it. The console fetches alerts from the server-side `GRAFANA_API_URL`: the in-network
   `http://grafana:3000` for this stack's own Grafana, which compose already sets, or
   `SHARED_GRAFANA_URL` for a shared one.
5. Restart the `dashboard` service and open the console: `GET /api/alerts` reports
   `configured: true, available: true`.

An empty (or missing) token file reports `configured: false` and the bar says nothing
about Grafana; that is the expected state until step 3. A token file that exists but
cannot be read or decoded, or a token Grafana rejects or cannot be reached with, reports
`configured: true, available: false` with a note. To rotate,
create a new token, replace the file, restart `dashboard`, then delete the old token in
Grafana. The development stack mounts no token, so alerts stay off there.

### On this stack's own Grafana

Sign in to it with the `admin` user and the password in `secrets/grafana_admin_password.txt`
to create the service account.

### On a shared Grafana

With shared monitoring this stack runs no Grafana and has no Grafana login of its own, so
nothing here holds a password for it. Ask whoever administers the shared Grafana to create the
**Viewer** service account and its token (steps 1 and 2), in the organization that holds
GrooveMap's imported alert rules, and hand you the token through your secret store; then
continue at step 3. The file is the same `secrets/grafana_viewer_token.txt`, and the console
reaches the shared Grafana at `SHARED_GRAFANA_URL` (or `GRAFANA_URL` when that is unset).

A Viewer sees every firing alert of its organization, and the console lists all of them. Import
GrooveMap into an organization of its own on the shared Grafana
([Shared Grafana](observability.md#shared-grafana)) so the attention bar shows only GrooveMap's
alerts; a Viewer of an organization other stacks share would show theirs too.

## Console sign-in over HTTPS

The console's session cookie is Secure by default. The dev stack opts out
(`SESSION_COOKIE_SECURE=false` on `dashboard` in `docker-compose.yml`); the production overlay
must not, so the production console has to be reached over HTTPS. Over plain http the cookie is
dropped and sign-in silently returns to the login form. Check how operators reach the console
before any console image bump, and see
[Console session cookie and HTTPS](configuration.md#console-session-cookie-and-https) for what the
TLS endpoint must forward. After upgrading from a console that kept its bearer in
`localStorage`, every operator signs in once; rolling back to that image also needs a new
sign-in.

## Backups and restore drills

Backups are environment-specific and must be tested, not merely scheduled.
Record:

| Item | Evidence |
| --- | --- |
| PostgreSQL backup | Tool/version, timestamp, size, checksum, retention location |
| Neo4j backup | Tool/version, timestamp, size, checksum, retention location |
| Restore drill | Isolated target, duration, integrity checks, operator |
| Recovery objectives | Measured RPO and RTO against the agreed targets |

Do not store backup archives in this repository. See
[Database resilience](database-resilience.md) for failure-mode planning.

### Shared PostgreSQL checklist

Reusing an existing PostgreSQL does not add GrooveMap's database to its backup allowlist. Check,
read-only, and record the answers next to the backup evidence above:

1. Is GrooveMap's database (`EXTERNAL_POSTGRES_DATABASE`, default `groovemap`) in the backup's
   protected-database list?
2. Which schemas does the backup exclude? Keep the operator's policy. An excluded
   `musicbrainz` schema is reconstructible, but a restore then has no MusicBrainz data until the
   import runs again: plan for a long re-import (about 10 hours and 43 GB of PostgreSQL on the measured host, plus the
   39.6 GB dump; see `docs/homelab.md`, Hardware and sizing).
3. Does restore verification include the GrooveMap database, and when was it last restored to a
   scratch target?
4. Dedicated stores (Neo4j, RabbitMQ, Valkey, and PostgreSQL when not external): is each volume
   backed up? Neo4j, RabbitMQ and Valkey contents are rebuilt by re-import. **User accounts,
   collections, the identity ledger and the admin audit log are not reconstructible from dumps**,
   so the PostgreSQL backup is the only copy.

### Recovery bundle

The bootstrap-generated secrets (JWT key, encryption master key, PostgreSQL, Neo4j, RabbitMQ and
Valkey passwords) cannot be re-created: a new value leaves the restored data unreadable.
`just recovery-manifest` lists what to capture without printing any value: `.env`,
`docker-compose.override.yml`, each `secrets/` file by name, mode, owner and SHA-256 fingerprint,
the deployment commit and its dirty state, the promoted image digests, and the external stores
that need their own backups. It needs python3 3.10 or newer (uv is optional) and writes nothing.
Put those files in one bundle and encrypt it (SOPS with age) before it leaves the host; keep it
separate from the database backups and out of this repository.

Rules: never reset an existing secret (`just secrets-bootstrap` skips existing files, and
`just deploy` stops with exit 3 if one changed); never expose a value; never purge persistent keys
or volumes (`docker compose down -v`, `docker volume rm`, deleting `secrets/`) after a failed
staging. To recover, restore `secrets/` (directory 0700, files 0600), `.env` and the override from
the decrypted bundle before any container starts and before `just secrets-bootstrap`, check out the
pinned commit, restore the data, then run `just deploy --no-wait`.

With an external PostgreSQL or Valkey (`GROOVEMAP_POSTGRES=external`, `GROOVEMAP_VALKEY=external`),
that server's backups, upgrades, restarts and monitoring belong to its operator, and the
PostgreSQL row above is their evidence to record. This stack neither backs it up nor measures
its disk. See [Existing PostgreSQL and Valkey](homelab.md#existing-postgresql-and-valkey).

## Update an infrastructure image

Neo4j, RabbitMQ, and Valkey images are declared directly in `docker-compose.yml`
with a readable tag and immutable digest. PostgreSQL is the exception: `postgres` runs
`ghcr.io/groovemap-music/postgres` (`POSTGRES_IMAGE`), the official `postgres:19-alpine`
plus pgvector. Its base digest is bumped in
[groovemap-music/postgres](https://github.com/groovemap-music/postgres), which publishes a
new release; deployment then promotes that release like any service release
([Promote a service release](#promote-a-service-release)). That repository's CI runs its
`just collation-proof` on every change: a data directory built under the pinned base must read
unchanged. Keep it on Alpine (musl), because a glibc image reorders every `en_US.UTF-8` text
index. An update should include:

- upstream release-note and compatibility review;
- backup and restore validation appropriate to the data store;
- updated tag and matching manifest digest;
- `just check` results;
- a documented rollback image digest;
- an approved maintenance window for the live change.

Major database upgrades may require a purpose-built migration plan. A passing
Compose render does not prove on-disk compatibility. PostgreSQL 18 to 19 has one:
[PostgreSQL 18 to 19 upgrade](postgres-upgrade.md) (`just pg-upgrade`, rehearsed by
`just smoke-pg-upgrade`), a `pg_upgrade --copy` into a new volume with a tested rollback.

RabbitMQ 4.3 dropped the Mnesia metadata store: a node whose `rabbitmq_data`
volume was created under an earlier 4.x release must have every feature flag
from 4.0 through 4.2 enabled (`rabbitmqctl enable_feature_flag all`, which
includes `khepri_db`) before its image is moved to a 4.3 digest. A fresh volume
needs nothing. Valkey upgrades should be validated against a copy of `valkey_data`.

## A refused MusicBrainz dump

`brainzgraphinator` (`musicbrainz-graph-enricher` `v0.8.0` and later) withdraws graph data only for a dump it
applied in full. When it refuses a sweep, its `/health` answers `503` with `unhealthy` and names the stream under
`withdrawal_blocked`, and Docker marks the container `unhealthy` after three failed probes (about 90 seconds).
It withdrew nothing for that stream and keeps consuming and writing. That is **no reason to roll back**, and
**restarting does not clear it**: the refusal is persisted on the stream's `(:MusicBrainzEnricherState)` node, and a
redelivered signal repeats the decision. Read the `reason` in the error log line "Refusing the withdrawal sweep" (it
also carries `data_type`, `version` and the counts):

| Reason | Ends when |
| --- | --- |
| `dead_lettered`, `no_record_count`, `record_count_shortfall` | the next dump of that stream that is applied in full sweeps (withdrawing what the refused dump would have, too) and lifts the block. Replay only dead letters that carry a `dump_version`. |
| `withdrawal_share` | **not by itself** when the removal is genuine: raise `MB_WITHDRAWAL_MAX_SHARE` above the logged share in `.env` and restart before the next dump completes. |

What reacts to `unhealthy`:

- Nothing restarts the container: Docker never restarts one for a failing healthcheck, and its restart policy acts on an exit only.
- `just status` reports `installed, unhealthy` as a finding and exits 0.
- `just deploy` and a bare `docker compose up -d --wait` exit 1 while it lasts. `just deploy` names the unhealthy container and
  prints the command for the rest; by hand, bring the other services up with
  `docker compose up -d --wait --no-deps <services>`. The rest of the stack is not affected.

The evidence, the first-dump case after the upgrade and the rollback to `v0.7.0` are in
[Reading `withdrawal_blocked`](release-records.md#reading-withdrawal_blocked).

## Procedures kept in the release records

These are standing procedures that a release record introduced. They apply today, not only to the window they were written for.

- **Check the application secrets before a deploy:** `just app-secrets-check` (development) or
  `just app-secrets-check-files` (production overlay). `catalog-api` refuses to start on a `JWT_SECRET_KEY` under 32 bytes or
  an `ENCRYPTION_MASTER_KEY` that is not 32 bytes of URL-safe base64. Fix the value, never the check. See
  [Before the upgrade: will the secrets start `catalog-api` `v0.22.0`?](release-records.md#before-the-upgrade-will-the-secrets-start-catalog-api-v0220).
- **Rolling `catalog-api` back after it encrypted Discogs credentials:** keep the same `ENCRYPTION_MASTER_KEY`. See
  [Rolling back `catalog-api` after it encrypted Discogs credentials](release-records.md#rolling-back-catalog-api-after-it-encrypted-discogs-credentials).
- **Ending the MusicBrainz extractor hold:** after the dead-letter check, `docker update --restart=always groovemap-extractor-musicbrainz`.
  See [Dead letters, and ending the extractor hold](release-records.md#dead-letters-and-ending-the-extractor-hold).
- **The pgvector update** that arrives with `postgres` `v19.0.5` cannot be downgraded: see
  [the record](release-records.md#postgres-v1905-pgvector-087-to-100-cannot-be-downgraded).
- **PostgreSQL 19 defaults** (production sets `jit=on`, as on 18; the other changed defaults and what each means here):
  [Promotion of postgres v19.0.0](release-records.md#promotion-of-postgres-v1900-2026-11-30).

## Wave-2 image promotion (identity and activity)

The native-identity and first-party-events program
([ADR 0009](https://github.com/groovemap-music/design/blob/main/docs/adr/0009-native-identity-and-provider-aliases.md),
[ADR 0010](https://github.com/groovemap-music/design/blob/main/docs/adr/0010-first-party-events-consent-and-deletion.md))
changed both `catalog-api` and `database-schema`. Both releases are now cut:
`database-schema` `v0.3.0` and `catalog-api` `v0.2.0` first carried the identity and
activity work. `RELEASED_IMAGE_DIGESTS` in `scripts/check-images.py` now records
`database-schema` `v0.6.0` and `catalog-api` `v0.6.0`, and those manifest digests are
recorded as reviewed there and in
[Recorded release digests](release-records.md#recorded-release-digests) below.

Recording a digest as reviewed is not an instruction to deploy it. Applying
either image to a live environment is a separate operator step: follow
[Promote a service release](#promote-a-service-release) above to update the
target environment's `.env` and obtain approval for that environment.

## Per-source extractor cutover

`extractor-discogs` and `extractor-musicbrainz` consume separate, source-owned
images. `DISCOGS_INGESTION_IMAGE` promotes `discogs-ingestion` and
`MUSICBRAINZ_INGESTION_IMAGE` promotes `musicbrainz-ingestion`. The retired
combined `catalog-ingestion` image and its single `CATALOG_INGESTION_IMAGE`
variable no longer exist. The per-source entrypoints take no `--source`
argument, and the MusicBrainz container no longer polls Discogs health: the two
sources ingest concurrently with no cross-container ordering, lock, or mutual
exclusion. Compose service names, container names, hostnames, the `8000` health
port, data volumes, exchanges, queues, and durable state markers are unchanged
by the split, which is what makes a source-local rollback possible.

The environment `.env` is untracked and is the only place real image values
live. Every value in it must be an immutable `@sha256:<manifest-digest>`
reference; a tag, `latest`, or a floating reference is not a deployment input
and is not a rollback target.

Cut over **one source at a time**, and never run an old and a new producer for
the same source against production exchanges at once — duplicated data and
completion events make parity evidence ambiguous and burn retry budgets.

1. Rehearse the new image against an isolated broker with source-matching
   consumers; compare fixtures, exchange and queue declarations, completion
   ordering, marker restart, health, trigger, and shutdown behavior.
2. Stop that source's extractor and confirm it is no longer publishing.
3. Record the currently deployed digest for that source as the rollback target.
4. Set only that source's variable in `.env` to the new manifest digest.
5. Run `just config` and `just config-prod`, and review the rendered diff.
6. Obtain approval, start the service, and verify health and its consumers.
7. Only then begin the other source's cutover.

Rollback is source-local. Quiesce the new producer for the affected source,
retain its data volume and durable state marker, then restore the recorded
known-good digest for that source alone. A Discogs rollback does not stop
MusicBrainz, or vice versa, unless an independent incident calls for both.

## Post-import identity maintenance

`musicbrainz-sql-loader` attaches a MusicBrainz release, release group, artist, or label to
its Discogs counterpart's native id only when the Discogs alias already resolves; otherwise it
mints a separate native id, and no later reload heals the split. **The Discogs import must
finish — not merely start — before the MusicBrainz import starts**, on the first load and on
every cycle. A read-only measurement on the predecessor system's database (2026-09-25)
found 3,661,734 MusicBrainz entities naming a Discogs counterpart (releases 1,877,974, artists
1,272,211, release groups 347,129, labels 164,420): loading MusicBrainz first could split most
of them across two native ids, while loading Discogs first leaves about 23,409 whose Discogs
target is not yet in the dump, plus new drift every cycle, which the re-attachment job below
heals.

**First load.** Both extractors start extracting immediately when their container starts, and
[Per-source extractor cutover](#per-source-extractor-cutover) is explicit that the two ingest
concurrently with no cross-container ordering, lock, or mutual exclusion — bringing up the full
Compose stack in one `docker compose up` starts `extractor-musicbrainz` alongside
`extractor-discogs`. The MusicBrainz ingestion path (`extractor-musicbrainz` and its two
consumers, `brainzgraphinator` for graph enrichment and `brainztableinator` for PostgreSQL)
therefore sits behind the `musicbrainz` Compose profile, so a plain `up` leaves it out. None
of the three is a dependency of any other Compose service, so nothing else fails to start
without them. Leave `COMPOSE_PROFILES` unset in `.env` for the first load.

`just deploy` automates this whole sequence: it starts the stack without the profile, waits
on the gate described below, then sets `COMPOSE_PROFILES=musicbrainz` and starts MusicBrainz
(see the [homelab guide](homelab.md#the-first-load-discogs-before-musicbrainz)). The manual
steps that follow are what it runs.

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --wait
```

For a local (non-production) stack, drop the two `-f` flags; [Quick
start](quick-start.md#4-start-only-with-operator-approval) shows the production invocation
these follow.

"Extraction finished" is not "import finished": the extractor publishes to RabbitMQ
asynchronously, so the Discogs consumers (`graphinator`, `tableinator`) have to drain too. The
admin panel's extraction history only records admin-*triggered* runs, so it does not cover this
automatic first run. Ask the stack instead (read-only; it only runs queries through
`docker compose exec`, so the host needs no database clients):

```bash
just discogs-import-status --prod                # one report; exit 0 complete, 3 in progress, 2 cannot determine
just discogs-import-status --prod --wait         # poll every 30s (--interval N) until complete
```

Drop `--prod` for a local stack; `-f FILE` (repeatable), `--env-file`, and `-p/--project-name`
pass through to Compose, `--timeout N` bounds `--wait`, and `--json` prints the final report
for a script. Interrupting `--wait` changes nothing, so it is safe to re-run. It reports
complete only when all of these hold for the newest Discogs dump version:

- PostgreSQL `loader_extraction_latch` (`loader = 'discogs'`) has all four `signals`
  (`artists`, `labels`, `masters`, `releases`) **and** `refreshed_at` set. `discogs-sql-loader`
  stamps `refreshed_at` in the transaction that commits its derived-relation pass, so four
  signals without it means that pass is still running or retrying (the report shows the
  `loader_derived_refresh_job` state and last error when there is one).
- Neo4j's `(:ExtractionCompletion {version})` for that same version has all four signals, and
  the graph has not started a newer version than PostgreSQL has.
- The eight `groovemap-discogs-graphinator-*` and `groovemap-discogs-tableinator-*` queues are
  at zero ready and zero unacknowledged messages. Attached consumers are *not* required: both
  consumers cancel their consumers `CONSUMER_CANCEL_DELAY` (300s) after finishing and re-check
  hourly, so a finished import normally shows none. A backlog with no consumer attached is
  called out. Messages in the `.dlq` queues are printed as warnings; they do not gate.

A previous dump's complete rows never count for the current one. A stopped service, a missing
relation or queue, or output the script cannot read is exit 2, never 0. The RabbitMQ
management UI at <http://localhost:15672> (see [Queue monitoring](monitoring.md#queue-monitoring))
and the admin panel's Queue Trends tab show the same queues by hand. Once it reports complete,
deploy the MusicBrainz ingestion path:

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml --profile musicbrainz up -d --wait
```

To keep the path enabled on later `up` runs, set `COMPOSE_PROFILES=musicbrainz` in `.env`.

The graph enricher's post-import maintenance (stub cleanup and aggregate stats) runs detached
after its fourth signal and records no durable completion marker, so the gate cannot see it;
look for `Post-import maintenance complete` in the `graphinator` logs if that matters for the
step you are about to take.

**Later cycles.** `extractor-discogs` and `extractor-musicbrainz` each then run on their own
periodic schedule (`PERIODIC_CHECK_DAYS`: 5 days and 3 days) with the same no-ordering
behavior, so nothing in the stack today keeps a later Discogs cycle ahead of the MusicBrainz
one it should precede — that is a known gap, not something this procedure enforces. The
re-attachment job below heals the resulting drift after the fact, and it runs by itself: this
stack sets `IDENTITY_AUTO_REATTACH_ENABLED=true` on the `api` service, so `catalog-api` re-attaches
and projects once per completed Discogs extraction. Do nothing by hand for a routine cycle. Run
the manual steps only for a dry run, a forced re-run, a failed or interrupted automatic run, or
a stack that sets the switch to `false`, and then once the Discogs import has completed and its
consumer queues have drained, using the same `just discogs-import-status` check as above (or,
for an admin-triggered re-run, the extraction history row reaching `completed`).

The re-attachment job itself is owned by `catalog-api`
([ADR 0014 section 8](https://github.com/groovemap-music/design/blob/main/docs/adr/0014-cross-catalog-edition-candidates.md#8-split-linked-items-catalog-re-attachment-outside-the-matcher),
amended
[2026-09-25](https://github.com/groovemap-music/design/blob/main/docs/adr/0014-cross-catalog-edition-candidates.md#2026-09-25-dependents-guard-replaced-by-the-native-id-merge)).
Then run the `gm_id` projection
([ADR 0009](https://github.com/groovemap-music/design/blob/main/docs/adr/0009-native-identity-and-provider-aliases.md),
amended
[2026-09-25](https://github.com/groovemap-music/design/blob/main/docs/adr/0009-native-identity-and-provider-aliases.md#2026-09-25-superseded-catalog-items-and-native-id-merge)).
See
[`catalog-api`'s README](https://github.com/groovemap-music/catalog-api/blob/main/api/README.md#re-attaching-load-order-split-catalog-items)
for the job's full rule, guards, and lock order.

1. Dry run the census first:

   ```bash
   docker exec groovemap-api catalog-identity-reattach
   ```

   Read the printed per-kind census before applying: `split` and `stale_gm_item_id` items,
   `eligible` (candidates minus guarded), `guarded` by reason, `dependents` by table, and
   `identifier_aliases` (held by candidates, and how many are `contested` — also held by the
   Discogs record).
2. Apply the repair, naming an existing active admin (see
   [Creating an Admin Account](admin-guide.md#creating-an-admin-account)):

   ```bash
   docker exec groovemap-api catalog-identity-reattach --apply --admin-id <admin-uuid>
   ```

   Alternative: `POST /api/admin/identity/reattach` (dry run by default; add `?apply=true` to
   write). Both return `202` with a job id and log the census and, for an applying run, the
   per-kind outcomes. Either path writes one `admin_audit_log` row under that job id first,
   before any identity write, as `identity.reattach.started`; a run whose row cannot be
   written does not start. The row becomes `identity.reattach.apply` when the run finishes, or
   `identity.reattach.failed` when it fails.
3. Then project `gm_id` onto Neo4j so the graph follows the alias table:

   ```bash
   docker exec groovemap-api catalog-identity-projection
   ```

   Alternative: `POST /api/admin/identity/project`.

The automatic watcher below runs this sequence after the first full load and after every
Discogs import, so run it by hand only in the cases listed under **Later cycles** above.
MusicBrainz publishes twice weekly and Discogs monthly, so new MusicBrainz-to-Discogs links
keep arriving ahead of their Discogs targets between Discogs cycles.

**Automatic by default.** `docker-compose.yml` sets `IDENTITY_AUTO_REATTACH_ENABLED: "true"` on
the `api` service (`groovemap-api`), inherited by the production and smoke overlays and
overridable in `docker-compose.prod.yml`'s, so `catalog-api` runs the re-attachment (apply) and then the
`gm_id` projection by itself, once per completed Discogs extraction, detected the same way as
above from `loader_extraction_latch`. `IDENTITY_AUTO_REATTACH_INTERVAL` (seconds, default 300)
sets how often it polls; the watcher idles until the relation exists.
Every replica polls, but a PostgreSQL advisory lock and a handled marker in `admin_audit_log`
keep a run to exactly once per extraction: the watcher writes its row first, before any
identity write, as `identity.reattach.auto.started` (a run whose row cannot be written does
not start), then to `identity.reattach.auto` when it finishes — that row is the durable
handled marker — or to `identity.reattach.auto.failed` when it fails. Neither started nor
failed is the marker, so a failed or interrupted run is retried under a new job id. The
first-load staged deploy and the MusicBrainz-after-Discogs cycle order above still apply — the
switch only replaces the manual `catalog-identity-reattach` / `catalog-identity-projection`
runs above, not the ordering they depend on. See
[`catalog-api`'s README](https://github.com/groovemap-music/catalog-api/blob/main/api/README.md#running-both-automatically-after-each-discogs-import)
for the full design.

The Identity Ledger's views refresh on their own: inline after every applying re-attachment run,
and after loads by the `IDENTITY_LEDGER_REFRESH_ENABLED` poll, which this stack turns on (see
[Identity ledger refresh](configuration.md#identity-ledger-refresh)). Neither path needs a manual step.

Operator notes:

- Safe to re-run: a second run reports the already-repaired and already-guarded items as
  `unchanged`.
- A row left at `identity.reattach.started` or `identity.reattach.auto.started` means the run
  was interrupted or its finalize update failed — check the API logs. Re-run the manual steps
  above yourself; the watcher retries an automatic run on its own, under a new job id. Either
  way the earlier row is untouched, and every supersession that named it as `decision_ref`
  still resolves.
- The exit code reflects only run-level failure. Read the per-item `reattached`, `guarded`,
  `unchanged`, and `failed` counts from the printed report, not the exit code.
- A guarded item — a split native id holding a `discogs` alias, another row's alias, or an
  alias whose source is not `catalog` (guard reasons `shared_native_id` and
  `non_catalog_alias`) — is a real item, not a load-order orphan, and is not a failure to
  retry. Dependents no longer guard: since catalog-api main `e061f7d`, `artifacts` and
  `owned_copies` rows are re-pointed to the survivor and ledgered in `catalog_item_moves`
  (reversible); `user_collections` and `user_wantlists` hold an alias-derived `gm_item_id`
  cache that is recomputed, not moved or ledgered; `observations` are untouched, since they
  reference copies and artifacts. The census reports a dependent item under `will_move`, not
  `guarded`.

## Monthly embedding refresh

[ADR 0013](https://github.com/groovemap-music/design/blob/main/docs/adr/0013-pgvector-catalog-embeddings.md)
adopts pgvector and FastRP graph embeddings for similar-artist retrieval. `analytics-engine`
ships the pipeline that computes them, `analytics-engine-embeddings`
(`insights/embedding_pipeline.py`), as a one-shot entry point rather than a scheduled loop:
"the deployment layer" invokes it once a month, after that month's dump has loaded — this
section is that trigger. No cron or `CronJob` convention exists in this repository; an operator
(or a CI step standing in for one) runs it by hand, the same shape as
[Post-import identity maintenance](#post-import-identity-maintenance) above. Production
scheduling is the homelab's concern, not this repository's.

### Prerequisite: pgvector

The pipeline reads and writes through `public.artist_embeddings` and authenticates as a member
of database-schema's `embedding_pipeline` role — both exist only once `database-schema`'s
initializer runs against a PostgreSQL instance with the `vector` extension installed. This
stack's `postgres` service runs `ghcr.io/groovemap-music/postgres` (`POSTGRES_IMAGE`): the official
`postgres:19-alpine` plus pgvector, published from
[groovemap-music/postgres](https://github.com/groovemap-music/postgres) (gm-deployment-p9ql).
schema-init connects as this stack's superuser, so it creates `vector`, `artist_embeddings` and
`embedding_pipeline` on its next run. A shared server needs the same image, or an equivalent with
pgvector, and an administrator who creates `vector`
([homelab.md](homelab.md#what-groovemap-needs-from-each-server)); until then the wiring below
cannot complete a real run there — `just embeddings-run` fails at authentication or "relation
does not exist", never silently succeeds.

### Provisioning the pipeline's login (once per stack)

ADR 0013's 2026-09-24 amendment: `database-schema` defines `embedding_pipeline` as a `NOLOGIN`
group role — `SELECT` on every relation in the `graph` schema, `SELECT, INSERT, UPDATE, DELETE`
on `public.artist_embeddings` alone, nothing else — and the LOGIN role that is a *member* of it
is "provisioned where credentials live": `deployment` (this repository) for development and CI,
the homelab for the shared production instance.

1. `just secrets-bootstrap` (production) or copying `.env.example` to `.env` (development)
   creates the `EMBEDDING_PIPELINE_POSTGRES_USERNAME`/`_PASSWORD` credential material, the same
   `_FILE` secret convention as every other login in this stack.
2. `just embeddings-provision-login` creates that LOGIN role, if it does not already exist, and
   grants it membership in `embedding_pipeline`. It is idempotent — safe to re-run after every
   dump load — and it is deliberately a no-op (exit 0, with a logged reason) until
   `embedding_pipeline` itself exists, so it never fails `just check`/CI over the pgvector
   dependency above.

### Running the job

Once the prerequisites above are met, after a month's dump has loaded and its consumer queues
have drained (the same RabbitMQ/Queue Trends signal
[Post-import identity maintenance](#post-import-identity-maintenance) uses):

```bash
SOURCE_DUMP_ID=discogs-2026-09 SOURCE_DUMP_DATE=2026-09-01 just embeddings-run
```

`SOURCE_DUMP_ID`/`SOURCE_DUMP_DATE` have no default — the invoker supplies them, since it is the
one that knows which dump just landed, and they become `artist_embeddings.source_dump_id`/
`source_dump_date` on every row the run writes. The job is idempotent per stored
`model_version` (which composes the algorithm version, an edge-set version, and the dump id):
re-running for a dump already recorded under this algorithm is a no-op.

`docker-compose.yml`'s `embeddings` service runs `analytics-engine-embeddings` against the same
released image the always-on `insights` service uses (`ANALYTICS_ENGINE_IMAGE`), with its
entrypoint overridden and no dependency on `api`/`valkey`/`neo4j` — the pipeline talks to
PostgreSQL only. It sits behind Compose's `jobs` profile so `docker compose up` never starts it.
`just embeddings-run` (`scripts/run-embeddings.sh`) runs it as `docker compose --env-file .env
[-f ...] --profile jobs run --rm --no-deps --name groovemap-embeddings-run embeddings`, so the
one-shot gets the same Compose files as the stack it targets:

- With `COMPOSE_FILE` set (in `.env` or the shell), no `-f` is passed and Compose reads the list.
  `just deploy` writes that list for the production stack and with any overlay, so on a
  production host the job runs with the production overlay, and on an external-store host
  (lux) it runs with the production overlay, the external PostgreSQL overlay and the
  override, and gets the `embedding_pipeline` `_FILE` secrets and the `postgres_ca` secret.
- Otherwise it is a dedicated production stack: `docker-compose.yml` +
  `docker-compose.prod.yml`, plus `docker-compose.override.yml` when the host has one, the same
  pair `just deploy` runs.
- `RUN_EMBEDDINGS_STACK=dev` (used only when `COMPOSE_FILE` is unset) runs the development
  stack instead: the base file alone, plus the override when present.

A bare `docker compose` run of the base file is never the production job: it drops the prod
overlay's `_FILE` secrets. The script is covered by `tests/deploy/test_run_embeddings.py`, which
renders the embeddings service rather than running it.

### The post-load operator index step

`embedding_pipeline` holds no DDL privilege and no ownership of `public.artist_embeddings` — it
never builds or rebuilds an index itself. Instead it logs the exact statement an operator (a
human, or an automation step on a different, more privileged credential) runs after the load's
transaction commits:

```sql
CREATE INDEX CONCURRENTLY IF NOT EXISTS <index_name>
ON public.artist_embeddings USING hnsw (embedding halfvec_cosine_ops)
WITH (m = 16, ef_construction = 64)
WHERE model_version = '<model_version>';
```

`<index_name>` and `<model_version>` come from the job's own log line (`_index_name` /
`stored_model_version` in `insights/embedding_pipeline.py`) — copy them verbatim rather than
re-deriving them; `database-schema`'s own `build_artist_embeddings_version_index` computes the
identical statement byte-for-byte and is the function an operator with programmatic access
should prefer over raw SQL. Run it as the stack superuser, never the `embedding_pipeline` login:

Run it detached, not in the foreground. A `CREATE INDEX CONCURRENTLY` build on a ~9M-row model
version runs for over an hour, and an interrupted one (dropped SSH session, killed client) leaves
an `INVALID` index behind that must be dropped before the build can be retried. `nohup` keeps the
psql client alive after the terminal closes, and the log records the outcome:

Set `INDEX_MEM` to the memory this host can give the build; the command refuses to start until you do. There is no number to
paste: the build is serial, so it is the hierarchical graph that has to fit in `maintenance_work_mem`, and a value that is too
small spills to disk and slows to a crawl (see "Memory and `/dev/shm`" below). The lux run, 9M rows on a 125 GiB host, used
`10GB`. As a rule of thumb (the lux figure scaled: about 1 GB per million rows) give it that, and never more than the host has free after Neo4j and
PostgreSQL's `shared_buffers` (a serial build does not need `/dev/shm`, so that limit does not apply).

```bash
INDEX_MEM='<memory for this host>'   # PostgreSQL rejects this placeholder, so the build does not start until you replace it
nohup docker exec groovemap-postgres psql -U groovemap -d groovemap -v ON_ERROR_STOP=1 \
  -c "SET maintenance_work_mem = '${INDEX_MEM}'" \
  -c "SET max_parallel_maintenance_workers = 0" \
  -c "CREATE INDEX CONCURRENTLY IF NOT EXISTS <index_name> ON public.artist_embeddings USING hnsw (embedding halfvec_cosine_ops) WITH (m = 16, ef_construction = 64) WHERE model_version = '<model_version>'" \
  > hnsw-<index_name>.log 2>&1 &
```

`SET max_parallel_maintenance_workers = 0` keeps the build serial; the "Memory and `/dev/shm`"
paragraph below says when parallel workers are safe. The session-level
`SET`s end with the connection, so there is no `RESET` to run.

When the job finishes, confirm the index is valid. `indisvalid` must be `t`:

```bash
docker exec groovemap-postgres psql -U groovemap -d groovemap -tAc \
  "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = '<index_name>'"
```

If it returns `f`, or the log shows an error, drop the broken index with
`DROP INDEX CONCURRENTLY IF EXISTS <index_name>` and rerun the build. Do not query
`catalog-api` against the new `model_version` until `indisvalid` is `t`.

Once `catalog-api` has switched its kNN retrieval to the new `model_version`, retire the
superseded one — index before rows, so the bulk `DELETE` has nothing left to maintain row by
row — via `retire_artist_embeddings_version`, or the equivalent:
`DROP INDEX CONCURRENTLY IF EXISTS <old_index_name>` then
`DELETE FROM public.artist_embeddings WHERE model_version = '<old_model_version>'`.

**Memory and `/dev/shm`.** ADR 0013's own documented `maintenance_work_mem` figure (2 GB) is a
code default, not a sizing recommendation — `gm-analytics-engine-ieu.3` measured a full-scale
build (6.87M rows, `halfvec(128)`, `m = 16`, `ef_construction = 64`) falling into a
disk-spilling slow mode at both settings tried below full speed:

| `maintenance_work_mem` | Result |
| --- | --- |
| 2 GB | Slowed to 15,000–18,000 tuples/minute past about 3.4M of 6,869,453 rows (52.3%); killed after ~1h25m. |
| 4.5 GB | Slowed past about 5.3M rows (77%). |
| 8 GB, with `max_parallel_maintenance_workers = 4` on a 6-CPU host | Full speed throughout: 552.8 s (6,869,453 rows) and 596.1 s (6,896,892 rows). |
| 8 GB, serial (`max_parallel_maintenance_workers = 0`), lux production, 9,152,168 rows | Outgrew memory at 8,847,504 tuples. Total `CREATE INDEX CONCURRENTLY` time 1 h 10 m 56 s (4,255,909 ms). Index 4,976 MB, valid. |

Recommended `maintenance_work_mem` for a model version of about 9M rows is **10GB**, and the build
is **serial** (`max_parallel_maintenance_workers = 0`) unless `/dev/shm` is at least that size.
The lux run above is the reason: at 8 GB, serial, the graph no longer fit in memory near the end
of the build. 10GB has not yet been measured on lux; treat it as the next setting to confirm, and
record the wall time and `indisvalid` result when it runs.

A parallel HNSW build keeps the graph in `/dev/shm`, and it needs `/dev/shm` (or Docker's
`--shm-size`) at least as large as the `maintenance_work_mem` it runs with. The stack's `postgres`
service sets `shm_size` from `POSTGRES_SHM_SIZE` (default `2g`, see
[configuration.md](configuration.md#postgresql-configuration)). Lux's postgres has 4 GB of shm, so
a 10GB build there must stay serial. Only enable parallel workers (`max_parallel_maintenance_workers`
above 0) when `POSTGRES_SHM_SIZE` is raised to at least the chosen `maintenance_work_mem`. These
figures describe this row count on a two-CPU-class host (the `gm-analytics-engine-ieu.3` bench)
and lux's production host, not a value to plan other hosts around. Re-measure on each host.

**First production run (lux, 2026-11-10).** The pipeline ran end to end against a real PostgreSQL
+ pgvector instance for the first time: analytics-engine `eb6eecf9`, deploy `c55e2f9`,
`SOURCE_DUMP_ID=discogs-2026-11`.

| Measure | Result |
| --- | --- |
| Rows written | 9,152,168 |
| Wall time | About 37.5 min |
| Peak container memory | 15.8 GiB (limit 60 GiB) |
| Host available memory, lowest | Never below 43 GiB |
| `artist_embeddings` size | 6,739 MB |

The measured container peak (15.8 GiB) is about twice the 7.6–8.5 GB estimate from
`insights/embeddings.py::estimate_peak_bytes`, so the estimate is too low for this catalog size.
The figure is container memory, not process RSS alone. Report any further run's peak RSS and wall
time to `analytics-engine` (`docs/embeddings.md`), per gm-analytics-engine-ieu.3's follow-up note.

## Nightly similar-artists job

The exact similar-artist lists (`public.artist_similar_artists`) are computed by
`analytics-engine-similar-artists`, not by the monthly embeddings job (leave
`ENABLE_SIMILAR_ARTISTS=false`). The full catalog takes about 34 h at 8 threads (55 h upper bound),
far more than one quiet night, so the job runs in bounded windows and resumes from a checkpoint in
the next one until it publishes. The interface is analytics-engine's
`docs/similar_artists.md`, "Nightly runs"; this section is the deployment side of it.

What this repository provides:

- **The `similar-artists` service** (Compose profile `jobs`, so `docker compose up` never starts it).
  It runs the same digest-pinned `ANALYTICS_ENGINE_IMAGE` as `insights` and `embeddings`, with the
  `embedding_pipeline` login, the PostgreSQL TLS wiring and the `groovemap` network of the
  `embeddings` job, `mem_limit` and `memswap_limit` of 16g, and a `cpus` limit equal to `--threads`. Its command is
  `--spool-dir /spool --max-runtime ${SIMILAR_ARTISTS_MAX_RUNTIME:-19800} --threads
  ${SIMILAR_ARTISTS_THREADS:-8} --status-file /spool/status.json`.
- **The spool volume**, `similar_artists_spool`, with the explicit name
  `groovemap_similar_artists_spool` (not project-prefixed), so a scheduler outside the Compose
  project mounts it by that name. `docker compose down` keeps it; only `down -v` or
  `docker volume rm` removes it, and with it a paused run's checkpoint. Plan for about 3.75 GB of
  lists plus two checkpoint files of about 3.78 GB each at K=50 (the job needs about 11.3 GB free), so
  budget 2x, roughly 25 GB. `data-volume-init` hands the volume to `${UID}:${GID}`, the user the
  job runs as.
- **`just similar-artists-run`**, one window by hand. It exits with the job's own code, unchanged.

### The multi-night cycle

Run the window while the stack is quiet and no extraction, embeddings run or catalog reset is
active:

```bash
just similar-artists-run; echo "exit $?"
```

1. **Start.** Run it once the monthly embeddings job has loaded a `model_version` with no published
   release. With no `--model-version` the job picks that one version; several unpublished versions
   is an exit 2 that asks for one.
2. **Resume.** Run it again with the same volume. A spool whose identity (model, artist count,
   dimensions, K, block size) matches continues from its checkpoint, so a run split over many windows
   gives the same lists as one run. A kill loses at most 30 minutes of work: let `--max-runtime`
   end the window instead.
3. **Finish.** The window that completes the last block writes the lists in one transaction,
   publishes them, retires releases older than the previous one, and removes that version's spool
   directory. Running again is a no-op (`done`, `already_published`).

Tell the outcomes apart by the exit code and the last stdout line (also `/spool/status.json`), a
JSON object with `"kind": "similar_artists_status"`:

| Exit | `status` | Meaning | What to do |
| ---: | --- | --- | --- |
| 0 | `done` | Published by this run, already published, or nothing pending (`model_version: null`) | Nothing until the next month's embeddings |
| 0 | `skipped` | An extraction latch is open or the embeddings run holds its lock; `reason` names it. Nothing was computed | Nothing; the next night checks again |
| 75 | `paused` | The window ended first; the checkpoint is valid (`blocks_done` of `blocks_total`) | Run again in the next window. This is success, not a failure |
| 1 | `failed` | A runtime failure (database error, memory budget, spool lock held, failed publish); `error` says which | Fix the cause, then run again; it resumes |
| 2 | `failed` | Refused before any work (bad arguments, non-persistent spool, missing credentials, ambiguous model) | Fix the configuration |

Read the status with:

```bash
docker compose run --rm --no-deps --entrypoint cat similar-artists /spool/status.json
```

A scheduler must count exit 0 **and** 75 as success. A run can overrun its window by about two
minutes (the block in progress finishes), so set the scheduler's timeout well above
`--max-runtime`.

### Inspecting and clearing the spool

```bash
docker compose run --rm --no-deps --entrypoint ls similar-artists -lR /spool
docker volume inspect groovemap_similar_artists_spool
```

The spool holds one directory per `model_version` (a hash of its name) with `positions.i32`,
`scores.f32`, `meta.json` and `checkpoint.npz`, next to `.lock` and `status.json`. A published version's
directory is removed by the job. To abandon a run and start over (a wrong or superseded
`model_version`, or a corrupt checkpoint), stop any running window, then remove that version's directory
or the whole volume, which needs operator approval because it discards days of compute:

```bash
docker volume rm groovemap_similar_artists_spool   # no container may be using it
```

The next `just similar-artists-run` recreates it empty, owned by `${UID}:${GID}`. Clearing the
spool never touches the database: lists written by an unfinished run roll back with its transaction.

### Rollback

- **A bad published release.** Republish the previous `model_version` with database-schema's
  `publish_artist_embedding_release`; its rows are kept (only releases older than the previous one are
  retired), and `catalog-api` switches back.
- **Stop the job.** Disable the schedule (Cronduit: remove or pause the job; systemd: stop the timer).
  The `similar-artists` service is a one-shot and has no restart policy. Leaving the volume in place keeps the checkpoint,
  and removing it costs only the compute done so far.
- **An image rollback.** `similar-artists` shares `ANALYTICS_ENGINE_IMAGE` with `insights` and
  `embeddings`, so rolling the image back through the normal promotion flow rolls all three back. A
  spool resumes whenever its identity (model, artist count, dimensions, K, block size) still matches.

### Scheduling the nightly run

Cronduit ([SimplicityGuy/cronduit](https://github.com/SimplicityGuy/cronduit)) is the recommended
scheduler: it is a small self-hosted scheduler with a web UI and run history, it starts the job as a
Docker container from a TOML file, it counts a configurable set of exit codes as success, and it can
send a webhook when a run fails or times out. Whatever scheduler you use, four things hold:

- **The window.** Give the job `--max-runtime` and a scheduler timeout above it. The default
  19800 s is 5 h 30 min, under a 6 h 30 min timeout.
- **Exit 75 and `skipped` are success.** 75 (`paused`) is the expected end of most windows and `skipped`
  exits 0. If the scheduler alerts on them, you get a false alarm every night until the catalog is done.
- **Concurrency 1.** The spool is single-writer: the job holds an `flock` on `/spool/.lock`, and a
  second run fails with exit 1. Do not let the scheduler overlap runs (a run that overruns the next
  start time must be skipped, not stacked).
- **The same image and volume.** Use the digest from `ANALYTICS_ENGINE_IMAGE`, never a tag, and the
  `groovemap_similar_artists_spool` volume.

#### Cronduit (recommended)

Run Cronduit from its secure compose variant (`examples/docker-compose.secure.yml`): a
`docker-socket-proxy` sidecar holds the only Docker socket mount and Cronduit reaches it through
`DOCKER_HOST`, never mounting `/var/run/docker.sock` itself. Pin the Cronduit image by digest, bind
its UI to loopback or put it behind your authenticating proxy, and set `TZ` to the host's local time.
A Cronduit instance has one `DOCKER_HOST`, so it must be the one for the Docker host that runs
GrooveMap. Cronduit has no `user` option, so the container runs as the image's user, 1000:1000;
leave `UID`/`GID` at 1000 on that host or the job cannot write the spool.

`success_exit_codes`, `memory` and per-job limits need a Cronduit release that supports them
(cronduit-m76, cronduit-yd2); check `cronduit check` accepts the file before relying on it. Secrets come
from Cronduit's own environment through `${ENV}` references, which Cronduit resolves at parse time and
never stores in clear text: do not write the values into the file.

`[jobs.env]` needs Cronduit **1.3.2 or later**. Cronduit 1.3.1 and earlier accept the `[jobs.env]` table
but never pass its values to a docker job's container (fixed in cronduit `d363a0c`, "pass `[jobs.env]`
values to docker job containers"). The job then starts with no environment and exits 2 in under a second
with `UsageError: EMBEDDING_PIPELINE_POSTGRES_USERNAME, EMBEDDING_PIPELINE_POSTGRES_PASSWORD and
POSTGRES_DATABASE are required`, and its log reports `"environment":"development"`. Cronduit shows the
run as `failed` each night. If the run log shows that message although the variables are set in `[jobs.env]`,
check the Cronduit release first.

```toml
[[jobs]]
name = "similar-artists"
schedule = "0 1 * * *"
image = "ghcr.io/groovemap-music/analytics-engine@sha256:<ANALYTICS_ENGINE_IMAGE digest>"
cmd = ["similar-artists", "--spool-dir", "/spool", "--max-runtime", "19800", "--threads", "8", "--status-file", "/spool/status.json"]
network = "groovemap_groovemap"
volumes = ["groovemap_similar_artists_spool:/spool"]
timeout = "6h30m"
success_exit_codes = [0, 75]
memory = "16g"

[jobs.env]
POSTGRES_HOST = "${GROOVEMAP_POSTGRES_HOST}"
POSTGRES_DATABASE = "groovemap"
PGSSLMODE = "${GROOVEMAP_PGSSLMODE}"
PGSSLROOTCERT = "${GROOVEMAP_PGSSLROOTCERT}"
EMBEDDING_PIPELINE_POSTGRES_USERNAME = "${EMBEDDING_PIPELINE_POSTGRES_USERNAME}"
EMBEDDING_PIPELINE_POSTGRES_PASSWORD = "${EMBEDDING_PIPELINE_POSTGRES_PASSWORD}"
```

- `image` is the digest in `scripts/check-images.py` (`ANALYTICS_ENGINE_IMAGE`), so promoting a
  release means updating this one value too.
- `cmd` starts with the `similar-artists` subcommand, not the `analytics-engine-similar-artists` script.
  Cronduit's `cmd` replaces only the image's CMD and Cronduit has no entrypoint setting, so the job goes
  through the image's `analytics-engine` entrypoint, which dispatches subcommands from analytics-engine
  v0.10.0 (gm-analytics-engine-ej6s). On v0.9.0 that entrypoint ignores its arguments and starts the
  insights server, which would run until the timeout. `--threads` and `--status-file` match the Compose
  `similar-artists` service, so `/spool/status.json` holds the last night's status.
- **Size `--threads` and `cpus` together.** The example is sized for an 8-core host (lux). On a host with
  fewer cores set both to a number it can grant: Docker refuses to create a container whose CPU limit
  exceeds the host's cores ("range of CPUs is from 0.01 to 4.00"). Run time scales roughly inversely with
  threads, so 4 threads take about twice the 34 h of the full catalog at 8. In Compose both come from the
  one setting `SIMILAR_ARTISTS_THREADS` (`just deploy` writes it to `.env` as the host's core count, at most 8, when it is unset); with a scheduler, set the `--threads` value
  and the job's `cpus` to the same number.
- `network` is the stack's Compose network, `<compose project>_groovemap`; `docker network ls` shows it.
  `PGSSLROOTCERT` must be a path that exists inside the job container: mount the CA with an extra `volumes`
  entry, or leave the TLS keys out when the database is on the same Compose network without TLS.
- `19800` s of work plus up to two minutes of overrun leaves about an hour of the `6h30m` timeout
  for process start and the 45 s read; the timeout is the safety net, not the plan.
- Cronduit starts one run per schedule tick. A run still going at 01:00 the next day is a
  failure to look at, not something to stack, so keep the job's concurrency at one.
- Add a webhook on `failed` and `timeout` if you have a receiver; without one, a failed night is
  visible only in Cronduit's UI and in `/spool/status.json`.

#### Alternatives

- **systemd timer.** A `OnCalendar=*-*-* 01:00:00` timer starting a `Type=oneshot` service that runs
  `just similar-artists-run` from the stack directory. Set `SuccessExitStatus=75`, `TimeoutStartSec=6h30m`
  and `SIMILAR_ARTISTS_MAX_RUNTIME=19800`. A oneshot unit is never started twice at once, which gives
  concurrency 1. `Persistent=true` runs a night missed while the host was off.
- **Host cron.** `0 1 * * * cd /srv/groovemap && flock -n /run/groovemap-similar-artists.lock just
  similar-artists-run`. `flock -n` is the concurrency guard. cron has no notion of success codes, so
  treat exit 75 as normal in whatever wrapper mails or logs failures (`just similar-artists-run || [ $? -eq 75 ]`).
- **Ofelia and other Docker-label schedulers.** Define a job-run for the image and volume
  (check the scheduler's documentation for the label names and its no-overlap setting). These
  schedulers generally treat any non-zero exit as failure, so a paused window raises an alert. Wrap the command
  (`sh -c '... ; rc=$?; [ $rc -eq 75 ] && exit 0; exit $rc'`) or use one that supports success codes.
- **Kubernetes CronJob.** A `CronJob` with `concurrencyPolicy: Forbid`, `activeDeadlineSeconds` above 19800,
  a PersistentVolumeClaim of at least 25 GiB mounted at `/spool`, the image by digest and
  `restartPolicy: Never`. Kubernetes counts only exit 0 as success: end the container command with a wrapper that
  maps 75 to 0, or the Job's backoff retries the paused window immediately. Set `memory` requests and limits to 16Gi.

## Media-aware loader upgrade

Promoting the media-aware SQL loader and graph enricher images does not populate
the ADR 0007 canonical `media` block for data that is already stored. Both
release upsert paths gate the rewrite on a changed content hash, and a
re-ingested release that has not changed upstream hashes identically, so
pre-existing rows keep `media` NULL and their release nodes gain no `Medium`,
`MediaFamily`, or `ISSUED_ON`. Nothing backfills them on its own.

After promoting the media-aware images, backfill deliberately:

1. Confirm the promoted `discogs-sql-loader` carries the media backfill fix
   (bead `gm-discogs-sql-loader-3ce.1`). Without it the Discogs path still skips
   hash-identical releases and their `media` stays NULL no matter how often the
   extractor republishes them. The MusicBrainz loader's release upsert always
   writes `media = EXCLUDED.media`, so that source needs no loader change.
2. Record the current row counts of `releases` and `musicbrainz.releases` with a
   non-NULL `media`, as the before figure for the backfill.
3. Obtain approval: a full reprocess republishes every record, so it is a live
   state change with real broker, loader, and store load.
4. Trigger a **force_reprocess** extraction on **both** extractors, one source
   at a time, from the admin panel (see [Admin guide](admin-guide.md)). Forcing
   the run is what matters: it reprocesses every file regardless of the existing
   state markers, so the media-aware loaders and enrichers see each pre-existing
   release again and write its media block.
5. Verify the backfill: `releases.media` and `musicbrainz.releases.media` are
   non-NULL for a sample of pre-upgrade releases, the counts from step 2 have
   risen to the expected totals, and Neo4j carries `Medium`, `MediaFamily`,
   `IN_FAMILY`, `ISSUED_ON`, and `Release.media_families` for those releases.

Run one source's force_reprocess to completion before starting the other, so a
failure is attributable and the retry budget is not spent twice at once.

## Identifier lookup smoke prerequisites

`just smoke-media` asserts two records against one published release event. The
[ADR 0007](https://github.com/groovemap-music/design/blob/main/docs/adr/0007-canonical-media-taxonomy.md)
media block reaching both stores is the first, and the catalog-identifiers path
of
[ADR 0011](https://github.com/groovemap-music/design/blob/main/docs/adr/0011-catalog-identifiers-and-manufacturing-credits.md)
is the second: the event's `identifiers` and `companies` blocks and its country
have to become a `provider_aliases` row keyed on the release's native id, a
`CREDITED_TO` edge to a `Company` node, a `Release.country` property, and an
answer from `GET /api/lookup/barcode/{value}`.

The required identifier-capable images are now recorded in
[Recorded release digests](release-records.md#recorded-release-digests). Run `just smoke-media`
against an untracked digest-pinned environment file in its disposable project
to verify the probes before promoting any image to a live environment.

| Wave | Variable | What the probes need from it |
| --- | --- | --- |
| 2 | `DATABASE_SCHEMA_IMAGE` | The `data->'identifiers'` and `data->'companies'` GIN indexes, and the `Release.country` range index. |
| 2 | `DISCOGS_SQL_LOADER_IMAGE` | Minting the `barcode`, `catalog_number`, and `matrix` aliases against the release's `gm_item_id`. |
| 2 | `DISCOGS_GRAPH_ENRICHER_IMAGE` | The `Company` nodes, the `CREDITED_TO` edges, and `Release.country`. |
| 3 | `CATALOG_API_IMAGE` | `GET /api/lookup/{provider}/{value}` for the `barcode` and `catalog_number` namespaces. |

Two things this run does **not** need. It needs no producer image: it publishes
the producers' promoted contract fixtures itself rather than extracting a dump,
so the identifiers and companies blocks it asserts are the ones the promoted
fixture in `config/media-smoke/` carries, recorded in `config/provenance.json`.
And it needs no MusicBrainz-side change: ADR 0011's MusicBrainz work writes
`mb_country` on releases the Discogs enricher already created, which these
probes do not assert.

The run publishes the catalog API on `127.0.0.1:18005` for the duration, because
the lookup hop is the only thing that shows a minted alias actually resolves.
Override the port with `SMOKE_MEDIA_API_PORT` when 18005 is taken. As with every
smoke recipe here, the stack is disposable, runs under its own Compose project
name, and is destroyed with its volumes on exit; recording a digest as reviewed
is not an instruction to deploy it.

## Activity partitions and retention

`catalog-api` owns partition creation for the two append-only, month-partitioned
tables [ADR 0010](https://github.com/groovemap-music/design/blob/main/docs/adr/0010-first-party-events-consent-and-deletion.md)
adds, `activity.events` and `activity.impressions`. At startup it ensures the
current and next calendar month's partitions exist for both tables
(`api.activity.ensure_startup_partitions`), and on every write it ensures the
partition for that event's or impression's own month
(`api.activity._ensure_partition`); both call the
`activity.ensure_month_partition` function `database-schema` declares, so a
write into a month with no partition creates it rather than failing or landing
in the `_default` partition. No scheduler is involved: deployment has no
periodic-job primitive today, and partition creation needs none.

### Retention is deferred

ADR 0010 explicitly defers retention periods per table and per purpose, and the
partition-drop schedule that would implement them, to a future decision. Until
that decision is filed and a bead cuts it, no partition is dropped on a
schedule, and none should be dropped manually except by operator approval under
the procedure below.

### Manual partition drop procedure

Once a retention period is decided, or a partition needs manual removal for
another operator-approved reason:

1. Identify the month partition by name: `activity.events_y<YYYY>m<MM>` or
   `activity.impressions_y<YYYY>m<MM>` — the format
   `activity.ensure_month_partition` builds, for example
   `activity.events_y2026m01`.
2. Verify the partition carries no retention hold: confirm the month is fully
   outside the approved retention period and that no open erasure, export, or
   legal-hold request references data in it.
3. Obtain operator approval for the exact partition and environment.
4. `DROP TABLE activity.<table>_y<YYYY>m<MM>;`. This is a DDL statement, not a
   row-level `DELETE`, so the `activity_events_reject_mutation` /
   `activity_impressions_reject_mutation` immutability trigger
   (`BEFORE UPDATE OR DELETE ... FOR EACH ROW`, declared in
   `database-schema`'s `postgres.py`) does not fire and does not block it: the
   trigger guards row-level mutation of live rows, and dropping a whole
   partition table is a schema operation it was never declared to intercept.
   Partition-level removal, not row deletion, is the retention mechanism ADR
   0010 describes.
5. For an `activity.events` partition, immediately run
   `SELECT activity.purge_idempotency_keys('<dropped partition upper bound>');`,
   for example `'2026-02-01 00:00:00+00'` after dropping `activity.events_y2026m01`
   (the bound is the exclusive first instant of the next month). The statement
   returns how many keys it removed. It is needed because
   `activity.event_idempotency`, the table that dedupes a retry across partitions,
   is a plain non-partitioned table: `DROP TABLE` fires no row trigger, so the keys
   the dropped month's events held stay behind. The function deletes only keys with
   `occurred_at` before the bound whose event is no longer stored, so it can never
   release a key that still dedupes. Until it runs, a retry under a dropped
   event's key is stored afresh, so the dedup window is the retention window.
   Dropping an `activity.impressions` partition needs no purge: impressions hold
   no idempotency key.
6. Record the dropped partition, its date range, its row count if known, the
   number of keys purged, and the approval in the maintenance record.

This procedure is independent of the per-user erasure path (see
`just smoke-erasure` below): erasure hard-deletes a single subject's rows under
a session-local trigger bypass regardless of retention status, while a
partition drop removes a whole month for every subject once retention allows
it.
Erasure also releases the subject's idempotency keys without any step here:
`database-schema` deletes a key when the event holding it is deleted, and removes
the subject's keys that name no stored event when the pseudonym link goes
(`just smoke-erasure` asserts `activity.event_idempotency` holds no rows for the
erased subject). The key table and the purge function arrive with `database-schema` `v0.5.0`
(the pinned release; earlier releases lack them).

## Catalog reset

A full reset of imported data with one fresh ingest is a separate, operator-approved procedure:
see [Catalog reset and fresh ingest](catalog-reset.md).

## One-time data migrations

The retained scripts default to read-only counts and require `--apply` to
mutate data:

```bash
scripts/cleanup-implausible-years.sh
scripts/compute-label-stats.sh
scripts/migrate-master-year-to-int.sh
```

Before approval, review the script, target, backup, affected-record count,
expected duration, validation query, and rollback. CI never invokes mutation.

## Promoted extraction rules

`discogs-ingestion` owns the editable extraction rules. ADR 0005 assigned this
ownership to it, retiring the combined `catalog-ingestion` repository. Deployment
carries the runtime copy and `config/provenance.json`, which records the producer
commit and source/promoted hashes. Update them together from a reviewed producer
commit; `scripts/check-images.py` rejects a mismatched promoted hash.

## Environment changes

The following operations require explicit approval because they change live
state:

- `just smoke`, `just smoke-infra`, `just smoke-media`, `just smoke-erasure`, `just smoke-released`, `just smoke-released-fixture`, `just smoke-pg-upgrade`, or `just down`;
- `just pg-upgrade run`, `cutover` or `rollback` ([PostgreSQL 18 to 19 upgrade](postgres-upgrade.md));
- `docker compose up`, `restart`, `stop`, `down`, or `scale`;
- database restore, vacuum policy changes, queue deletion, or cache flush;
- data migration with `--apply`;
- a `force_reprocess` extraction trigger, including the media backfill above;
- secret rotation;
- performance testing.

Capture a pre-change snapshot, exact commands, image digests, validation
results, and rollback outcome in the maintenance record.

`just smoke-erasure` starts its own disposable Compose stack (own project
name, own subnet), registers a throwaway account, exports and erases it, and
asserts the ADR 0010 export and deletion claims hold across PostgreSQL,
Neo4j, and Valkey before tearing the stack and its volumes down. It needs an
operator-approved `.env` with every `*_IMAGE` variable pinned to an approved
digest, the same requirement `just smoke-media` has. See
[The erasure and export assertion](testing-guide.md#the-erasure-and-export-assertion)
for what it seeds, asserts, and its optional `SMOKE_ERASURE_*` knobs.
`just check` and CI never run it.

## Review checklist

- [ ] Repository gate passes.
- [ ] Every internal image uses its owning repository name and a manifest digest.
- [ ] Infrastructure images remain digest-pinned.
- [ ] Base and production Compose renders were reviewed.
- [ ] No secret, `.env`, auth, volume, backup, or performance artifact is staged.
- [ ] Backup and rollback evidence exists for stateful changes.
- [ ] The operator approved the exact target and action.
- [ ] Post-change health and application behavior were verified.
