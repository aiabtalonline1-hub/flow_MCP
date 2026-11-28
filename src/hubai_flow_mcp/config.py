"""Configuration helpers for HubAI Flow MCP."""

from __future__ import annotations

import os
import re
import sys

FLOW_HOME_URL = "https://flow.google.com/?hl=en"


def get_profile_dir() -> str:
    """Return the persistent Chrome profile directory for Google Flow sessions."""
    default_dir = os.path.expanduser("~/.google-flow-mcp/chrome-profile")
    path = os.environ.get("FLOW_CHROME_PROFILE", default_dir)
    os.makedirs(path, exist_ok=True)
    return path


def get_media_dir() -> str:
    """Return the directory where generated videos and images are saved."""
    default_dir = os.path.expanduser("~/Downloads/google-flow")
    path = os.path.expanduser(os.environ.get("FLOW_MEDIA_DIR") or default_dir)
    os.makedirs(path, exist_ok=True)
    return path


def show_browser_enabled() -> bool:
    """Whether to show the Chrome window during generation.

    Defaults to visible on Windows to prevent background tab throttling.
    """
    raw = os.environ.get("FLOW_SHOW_BROWSER")
    if raw is not None:
        return raw.strip().lower() in ("1", "true", "yes")
    return sys.platform == "win32"


def slugify(text: str, max_len: int = 40) -> str:
    """Create a filesystem-safe slug from a prompt."""
    cleaned = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return cleaned[:max_len] or "hubai_flow"
