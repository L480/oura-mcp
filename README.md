# oura-mcp

[![CI](https://github.com/L480/oura-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/L480/oura-mcp/actions/workflows/ci.yml)
[![GHCR](https://img.shields.io/badge/ghcr.io-l480%2Foura--mcp-blue?logo=github)](https://github.com/L480/oura-mcp/pkgs/container/oura-mcp)

One container with [oura-exporter](https://github.com/L480/oura-exporter), a Prometheus and the
official [Prometheus MCP server](https://github.com/prometheus/prometheus-mcp). Log in to Oura once,
then ask Claude about your sleep, readiness and heart rate; the data stays in the container volume.

## Quick start

1. Create an application at the [Oura developer portal](https://cloud.ouraring.com/oauth/applications)
   with the redirect URI `http://localhost:8000/callback`. An existing application works: one
   application serves any number of accounts.
2. `cp .env.example .env` and set `OURA_CLIENT_ID` and `OURA_CLIENT_SECRET`.
3. Log in, optionally importing history first (use the first day you wore the ring):
   `docker compose run --rm -it oura-mcp backfill --start 2025-01-01`. Without history:
   `docker compose run --rm -it oura-mcp`, open the link, approve, paste the URL you land on, then
   Ctrl-C.
4. `docker compose up -d`
5. `claude mcp add --transport http oura http://127.0.0.1:8080/mcp`

A second Oura account needs its own instance and volume, not a second login in the same one.

## What's in it

`oura-exporter` pushes every Oura data point with its real measurement time into the embedded
Prometheus, which keeps it for 100 years by default. The MCP server answers PromQL queries on that
data and exposes read-only tools only (no snapshot, delete or reload). For the metrics see the
[oura-exporter README](https://github.com/L480/oura-exporter#metrics); the exporter's own health
metrics are scraped as `job="oura-exporter"`.

`docker compose run --rm -it oura-mcp backfill --start YYYY-MM-DD [--end YYYY-MM-DD]` imports
history older than the exporter's lookback window (`OURA_LOOKBACK_DAYS`, default 3). Stop the
service first, the exporter allows one process per data directory.

## Exposing the MCP endpoint

The endpoint has no authentication by default and returns all stored health data to whoever reaches
it. Keep it on loopback or a private network. To expose it, set `PROMETHEUS_MCP_WEB_CONFIG_FILE` to
an [exporter-toolkit web config](https://github.com/prometheus/exporter-toolkit/blob/master/docs/web-configuration.md)
(basic auth, TLS) mounted into the container. An MCP gateway such as Cloudflare's MCP server portal
can send the `Authorization` header.

## Configuration

Set in `.env`, see [`.env.example`](.env.example).

| Variable | Default | Meaning |
| --- | --- | --- |
| `OURA_CLIENT_ID`, `OURA_CLIENT_SECRET` | required | Oura application credentials (`OURA_CLIENT_SECRET_FILE` works too). |
| `PROMETHEUS_RETENTION` | `100y` | How long Prometheus keeps the data. |
| `PROMETHEUS_LISTEN_ADDRESS` | `127.0.0.1:9090` | Prometheus API inside the container. `0.0.0.0` exposes an unauthenticated API including remote write. |
| `PROMETHEUS_MCP_WEB_LISTEN_ADDRESS` | `:8080` | MCP endpoint, path `/mcp`. |
| `PROMETHEUS_MCP_WEB_CONFIG_FILE` | unset | Basic auth / TLS for the MCP endpoint. |
| `PROMETHEUS_MCP_MCP_TOOLS` | read-only set | Replaces the enabled MCP tools (a list of tool names or `all`/`core`). |
| `TZ` | `UTC` | Decides where a day ends for the daily values. |

Every other [oura-exporter option](https://github.com/L480/oura-exporter/blob/main/.env.example)
and every `PROMETHEUS_MCP_*` flag works as well. `OURA_REMOTE_WRITE_URL` is preset.

## Versions

The image is a pinned `ghcr.io/l480/oura-exporter` release with Prometheus and prometheus-mcp
binaries added on top; no exporter code is copied. Dependabot bumps all three base images.
