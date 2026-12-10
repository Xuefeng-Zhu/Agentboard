"""Shared live-client primitives from the E3 full-run harness (053d818)."""
import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

from runtime import HERE

TIMEOUT = 600


def save(path, row):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as out:
        json.dump(row, out, indent=2, ensure_ascii=False)
        out.write("\n")
    os.replace(out.name, path)


@contextlib.contextmanager
def _serve_once(tmp, repo, seed, audit):
    from agentboard.hooks import server_info_path

    store = tmp / "store"
    shutil.copytree(seed / "board", store)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with (tmp / "serve.log").open("w") as log:
        proc = subprocess.Popen([sys.executable, "-u", str(HERE / "eval_server.py"), "--port", str(port),
                                 "--db", str(store), "--repo", str(repo)], cwd=HERE,
                                stdout=log, stderr=subprocess.STDOUT,
                                env={**os.environ, "AGENTBOARD_TOOL_LOG": str(audit)})
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline and proc.poll() is None:
                if server_info_path(store).is_file():
                    with socket.socket() as client:
                        if client.connect_ex(("127.0.0.1", port)) == 0:
                            yield f"http://127.0.0.1:{port}/mcp"
                            return
                time.sleep(.1)
            status = proc.poll()
            detail = "timed out after 60 s" if status is None else f"server exited with {status}"
            raise RuntimeError(f"MCP startup failed on port {port}: {detail}")
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


@contextlib.contextmanager
def server(tmp, repo, seed, attempts):
    audit = tmp / "mcp-calls.jsonl"
    audit.touch()
    for i in range(2):
        work = tmp / f"server-{i + 1}"
        work.mkdir()
        attempt = {}
        attempts.append(attempt)
        try:
            with contextlib.ExitStack() as stack:
                try:
                    url = stack.enter_context(_serve_once(work, repo, seed, audit))
                except (OSError, RuntimeError) as exc:
                    attempt["startup_error"] = str(exc)
                    if i == 1:
                        raise
                    continue
                yield url
                return
        finally:
            log = work / "serve.log"
            attempt["log"] = log.read_text(errors="replace") if log.exists() else ""


def tool_calls(tmp):
    audit = tmp / "mcp-calls.jsonl"
    return [json.loads(line) for line in audit.read_text().splitlines()] if audit.exists() else []
