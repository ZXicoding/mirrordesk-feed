"""Fetch latest posts from whitelisted X sources and build a static feed.

Runs on GitHub Actions (overseas IP, no proxy needed). Output is a plain
directory that gets published to the gh-pages branch and served by GitHub Pages:

    out/latest.json
    out/shots/<platform>_<author>_<message_id>.png
    out/avatars/<handle>.jpg|png

The phone pulls this feed when no local proxy is available.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from playwright.async_api import async_playwright

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36")

CONCURRENCY = 3
NAV_TIMEOUT = 30000
NAV_RETRIES = 2
SETTLE_MS = 9000
KEEP_HOURS = 72

X_ARTICLE_JS = """(el) => {
  const links = [...el.querySelectorAll('a[href]')].map(a => a.getAttribute('href') || '');
  const statusHref = links.find(h => /^\\/[^/]+\\/status\\/\\d+/.test(h));
  const statusId = statusHref ? (statusHref.match(/\\/status\\/(\\d+)/) || [])[1] : null;
  const statusHandle = statusHref ? (statusHref.match(/^\\/([^/]+)\\//) || [])[1] : null;
  const handleEl = [...el.querySelectorAll('span[dir="ltr"]')]
      .find(e => (e.innerText || '').trim().startsWith('@'));
  const handle = handleEl ? handleEl.innerText.trim().replace(/^@/, '') : null;
  const nameEl = el.querySelector('div[dir="auto"].font-semibold');
  const name = nameEl ? nameEl.innerText.trim() : null;
  const textEl = [...el.querySelectorAll('div[dir="auto"][lang]')]
      .find(e => (e.className || '').includes('whitespace-pre-wrap'));
  const text = textEl ? textEl.innerText.trim() : '';
  const verifiedEl = el.querySelector('svg[aria-label*="Verified"]');
  const verifiedType = verifiedEl ? verifiedEl.getAttribute('aria-label') : null;
  const tooltip = el.querySelector('a[href*="/status/"] time');
  const shortTimeEl = [...el.querySelectorAll('span')]
      .find(e => /^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\\s+\\d{1,2}$|^\\d+[smhd]$|^\\d+:\\d+$/.test((e.innerText || '').trim()));
  const avImg = [...el.querySelectorAll('img[src*="profile_images"]')]
      .find(i => (i.alt || '').replace(/^@/, '').toLowerCase() === (handle || '').toLowerCase())
      || el.querySelector('img[src*="profile_images"]');
  return {
    statusId, statusHandle, handle, name, text, verifiedType,
    postedAt: tooltip ? tooltip.getAttribute('datetime') : (shortTimeEl ? shortTimeEl.innerText.trim() : null),
    statusHref, avatarUrl: avImg ? avImg.src : ''
  };
}"""

GATE_JS = """(el) => {
  const r = el.getBoundingClientRect();
  const hits = [...document.querySelectorAll('div,button,span,h2')].filter(e => {
    const t = (e.innerText || '').trim();
    if (!/^(Continue to X|Log in or sign up for X|See .+ full profile)$/.test(t)) return false;
    const b = e.getBoundingClientRect();
    return b.width > 80 && b.top < r.bottom && b.bottom > r.top;
  });
  return hits.map(e => e.innerText.trim());
}"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def item_id(platform: str, author_id: str, message_id: str) -> str:
    return hashlib.sha1(f"{platform}|{author_id}|{message_id}".encode()).hexdigest()


async def _download_avatar(ctx, handle: str, url: str, avatars_dir: Path) -> str | None:
    hl = re.sub(r"[^a-z0-9_]", "_", handle.lower())
    for ext in (".jpg", ".png"):
        if (avatars_dir / f"{hl}{ext}").is_file() and (avatars_dir / f"{hl}{ext}").stat().st_size > 300:
            return f"{hl}{ext}"
    if not url:
        return None
    if url.startswith("/"):
        url = "https://x.com" + url
    try:
        res = await ctx.request.get(url, timeout=15000)
        ctype = (res.headers.get("content-type") or "").lower()
        body = await res.body()
        if res.status == 200 and len(body) > 300 and "image" in ctype:
            ext = ".png" if "png" in ctype else ".jpg"
            (avatars_dir / f"{hl}{ext}").write_bytes(body)
            return f"{hl}{ext}"
    except Exception:
        pass
    return None


async def _fetch_one(browser, src: dict, per_source: int, out: Path,
                     sem: asyncio.Semaphore) -> dict:
    shots = out / "shots"
    avatars = out / "avatars"
    async with sem:
        started = now_iso()
        items = []
        err = None
        ctx = await browser.new_context(
            user_agent=UA, locale="en-US",
            viewport={"width": 1280, "height": 900},
            device_scale_factor=2,
            extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
        )
        try:
            page = await ctx.new_page()
            cards = page.locator("article")
            last_nav_err = None
            for attempt in range(NAV_RETRIES):
                try:
                    resp = await page.goto(src["url"], timeout=NAV_TIMEOUT, wait_until="domcontentloaded")
                    if resp is None or resp.status >= 400:
                        raise RuntimeError(f"HTTP {resp.status if resp else 'no response'}")
                    deadline = time.time() + SETTLE_MS / 1000.0
                    while time.time() < deadline and await cards.count() == 0:
                        await page.wait_for_timeout(250)
                    if await cards.count() > 0:
                        await page.wait_for_timeout(300)
                        break
                    last_nav_err = "页面已打开但未渲染消息卡片"
                except Exception as e:
                    last_nav_err = f"{type(e).__name__}: {str(e)[:120]}"
                if attempt + 1 < NAV_RETRIES:
                    await page.wait_for_timeout(700)
            if await cards.count() == 0:
                raise RuntimeError(last_nav_err or "未找到消息卡片")

            budget = per_source * (2 if src.get("priority") else 1)
            total = await cards.count()
            src_handle = (src.get("handle") or "").lower().lstrip("@")
            picked = []
            for i in range(total):
                card = cards.nth(i)
                try:
                    meta = await card.evaluate(X_ARTICLE_JS)
                    if src_handle and (meta.get("handle") or "").lower() != src_handle:
                        continue
                    if not meta.get("statusId"):
                        continue
                    text = (meta.get("text") or "").strip()
                    if not text:
                        continue
                    picked.append((card, meta, text))
                    if len(picked) >= budget:
                        break
                except Exception:
                    continue

            for card, meta, text in picked:
                try:
                    handle = (meta.get("handle") or src_handle)
                    author_id = "@" + handle
                    author_name = meta.get("name") or src.get("display_name") or author_id
                    message_id = meta["statusId"]
                    shot_name = f"x_{re.sub(r'[^A-Za-z0-9_-]', '_', author_id)}_{message_id}.png"
                    shot_path = shots / shot_name
                    if not shot_path.exists():
                        await card.evaluate(
                            "e => { const r = e.getBoundingClientRect();"
                            " window.scrollBy(0, r.top - 90); }"
                        )
                        await page.wait_for_timeout(150)
                        if await card.evaluate(GATE_JS):
                            continue
                        await card.screenshot(path=str(shot_path), animations="disabled", timeout=15000)
                    av_name = None
                    av_url = (meta.get("avatarUrl") or "").strip()
                    if av_url:
                        av_name = await _download_avatar(ctx, handle, av_url, avatars)
                    rec = {
                        "id": item_id("x", author_id, message_id),
                        "platform": "x",
                        "domain": src.get("domain", "其他"),
                        "author_id": author_id,
                        "author_name": author_name,
                        "message_id": message_id,
                        "original_text": text,
                        "translated_text": None,
                        "translation_status": "pending",
                        "screenshot_path": shot_name,
                        "sha256": hashlib.sha256(shot_path.read_bytes()).hexdigest(),
                        "source_url": (f"https://x.com/{meta.get('statusHandle') or src_handle}"
                                       f"/status/{message_id}") if meta.get("statusHref") else src["url"],
                        "posted_at": meta.get("postedAt"),
                        "fetched_at": now_iso(),
                        "verified_badge": 1 if meta.get("verifiedType") else 0,
                        "verified_type": meta.get("verifiedType"),
                        "avatar_path": av_name,
                        "proxy": "",
                    }
                    items.append(rec)
                except Exception as e:
                    err = f"card: {type(e).__name__}: {str(e)[:120]}"
                    continue
            status = "ok" if not err else "partial"
        except Exception as e:
            status = "error"
            err = f"{type(e).__name__}: {str(e)[:180]}"
        finally:
            await ctx.close()
        return {"id": f"x:{src.get('handle')}", "status": status, "new_items": len(items),
                "error": err, "started": started, "items": items}


def _parse_ts(s: str | None) -> float:
    try:
        return datetime.fromisoformat(s or "").timestamp()
    except Exception:
        return 0.0


def merge_items(prev: list[dict], fresh: list[dict], shots_dir: Path) -> list[dict]:
    """Keep recent previous items (whose screenshots still exist), overlay fresh ones."""
    cutoff = time.time() - KEEP_HOURS * 3600
    by_id: dict[str, dict] = {}
    for it in prev:
        if _parse_ts(it.get("fetched_at")) < cutoff:
            continue
        shot = it.get("screenshot_path")
        if shot and not (shots_dir / shot).is_file():
            continue
        by_id[it["id"]] = it
    for it in fresh:
        old = by_id.get(it["id"])
        if old:
            # Keep first-seen time and any translation already attached upstream.
            it["fetched_at"] = old.get("fetched_at") or it["fetched_at"]
            if old.get("translated_text"):
                it["translated_text"] = old["translated_text"]
                it["translation_status"] = old.get("translation_status") or "done"
            if not it.get("avatar_path"):
                it["avatar_path"] = old.get("avatar_path")
        by_id[it["id"]] = it
    items = sorted(by_id.values(), key=lambda x: _parse_ts(x.get("fetched_at")), reverse=True)
    return items


def prune_files(items: list[dict], out: Path) -> None:
    keep_shots = {it["screenshot_path"] for it in items if it.get("screenshot_path")}
    keep_avatars = {it["avatar_path"] for it in items if it.get("avatar_path")}
    for d, keep in ((out / "shots", keep_shots), (out / "avatars", keep_avatars)):
        if not d.is_dir():
            continue
        for f in d.iterdir():
            if f.is_file() and f.name not in keep:
                f.unlink()


async def run(sources: list[dict], per_source: int, out: Path, prev_dir: Path | None) -> dict:
    (out / "shots").mkdir(parents=True, exist_ok=True)
    (out / "avatars").mkdir(parents=True, exist_ok=True)
    prev_items = []
    prev_file = (prev_dir / "latest.json") if prev_dir else None
    if prev_file and prev_file.is_file():
        try:
            prev_items = json.loads(prev_file.read_text(encoding="utf-8")).get("items", [])
        except Exception:
            prev_items = []
        # Carry over previous screenshots/avatars so unchanged items keep working.
        for sub in ("shots", "avatars"):
            src_dir = prev_dir / sub
            dst_dir = out / sub
            if src_dir.is_dir():
                for f in src_dir.iterdir():
                    if f.is_file() and not (dst_dir / f.name).exists():
                        shutil.copy2(f, dst_dir / f.name)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=[
            "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
            "--disable-blink-features=AutomationControlled",
        ])
        sem = asyncio.Semaphore(CONCURRENCY)
        try:
            tasks = [asyncio.create_task(_fetch_one(browser, s, per_source, out, sem))
                     for s in sources]
            results = []
            for fut in asyncio.as_completed(tasks):
                results.append(await fut)
        finally:
            await browser.close()

    fresh = [it for r in results for it in r["items"]]
    items = merge_items(prev_items, fresh, out / "shots")
    prune_files(items, out)
    payload = {
        "generated_at": now_iso(),
        "count": len(items),
        "sources": len(sources),
        "ok": sum(1 for r in results if r["status"] == "ok"),
        "errors": [{"id": r["id"], "error": r["error"]} for r in results if r["status"] == "error"],
        "items": items,
    }
    (out / "latest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return payload


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sources", default="sources.json")
    ap.add_argument("--prev", default="")
    ap.add_argument("--out", default="public/feed")
    args = ap.parse_args()
    cfg = json.loads(Path(args.sources).read_text(encoding="utf-8"))
    sources = [s for s in cfg.get("sources", []) if s.get("url")]
    per_source = int(cfg.get("max_items_per_source", 8))
    out = Path(args.out)
    prev = Path(args.prev) if args.prev else None
    payload = asyncio.run(run(sources, per_source, out, prev))
    print(f"FETCH_DONE sources={payload['sources']} ok={payload['ok']} "
          f"errors={len(payload['errors'])} items={payload['count']} "
          f"generated_at={payload['generated_at']}", flush=True)
    for e in payload["errors"][:12]:
        print("  ERR", e["id"], (e["error"] or "")[:120], flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
