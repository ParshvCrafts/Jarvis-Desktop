import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class FakeModel:
    """A real HTTP server speaking the OpenAI streaming format. Script it with one entry per request:
    a list of delta dicts, ("status", code, body, headers?), or ("hang",)."""

    def __init__(self):
        self.script, self.seen, self.release = [], [], threading.Event()
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen.append({"body": body, "auth": self.headers.get("Authorization")})
                step = outer.script.pop(0)
                if isinstance(step, tuple) and step[0] == "status":
                    self.send_response(step[1])
                    for k, v in (step[3] if len(step) > 3 else {}).items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(step[2].encode())
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if step == ("hang",):
                    self.wfile.flush()
                    outer.release.wait(10)
                    return
                for delta in step:
                    if delta == "hang":
                        outer.release.wait(10)
                        return
                    self.wfile.write(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n".encode())
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}/v1"


@pytest.fixture
def model():
    m = FakeModel()
    yield m
    m.release.set()
    m.srv.shutdown()


@pytest.fixture
def model2():
    m = FakeModel()
    yield m
    m.release.set()
    m.srv.shutdown()


def tool_call(name, args, i=0, id="c1"):
    return {"tool_calls": [{"index": i, "id": id, "function": {"name": name, "arguments": args}}]}
