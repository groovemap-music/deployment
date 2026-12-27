# Changelog

What changed in this deployment repository, and what to do about it when you run GrooveMap on
your own host. This repository is unversioned, so entries are dated; newest first. To upgrade,
follow [Upgrading an existing deployment](docs/homelab.md#upgrading-an-existing-deployment):
`git pull`, `just env-init`, `just deploy`. Report vulnerabilities as described in
[SECURITY.md](SECURITY.md).

## 2026-12-26

- **Every GrooveMap image moves to the 2026-12-26 release set.** Read
  [The 2026-12-26 release set](docs/homelab.md#the-2026-12-26-release-set) before you upgrade.
- **The extractors delete old dumps.** Copy any dump you want to keep first. Discogs keeps two
  complete versions (`DISCOGS_KEEP_VERSIONS`), MusicBrainz one (`MUSICBRAINZ_KEEP_VERSIONS`).
- **The extractors need trigger tokens.** Run `just secrets-bootstrap` after `git pull`; it adds
  the two token files and changes nothing else.
- **Self-service sign-up is closed** unless you set `REGISTRATION_ENABLED=true`.
- **`NLQ_MODEL` now defaults to catalog-api's own model.** Remove a pinned
  `claude-sonnet-4-20250514` from `.env`: with NLQ on, the API no longer starts with it.
- **Behind a reverse proxy,** set `EXPLORE_FORWARDED_ALLOW_IPS` and `EXPLORE_PUBLIC_URL`, and make
  the proxy keep the console's `Host` header unchanged.

## 2026-12-16

- **Production containers no longer receive development credentials.** Nothing to do beyond the
  normal upgrade.
- **Generated secrets** are always created with `python3`, are never empty, and are mode 0600.
  `just deploy` refuses a `secrets/` file that still holds a public `secrets.example`
  placeholder (`your-...-here`). Replace any such file with a generated secret.

## 2026-12-15

- **PostgreSQL is sized from host memory**, so the memory budget fits a 16 GB host.
  `just deploy` writes the sizing to `.env`; nothing to do.
- **`just env-init` completes a `.env` that has no image pins** instead of keeping it as it was.

## 2026-12-14

- **PostgreSQL, Neo4j and RabbitMQ listen on loopback only in production.** If another machine
  connects to them, set `DATA_BIND_ADDRESS` in `.env` before you redeploy, or use an SSH tunnel.
- **`just deploy` owns `COMPOSE_FILE`** for the production stack. Leave the line it writes in
  `.env` alone, so a bare `docker compose` command targets the same files.
- **Database and broker passwords are passed to clients in the environment, never on a command
  line.**

## Earlier changes that need care on your install

- **PostgreSQL 19.** If your bundled PostgreSQL holds version 18 data, do the
  [PostgreSQL 18 to 19 upgrade](docs/postgres-upgrade.md) in a maintenance window first. Until
  then `just deploy` stops before starting anything.
- **Grafana runs as your user.** An older `grafana_data` volume needs a one-time re-own; see
  [Grafana now runs as your user](docs/homelab.md#grafana-now-runs-as-your-user).
- **`/logs` is a tmpfs.** Read logs with `docker compose logs <service>`; the old `*_logs` volumes
  stay on disk until you remove them. See
  [`/logs` is now a tmpfs](docs/homelab.md#logs-is-now-a-tmpfs-any-host-uid-works).
- **MusicBrainz sits behind the `musicbrainz` Compose profile.** `just deploy` sets
  `COMPOSE_PROFILES` for an existing MusicBrainz deployment; otherwise add it to `.env`.
