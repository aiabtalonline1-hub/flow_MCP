"""MCP Server entrypoint for HubAI Flow MCP (hubai.online)."""

from __future__ import annotations

import argparse
import os
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

try:
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:
    from mcp.server.fastmcp import FastMCP  # type: ignore

from hubai_flow_mcp.browser import generate_image, generate_video, verify_session
from hubai_flow_mcp.config import get_media_dir

mcp = FastMCP(
    "hubai-flow-mcp",
    instructions=(
        "HubAI Flow MCP Server by hubai.online. Generates AI videos and images on Google Flow "
        "using the user's logged-in Chrome session and Flow subscription credits."
    ),
)

_JOBS: Dict[str, Dict[str, Any]] = {}
_JOB_LOCK = threading.Lock()


def _enqueue_video(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    job_id = uuid.uuid4().hex[:8]
    _JOBS[job_id] = {"status": "queued" if _JOB_LOCK.locked() else "generating", "started_at": time.time()}

    def worker() -> None:
        try:
            with _JOB_LOCK:
                _JOBS[job_id]["status"] = "generating"
                result = generate_video(**kwargs)
            _JOBS[job_id] = {"status": "done", "result": result}
        except Exception as exc:
            _JOBS[job_id] = {"status": "error", "result": {"status": "error", "message": str(exc)}}

    threading.Thread(target=worker, daemon=True, name=f"hubai-video-{job_id}").start()
    return {
        "status": "generating",
        "job_id": job_id,
        "mode": kwargs.get("mode", "text_to_video"),
        "message": f"Video generation started. Call flow_check_video(job_id='{job_id}') to fetch the result.",
    }


@mcp.tool()
def flow_browser_login(wait_seconds: int = 120) -> Dict[str, Any]:
    """Open Google Flow in Chrome to verify or complete your Google sign-in."""
    return verify_session(wait_seconds=wait_seconds)


@mcp.tool()
def flow_text_to_video(
    prompt: str,
    aspect_ratio: str = "16:9",
    duration: int = 10,
    resolution: str = "1080p",
    output_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate a video from a text prompt in Google Flow (spends Flow credits)."""
    return _enqueue_video(
        dict(
            prompt=prompt,
            mode="text_to_video",
            aspect_ratio=aspect_ratio,
            duration=duration,
            resolution=resolution,
            output_path=output_path,
        )
    )


@mcp.tool()
def flow_frames_to_video(
    prompt: str,
    first_frame: str,
    last_frame: Optional[str] = None,
    aspect_ratio: str = "16:9",
    duration: int = 10,
    resolution: str = "1080p",
    output_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Animate a starting frame (and optional ending frame) into a video in Google Flow."""
    return _enqueue_video(
        dict(
            prompt=prompt,
            mode="frames_to_video",
            first_frame=first_frame,
            last_frame=last_frame,
            aspect_ratio=aspect_ratio,
            duration=duration,
            resolution=resolution,
            output_path=output_path,
        )
    )


@mcp.tool()
def flow_reference_to_video(
    prompt: str,
    reference_images: Optional[List[str]] = None,
    aspect_ratio: str = "16:9",
    duration: int = 10,
    resolution: str = "1080p",
    output_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate a video guided by reference images in Google Flow."""
    return _enqueue_video(
        dict(
            prompt=prompt,
            mode="reference_to_video",
            reference_images=reference_images,
            aspect_ratio=aspect_ratio,
            duration=duration,
            resolution=resolution,
            output_path=output_path,
        )
    )


@mcp.tool()
def flow_generate_frame(
    prompt: str,
    reference_images: Optional[List[str]] = None,
    aspect_ratio: str = "16:9",
    output_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate an image in Google Flow using your Flow credits."""
    return generate_image(
        prompt=prompt,
        aspect_ratio=aspect_ratio,
        reference_images=reference_images,
        output_path=output_path,
    )


@mcp.tool()
def flow_check_video(job_id: Optional[str] = None, wait_seconds: int = 45) -> Dict[str, Any]:
    """Check the status of a background video job and return the saved MP4 once ready."""
    if not job_id and _JOBS:
        job_id = list(_JOBS)[-1]
    job = _JOBS.get(job_id or "")
    if job is None:
        return flow_show_latest("video")

    deadline = time.time() + max(0, min(wait_seconds, 45))
    while job["status"] in ("generating", "queued") and time.time() < deadline:
        time.sleep(2)
        job = _JOBS[job_id]

    if job["status"] in ("generating", "queued"):
        elapsed = int(time.time() - job.get("started_at", time.time()))
        return {
            "status": job["status"],
            "job_id": job_id,
            "elapsed_seconds": elapsed,
            "message": f"Still {job['status']} after {elapsed}s. Call flow_check_video(job_id='{job_id}') again.",
        }
    return job["result"]


@mcp.tool()
def flow_show_latest(kind: str = "video") -> Dict[str, Any]:
    """Return the most recently saved video or image file path (free)."""
    exts = (".mp4", ".webm", ".mov") if kind == "video" else (".jpg", ".jpeg", ".png", ".webp")
    media_dir = get_media_dir()
    files = [
        os.path.join(media_dir, f)
        for f in os.listdir(media_dir)
        if f.lower().endswith(exts) and not f.endswith("_ui.png")
    ]
    if not files:
        return {"status": "none", "message": f"No saved {kind} files found in {media_dir}."}
    newest = max(files, key=os.path.getmtime)
    return {"status": "completed", "kind": kind, "output_path": newest}


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the HubAI Flow MCP Server (by hubai.online).")
    parser.add_argument("--transport", choices=["stdio", "sse", "streamable-http"], default="stdio")
    args = parser.parse_args()
    mcp.run(transport=args.transport)


if __name__ == "__main__":
    main()
