from __future__ import annotations

import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import supervisor

PY = sys.executable

FAKE_PROMETHEUS = textwrap.dedent(
    """
    import http.server, sys
    listen = [a for a in sys.argv if a.startswith("--web.listen-address=")][0].split("=", 1)[1]
    host, _, port = listen.rpartition(":")

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    http.server.HTTPServer((host or "127.0.0.1", int(port)), Handler).serve_forever()
    """
)
SLEEP = "import time; time.sleep(60)"


def free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class AddressTests(unittest.TestCase):
    def test_probe_address(self) -> None:
        cases = {
            ":8080": ("127.0.0.1", 8080),
            "0.0.0.0:9090": ("127.0.0.1", 9090),
            "127.0.0.1:9090": ("127.0.0.1", 9090),
            "[::]:9090": ("127.0.0.1", 9090),
            "[::1]:9090": ("::1", 9090),
            "example.org:1": ("example.org", 1),
            ":8080\n:8081": ("127.0.0.1", 8080),
        }
        for listen, expected in cases.items():
            with self.subTest(listen=listen):
                self.assertEqual(supervisor.probe_address(listen), expected)

    def test_probe_address_invalid(self) -> None:
        for listen in ("", "8080", "host:"):
            with self.subTest(listen=listen), self.assertRaises(ValueError):
                supervisor.probe_address(listen)

    def test_base_url(self) -> None:
        self.assertEqual(supervisor.prometheus_base_url({}), "http://127.0.0.1:9090")
        env = {"PROMETHEUS_LISTEN_ADDRESS": "[::1]:9191"}
        self.assertEqual(supervisor.prometheus_base_url(env), "http://[::1]:9191")


class ArgvTests(unittest.TestCase):
    def test_prometheus_defaults(self) -> None:
        argv = supervisor.prometheus_argv({}, supervisor.Settings())
        self.assertEqual(
            argv,
            [
                "prometheus",
                "--config.file=/etc/oura-mcp/prometheus.yml",
                "--storage.tsdb.path=/data/prometheus",
                "--storage.tsdb.retention.time=100y",
                "--web.listen-address=127.0.0.1:9090",
                "--web.enable-remote-write-receiver",
            ],
        )

    def test_prometheus_env(self) -> None:
        env = {
            "PROMETHEUS_RETENTION": "90d",
            "PROMETHEUS_LISTEN_ADDRESS": "0.0.0.0:9099",
        }
        argv = supervisor.prometheus_argv(env, supervisor.Settings())
        self.assertIn("--storage.tsdb.retention.time=90d", argv)
        self.assertIn("--web.listen-address=0.0.0.0:9099", argv)
        self.assertFalse([a for a in argv if "admin" in a or "lifecycle" in a])

    def test_mcp_default_tools(self) -> None:
        argv = supervisor.mcp_argv({}, supervisor.Settings())
        self.assertEqual(argv[0], "prometheus-mcp")
        self.assertIn("--mcp.transport=http", argv)
        self.assertIn("--prometheus.url=http://127.0.0.1:9090", argv)
        self.assertIn("--no-docs.auto-update", argv)
        tools = [a.split("=", 1)[1] for a in argv if a.startswith("--mcp.tools=")]
        self.assertEqual(tuple(tools), supervisor.DEFAULT_TOOLS)
        self.assertFalse({"quit", "reload", "snapshot", "delete_series"} & set(tools))

    def test_mcp_tools_override(self) -> None:
        argv = supervisor.mcp_argv(
            {"PROMETHEUS_MCP_MCP_TOOLS": "core"}, supervisor.Settings()
        )
        self.assertFalse([a for a in argv if a.startswith("--mcp.tools=")])

    def test_mcp_follows_prometheus_address(self) -> None:
        env = {"PROMETHEUS_LISTEN_ADDRESS": ":9191"}
        argv = supervisor.mcp_argv(env, supervisor.Settings())
        self.assertIn("--prometheus.url=http://127.0.0.1:9191", argv)

    def test_exit_code(self) -> None:
        self.assertEqual(supervisor.exit_code(3), 3)
        self.assertEqual(supervisor.exit_code(-9), 137)


class SupervisionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.prom = self.dir / "prom.py"
        self.prom.write_text(FAKE_PROMETHEUS)
        self.port = free_port()
        self.env = {
            "OURA_MCP_VERSION": "test",
            "PROMETHEUS_LISTEN_ADDRESS": f"127.0.0.1:{self.port}",
        }

    def settings(
        self, mcp: str, exporter: str, prometheus: str | None = None
    ) -> supervisor.Settings:
        return supervisor.Settings(
            binaries=supervisor.Binaries(
                prometheus=[PY, prometheus or str(self.prom)],
                prometheus_mcp=[PY, "-c", mcp],
                exporter=[PY, "-c", exporter],
            ),
            data_dir=str(self.dir),
            ready_timeout=15,
            stop_grace=5,
            poll_interval=0.05,
        )

    def test_child_exit_stops_the_rest(self) -> None:
        settings = self.settings(
            SLEEP, "import time, sys; time.sleep(0.5); sys.exit(3)"
        )
        started = time.monotonic()
        code = supervisor.run(self.env, threading.Event(), settings)
        self.assertEqual(code, 3)
        self.assertLess(time.monotonic() - started, 10)

    def test_stop_event_exits_zero(self) -> None:
        settings = self.settings(SLEEP, SLEEP)
        stop = threading.Event()
        threading.Timer(1.5, stop.set).start()
        self.assertEqual(supervisor.run(self.env, stop, settings), 0)

    def test_sigterm_ignoring_child_is_killed(self) -> None:
        ignore = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
        settings = self.settings(SLEEP, ignore)
        settings.stop_grace = 1
        stop = threading.Event()
        threading.Timer(1.5, stop.set).start()
        started = time.monotonic()
        self.assertEqual(supervisor.run(self.env, stop, settings), 0)
        self.assertLess(time.monotonic() - started, 8)

    def test_prometheus_dying_before_ready(self) -> None:
        dying = self.dir / "dying.py"
        dying.write_text("import sys; sys.exit(7)")
        settings = self.settings(SLEEP, SLEEP, prometheus=str(dying))
        self.assertEqual(supervisor.run(self.env, threading.Event(), settings), 7)

    def test_healthcheck(self) -> None:
        settings = self.settings(SLEEP, "import sys; sys.exit(0)")
        settings.binaries = supervisor.Binaries(
            prometheus=settings.binaries.prometheus,
            exporter=[PY, "-c", "import sys; sys.exit(0)", "--"],
        )
        stop = threading.Event()
        runner = threading.Thread(
            target=supervisor.run, args=(self.env, stop, settings)
        )
        runner.start()
        self.addCleanup(runner.join)
        self.addCleanup(stop.set)
        mcp_port = free_port()
        env = {**self.env, "PROMETHEUS_MCP_WEB_LISTEN_ADDRESS": f":{mcp_port}"}
        for _ in range(100):
            if supervisor.http_ok(f"http://127.0.0.1:{self.port}/-/ready"):
                break
            time.sleep(0.1)
        self.assertEqual(supervisor.check_prometheus(env), None)
        self.assertIn("prometheus-mcp", supervisor.check_mcp(env) or "")
        self.assertEqual(supervisor.check_exporter(env, settings), None)
        self.assertEqual(supervisor.healthcheck(env, settings), 1)
        settings.binaries = supervisor.Binaries(
            exporter=[PY, "-c", "import sys; sys.exit(1)"]
        )
        self.assertIn("oura-exporter", supervisor.check_exporter(env, settings) or "")


class BackfillTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.calls = self.dir / "calls.txt"

    def fake(self, name: str, code: int, write: bool) -> list[str]:
        script = self.dir / f"{name}.py"
        script.write_text(
            textwrap.dedent(
                f"""
                import sys
                with open({str(self.calls)!r}, "a") as f:
                    f.write(" ".join(sys.argv[1:]) + "\\n")
                if {write} and "--output" in sys.argv:
                    open(sys.argv[sys.argv.index("--output") + 1], "w").write("# EOF\\n")
                sys.exit({code})
                """
            )
        )
        return [PY, str(script), name]

    def settings(self, exporter_code: int, promtool_code: int) -> supervisor.Settings:
        return supervisor.Settings(
            binaries=supervisor.Binaries(
                exporter=self.fake("exporter", exporter_code, True),
                promtool=self.fake("promtool", promtool_code, False),
            ),
            data_dir=str(self.dir),
        )

    def test_sequence_and_cleanup(self) -> None:
        om = f"{self.dir}/backfill.om"
        code = supervisor.backfill("2026-01-01", "2026-02-01", {}, self.settings(0, 0))
        self.assertEqual(code, 0)
        self.assertEqual(
            self.calls.read_text().splitlines(),
            [
                f"exporter backfill --start 2026-01-01 --end 2026-02-01 --output {om}",
                f"promtool tsdb create-blocks-from --max-block-duration=486h openmetrics {om} {self.dir}/prometheus",
            ],
        )
        self.assertFalse(Path(om).exists())

    def test_end_is_optional(self) -> None:
        supervisor.backfill("2026-01-01", None, {}, self.settings(0, 0))
        self.assertNotIn("--end", self.calls.read_text().splitlines()[0])

    def test_exporter_failure_skips_import(self) -> None:
        code = supervisor.backfill("2026-01-01", None, {}, self.settings(4, 0))
        self.assertEqual(code, 4)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)
        self.assertFalse((self.dir / "backfill.om").exists())

    def test_import_failure(self) -> None:
        code = supervisor.backfill("2026-01-01", None, {}, self.settings(0, 5))
        self.assertEqual(code, 5)
        self.assertFalse((self.dir / "backfill.om").exists())


class CliTests(unittest.TestCase):
    def test_unknown_args_exit_2(self) -> None:
        for argv in (["bogus"], ["--nope"], ["backfill"], ["backfill", "--start", "x"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as raised:
                supervisor.build_parser().parse_args(argv)
            self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
