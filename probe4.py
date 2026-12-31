import asyncio, json, re, urllib.request, urllib.error
from playwright.async_api import async_playwright

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36")
URL = "https://syndication.twitter.com/srv/timeline-profile/screen-name/POTUS"

def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "ignore")

html = get(URL)
print("len", len(html), flush=True)
m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
print("next_data", bool(m), flush=True)
if m:
    d = json.loads(m.group(1))
    pp = d.get("props", {}).get("pageProps", {})
    print("pageProps keys:", list(pp.keys()), flush=True)
    tl = pp.get("timeline") or {}
    print("timeline keys:", list(tl.keys()) if isinstance(tl, dict) else type(tl), flush=True)
    entries = tl.get("entries") if isinstance(tl, dict) else None
    print("entries:", len(entries) if entries else 0, flush=True)
    if entries:
        e0 = entries[0]
        print("entry0 keys:", list(e0.keys()), flush=True)
        s = json.dumps(e0, ensure_ascii=False)
        print("entry0:", s[:1800], flush=True)
        # find tweet-like object
        for e in entries[:3]:
            c = e.get("content") or {}
            print("content keys:", list(c.keys()), flush=True)

async def shot():
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--disable-blink-features=AutomationControlled"])
        ctx = await b.new_context(user_agent=UA, locale="en-US", viewport={"width": 1280, "height": 900}, device_scale_factor=2)
        page = await ctx.new_page()
        resp = await page.goto(URL, timeout=30000, wait_until="domcontentloaded")
        await page.wait_for_timeout(6000)
        print("goto status", resp.status if resp else None, "title", await page.title(), flush=True)
        for sel in ("article", "iframe", ".twitter-tweet", "[data-testid='tweet']"):
            print("count", sel, await page.locator(sel).count(), flush=True)
        await page.screenshot(path="/tmp/synd_page.png")
        arts = page.locator("article")
        if await arts.count() > 0:
            await arts.first.screenshot(path="/tmp/synd_card.png")
        await b.close()

asyncio.run(shot())
