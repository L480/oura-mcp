# syntax=docker/dockerfile:1.7

FROM prom/prometheus:v3.17.0@sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c AS prometheus
FROM ghcr.io/prometheus/prometheus-mcp:v0.19.0-rc.0@sha256:5f482413be181560d454b88458f8e4ce65c0713501ef827d314ec267ebc71d84 AS prometheus-mcp
FROM ghcr.io/l480/oura-exporter:0.5.8@sha256:de75e94fcc4ef8da7fc00c6f24fa6e20baee509ec7af110a122e607a8b0f81a9
ARG VERSION=0.0.0
COPY --from=prometheus /bin/prometheus /bin/promtool /usr/local/bin/
COPY --from=prometheus-mcp /bin/prometheus-mcp /usr/local/bin/
COPY prometheus.yml /etc/oura-mcp/prometheus.yml
COPY supervisor.py /usr/local/lib/oura-mcp/supervisor.py
ENV OURA_MCP_VERSION=${VERSION} \
    OURA_REMOTE_WRITE_URL=http://127.0.0.1:9090/api/v1/write \
    LISTEN_ADDRESS=127.0.0.1 \
    PROMETHEUS_MCP_WEB_LISTEN_ADDRESS=:8080 \
    PROMETHEUS_MCP_PROMETHEUS_TIMEOUT=50s
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=15s --start-period=60s --retries=3 \
    CMD ["python", "/usr/local/lib/oura-mcp/supervisor.py", "--healthcheck"]
ENTRYPOINT ["python", "/usr/local/lib/oura-mcp/supervisor.py"]
