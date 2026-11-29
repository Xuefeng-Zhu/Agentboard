"""Tests for the AgentBoard browser dashboard, read-only JSON API, and persisted Event feed."""

from __future__ import annotations

import http.client
import json
import re
import socket
import subprocess
import threading
import time
import urllib.parse
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import pytest
import uvicorn

from agentboard.cli import build_parser, seed_demo_board
from agentboard.db_thread import DBWorker
from agentboard.server import create_server
from agentboard.store import Board


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def _running_server(
    store_path: Path,
    *,
    read_only: bool = False,
) -> Iterator[tuple[int, DBWorker]]:
    mcp, worker = create_server(store_path, read_only=read_only)
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        host="127.0.0.1",
    )
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5.0
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started, "uvicorn failed to start"
        yield port, worker
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
        worker.close()


def _http_get(port: int, path: str) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        body = resp.read()
        headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, headers, body
    finally:
        conn.close()


def test_persisted_event_nodes_and_since_filtering(tmp_path: Path) -> None:
    store = tmp_path / "board"
    with Board.open(store) as board:
        board.plan_tasks(
            [
                {"id": "T-1", "title": "Build API", "touches": ["api.py"]},
                {"id": "T-2", "title": "Write docs", "touches": ["README.md"]},
            ]
        )
        board.take_task("claude", "T-1")
        board.claim_files("claude", ["api.py"], task_id="T-1", ttl_minutes=30)
        conflict = board.claim_files("codex", ["api.py"], task_id="T-2", ttl_minutes=30)
        assert conflict["conflict"] is True
        board.log_decision(
            agent="claude",
            summary="Use FastAPI",
            rationale="Typed routes and OpenAPI",
            about_paths=["api.py"],
            about_task="T-1",
            decision_id="D-1",
        )
        board.record_commit("abc1234", "feat: api", ["api.py"], task_id="T-1")
        board.handoff("claude", "codex", note="Taking a break")
        board.release("codex", ["api.py"])
        board.flush()

        all_ev = board.list_events()
        kinds = [e["kind"] for e in all_ev["events"]]
        for expected_kind in ("task", "claim", "conflict", "decision", "commit", "handoff", "release"):
            assert expected_kind in kinds
        assert all_ev["latest_seq"] == len(all_ev["events"])

        # Cursor filtering by seq returns strictly newer events
        midpoint = all_ev["events"][2]["seq"]
        tail = board.list_events(since=midpoint)
        assert all(e["seq"] > midpoint for e in tail["events"])
        assert len(tail["events"]) == len(all_ev["events"]) - 3

    # Reopen store and verify Event nodes persisted in Relate and seq continues monotonically
    with Board.open(store) as reopened:
        persisted = reopened.list_events()
        assert persisted["count"] == all_ev["count"]
        prev_seq = persisted["latest_seq"]
        reopened.claim_files("gemini", ["README.md"], task_id="T-2", ttl_minutes=30)
        after = reopened.list_events(since=prev_seq)
        assert after["count"] == 1
        assert after["events"][0]["kind"] == "claim"
        assert after["events"][0]["seq"] == prev_seq + 1


def test_dashboard_static_and_api_endpoints(tmp_path: Path) -> None:
    store = tmp_path / "board"
    with Board.open(store) as board:
        seed_demo_board(board)
        board.declare_interface("claude", "T-3", "GET /api/todos", provides=["todos[]"])
        board.declare_interface("codex", "T-4", "GET /api/todos", requires=["items[]"])
        board.flush()

    with _running_server(store) as (port, worker):
        # 1. Static assets served alongside /mcp
        status, headers, body = _http_get(port, "/")
        assert status == 200
        assert "text/html" in headers.get("content-type", "")
        html = body.decode("utf-8")
        assert "AgentBoard" in html
        assert "/static/app.js" in html
        assert "/static/style.css" in html
        assert "Interface" in html and "REQUIRES" in html

        status_js, headers_js, body_js = _http_get(port, "/static/app.js")
        assert status_js == 200
        assert "javascript" in headers_js.get("content-type", "")
        assert b"/api/events" in body_js

        status_css, headers_css, body_css = _http_get(port, "/static/style.css")
        assert status_css == 200
        assert "text/css" in headers_css.get("content-type", "")
        assert len(body_css) > 100

        # 2. /api/snapshot shape
        status, _, body = _http_get(port, "/api/snapshot")
        assert status == 200
        snap: dict[str, Any] = json.loads(body.decode("utf-8"))
        for key in ("agents", "tasks", "claims", "decisions", "commits", "handoffs", "files", "store"):
            assert key in snap
        assert snap["store"]["mode"] == "Relate directory store"
        assert len(snap["agents"]) == 3
        assert all(a["last_seen"].endswith("Z") and not a["stale"] for a in snap["agents"])
        assert len(snap["tasks"]) == 8
        assert len(snap["claims"]) == 5
        assert len(snap["decisions"]) == 4
        assert len(snap["commits"]) == 3
        assert snap["interfaces"][0]["name"] == "GET /api/todos"
        assert snap["contract_conflicts"][0]["missing"] == ["items[]"]

        # Verify task deps/status/owner, claim expiry, decision superseded links
        tasks_by_id = {t["id"]: t for t in snap["tasks"]}
        assert tasks_by_id["T-6"]["status"] == "blocked"
        assert tasks_by_id["T-6"]["assigned_to"] == "gemini"
        assert set(tasks_by_id["T-6"]["depends_on"]) == {"T-3", "T-5"}
        assert all("expires_at" in c and c["expires_at"] for c in snap["claims"])
        decs_by_id = {d["id"]: d for d in snap["decisions"]}
        assert decs_by_id["D-1"]["active"] is False
        assert decs_by_id["D-1"]["superseded_by"] == ["D-3"]
        assert decs_by_id["D-3"]["supersedes"] == ["D-1"]

        # 3. /api/why?path=
        status, _, body = _http_get(port, "/api/why?path=" + urllib.parse.quote("backend/db.py"))
        assert status == 200
        why_data = json.loads(body.decode("utf-8"))
        assert why_data["path"] == "backend/db.py"
        assert {d["id"] for d in why_data["decisions"]} == {"D-1", "D-3"}
        assert len(why_data["commits"]) >= 2

        status_bad, _, _ = _http_get(port, "/api/why")
        assert status_bad == 400

        # 4. /api/recall?q=
        worker.call(
            "log_decision",
            "claude",
            "Do not cache todos in process memory; use Redis",
            "In-memory caching drifts across uvicorn workers.",
            about_paths=["backend/api/todos.py"],
            about_task="T-3",
            decision_id="D-cache",
        )
        status, _, body = _http_get(
            port,
            "/api/recall?q=" + urllib.parse.quote("should we cache in memory?") + "&k=3",
        )
        assert status == 200
        recall_data = json.loads(body.decode("utf-8"))
        assert recall_data["backend"] == "relate_vector_index"
        assert len(recall_data["results"]) == 3
        assert recall_data["results"][0]["id"] == "D-cache"
        assert isinstance(recall_data["results"][0]["score"], float)

        status_bad_q, _, _ = _http_get(port, "/api/recall")
        assert status_bad_q == 400

        # 5. /api/events?since= — verify claim conflict appears immediately in activity feed
        status, _, body = _http_get(port, "/api/events")
        assert status == 200
        ev_before = json.loads(body.decode("utf-8"))
        assert sum(e["kind"] == "contract" for e in ev_before["events"]) == 2
        cursor = ev_before["latest_seq"]
        assert cursor > 0

        conflict_res = worker.call(
            "claim_files",
            "codex",
            ["backend/api/todos.py"],
            task_id="T-4",
        )
        assert conflict_res["conflict"] is True

        status, _, body = _http_get(port, f"/api/events?since={cursor}")
        assert status == 200
        ev_after = json.loads(body.decode("utf-8"))
        assert ev_after["count"] == 1
        conflict_ev = ev_after["events"][0]
        assert conflict_ev["kind"] == "conflict"
        assert conflict_ev["agent"] == "codex"
        assert conflict_ev["details"]["holder"] == "claude"
        assert "backend/api/todos.py" in conflict_ev["details"]["paths"]
        assert ev_after["latest_seq"] == cursor + 1

        # Verify endpoints are read-only (POST rejected with 405)
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("POST", "/api/snapshot", body=b"{}")
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 405
        finally:
            conn.close()


def _http_post_json(
    port: int,
    path: str,
    payload: Any,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    raw = json.dumps(payload).encode("utf-8") if not isinstance(payload, (bytes, bytearray)) else payload
    try:
        conn.request("POST", path, body=raw, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        body = resp.read()
        headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, headers, body
    finally:
        conn.close()


def test_dashboard_cli_parser_has_dashboard_command() -> None:
    parser = build_parser()
    args = parser.parse_args(["dashboard", "--port", "9001", "--read-only"])
    assert args.command == "dashboard"
    assert args.port == 9001
    assert args.read_only is True


def test_api_caption_endpoint_in_memory_and_read_only_safe(tmp_path: Path) -> None:
    store = tmp_path / "board"
    with Board.open(store) as board:
        seed_demo_board(board)
        board.flush()
        initial_event_count = board.list_events()["count"]

    # Run server in read_only=True mode to verify /api/caption never writes to the store
    with _running_server(store, read_only=True) as (port, _worker):
        # Initial caption is empty
        status, _, body = _http_get(port, "/api/caption")
        assert status == 200
        cap0 = json.loads(body.decode("utf-8"))
        assert cap0["text"] == ""
        assert cap0["seq"] == 0

        # POST /api/caption updates in-memory state and is surfaced via /api/events
        status, _, body = _http_post_json(
            port,
            "/api/caption",
            {"text": "Three coding agents share one Relate graph"},
        )
        assert status == 200
        cap1 = json.loads(body.decode("utf-8"))
        assert cap1["text"] == "Three coding agents share one Relate graph"
        assert cap1["seq"] == 1
        assert cap1["updated_at"] is not None and cap1["updated_at"].endswith("Z")

        status, _, body = _http_get(port, "/api/events")
        assert status == 200
        ev_payload = json.loads(body.decode("utf-8"))
        assert ev_payload["caption"] == "Three coding agents share one Relate graph"
        assert ev_payload["caption_seq"] == 1
        assert ev_payload["count"] == initial_event_count

        # Update caption again and verify monotonic caption_seq
        status, _, body = _http_post_json(port, "/api/caption", {"text": "  Step 2: conflict  "})
        assert status == 200
        cap2 = json.loads(body.decode("utf-8"))
        assert cap2["text"] == "Step 2: conflict"
        assert cap2["seq"] == 2

        # Invalid requests return 400
        status_bad1, _, _ = _http_post_json(port, "/api/caption", {"wrong": "field"})
        assert status_bad1 == 400
        status_bad2, _, _ = _http_post_json(port, "/api/caption", {"text": 123})
        assert status_bad2 == 400
        status_bad3, _, _ = _http_post_json(port, "/api/caption", b"not-json")
        assert status_bad3 == 400

        # Dashboard assets include local timezone formatting, edge labels hidden by default, and demo caption bar
        status_js, _, body_js = _http_get(port, "/static/app.js")
        assert status_js == 200
        js_src = body_js.decode("utf-8")
        assert "toLocaleTimeString" in js_src
        assert "showEdgeLabels: false" in js_src
        assert "demo-caption-bar" in js_src

    # Verify Relate store was untouched (caption is in-memory only)
    with Board.open(store, read_only=True) as check_board:
        assert check_board.list_events()["count"] == initial_event_count


def test_auto_search_recognizes_known_file_with_spaces(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except playwright.Error as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip("Playwright Chromium is not installed")
            raise
        with browser, _running_server(tmp_path / "board") as (port, worker):
            worker.call("claim_files", "qa", ["café space.py"])
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{port}/", timeout=90000, wait_until="domcontentloaded")
            playwright.expect(page.locator("#stat-claims")).to_have_text("1")
            for text, endpoint in (("café space.py", "/api/why"), ("why use a cache?", "/api/recall")):
                page.locator("#search-input").fill(text)
                with page.expect_response(lambda r: urllib.parse.urlsplit(r.url).path == endpoint):
                    page.get_by_role("button", name="Ask", exact=True).click()


def test_graph_and_board_views_in_chromium(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    store = tmp_path / "board"
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    (tmp_path / "lib.js").write_text("export function render() {}\n")
    (tmp_path / "app.js").write_text('import {render} from "./lib";\nexport const show = () => render();\n')
    subprocess.run(["git", "add", "lib.js", "app.js"], cwd=tmp_path, check=True)
    with Board.open(store) as board:
        seed_demo_board(board)
        board.declare_interface("claude", "T-3", "Todo", provides=["title"])
        board.declare_interface("codex", "T-4", "Todo", requires=["title", "id"])

    with playwright.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except playwright.Error as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip("Playwright Chromium is not installed")
            raise
        with browser, _running_server(store) as (port, worker):
            page = browser.new_page(viewport={"width": 1920, "height": 1080})
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
            base = f"http://127.0.0.1:{port}/"
            expect = playwright.expect
            page.goto(base + "?demo=1")

            expect(page.get_by_role("heading", name="Coordination graph")).to_be_visible()
            expect(page.locator(".file-cluster")).to_have_count(4)
            expect(page.locator(".timeline-row")).to_have_count(3)
            expect(page.locator(".task-span")).to_have_count(3)
            expect(page.locator(".time-mark.commit")).to_have_count(3)
            expect(page.locator(".time-mark.decision")).to_have_count(4)
            expect(page.locator(".n-decision.superseded")).to_have_count(1)
            task = page.locator('[data-node="task:T-3"]')
            position = task.get_attribute("transform")
            assert task.bounding_box()["x"] < page.locator('[data-node="task:T-4"]').bounding_box()["x"]
            task.click()
            expect(page.locator("#node-inspector")).to_contain_text("Implement CRUD")
            expect(page.locator('.dimmed[data-node="agent:gemini"]')).to_be_visible()
            page.locator("#btn-reset").click()
            expect(page.locator(".graph-node.dimmed")).to_have_count(0)
            page.locator(".contract-conflict .edge-label").click()
            expect(page.locator("#node-inspector")).to_contain_text("Missing fields")
            page.locator("#btn-close-inspector").click()

            page.locator('[data-node="file:backend/db.py"]').click()
            expect(page.locator("#search-results")).to_contain_text("SUPERSEDED by D-3")
            expect(page.locator('.focused[data-node="decision:D-3"]')).to_be_visible()
            page.locator('[data-mode="impact"]').click()
            page.locator("#search-input").fill("render")
            page.get_by_role("button", name="Ask", exact=True).click()
            expect(page.locator("#search-results")).to_contain_text("app.js::show")
            expect(page.locator('.focused[data-node="symbol:lib.js::render"]')).to_be_visible()
            expect(page.locator('.focused[data-node="symbol:app.js::show"]')).to_be_visible()
            page.locator('[data-mode="path"]').click()
            page.locator("#search-input").fill("show")
            page.locator("#path-target").fill("render")
            page.get_by_role("button", name="Ask", exact=True).click()
            expect(page.locator(".path-result").first).to_have_attribute("aria-pressed", "true")
            expect(page.locator(".graph-edge.focused").first).to_contain_text("CALLS")
            page.locator("#btn-labels").click()
            expect(page.locator("#btn-labels")).to_have_text("Labels: On")
            page.locator("#btn-fit").click()
            camera = page.locator("#graph-canvas").get_attribute("viewBox")
            worker.call("claim_files", "codex", ["frontend/src/another.ts"], task_id="T-4")
            expect(page.locator('[data-node="file:frontend/src/another.ts"]')).to_be_visible()
            expect(task).to_have_attribute("transform", position)
            expect(page.locator("#graph-canvas")).to_have_attribute("viewBox", camera)
            page.get_by_role("button", name="Board", exact=True).click()
            assert "view=board" in page.url and "demo=1" in page.url
            page.reload()
            expect(page.get_by_role("heading", name="Task board")).to_be_visible()
            expect(page.locator(".board-column")).to_have_count(3)
            expect(page.locator(".board-card")).to_have_count(8)
            expect(page.locator('[data-task="T-6"]')).to_contain_text("Blocked")
            expect(page.locator('[data-task="T-4"]')).to_contain_text("Contract conflict")
            commit = page.locator('[data-task="T-3"] .board-commit')
            commit.locator("summary").click()
            expect(commit.locator("p")).to_contain_text("add GET/POST /api/todos")
            page.locator('[data-mode="recall"]').click()
            page.locator("#search-input").fill("JWT cookie auth")
            page.get_by_role("button", name="Ask", exact=True).click()
            expect(page.locator(".result-card").first).to_contain_text("D-4")
            expect(page.locator(".score-pill").first).to_be_visible()
            expect(page.locator("#feed-list")).to_contain_text("c7d8e9f")

            _http_post_json(port, "/api/caption", {"text": "Finishing the UI"})
            expect(page.locator("#demo-caption-text")).to_have_text("Finishing the UI")
            worker.call("complete_task", "T-4", agent="codex")
            expect(page.locator('[data-status="done"] [data-task="T-4"]')).to_be_visible()
            page.get_by_role("button", name="Graph", exact=True).click()
            expect(task).to_have_attribute("transform", position)
            expect(page.locator('.task-span').filter(has_text="T-4")).to_have_attribute(
                "title", re.compile("on completing T-4")
            )
            assert not errors
