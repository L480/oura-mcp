# Security Policy

## Supported versions

Only the latest published release (image tags `latest` / `X.Y.Z`) is supported with security
fixes. There is no LTS branch.

## Reporting a vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities. Report privately via
[GitHub Security Advisories](https://github.com/L480/oura-mcp/security/advisories/new).

Expect an initial response within a few days. Vulnerabilities in oura-exporter, Prometheus or
prometheus-mcp themselves belong to those projects; this repository only bundles them.

## Threat model of a deployment

The volume holds personal health data and a long-lived Oura credential, and the MCP endpoint
serves that data. The deployment, not just the code, is part of the security surface:

- **The MCP endpoint is unauthenticated unless `PROMETHEUS_MCP_WEB_CONFIG_FILE` is set**, and it
  returns any stored health data to whoever reaches it. Bind it to localhost or a private network,
  as the compose example does (`127.0.0.1:8080`), or require basic auth/TLS via the web config.
- **The Prometheus API listens on loopback inside the container** by default and has no admin or
  lifecycle API. `PROMETHEUS_LISTEN_ADDRESS=0.0.0.0` would expose an unauthenticated API, including
  remote write, to everything that reaches the port; do not publish it.
- **The MCP server has no write tools enabled**: no snapshot, delete or reload tools.
- **The volume holds a single-use Oura refresh token.** Run one instance per volume and never copy
  it; a copy makes the next token refresh fail for one of the two. Protect the volume and every
  backup of it. If it leaks, revoke the application's access in the Oura account settings.
- **Prefer `OURA_CLIENT_SECRET_FILE`** over `OURA_CLIENT_SECRET`: environment variables are visible
  through `docker inspect`, a mounted file is not.
- **The container is hardened by default**: non-root user (UID 6872), read-only root file system,
  no capabilities, `no-new-privileges`. The only writable path is `/data`.
