"""Playwright browser controller for Google Flow (hubai.online)."""

from __future__ import annotations

import base64
import os
import re
import time
import uuid
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional

from playwright.sync_api import BrowserContext, Page, sync_playwright

from hubai_flow_mcp.config import (
    FLOW_HOME_URL,
    get_media_dir,
    get_profile_dir,
    show_browser_enabled,
    slugify,
)

_CTA_PATTERN = re.compile(r"create with (google )?flow|get started|start creating", re.I)
_NEW_PROJECT_PATTERN = re.compile(r"^\+?\s*new project$", re.I)


@contextmanager
def open_flow_browser(visible: Optional[bool] = None) -> Iterator[BrowserContext]:
    """Launch persistent Chrome context using the saved Google Flow profile."""
    profile_dir = get_profile_dir()
    lock_file = os.path.join(profile_dir, "SingletonLock")
    if os.path.lexists(lock_file):
        try:
            os.remove(lock_file)
        except OSError:
            pass

    show = show_browser_enabled() if visible is None else visible
    args = ["--no-first-run", "--no-default-browser-check", "--lang=en-US"]
    if not show:
        args.extend(
            [
                "--window-position=-32000,-32000",
                "--window-size=1440,900",
                "--disable-background-timer-throttling",
                "--disable-backgrounding-occluded-windows",
                "--disable-renderer-backgrounding",
            ]
        )

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=profile_dir,
            channel="chrome",
            headless=False,
            chromium_sandbox=True,
            accept_downloads=True,
            locale="en-US",
            extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
            viewport={"width": 1440, "height": 900},
            args=args,
        )
        try:
            yield ctx
        finally:
            ctx.close()


def _navigate(page: Page, url: str = FLOW_HOME_URL) -> None:
    """Navigate with simple retry on transient ERR_ABORTED redirects."""
    for attempt in range(3):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            return
        except Exception as exc:
            if "ERR_ABORTED" not in str(exc) or attempt == 2:
                raise
            time.sleep(2)


def _is_authenticated(page: Page) -> bool:
    """Return True if the page is inside a signed-in Google Flow workspace."""
    url = page.url
    if "accounts.google.com" in url or "/about" in url:
        return False
    if page.locator("textarea:visible, [contenteditable='true'][role='textbox']:visible").count() > 0:
        return True
    new_proj = page.get_by_text(re.compile(r"new project", re.I))
    if new_proj.count() > 0 and new_proj.first.is_visible():
        return True
    try:
        return "flow.google.com" in url and bool(
            page.evaluate(
                """() => [...document.querySelectorAll('[aria-label]')]
                .some(el => /[\\w.+-]+@[\\w-]+\\.[\\w.-]+/.test(el.getAttribute('aria-label') || ''))"""
            )
        )
    except Exception:
        return False


def _click_cta_if_present(page: Page) -> bool:
    for role in ("button", "link"):
        loc = page.get_by_role(role, name=_CTA_PATTERN)
        if loc.count() > 0 and loc.first.is_visible():
            loc.first.click()
            time.sleep(3)
            return True
    return False


def _open_new_project(page: Page) -> None:
    """Click '+ New project' once if on the Flow dashboard, then wait for editor."""
    if _click_cta_if_present(page):
        time.sleep(3)

    btn = page.get_by_role("button", name=re.compile(r"new project", re.I))
    if btn.count() > 0 and btn.first.is_visible():
        btn.first.click()
        time.sleep(6)
        return

    txt = page.get_by_text(_NEW_PROJECT_PATTERN)
    if txt.count() > 0 and txt.first.is_visible():
        try:
            txt.first.click(timeout=10000)
            time.sleep(6)
        except Exception:
            pass


def _find_prompt_box(page: Page) -> Any:
    box = page.get_by_role("textbox", name=re.compile(r"what do you want to create|describe", re.I))
    if box.count() == 0:
        box = page.locator("textarea:visible, [contenteditable='true'][role='textbox']:visible")
    target = box.first
    target.wait_for(state="visible", timeout=35000)
    return target


def _configure_settings(page: Page, kind: str, aspect_ratio: str, resolution: Optional[str] = None) -> Dict[str, Any]:
    """Attempt to apply Video/Image, aspect ratio, resolution, and x1 count in Flow's settings pill."""
    applied: Dict[str, Any] = {}
    try:
        pill = page.locator("button").filter(has_text=re.compile(r"(Video|Image).*x\d", re.I))
        if pill.count() == 0 or not pill.first.is_visible():
            return applied
        pill.first.click()
        time.sleep(1)

        kind_opt = page.get_by_role("radio", name=re.compile(rf"^{kind}$", re.I))
        if kind_opt.count() > 0 and kind_opt.first.is_visible():
            kind_opt.first.click()
            applied["kind"] = kind
            time.sleep(0.5)

        ratio_opt = page.get_by_role("radio", name=re.compile(rf"(^|\s){re.escape(aspect_ratio)}$"))
        if ratio_opt.count() > 0 and ratio_opt.first.is_visible():
            ratio_opt.first.click()
            applied["aspect_ratio"] = aspect_ratio
            time.sleep(0.5)

        if resolution:
            res_opt = page.get_by_role("radio", name=re.compile(rf"{re.escape(resolution)}", re.I))
            if res_opt.count() > 0 and res_opt.first.is_visible():
                res_opt.first.click()
                applied["resolution"] = resolution
                time.sleep(0.5)

        cnt_opt = page.get_by_role("radio", name=re.compile(r"^x1$"))
        if cnt_opt.count() > 0 and cnt_opt.first.is_visible():
            cnt_opt.first.click()
            applied["count"] = 1
            time.sleep(0.5)
    except Exception:
        pass
    finally:
        try:
            page.keyboard.press("Escape")
            time.sleep(0.4)
        except Exception:
            pass
    return applied


def _collect_video_srcs(page: Page) -> List[str]:
    return page.evaluate(
        """() => [...document.querySelectorAll('video')]
        .map(v => v.currentSrc || v.src || (v.querySelector('source') || {}).src || '')
        .filter(Boolean)"""
    )


def _download_bytes(ctx: BrowserContext, page: Page, url: str) -> Optional[bytes]:
    if url.startswith("blob:"):
        b64 = page.evaluate(
            """async (u) => {
                const r = await fetch(u);
                const buf = await r.arrayBuffer();
                const bytes = new Uint8Array(buf);
                let s = '';
                for (let i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
                return btoa(s);
            }""",
            url,
        )
        return base64.b64decode(b64) if b64 else None
    resp = ctx.request.get(url, timeout=120000)
    return resp.body() if resp.ok else None


def verify_session(wait_seconds: int = 120) -> Dict[str, Any]:
    """Open Google Flow in visible Chrome to verify or complete sign-in."""
    with open_flow_browser(visible=True) as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        _navigate(page, FLOW_HOME_URL)
        time.sleep(4)
        _click_cta_if_present(page)

        deadline = time.time() + max(1, wait_seconds)
        logged_in = False
        while time.time() < deadline:
            try:
                if _is_authenticated(page):
                    logged_in = True
                    break
            except Exception:
                pass
            time.sleep(2)

        shot = os.path.join(get_media_dir(), "flow_session_status.png")
        page.screenshot(path=shot)
        return {
            "status": "authenticated" if logged_in else "waiting_for_login",
            "current_url": page.url,
            "profile_dir": get_profile_dir(),
            "screenshot_path": shot,
            "message": (
                "Google Flow session is authenticated and ready."
                if logged_in
                else "Not signed in yet. Sign in using regular Chrome with the profile dir, then retry."
            ),
        }


def generate_video(
    prompt: str,
    mode: str = "text_to_video",
    aspect_ratio: str = "16:9",
    duration: int = 10,
    resolution: str = "1080p",
    first_frame: Optional[str] = None,
    last_frame: Optional[str] = None,
    reference_images: Optional[List[str]] = None,
    output_path: Optional[str] = None,
    timeout_seconds: int = 600,
) -> Dict[str, Any]:
    """Generate a video in Google Flow and download the resulting MP4."""
    if not output_path:
        fname = f"hubai_flow_{slugify(prompt)}_{uuid.uuid4().hex[:6]}.mp4"
        output_path = os.path.join(get_media_dir(), fname)
    else:
        output_path = os.path.abspath(output_path)
        os.makedirs(os.path.dirname(output_path), exist_ok=True)

    captured_mp4s: List[str] = []

    def on_response(resp: Any) -> None:
        try:
            ct = resp.headers.get("content-type", "").lower()
            u = resp.url
            if "video/mp4" in ct or u.endswith(".mp4") or ("video" in ct and "googlevideo.com" in u):
                if u not in captured_mp4s:
                    captured_mp4s.append(u)
        except Exception:
            pass

    with open_flow_browser() as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.on("response", on_response)
        _navigate(page, FLOW_HOME_URL)
        time.sleep(5)
        _open_new_project(page)

        if "accounts.google.com" in page.url or "/about" in page.url:
            raise RuntimeError("Not signed in to Google Flow. Run flow_browser_login first.")

        # Upload optional frames / reference images
        files = [
            os.path.abspath(p)
            for p in ([first_frame, last_frame] + (reference_images or []))
            if p and os.path.exists(p)
        ]
        if files:
            fi = page.locator("input[type='file']")
            if fi.count() > 0:
                fi.first.set_input_files(files)
                time.sleep(4)

        prompt_box = _find_prompt_box(page)
        settings = _configure_settings(page, kind="video", aspect_ratio=aspect_ratio, resolution=resolution)

        initial_srcs = set(_collect_video_srcs(page))
        initial_captured = len(captured_mp4s)
        full_prompt = f"Create a {duration}-second {resolution} video ({aspect_ratio}): {prompt}"

        prompt_box.click()
        prompt_box.fill(full_prompt)
        time.sleep(1)

        submitted = False
        for pat in (r"^start generation$", r"^generate$", r"^submit$", r"^send$"):
            btn = page.get_by_role("button", name=re.compile(pat, re.I))
            if btn.count() > 0 and btn.last.is_visible() and btn.last.is_enabled():
                btn.last.click()
                submitted = True
                break
        if not submitted:
            prompt_box.press("Enter")

        deadline = time.time() + timeout_seconds
        final_src: Optional[str] = None
        approved = False

        while time.time() < deadline:
            if not approved:
                for role in ("radio", "button"):
                    app = page.get_by_role(role, name="Approve", exact=True)
                    if app.count() > 0 and app.last.is_visible():
                        app.last.click()
                        approved = True
                        time.sleep(3)
                        break

            if len(captured_mp4s) > initial_captured:
                final_src = captured_mp4s[-1]
                break

            # Hover generated video thumbnails so Flow loads the <video> stream
            thumbs = page.locator('img[alt="Generated video thumbnail"]')
            if thumbs.count() > 0:
                try:
                    thumbs.last.hover(timeout=3000)
                    time.sleep(1.5)
                except Exception:
                    pass

            new_srcs = [s for s in _collect_video_srcs(page) if s not in initial_srcs]
            if new_srcs:
                final_src = new_srcs[-1]
                break

            time.sleep(3)

        ui_shot = os.path.splitext(output_path)[0] + "_ui.png"
        page.screenshot(path=ui_shot)

        saved_path: Optional[str] = None
        if final_src:
            data = _download_bytes(ctx, page, final_src)
            if data:
                with open(output_path, "wb") as f:
                    f.write(data)
                saved_path = output_path

        return {
            "status": "completed" if saved_path else "timed_out",
            "mode": mode,
            "project_url": page.url,
            "settings": settings,
            "prompt": full_prompt,
            "output_path": saved_path,
            "ui_screenshot": ui_shot,
            "message": (
                f"Video saved to {saved_path}"
                if saved_path
                else f"Video did not finish within {timeout_seconds}s. Check {page.url}"
            ),
        }


def generate_image(
    prompt: str,
    aspect_ratio: str = "16:9",
    reference_images: Optional[List[str]] = None,
    output_path: Optional[str] = None,
    timeout_seconds: int = 240,
) -> Dict[str, Any]:
    """Generate an image in Google Flow and save it locally."""
    if not output_path:
        fname = f"hubai_flow_{slugify(prompt)}_{uuid.uuid4().hex[:6]}.jpg"
        output_path = os.path.join(get_media_dir(), fname)
    else:
        output_path = os.path.abspath(output_path)
        os.makedirs(os.path.dirname(output_path), exist_ok=True)

    with open_flow_browser() as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        _navigate(page, FLOW_HOME_URL)
        time.sleep(5)
        _open_new_project(page)

        if "accounts.google.com" in page.url or "/about" in page.url:
            raise RuntimeError("Not signed in to Google Flow. Run flow_browser_login first.")

        files = [os.path.abspath(p) for p in (reference_images or []) if p and os.path.exists(p)]
        if files:
            fi = page.locator("input[type='file']")
            if fi.count() > 0:
                fi.first.set_input_files(files)
                time.sleep(4)

        prompt_box = _find_prompt_box(page)
        settings = _configure_settings(page, kind="image", aspect_ratio=aspect_ratio)

        before_imgs = set(
            page.evaluate(
                """() => [...document.querySelectorAll('img')]
                .filter(i => i.naturalWidth > 200)
                .map(i => i.src)"""
            )
        )

        prompt_box.click()
        prompt_box.fill(f"Generate an image ({aspect_ratio}): {prompt}")
        time.sleep(1)
        prompt_box.press("Enter")

        deadline = time.time() + timeout_seconds
        found_src: Optional[str] = None
        while time.time() < deadline:
            for role in ("radio", "button"):
                app = page.get_by_role(role, name="Approve", exact=True)
                if app.count() > 0 and app.last.is_visible():
                    app.last.click()
                    time.sleep(3)
                    break

            imgs = page.evaluate(
                """() => [...document.querySelectorAll('img')]
                .filter(i => i.naturalWidth > 200)
                .map(i => i.src)"""
            )
            new_imgs = [s for s in imgs if s not in before_imgs]
            if new_imgs:
                found_src = re.sub(r"=[^/=]*$", "=s0", new_imgs[-1])
                break
            time.sleep(3)

        saved_path: Optional[str] = None
        if found_src:
            data = _download_bytes(ctx, page, found_src)
            if data:
                with open(output_path, "wb") as f:
                    f.write(data)
                saved_path = output_path

        return {
            "status": "completed" if saved_path else "timed_out",
            "mode": "image",
            "project_url": page.url,
            "settings": settings,
            "output_path": saved_path,
            "message": f"Image saved to {saved_path}" if saved_path else "Image generation timed out.",
        }
