# syntax=docker/dockerfile:1.7

# Built from source because the upstream binaries ship Go < 1.27.5 and x/net < 0.64.0
# (CVE-2026-97044 and others). Go back to the upstream images once they are fixed.
FROM golang:1.27.5-trixie@sha256:261318a21dda88645cf53c3b637541e430b830b17fe6254b4efad80d352934d2 AS go
ENV CGO_ENABLED=0 GOTOOLCHAIN=local
SHELL ["/bin/bash", "-euo", "pipefail", "-c"]

FROM go AS prometheus
ARG PROMETHEUS_VERSION=3.17.0
ARG PROMETHEUS_COMMIT=09044a3c117f4690a75518ae0ef591a9c7181939
WORKDIR /src
ADD --checksum=sha256:7ccce00ce1179e1b9efb28c82b63b6bed11b6503be9a371cb364f6be9cb84d01 \
    https://github.com/prometheus/prometheus/releases/download/v${PROMETHEUS_VERSION}/prometheus-web-ui-${PROMETHEUS_VERSION}.tar.gz /tmp/web-ui.tar.gz
RUN git clone -q --depth 1 --branch "v${PROMETHEUS_VERSION}" https://github.com/prometheus/prometheus . \
    && test "$(git rev-parse HEAD)" = "${PROMETHEUS_COMMIT}" \
    && tar -xzf /tmp/web-ui.tar.gz -C web/ui \
    && scripts/compress_assets.sh \
    && go get golang.org/x/net@v0.64.0 \
    && v=github.com/prometheus/common/version \
    && go build -trimpath -tags netgo,builtinassets -o /bin/ \
        -ldflags "-s -w -X ${v}.Version=${PROMETHEUS_VERSION} -X ${v}.Revision=${PROMETHEUS_COMMIT} -X ${v}.Branch=HEAD" \
        ./cmd/prometheus ./cmd/promtool

FROM go AS prometheus-mcp
ARG PROMETHEUS_MCP_VERSION=0.19.0-rc.0
ARG PROMETHEUS_MCP_COMMIT=7c35348e536816c4b793366b0268825dc66b05b1
WORKDIR /src
RUN git clone -q --depth 1 --branch "v${PROMETHEUS_MCP_VERSION}" https://github.com/prometheus/prometheus-mcp . \
    && test "$(git rev-parse HEAD)" = "${PROMETHEUS_MCP_COMMIT}" \
    && make docs \
    && test -d cmd/prometheus-mcp/external/docs/docs \
    && go get golang.org/x/net@v0.64.0 \
    && v=github.com/prometheus/common/version \
    && go build -trimpath -o /bin/ \
        -ldflags "-s -w -X ${v}.Version=${PROMETHEUS_MCP_VERSION} -X ${v}.Revision=${PROMETHEUS_MCP_COMMIT} -X ${v}.Branch=HEAD" \
        ./cmd/prometheus-mcp

FROM ghcr.io/l480/oura-exporter:0.5.10@sha256:24099cbe69e59c9fb7090eba3265cb1298f1762d50afb95651a76166e8839d32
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
