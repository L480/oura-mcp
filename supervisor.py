"""Runs Prometheus, the Prometheus MCP server and oura-exporter in one container."""

from __future__ import annotations

import argparse
import datetime
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

DATA_DIR = "/data"
PROMETHEUS_CONFIG = "/etc/oura-mcp/prometheus.yml"
READY_TIMEOUT = 120.0
STOP_GRACE = 20.0
CHECK_TIMEOUT = 5.0
DEFAULT_TOOLS = (
    "alertmanagers",
    "build_info",
    "config",
    "exemplar_query",
    "flags",
    "healthy",
    "list_alerts",
    "list_rules",
    "list_targets",
    "ready",
    "runtime_info",
    "targets_metadata",
    "tsdb_stats",
    "wal_replay_status",
)
WILDCARD_HOSTS = ("", "0.0.0.0", "::", "[::]")


@dataclass(frozen=True)
class Binaries:
    prometheus: Sequence[str] = ("prometheus",)
    prometheus_mcp: Sequence[str] = ("prometheus-mcp",)
    exporter: Sequence[str] = ("oura-exporter",)
    promtool: Sequence[str] = ("promtool",)


@dataclass
class Settings:
    binaries: Binaries = field(default_factory=Binaries)
    data_dir: str = DATA_DIR
    prometheus_config: str = PROMETHEUS_CONFIG
    ready_timeout: float = READY_TIMEOUT
    stop_grace: float = STOP_GRACE
    poll_interval: float = 0.2


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def probe_address(listen: str) -> tuple[str, int]:
    """Host and port to connect to for a listen address like `:8080` or `[::1]:9090`."""
    lines = listen.strip().splitlines()
    host, sep, port = (lines[0] if lines else "").rpartition(":")
    if not sep or not port.isdigit():
        raise ValueError(f"invalid listen address: {listen!r}")
    if host in WILDCARD_HOSTS:
        host = "127.0.0.1"
    return host.strip("[]"), int(port)


def url_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def prometheus_listen(env: Mapping[str, str]) -> str:
    return env.get("PROMETHEUS_LISTEN_ADDRESS") or "127.0.0.1:9090"


def prometheus_base_url(env: Mapping[str, str]) -> str:
    host, port = probe_address(prometheus_listen(env))
    return f"http://{url_host(host)}:{port}"


def prometheus_argv(env: Mapping[str, str], settings: Settings) -> list[str]:
    return [
        *settings.binaries.prometheus,
        f"--config.file={settings.prometheus_config}",
        f"--storage.tsdb.path={settings.data_dir}/prometheus",
        f"--storage.tsdb.retention.time={env.get('PROMETHEUS_RETENTION') or '100y'}",
        f"--web.listen-address={prometheus_listen(env)}",
        "--web.enable-remote-write-receiver",
    ]


def mcp_argv(env: Mapping[str, str], settings: Settings) -> list[str]:
    argv = [
        *settings.binaries.prometheus_mcp,
        "--mcp.transport=http",
        f"--prometheus.url={prometheus_base_url(env)}",
        "--no-docs.auto-update",
    ]
    if not env.get("PROMETHEUS_MCP_MCP_TOOLS"):
        argv.extend(f"--mcp.tools={tool}" for tool in DEFAULT_TOOLS)
    return argv


def exit_code(returncode: int) -> int:
    return returncode if returncode >= 0 else 128 - returncode


def spawn(argv: Sequence[str], *, inherit_stdin: bool) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        list(argv), stdin=None if inherit_stdin else subprocess.DEVNULL
    )


def terminate_all(
    children: Mapping[str, subprocess.Popen[bytes]], grace: float
) -> None:
    for child in children.values():
        if child.poll() is None:
            try:
                child.terminate()
            except ProcessLookupError:
                pass
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline and any(
        c.poll() is None for c in children.values()
    ):
        time.sleep(0.05)
    for child in children.values():
        if child.poll() is None:
            try:
                child.kill()
            except ProcessLookupError:
                pass
            child.wait()


def supervise(
    children: Mapping[str, subprocess.Popen[bytes]],
    stop: threading.Event,
    settings: Settings,
) -> int:
    code = 0
    while True:
        if stop.is_set():
            code = 0
            break
        exited = [
            (n, c.returncode) for n, c in children.items() if c.poll() is not None
        ]
        if exited:
            name, returncode = exited[0]
            log(f"{name} exited with code {returncode}")
            code = exit_code(returncode)
            break
        stop.wait(settings.poll_interval)
    terminate_all(children, settings.stop_grace)
    return code


def wait_ready(
    url: str,
    prometheus: subprocess.Popen[bytes],
    stop: threading.Event,
    settings: Settings,
) -> bool | int:
    """True when ready, False when stopped, or the exit code if Prometheus died."""
    waited = 0.0
    while waited < settings.ready_timeout:
        if stop.is_set():
            return False
        if prometheus.poll() is not None:
            log(f"prometheus exited with code {prometheus.returncode}")
            return exit_code(prometheus.returncode) or 1
        if http_ok(url):
            return True
        stop.wait(0.5)
        waited += 0.5
    log(f"prometheus not ready after {settings.ready_timeout:.0f}s")
    return 1


def http_ok(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=CHECK_TIMEOUT) as response:
            return bool(response.status == 200)
    except (urllib.error.URLError, OSError, ValueError):
        return False


def run(
    env: Mapping[str, str],
    stop: threading.Event,
    settings: Settings | None = None,
) -> int:
    settings = settings or Settings()
    log(f"oura-mcp {env.get('OURA_MCP_VERSION', 'unknown')}")
    children: dict[str, subprocess.Popen[bytes]] = {}
    try:
        children["prometheus"] = spawn(
            prometheus_argv(env, settings), inherit_stdin=False
        )
        ready = wait_ready(
            f"{prometheus_base_url(env)}/-/ready",
            children["prometheus"],
            stop,
            settings,
        )
        if ready is not True:
            terminate_all(children, settings.stop_grace)
            return 0 if ready is False else ready
        children["prometheus-mcp"] = spawn(mcp_argv(env, settings), inherit_stdin=False)
        children["oura-exporter"] = spawn(
            settings.binaries.exporter, inherit_stdin=True
        )
    except BaseException:
        terminate_all(children, settings.stop_grace)
        raise
    return supervise(children, stop, settings)


def check_prometheus(env: Mapping[str, str]) -> str | None:
    if http_ok(f"{prometheus_base_url(env)}/-/ready"):
        return None
    return "prometheus: /-/ready did not return 200"


def check_mcp(env: Mapping[str, str]) -> str | None:
    host, port = probe_address(env.get("PROMETHEUS_MCP_WEB_LISTEN_ADDRESS") or ":8080")
    try:
        with socket.create_connection((host, port), timeout=CHECK_TIMEOUT):
            return None
    except OSError as error:
        return f"prometheus-mcp: cannot connect to {host}:{port}: {error}"


def check_exporter(env: Mapping[str, str], settings: Settings) -> str | None:
    try:
        result = subprocess.run(
            [*settings.binaries.exporter, "--healthcheck"],
            env=dict(env),
            capture_output=True,
            timeout=CHECK_TIMEOUT,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as error:
        return f"oura-exporter: healthcheck failed: {error}"
    if result.returncode != 0:
        return f"oura-exporter: healthcheck exited with code {result.returncode}"
    return None


def healthcheck(env: Mapping[str, str], settings: Settings | None = None) -> int:
    settings = settings or Settings()
    failures = [
        failure
        for failure in (
            check_prometheus(env),
            check_mcp(env),
            check_exporter(env, settings),
        )
        if failure
    ]
    for failure in failures:
        log(failure)
    return 1 if failures else 0


def backfill(
    start: str,
    end: str | None,
    env: Mapping[str, str],
    settings: Settings | None = None,
) -> int:
    settings = settings or Settings()
    output = f"{settings.data_dir}/backfill.om"
    export = [*settings.binaries.exporter, "backfill", "--start", start]
    if end:
        export.extend(["--end", end])
    export.extend(["--output", output])
    importer = [
        *settings.binaries.promtool,
        "tsdb",
        "create-blocks-from",
        "--max-block-duration=486h",
        "openmetrics",
        output,
        f"{settings.data_dir}/prometheus",
    ]
    try:
        code = subprocess.run(export, env=dict(env), check=False).returncode
        if code == 0:
            code = subprocess.run(importer, env=dict(env), check=False).returncode
    finally:
        try:
            os.remove(output)
        except FileNotFoundError:
            pass
    return exit_code(code)


def iso_date(value: str) -> str:
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not YYYY-MM-DD") from None
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="supervisor.py",
        description="Without arguments: run Prometheus, the Prometheus MCP server and oura-exporter.",
    )
    parser.add_argument(
        "--healthcheck", action="store_true", help="probe all three; exit 0 if healthy"
    )
    commands = parser.add_subparsers(dest="command")
    sub = commands.add_parser(
        "backfill", help="import history into Prometheus (service must be stopped)"
    )
    sub.add_argument(
        "--start", required=True, type=iso_date, help="first day, YYYY-MM-DD"
    )
    sub.add_argument(
        "--end", type=iso_date, help="last day, YYYY-MM-DD (default: today)"
    )
    return parser


def install_signal_handlers(stop: threading.Event) -> None:
    def handler(_signum: int, _frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.healthcheck and args.command:
        build_parser().error("--healthcheck takes no command")
    if args.healthcheck:
        return healthcheck(os.environ)
    if args.command == "backfill":
        return backfill(args.start, args.end, os.environ)
    stop = threading.Event()
    install_signal_handlers(stop)
    return run(os.environ, stop)


if __name__ == "__main__":
    sys.exit(main())
