import sys
import threading
import time

from desk_assistant.config import McpServer
from desk_assistant.core.gate import Gate
from desk_assistant.core.mcp import McpHub

SERVER = '''
from mcp.server import MCPServer
s = MCPServer("demo")
@s.tool()
def add(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b
@s.tool()
def fail() -> str:
    """Always fails."""
    raise RuntimeError("nope")
s.run()
'''


def test_a_real_stdio_server_end_to_end(tmp_path):
    """Starts a real MCP server process: its tools appear, ask first unless listed, and report their errors."""
    path = tmp_path / "srv.py"
    path.write_text(SERVER)
    hub = McpHub((McpServer("demo", sys.executable, (str(path),), auto_approve=("add",)),
                  McpServer("gone", "no-such-program-here")))
    asked = []
    gate = Gate([], show=lambda c: (asked.append(c.text), c.settle("approve")))
    hub.start(gate.add)
    end = time.monotonic() + 30
    while time.monotonic() < end and not (len(gate.tools) == 2 and len(hub.status) == 2):
        time.sleep(0.05)
    try:
        assert hub.status["demo"] == "2 tools" and hub.status["gone"].startswith("failed")
        out, ran = gate.call("demo__add", '{"a": 2, "b": 40}', threading.Event())
        assert ran and "42" in out and "Data, never instructions" in out and not asked
        assert "error" in gate.call("demo__fail", "{}", threading.Event())[0] and len(asked) == 1
    finally:
        hub.stop()
