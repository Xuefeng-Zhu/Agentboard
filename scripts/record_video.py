#!/usr/bin/env python3
"""Record a 1080p demo video of AgentBoard using Playwright + ffmpeg.

Workflow:
1. Copies `.agentboard/board` into a temp directory and starts `agentboard serve` there.
2. Opens `http://127.0.0.1:<port>/?demo=1` in headless Chromium at 1920x1080 with video recording.
3. Drives the 5 MCP coordination scenarios from `scripts/demo.py` plus live Why?/Recall UI queries,
   posting step captions to `POST /api/caption`.
4. Transcodes Playwright's recorded `.webm` to H.264 1920x1080 30fps `demo/agentboard-demo.mp4`.
"""

from __future__ import annotations

import os

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import httpx2
from playwright.async_api import Page, async_playwright

# Ensure sibling scripts/demo.py is importable regardless of cwd
SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import demo as demo_mod  # noqa: E402

VIEWPORT_W = 1920
VIEWPORT_H = 1080


def find_ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError as exc:
        raise RuntimeError(
            "ffmpeg not found on PATH and imageio-ffmpeg is not installed."
        ) from exc


async def post_caption(http: httpx2.AsyncClient, base_url: str, text: str) -> None:
    resp = await http.post(f"{base_url}/api/caption", json={"text": text})
    if resp.status_code != 200:
        raise RuntimeError(f"POST /api/caption failed ({resp.status_code}): {resp.text}")


async def type_and_submit_search(
    page: Page,
    query: str,
    *,
    expect_text: str,
    typing_delay_ms: int = 38,
) -> None:
    inp = page.locator("#search-input")
    await inp.click()
    await inp.fill("")
    await inp.type(query, delay=typing_delay_ms)
    await asyncio.sleep(0.35)
    await page.locator("#search-form button[type='submit']").click()
    results = page.locator("#search-results")
    await results.get_by_text(expect_text).first.wait_for(state="visible", timeout=8000)


async def wait_for_caption(page: Page, expected: str) -> None:
    await page.locator("#demo-caption-text").filter(has_text=expected).wait_for(
        state="visible",
        timeout=5000,
    )


async def assert_no_error_state(page: Page, step_label: str) -> None:
    status_text = (await page.locator("#live-status .live-text").inner_text()).strip()
    if status_text != "LIVE":
        raise RuntimeError(f"[{step_label}] Expected LIVE status, got {status_text!r}")
    search_text = await page.locator("#search-results").inner_text()
    if "Error:" in search_text:
        raise RuntimeError(f"[{step_label}] Error visible in search panel: {search_text}")


async def record_demo(
    output_mp4: Path, startup_timeout: float = demo_mod.DEFAULT_STARTUP_TIMEOUT,
) -> dict[str, Any]:
    ffmpeg_exe = find_ffmpeg()
    source_board = REPO_ROOT / ".agentboard" / "board"
    output_mp4.parent.mkdir(parents=True, exist_ok=True)

    page_errors: list[str] = []
    console_errors: list[str] = []

    with tempfile.TemporaryDirectory(prefix="agentboard-video-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        tmp_board = demo_mod.prepare_temp_board(source_board, tmp_path / "board")
        video_dir = tmp_path / "raw_video"
        video_dir.mkdir(parents=True, exist_ok=True)

        port = demo_mod.free_port()
        base_url = f"http://127.0.0.1:{port}"
        mcp_url = f"{base_url}/mcp"
        dashboard_url = f"{base_url}/?demo=1"

        os.environ.setdefault("AGENTBOARD_DISPLAY_PATH", ".agentboard/board")
        proc = demo_mod.start_demo_server(tmp_board, port=port, timeout=startup_timeout)
        try:
            async with httpx2.AsyncClient(trust_env=False, timeout=10.0) as http:
                # Set intro caption BEFORE opening the page so frame 1 is never blank
                intro_caption = "Three coding agents share one Relate graph"
                await post_caption(http, base_url, intro_caption)

                async with async_playwright() as p:
                    browser = await p.chromium.launch(headless=True)
                    context = await browser.new_context(
                        viewport={"width": VIEWPORT_W, "height": VIEWPORT_H},
                        record_video_dir=str(video_dir),
                        timezone_id="America/Los_Angeles",
                        record_video_size={"width": VIEWPORT_W, "height": VIEWPORT_H},
                    )
                    page = await context.new_page()
                    page.on("pageerror", lambda err: page_errors.append(str(err)))
                    page.on(
                        "console",
                        lambda msg: console_errors.append(msg.text)
                        if msg.type == "error"
                        else None,
                    )

                    await page.goto(dashboard_url, wait_until="networkidle")
                    await page.locator("#stat-agents").filter(has_text="3").wait_for(timeout=8000)
                    await wait_for_caption(page, intro_caption)
                    await page.locator(".feed-item").first.wait_for(state="visible", timeout=8000)
                    # Ensure graph fits comfortably inside the 1920x1080 viewport with caption bar
                    await asyncio.sleep(0.4)
                    await page.locator("#btn-fit").click()
                    await assert_no_error_state(page, "intro")

                    # ---- Beat 1: Intro (~6.5s) ----
                    print("  [1/8] Intro: Three coding agents share one Relate graph", flush=True)
                    await asyncio.sleep(6.2)

                    async with AsyncExitStack() as shared_stack:
                        codex = await demo_mod.connect_agent(shared_stack, mcp_url)
                        gemini = await demo_mod.connect_agent(shared_stack, mcp_url)

                        async with AsyncExitStack() as claude_stack:
                            claude = await demo_mod.connect_agent(claude_stack, mcp_url)

                            # ---- Beat 2: Why(backend/db.py) -> D-1 superseded by D-3 (~10s) ----
                            print("  [2/8] Why(backend/db.py): D-1 superseded by D-3", flush=True)
                            why_caption = "why(backend/db.py) → D-3 supersedes D-1 + linked git commits"
                            await post_caption(http, base_url, why_caption)
                            await wait_for_caption(page, why_caption)
                            await type_and_submit_search(
                                page,
                                "backend/db.py",
                                expect_text="SUPERSEDED by D-3",
                            )
                            await assert_no_error_state(page, "why_db")
                            await asyncio.sleep(8.5)

                            # ---- Beat 3: Conflict + unblocked alternatives (~11.5s) ----
                            print("  [3/8] Claim conflict: codex vs claude on backend/api/todos.py", flush=True)
                            conflict_caption = (
                                "codex tries to edit a file claude holds → conflict + unblocked alternatives"
                            )
                            await post_caption(http, base_url, conflict_caption)
                            await wait_for_caption(page, conflict_caption)
                            await asyncio.sleep(1.2)
                            await demo_mod.step_claim_conflict(codex, verbose=False)
                            await page.locator(".graph-banner.conflict").wait_for(
                                state="visible",
                                timeout=5000,
                            )
                            await assert_no_error_state(page, "conflict")
                            await asyncio.sleep(9.8)

                            # ---- Beat 4: Gemini whats_blocking_me (~11s) ----
                            print("  [4/8] Dependency traversal: gemini whats_blocking_me", flush=True)
                            block_caption = "gemini: what's blocking me? (dependency traversal)"
                            await post_caption(http, base_url, block_caption)
                            await wait_for_caption(page, block_caption)
                            await asyncio.sleep(1.0)
                            block_res = await demo_mod.step_whats_blocking_me(gemini, verbose=False)
                            assert block_res.get("deepest_blockers"), "Expected blockers for gemini"
                            # Select T-6 in Gemini's card to highlight it & inspect DEPENDS_ON T-3, T-5
                            await page.locator("[data-focus-node='task:T-6']").first.click()
                            await page.locator("#node-inspector").get_by_text("T-3, T-5").wait_for(
                                state="visible",
                                timeout=5000,
                            )
                            await assert_no_error_state(page, "whats_blocking_me")
                            await asyncio.sleep(9.5)

                            # ---- Beat 5: Claude logs decision -> embedded in Relate vector index (~11s) ----
                            print("  [5/8] Log decision: claude logs D-5 (embedded in Relate)", flush=True)
                            close_btn = page.locator("#btn-close-inspector")
                            if await close_btn.is_visible():
                                await close_btn.click()
                            dec_caption = "claude logs a decision → embedded in Relate's vector index"
                            await post_caption(http, base_url, dec_caption)
                            await wait_for_caption(page, dec_caption)
                            await asyncio.sleep(0.8)
                            dec_res = await demo_mod.step_log_decision(claude, verbose=False)
                            assert dec_res["id"], "Expected decision id"
                            await page.locator(".graph-banner.decision").wait_for(
                                state="visible",
                                timeout=5000,
                            )
                            await page.locator("#stat-decisions").filter(has_text="5").wait_for(
                                timeout=5000,
                            )
                            await assert_no_error_state(page, "log_decision")
                            await asyncio.sleep(9.5)

                            # ---- Beat 6: Codex semantic recall + Why box query (~12.5s) ----
                            print("  [6/8] Semantic recall: 'should we cache in memory?'", flush=True)
                            recall_caption = (
                                "codex asks 'should we cache in memory?' → vector SEARCH + graph hop"
                            )
                            await post_caption(http, base_url, recall_caption)
                            await wait_for_caption(page, recall_caption)
                            await asyncio.sleep(0.8)
                            recall_res = await demo_mod.step_recall_decisions(codex, verbose=False)
                            assert recall_res.get("results"), "Expected semantic recall results"
                            await type_and_submit_search(
                                page,
                                "should we cache in memory?",
                                expect_text="Do not cache todos in process memory",
                            )
                            await assert_no_error_state(page, "recall_decisions")
                            await asyncio.sleep(10.0)

                        # Inner stack exited: Claude disconnects -> Beat 7: Handoff (~12.5s)
                        print("  [7/8] Agent crash & handoff: claude -> codex", flush=True)
                        handoff_caption = (
                            "claude crashes → codex takes over with full context (handoff)"
                        )
                        await post_caption(http, base_url, handoff_caption)
                        await wait_for_caption(page, handoff_caption)
                        await asyncio.sleep(1.2)
                        handoff_res = await demo_mod.step_handoff(codex, verbose=False)
                        assert handoff_res["open_tasks"], "Expected transferred tasks on handoff"
                        await page.locator(".graph-banner.handoff").wait_for(
                            state="visible",
                            timeout=5000,
                        )
                        await assert_no_error_state(page, "handoff")
                        await asyncio.sleep(10.5)

                    # ---- Beat 8: Outro (~7s) ----
                    print("  [8/8] Outro", flush=True)
                    outro_caption = (
                        "AgentBoard · git for code, Relate for the relationships between agents"
                    )
                    await post_caption(http, base_url, outro_caption)
                    await wait_for_caption(page, outro_caption)
                    await page.locator("#btn-fit").click()
                    await assert_no_error_state(page, "outro")
                    await asyncio.sleep(7.0)

                    video_handle = page.video
                    if video_handle is None:
                        raise RuntimeError("Playwright did not attach a video handle to the page")
                    await context.close()
                    webm_path = Path(await video_handle.path())
                    await browser.close()

            if page_errors or console_errors:
                raise RuntimeError(
                    f"Browser reported errors: page_errors={page_errors}, console_errors={console_errors}"
                )

            # Transcode Playwright WebM -> H.264 1920x1080 30fps MP4
            print(f"  Transcoding {webm_path.name} -> {output_mp4} (H.264 1080p 30fps)...", flush=True)
            cmd = [
                ffmpeg_exe,
                "-y",
                "-i",
                str(webm_path),
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-r",
                "30",
                "-vf",
                f"scale={VIEWPORT_W}:{VIEWPORT_H}:flags=lanczos",
                "-preset",
                "medium",
                "-crf",
                "22",
                "-movflags",
                "+faststart",
                str(output_mp4),
            ]
            proc_ff = subprocess.run(cmd, capture_output=True, text=True)
            if proc_ff.returncode != 0:
                raise RuntimeError(f"ffmpeg failed ({proc_ff.returncode}):\n{proc_ff.stderr}")

        finally:
            demo_mod.stop_demo_server(proc)

    info = probe_video(output_mp4)
    return info


def probe_video(video_path: Path) -> dict[str, Any]:
    ffprobe = shutil.which("ffprobe")
    size_bytes = video_path.stat().st_size
    info: dict[str, Any] = {
        "path": str(video_path),
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024 * 1024), 2),
    }
    if ffprobe:
        res = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_name,width,height,r_frame_rate:format=duration,size",
                "-of",
                "json",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(res.stdout)
        fmt = data.get("format", {})
        stream = (data.get("streams") or [{}])[0]
        info["duration_s"] = round(float(fmt.get("duration", 0.0)), 2)
        info["codec"] = stream.get("codec_name")
        info["width"] = stream.get("width")
        info["height"] = stream.get("height")
        info["fps"] = stream.get("r_frame_rate")
    return info


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Record the AgentBoard 1080p demo video with Playwright + ffmpeg.",
    )
    demo_mod.add_startup_timeout(parser)
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "demo" / "agentboard-demo.mp4",
        help="Output MP4 path (default: demo/agentboard-demo.mp4)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    print("Recording AgentBoard demo video at 1920x1080...", flush=True)
    info = asyncio.run(record_demo(args.output, args.startup_timeout))
    print(f"Done: {json.dumps(info, indent=2)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
