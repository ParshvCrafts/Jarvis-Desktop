"""Tools from MCP servers (Model Context Protocol), so any existing server plugs in without code here.

Another program wrote these tools, so they get the strictest treatment: every call waits for your approval unless you
listed the tool in auto_approve, their results count as private data, and their text is fenced as data. The SDK is
async; one background thread runs its loop."""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from collections.abc import Callable

from ..config import McpServer
from .gate import Tool

log = logging.getLogger("desk.mcp")
CONNECT_S = 30.0
CALL_S = 60.0


def tool_name(server: str, tool: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", f"{server}__{tool}")[:64]


def as_text(result) -> str:
    parts = [getattr(c, "text", None) or f"[{getattr(c, 'type', 'content')}]" for c in getattr(result, "content", [])]
    return "\n".join(parts) or "(no text)"


def _default_client(server: McpServer):
    from mcp import Client, StdioServerParameters
    if server.url:
        return Client(server.url)
    return Client(StdioServerParameters(command=server.command, args=list(server.args), env=server.env or None))


class McpHub:
    def __init__(self, servers: tuple[McpServer, ...], connect: Callable = _default_client):
        self.servers, self.connect = servers, connect
        self.loop = asyncio.new_event_loop()
        self.stop_event: asyncio.Event | None = None
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True, name="mcp")
        self.status: dict[str, str] = {}

    def start(self, add: Callable[[Tool], None]) -> None:
        """Connects in the background; each server's tools appear when it is ready. One failing server never holds up
        the others or the app."""
        self.thread.start()
        for s in self.servers:
            asyncio.run_coroutine_threadsafe(self._serve(s, add), self.loop)

    async def _serve(self, server: McpServer, add: Callable[[Tool], None]) -> None:
        self.stop_event = self.stop_event or asyncio.Event()
        try:
            async with self.connect(server) as client:
                listed, cursor = [], None
                async with asyncio.timeout(CONNECT_S):
                    while True:
                        page = await client.list_tools(cursor=cursor)
                        listed += page.tools
                        cursor = getattr(page, "next_cursor", None)
                        if not cursor:
                            break
                for t in listed:
                    add(self._tool(server, client, t))
                self.status[server.name] = f"{len(listed)} tools"
                log.info("mcp %s: %d tools", server.name, len(listed))
                await self.stop_event.wait()
        except Exception as e:  # noqa: BLE001  one server's problem, said in the log and in `desk-assistant doctor`
            self.status[server.name] = f"failed: {type(e).__name__}: {e}"[:200]
            log.warning("mcp %s failed", server.name, exc_info=True)

    def _tool(self, server: McpServer, client, t) -> Tool:
        def run(args: dict, cancel: threading.Event) -> dict | str:
            fut = asyncio.run_coroutine_threadsafe(client.call_tool(t.name, args), self.loop)
            end = time.monotonic() + CALL_S
            while not fut.done():
                if cancel.wait(0.05) or time.monotonic() > end:
                    fut.cancel()
                    return {"ok": False, "error": "stopped; it may have been partly done" if cancel.is_set() else
                            f"{server.name} did not answer in {CALL_S:.0f} s"}
            result = fut.result()
            text = as_text(result)
            return {"ok": False, "error": text[:500]} if getattr(result, "is_error", False) else text
        schema = getattr(t, "input_schema", None) or {"type": "object", "properties": {}}
        return Tool(tool_name(server.name, t.name), (t.description or t.name)[:1000], schema, run,
                    effect="act" if t.name in server.auto_approve else "send",
                    private=True, outgoing=True, untrusted=True, cancellable=True,
                    checked=False)

    def stop(self) -> None:
        if self.stop_event is not None:
            self.loop.call_soon_threadsafe(self.stop_event.set)
