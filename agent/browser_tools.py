"""Phase 2 — real browser automation via Playwright (optional dependency).

Persistent profile dir so logins survive. Reading/navigating is free;
submit/pay/send actions go through the approval gate (browser_submit /
browser_purchase in actions.SENSITIVE). If Playwright is not installed the
tools raise a clear Arabic error with install steps — never faked.
"""
from __future__ import annotations

import time
from pathlib import Path

from .security import UnsafeTarget, validate_remote_url


class BrowserUnavailable(RuntimeError):
    pass


INSTALL_HINT = ("المتصفح محتاج Playwright: pip install playwright ثم "
                "playwright install chromium — وبعدها أعد تشغيل الوكيل.")


class Browser:
    def __init__(self, profile_dir: str | Path, headless: bool = False,
                 page_factory=None, allow_private_network: bool = False):
        self.profile_dir = Path(profile_dir)
        self.headless = headless
        self.allow_private_network = allow_private_network
        self._page_factory = page_factory  # injectable for tests
        self._ctx = None
        self._page = None
        self._playwright = None
        self._route_installed = False

    def _page_obj(self):
        if self._page is not None:
            return self._page
        if self._page_factory is not None:
            self._page = self._page_factory()
            return self._page
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as e:
            raise BrowserUnavailable(INSTALL_HINT) from e
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._playwright = sync_playwright().start()
        self._ctx = self._playwright.chromium.launch_persistent_context(
            str(self.profile_dir), headless=self.headless)
        self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        return self._page

    def open(self, url: str) -> str:
        try:
            url = validate_remote_url(url, self.allow_private_network)
        except UnsafeTarget as exc:
            raise BrowserUnavailable(str(exc)) from exc
        page = self._page_obj()
        if hasattr(page, "route") and not self._route_installed:
            def guard(route):
                # Browser-internal and embedded resources never perform a new
                # network lookup; only HTTP(S) requests need SSRF validation.
                from urllib.parse import urlsplit
                scheme = urlsplit(route.request.url).scheme.lower()
                if scheme in {"data", "blob", "about"}:
                    route.continue_()
                    return
                if scheme not in {"http", "https"}:
                    route.abort()
                    return
                try:
                    validate_remote_url(route.request.url, self.allow_private_network)
                    route.continue_()
                except UnsafeTarget:
                    route.abort()
            try:
                page.route("**/*", guard)
                self._route_installed = True
            except Exception:
                pass
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        try:
            validate_remote_url(page.url, self.allow_private_network)
        except UnsafeTarget as exc:
            raise BrowserUnavailable("تم إيقاف التنقل لأن الصفحة انتهت إلى عنوان محلي/خاص: " + str(exc)) from exc
        return f"اتفتح: {page.title()} — {page.url}"

    def extract(self, selector: str = "body", limit: int = 8000) -> str:
        page = self._page_obj()
        text = page.inner_text(selector, timeout=10000)
        return text[:limit]

    def click(self, selector: str) -> str:
        page = self._page_obj()
        page.click(selector, timeout=10000)
        page.wait_for_timeout(800)
        return f"اتضغط {selector} — دلوقتي: {page.title()} {page.url}"

    def type_text(self, selector: str, text: str) -> str:
        page = self._page_obj()
        page.fill(selector, text, timeout=10000)
        return f"اتكتب في {selector} ({len(text)} حرف) — لسه ما اتبعتش، الإرسال بموافقة."

    def submit(self, selector: str) -> str:
        """Sensitive: only reached after approval gate."""
        page = self._page_obj()
        page.click(selector, timeout=10000)
        page.wait_for_timeout(1500)
        return f"اتنفذ الإرسال/التأكيد {selector} — {page.title()} {page.url}"

    _ELEMENTS_JS = """() => {
      const els = [...document.querySelectorAll(
        'a[href],button,input,select,textarea,[role=button]')]
        .filter(e => e.offsetParent !== null || e.type === 'hidden');
      return els.slice(0, 80).map((e, i) => {
        e.dataset.wakiliIndex = String(i + 1);
        const label = (e.innerText || e.value || e.placeholder ||
                       e.getAttribute('aria-label') || '').trim().slice(0, 80);
        return {index: i + 1, tag: e.tagName.toLowerCase(),
                type: e.type || '', label, href: e.href || ''};
      });
    }"""

    def snapshot_numbered(self) -> str:
        """Numbered interactive elements [1] [2]… (v1.0.3)."""
        page = self._page_obj()
        items = page.evaluate(self._ELEMENTS_JS)
        if not items:
            return "لا عناصر تفاعلية ظاهرة في الصفحة الحالية."
        lines = []
        for it in items:
            extra = f" → {it['href']}" if it.get("href") else ""
            lines.append(f"[{it['index']}] <{it['tag']}"
                         f"{(':' + it['type']) if it.get('type') else ''}> "
                         f"{it.get('label','')}{extra}")
        return "\n".join(lines)

    def click_index(self, index: int) -> str:
        """Click element numbered by snapshot_numbered. Approval-gated
        at the tool layer; the index is resolved in-page, never a
        model-supplied selector."""
        if not 1 <= int(index) <= 80:
            raise BrowserUnavailable("رقم عنصر خارج النطاق 1–80.")
        page = self._page_obj()
        selector = f'[data-wakili-index="{int(index)}"]'
        page.click(selector, timeout=10000)
        page.wait_for_timeout(800)
        return f"اتضغط العنصر [{index}] — دلوقتي: {page.title()} {page.url}"

    def screenshot(self, out_dir: str | Path) -> str:
        page = self._page_obj()
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"shot-{int(time.time())}.png"
        page.screenshot(path=str(path))
        return f"لقطة شاشة: {path}"

    def close(self) -> None:
        if self._ctx is not None:
            self._ctx.close()
        if self._playwright is not None:
            self._playwright.stop()
        self._ctx = self._page = self._playwright = None
        self._route_installed = False
