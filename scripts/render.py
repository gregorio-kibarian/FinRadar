"""Optional headless Chromium (Playwright) rendering.

Careers pages of finance firms are often built in JavaScript: the job list is
loaded from an ATS API after the page opens. Rendering the page and recording
every URL it requests reveals that ATS (for example a call to
boards-api.greenhouse.io/v1/boards/<token>/jobs), so the company can be read
through the ATS API from then on.

render_many(urls) -> {url: Rendered(status, final_url, html, requests)}
available() is False when Playwright is not installed: callers then skip rendering.
"""
import asyncio
from dataclasses import dataclass, field

from common import BROWSER_UA


@dataclass
class Rendered:
    status: int
    final_url: str
    html: str
    requests: list[str] = field(default_factory=list)


async def _render_one(browser, url, sem, timeout_ms):
    async with sem:
        ctx = await browser.new_context(user_agent=BROWSER_UA, locale="en-US")
        page = await ctx.new_page()
        reqs: list[str] = []
        page.on("request", lambda r: reqs.append(r.url))
        await page.route("**/*", lambda route: route.abort()
                         if route.request.resource_type in ("image", "media", "font") else route.continue_())
        try:
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            try:
                await page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass  # pages with analytics or chat widgets never go idle
            await page.mouse.wheel(0, 4000)
            await page.wait_for_timeout(1200)
            html = await page.content()
            frames = []
            for f in page.frames[1:6]:
                if f.url.startswith("http"):
                    try:
                        frames.append(f.url + "\n" + await f.content())
                    except Exception:
                        frames.append(f.url)
            return url, Rendered(resp.status if resp else 0, page.url, html + "\n".join(frames), reqs)
        except Exception as e:
            return url, Rendered(0, url, f"{type(e).__name__}: {e}", reqs)
        finally:
            await ctx.close()


async def _render_many(urls, concurrency, timeout_ms):
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        sem = asyncio.Semaphore(concurrency)
        results = await asyncio.gather(*[_render_one(browser, u, sem, timeout_ms) for u in urls])
        await browser.close()
    return dict(results)


def render_many(urls, concurrency: int = 6, timeout_ms: int = 30000) -> dict:
    urls = list(dict.fromkeys(u for u in urls if u))
    if not urls:
        return {}
    return asyncio.run(_render_many(urls, concurrency, timeout_ms))


def available() -> bool:
    try:
        import playwright  # noqa: F401
        return True
    except ImportError:
        return False
