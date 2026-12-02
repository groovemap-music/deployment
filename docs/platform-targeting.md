# Platform Targeting Configuration

This document explains how the deployment repository handles CPU architectures. It builds no images and installs no
service packages, so platform targeting here is about which image manifests an environment promotes and which
architecture each container runs on.

## Internal GrooveMap images

Each source repository builds and publishes its own image as a multi-arch index listing `linux/amd64` and
`linux/arm64`, so an arm64 homelab runs the whole stack natively. `RELEASED_IMAGE_DIGESTS` pins each release's
**index digest**, never a per-platform manifest digest: a per-platform digest runs on that platform only.
`scripts/check-images.py` records the platforms each pinned index lists (`RELEASED_IMAGE_PLATFORMS`) and refuses a
pin whose index lacks `linux/amd64` or `linux/arm64`. When promoting a release, resolve the index digest and verify its
platforms (see [Promote a service release](maintenance.md#promote-a-service-release)). An override may not pin a
`platform` on any service.

## Third-party images

Database, broker, cache, exporter, and telemetry images in `docker-compose.yml` must be pinned to the **multi-arch
index digest of a platform-neutral tag**, so every engine pulls its native build. `scripts/check-images.py`
(`PLATFORM_TAG_SUFFIX`) rejects a tag that names one architecture, such as `0.162.0-386` or `v1.2.3-arm64`: that tag
resolves to a single-platform manifest whose digest runs on that platform only. Variant suffixes such as `-alpine` or
`-community` are not platforms and stay valid.

The check exists because Dependabot once proposed a single-platform `-386` collector tag; the pinned `linux/386`
binary segfaulted at startup on an arm64 engine.

## Disposable smoke stacks

No smoke overlay (`docker-compose.smoke.yml`, `docker-compose.media-smoke.yml`, `docker-compose.erasure-smoke.yml`,
`docker-compose.released-fixture-smoke.yml`) names a platform, and `DOCKER_DEFAULT_PLATFORM` must be unset: every
service runs the host's native architecture. The one exception is `docker-compose.pg-upgrade-smoke.yml`
(`just smoke-pg-upgrade`), whose postgres stays `linux/amd64` because the rehearsal upgrades from `postgres` v18.6.1,
which is published for that platform only.

## Validation toolchain

`just check` runs on the host. `.mise.toml` pins Python, uv, just, and gitleaks, and `uv.lock` is a universal lock for
the validation dependencies in `pyproject.toml`; it carries no `[tool.uv] environments` restriction because nothing in
this repository is installed into an image.

## References

- [Docker multi-platform images](https://docs.docker.com/build/building/multi-platform/)
- [Container image standards](dockerfile-standards.md)
