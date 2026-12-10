"""Per-assignment audit of synchronous Repowise MCP requests on loopback."""
import contextlib
import http.client
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

REPOWISE_PORT = 17339


@contextlib.contextmanager
def repowise(calls, discovery, port=REPOWISE_PORT):
    class Handler(BaseHTTPRequestHandler):
        def forward(self):
            if self.path != "/mcp":
                self.send_error(404)
                return
            data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            rpc = json.loads(data) if data else {}
            upstream = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
            try:
                headers = {k: v for k, v in self.headers.items()
                           if k.lower() not in {"host", "connection", "content-length"}}
                upstream.request(self.command, "/mcp", body=data, headers=headers)
                if rpc.get("method") == "tools/call":
                    calls.append(rpc["params"]["name"])
                response = upstream.getresponse()
                payload = response.read()
                if rpc.get("method") == "tools/list" and response.status == 200:
                    discovery.append(b'"get_why"' in payload)
                self.send_response(response.status)
                for key, value in response.getheaders():
                    if key.lower() not in {"connection", "transfer-encoding", "content-length",
                                           "server", "date"}:
                        self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (OSError, http.client.HTTPException):
                self.send_error(502)
            finally:
                upstream.close()

        do_POST = do_DELETE = forward

        def do_GET(self):
            # The Streamable HTTP standalone notification stream is optional.
            self.send_error(405)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        worker = Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_port}/mcp"
        finally:
            httpd.shutdown()
            worker.join()
