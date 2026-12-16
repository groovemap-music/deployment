# Security policy

## Reporting a vulnerability

Report vulnerabilities privately through GitHub security advisories:
use the **Report a vulnerability** button on the repository's **Security** tab
(<https://github.com/groovemap-music/deployment/security/advisories/new>).

Please do not open a public issue, pull request or discussion for a vulnerability, and do not
include real credentials, `.env` contents or private hostnames in a report. Describe the
affected file or recipe, the steps to reproduce it and the impact. We acknowledge a report
within a few days and tell you when a fix is released.

## Scope

This repository owns GrooveMap's whole-stack deployment configuration: the Compose files, the
production overlay, the `just` recipes and `scripts/`. Report here when the configuration
exposes a service, leaks a secret or weakens a hardening setting. Vulnerabilities in a GrooveMap
service itself belong to that service's repository.

## Supported versions

This repository is unversioned. Only the current `main` is supported. Follow the
[CHANGELOG](CHANGELOG.md) when you upgrade.
