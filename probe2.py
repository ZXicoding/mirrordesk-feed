import asyncio, sys
from playwright.async_api import async_playwright

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36")
ARGS = ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
        "--disable-blink-features=AutomationControlled"]

async def probe(p, label, **launch_kw):
    try:
        browser = await p.chromium.launch(**launch_kw)
    except Exception as e:
        print(f"[{label}] launch failed: {type(e).__name__}: {str(e)[:200]}", flush=True)
        return
    ctx = await browser.new_context(user_agent=UA, locale="en-US",
                                    viewport={"width": 1280, "height": 900},
                                    device_scale_factor=2,
                                    extra_http_headers={"Accept-Language": "en-US,en;q=0.9"})
    page = await ctx.new_page()
    try:
        resp = await page.goto("https://x.com/POTUS", timeout=30000, wait_until="domcontentloaded")
        await page.wait_for_timeout(6000)
        n = await page.locator("article").count()
        html = await page.content()
        print(f"[{label}] status={resp.status if resp else None} articles={n} title={await page.title()!r} html_len={len(html)}", flush=True)
        print(f"[{label}] head: {html[:200].replace(chr(10),' ')}", flush=True)
    except Exception as e:
        print(f"[{label}] EXC {type(e).__name__}: {str(e)[:200]}", flush=True)
    await ctx.close()
    await browser.close()

async def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "headless"
    async with async_playwright() as p:
        if mode == "headless":
            await probe(p, "chromium-default-headless", headless=True, args=ARGS)
            await probe(p, "chrome-channel-headless", headless=True, channel="chrome", args=ARGS)
        else:
            await probe(p, "chrome-channel-headful", headless=False, channel="chrome", args=ARGS)

asyncio.run(main())
