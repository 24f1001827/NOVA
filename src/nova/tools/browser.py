"""Authenticated browser automation via Playwright (CDP attach or persistent Chrome/Edge profile)."""

from __future__ import annotations

import atexit
import concurrent.futures
import contextlib
import urllib.parse
from pathlib import Path
from typing import Any

from nova.core.registry import ToolRegistry
from nova.core.types import RiskTier

_PAGE_DISTILL_JS = """
() => {
    const interactive = [];
    const candidates = document.querySelectorAll(
        'a[href], button, input, textarea, select, [role="button"], [role="link"]'
    );
    let idx = 1;
    for (const el of candidates) {
        if (idx > 20) break;
        const rect = el.getBoundingClientRect();
        if (rect.width < 4 || rect.height < 4) continue;
        const style = window.getComputedStyle(el);
        if (style.visibility === 'hidden' || style.display === 'none') continue;

        const tag = el.tagName.toLowerCase();
        const role = el.getAttribute('role') || tag;
        const label = (
            el.innerText ||
            el.getAttribute('aria-label') ||
            el.getAttribute('placeholder') ||
            el.getAttribute('title') ||
            el.getAttribute('name') ||
            el.value ||
            ''
        ).replace(/\\s+/g, ' ').trim().slice(0, 65);

        if (!label && tag !== 'input' && tag !== 'textarea') continue;
        interactive.push({
            index: idx++,
            role: role,
            label: label
        });
    }

    const headings = Array.from(document.querySelectorAll('h1, h2, h3'))
        .map(h => h.innerText.replace(/\\s+/g, ' ').trim())
        .filter(Boolean)
        .slice(0, 12);

    const bodyText = (document.body ? document.body.innerText : '')
        .replace(/\\n{3,}/g, '\\n\\n')
        .trim();

    return {
        title: document.title || '',
        url: window.location.href,
        headings: headings,
        text: bodyText,
        interactive: interactive
    };
}
"""


class BrowserSessionManager:
    """Thread-pinned Playwright controller attaching via CDP or persistent installed Chrome/Edge."""

    def __init__(self, profile_dir: Path, cdp_url: str = "http://127.0.0.1:9222") -> None:
        self.profile_dir = profile_dir
        self.cdp_url = cdp_url
        # Lazy single-thread executor keeps Playwright greenlets pinned without spawning idle threads
        self._executor: concurrent.futures.ThreadPoolExecutor | None = None
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._context_closed: bool = False
        self._mode: str = "uninitialized"
        atexit.register(self.close)

    def _mark_closed(self, *_args: Any) -> None:
        self._context_closed = True

    def _reset_context(self) -> None:
        if self._context is not None:
            with contextlib.suppress(Exception):
                self._context.close()
        if self._browser is not None:
            with contextlib.suppress(Exception):
                self._browser.close()
        self._context = None
        self._browser = None
        self._context_closed = False

    def _run_on_pw_thread(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        if self._executor is None:
            self._executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="nova-playwright",
            )

        def _with_recovery() -> Any:
            try:
                return fn(*args, **kwargs)
            except Exception as exc:
                if "has been closed" in str(exc) or "TargetClosedError" in type(exc).__name__:
                    # User closed the browser window or a stale profile locked — relaunch cleanly once!
                    self._reset_context()
                    return fn(*args, **kwargs)
                raise

        future = self._executor.submit(_with_recovery)
        return future.result(timeout=35)

    def _bind_context(self, ctx: Any, mode: str) -> Any:
        self._context = ctx
        self._context_closed = False
        self._mode = mode
        with contextlib.suppress(Exception):
            ctx.on("close", self._mark_closed)
        return ctx

    def _ensure_context(self) -> Any:
        if self._context is not None:
            is_dead = self._context_closed
            if not is_dead and self._browser is not None:
                with contextlib.suppress(Exception):
                    is_dead = not self._browser.is_connected()
            if not is_dead:
                try:
                    # Verify at least one open page or healthy context
                    _ = self._context.pages
                    return self._context
                except Exception:  # noqa: BLE001
                    is_dead = True
            if is_dead:
                self._reset_context()

        from playwright.sync_api import sync_playwright

        if self._pw is None:
            self._pw = sync_playwright().start()

        # 1. Try attaching to an already-open Chrome/Edge exposing CDP on port 9222
        with contextlib.suppress(Exception):
            browser = self._pw.chromium.connect_over_cdp(self.cdp_url, timeout=1500)
            self._browser = browser
            ctx = browser.contexts[0] if browser.contexts else browser.new_context()
            return self._bind_context(ctx, f"cdp_attached ({self.cdp_url})")

        # 2. Launch user's natively installed Chrome or Edge with a persistent NOVA profile
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        for channel in ("chrome", "msedge"):
            with contextlib.suppress(Exception):
                ctx = self._pw.chromium.launch_persistent_context(
                    user_data_dir=str(self.profile_dir),
                    channel=channel,
                    headless=False,
                    args=["--disable-blink-features=AutomationControlled"],
                    no_viewport=True,
                )
                # Probe that the persistent context wasn't immediately handed off to an existing process
                if ctx.pages:
                    return self._bind_context(ctx, f"persistent_{channel}")
                with contextlib.suppress(Exception):
                    ctx.new_page()
                    return self._bind_context(ctx, f"persistent_{channel}")

        # 3. Clean non-persistent fallback (e.g., if persistent profile folder is locked by another window)
        for channel in ("chrome", "msedge"):
            with contextlib.suppress(Exception):
                browser = self._pw.chromium.launch(
                    channel=channel,
                    headless=False,
                    args=["--disable-blink-features=AutomationControlled"],
                )
                self._browser = browser
                ctx = browser.new_context(no_viewport=True)
                return self._bind_context(ctx, f"fresh_{channel}")

        # 4. Last resort: bundled Playwright Chromium if installed
        browser = self._pw.chromium.launch(headless=False)
        self._browser = browser
        ctx = browser.new_context(no_viewport=True)
        return self._bind_context(ctx, "fresh_chromium")

    def _active_page(self) -> Any:
        ctx = self._ensure_context()
        pages = [p for p in ctx.pages if not p.is_closed()]
        if not pages:
            return ctx.new_page()
        return pages[-1]

    def _distill_page(self, page: Any, max_chars: int = 2400) -> dict[str, Any]:
        raw = page.evaluate(_PAGE_DISTILL_JS)
        text = str(raw.get("text", ""))
        cap = max(400, min(max_chars, 8000))
        return {
            "browser_mode": self._mode,
            "title": str(raw.get("title", ""))[:120],
            "url": str(raw.get("url", ""))[:180],
            "headings": raw.get("headings", []),
            "text_excerpt": text[:cap],
            "truncated": len(text) > cap,
            "interactive_elements": raw.get("interactive", []),
        }

    def open_url(self, url: str) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            target = url.strip()
            if "://" not in target and not target.startswith("about:"):
                target = "https://" + target
            ctx = self._ensure_context()
            # Reuse blank initial tab if empty, otherwise open a clean tab
            pages = [p for p in ctx.pages if not p.is_closed()]
            if len(pages) == 1 and pages[0].url in {"about:blank", "chrome://newtab/", "edge://newtab/"}:
                page = pages[0]
            else:
                page = ctx.new_page()
            page.goto(target, wait_until="domcontentloaded", timeout=20000)
            page.bring_to_front()
            return self._distill_page(page, max_chars=2000)

        return self._run_on_pw_thread(_op)

    def search_web(self, query: str) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            encoded = urllib.parse.quote_plus(query.strip())
            search_url = f"https://duckduckgo.com/?q={encoded}"
            return self.open_url_in_current_or_new(search_url)

        return self._run_on_pw_thread(_op)

    def open_url_in_current_or_new(self, target: str) -> dict[str, Any]:
        ctx = self._ensure_context()
        pages = [p for p in ctx.pages if not p.is_closed()]
        if len(pages) == 1 and pages[0].url in {"about:blank", "chrome://newtab/", "edge://newtab/"}:
            page = pages[0]
        else:
            page = ctx.new_page()
        page.goto(target, wait_until="domcontentloaded", timeout=20000)
        page.wait_for_timeout(800)
        page.bring_to_front()
        return self._distill_page(page, max_chars=2400)

    def read_current_page(self, max_chars: int = 3200) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            page = self._active_page()
            return self._distill_page(page, max_chars=max_chars)

        return self._run_on_pw_thread(_op)

    def click_element(self, target: str) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            page = self._active_page()
            query = target.strip()

            # Support CSS selector prefix ('css:...') or visible text / accessible role matching
            if query.startswith("css:"):
                locator = page.locator(query[4:].strip()).first
            else:
                # Try exact button/link accessible name first, then general text match
                btn = page.get_by_role("button", name=query)
                lnk = page.get_by_role("link", name=query)
                if btn.count() > 0:
                    locator = btn.first
                elif lnk.count() > 0:
                    locator = lnk.first
                else:
                    locator = page.get_by_text(query).first

            locator.click(timeout=7000)
            page.wait_for_timeout(700)
            return {
                "clicked": query,
                "title": page.title(),
                "url": page.url,
            }

        return self._run_on_pw_thread(_op)

    def type_into_element(self, target: str, text: str, press_enter: bool = False) -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            page = self._active_page()
            query = target.strip()

            if query.startswith("css:"):
                locator = page.locator(query[4:].strip()).first
            else:
                by_placeholder = page.get_by_placeholder(query)
                by_label = page.get_by_label(query)
                by_role = page.get_by_role("textbox", name=query)
                if by_placeholder.count() > 0:
                    locator = by_placeholder.first
                elif by_label.count() > 0:
                    locator = by_label.first
                elif by_role.count() > 0:
                    locator = by_role.first
                else:
                    locator = page.locator("input:visible, textarea:visible").first

            locator.fill(text, timeout=7000)
            if press_enter:
                locator.press("Enter")
                page.wait_for_timeout(900)
            return {
                "typed_into": query,
                "pressed_enter": press_enter,
                "title": page.title(),
                "url": page.url,
            }

        return self._run_on_pw_thread(_op)

    def list_or_switch_tabs(self, switch_to_query: str = "") -> dict[str, Any]:
        def _op() -> dict[str, Any]:
            ctx = self._ensure_context()
            pages = [p for p in ctx.pages if not p.is_closed()]
            tabs = [
                {"index": i, "title": p.title(), "url": p.url}
                for i, p in enumerate(pages)
            ]
            switched_to = None
            q = switch_to_query.strip().lower()
            if q:
                for i, p in enumerate(pages):
                    if q == str(i) or q in p.title().lower() or q in p.url.lower():
                        # Move matched page to active focus; reorder awareness via bring_to_front
                        p.bring_to_front()
                        switched_to = {"index": i, "title": p.title(), "url": p.url}
                        break
            return {
                "browser_mode": self._mode,
                "tab_count": len(tabs),
                "tabs": tabs,
                "switched_to": switched_to,
            }

        return self._run_on_pw_thread(_op)

    def close(self) -> None:
        def _cleanup() -> None:
            try:
                if self._context is not None and self._mode.startswith("persistent_"):
                    with contextlib.suppress(Exception):
                        self._context.close()
                if self._pw is not None:
                    with contextlib.suppress(Exception):
                        self._pw.stop()
            finally:
                self._context = None
                self._browser = None
                self._pw = None

        try:
            if self._pw is not None and self._executor is not None:
                with contextlib.suppress(Exception):
                    self._executor.submit(_cleanup).result(timeout=3)
        finally:
            if self._executor is not None:
                self._executor.shutdown(wait=False, cancel_futures=True)
                self._executor = None


def register_browser_tools(registry: ToolRegistry, *, profile_dir: Path) -> BrowserSessionManager:
    """Register structured Playwright browser tools onto the provided ToolRegistry."""
    manager = BrowserSessionManager(profile_dir=profile_dir)

    @registry.tool(risk=RiskTier.REVERSIBLE, category="browser")
    def browser_open_url(url: str) -> dict[str, Any]:
        """Open a website URL in NOVA's persistent Chrome/Edge browser and read its structure.

        Args:
            url: Full URL or domain (e.g. 'https://github.com' or 'youtube.com').
        """
        return manager.open_url(url)

    @registry.tool(risk=RiskTier.REVERSIBLE, category="browser")
    def browser_search_web(query: str) -> dict[str, Any]:
        """Open a live web search in the browser and extract headings, results, and links.

        Args:
            query: Search query string.
        """
        return manager.search_web(query)

    @registry.tool(risk=RiskTier.READ_ONLY, category="browser")
    def browser_read_page(max_chars: int = 8000) -> dict[str, Any]:
        """Read clean distilled text, headings, and interactive buttons/inputs from the active browser tab.

        Args:
            max_chars: Maximum readable text characters to return.
        """
        return manager.read_current_page(max_chars=max_chars)

    @registry.tool(risk=RiskTier.REVERSIBLE, category="browser")
    def browser_click(target: str) -> dict[str, Any]:
        """Click a button, link, or element on the active browser page by visible label or 'css:<selector>'.

        Args:
            target: Visible button/link text (e.g. 'Sign in', 'Next') or CSS selector prefixed with 'css:'.
        """
        return manager.click_element(target)

    @registry.tool(risk=RiskTier.REVERSIBLE, category="browser")
    def browser_type_text(target: str, text: str, press_enter: bool = False) -> dict[str, Any]:
        """Fill text into a browser input/search field by placeholder, label, or 'css:<selector>'.

        Args:
            target: Input placeholder, aria-label, or 'css:<selector>'.
            text: Text value to type into the field.
            press_enter: Whether to press Enter after typing (useful for search boxes).
        """
        return manager.type_into_element(target, text, press_enter=press_enter)

    @registry.tool(risk=RiskTier.READ_ONLY, category="browser")
    def browser_list_or_switch_tabs(switch_to_query: str = "") -> dict[str, Any]:
        """List open browser tabs in NOVA's browser session, optionally focusing a matching tab.

        Args:
            switch_to_query: Optional tab index, title substring, or URL substring to bring to front.
        """
        return manager.list_or_switch_tabs(switch_to_query=switch_to_query)

    return manager
