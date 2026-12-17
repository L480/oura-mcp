"""Smoke test for the MCP endpoint: python mcp_smoke.py http://127.0.0.1:8080/mcp"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from typing import Any

FORBIDDEN_TOOLS = {"quit", "reload", "delete_series", "clean_tombstones", "snapshot"}
QUERY = 'up{job="oura-exporter"}'
RETRY_SECONDS = 90


class Client:
    def __init__(self, url: str) -> None:
        self.url = url
        self.session: str | None = None
        self.next_id = 0

    def post(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        request = urllib.request.Request(
            self.url, data=json.dumps(payload).encode(), headers=headers, method="POST"
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            self.session = response.headers.get("Mcp-Session-Id") or self.session
            body = response.read().decode()
            kind = response.headers.get("Content-Type", "")
        if "id" not in payload or not body.strip():
            return None
        if "text/event-stream" in kind:
            return self.from_sse(body, payload["id"])
        return json.loads(body)  # type: ignore[no-any-return]

    @staticmethod
    def from_sse(body: str, request_id: int) -> dict[str, Any]:
        for line in body.splitlines():
            if line.startswith("data:"):
                message = json.loads(line[5:].strip())
                if message.get("id") == request_id:
                    return message  # type: ignore[no-any-return]
        raise RuntimeError(f"no response for request {request_id} in event stream")

    def request(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self.next_id += 1
        reply = self.post(
            {
                "jsonrpc": "2.0",
                "id": self.next_id,
                "method": method,
                "params": params or {},
            }
        )
        if reply is None or "error" in reply:
            raise RuntimeError(f"{method} failed: {reply}")
        return reply["result"]

    def notify(self, method: str) -> None:
        self.post({"jsonrpc": "2.0", "method": method})


def up_is_one(result: dict[str, Any]) -> bool:
    if result.get("isError"):
        return False
    text = "".join(c.get("text", "") for c in result.get("content", []))
    try:
        parsed = json.loads(text)
        text = parsed["result"] if isinstance(parsed.get("result"), str) else text
    except (ValueError, AttributeError):
        pass
    return re.search(r"=>\s*1(\.0+)?\s*@", text) is not None


def main(url: str) -> int:
    client = Client(url)
    client.request(
        "initialize",
        {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "mcp-smoke", "version": "0"},
        },
    )
    client.notify("notifications/initialized")
    tools = {tool["name"] for tool in client.request("tools/list")["tools"]}
    print(f"tools: {', '.join(sorted(tools))}")
    if "query" not in tools:
        print("FAIL: tool 'query' missing", file=sys.stderr)
        return 1
    if tools & FORBIDDEN_TOOLS:
        print(
            f"FAIL: write tools exposed: {sorted(tools & FORBIDDEN_TOOLS)}",
            file=sys.stderr,
        )
        return 1
    deadline = time.monotonic() + RETRY_SECONDS
    while True:
        result = client.request(
            "tools/call", {"name": "query", "arguments": {"query": QUERY}}
        )
        if up_is_one(result):
            print(f"OK: {QUERY} == 1")
            return 0
        if time.monotonic() > deadline:
            print(
                f"FAIL: {QUERY} is not 1: {json.dumps(result)[:500]}", file=sys.stderr
            )
            return 1
        time.sleep(3)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    try:
        sys.exit(main(sys.argv[1]))
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        sys.exit(1)
