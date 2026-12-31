"""Fetch latest posts from whitelisted X sources and build a static feed.

Runs on GitHub Actions. x.com itself is behind a Cloudflare challenge for
datacenter IPs, but X's official syndication timeline endpoint

    https://syndication.twitter.com/srv/timeline-profile/screen-name/<handle>

returns the same tweet JSON (text, media, author, counts, timestamps) without
auth. Each tweet is rendered into a Twitter-style card with Playwright and
screenshotted, then published to the gh-pages branch (GitHub Pages):

    out/latest.json
    out/shots/<platform>_<author>_<message_id>.png
    out/avatars/<handle>.jpg|png

The phone pulls this feed when no local proxy is available.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import html
import json
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from playwright.async_api import async_playwright

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36")

SYND_URL = "https://syndication.twitter.com/srv/timeline-profile/screen-name/{handle}"
KEEP_HOURS = 72
FETCH_DELAY = 1.5          # 顺序请求，避免 syndication 端 429
HTTP_TIMEOUT = 15


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def item_id(platform: str, author_id: str, message_id: str) -> str:
    return hashlib.sha1(f"{platform}|{author_id}|{message_id}".encode()).hexdigest()


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _parse_ts(s: str | None) -> float:
    try:
        return datetime.fromisoformat((s or "").replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def _http_get(url: str, timeout: int = HTTP_TIMEOUT, retries: int = 3) -> tuple[int, bytes]:
    last = "request failed"
    for i in range(retries):
        req = urllib.request.Request(url, headers={
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/json,*/*",
            "Accept-Language": "en-US,en;q=0.9",
        })
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code in (429, 503) and i + 1 < retries:
                time.sleep(10 * (i + 1))
                continue
            return e.code, e.read()
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:100]}"
            if i + 1 < retries:
                time.sleep(1)
    raise RuntimeError(last)


def _iso(created_at: str | None) -> str | None:
    try:
        dt = datetime.strptime(created_at or "", "%a %b %d %H:%M:%S %z %Y")
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    except Exception:
        return created_at


def _parse_dt(created_at: str | None) -> datetime | None:
    try:
        return datetime.strptime(created_at or "", "%a %b %d %H:%M:%S %z %Y").astimezone(timezone.utc)
    except Exception:
        return None


def _display_text(tw: dict) -> str:
    ft = tw.get("full_text") or tw.get("text") or ""
    rng = tw.get("display_text_range")
    if isinstance(rng, list) and len(rng) == 2 and 0 <= rng[1] <= len(ft):
        ft = ft[:rng[1]]
    return ft.strip()


def _media_urls(tw: dict) -> list[dict]:
    ents = (tw.get("extended_entities") or {}).get("media") or (tw.get("entities") or {}).get("media") or []
    out = []
    for m in ents:
        u = m.get("media_url_https")
        if not u:
            continue
        out.append({"type": m.get("type") or "photo", "url": u})
    return out[:4]


# --------------------------------------------------------------------------- #
# syndication fetch
# --------------------------------------------------------------------------- #
def fetch_tweets(handle: str, per_source: int) -> list[dict]:
    st, body = _http_get(SYND_URL.format(handle=handle))
    if st != 200:
        raise RuntimeError(f"HTTP {st}")
    text = body.decode("utf-8", "ignore")
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', text, re.S)
    if not m:
        raise RuntimeError("no __NEXT_DATA__ (页面结构变化)")
    d = json.loads(m.group(1))
    entries = ((d.get("props") or {}).get("pageProps") or {}).get("timeline", {}).get("entries") or []
    out, seen = [], set()
    for e in entries:
        if e.get("type") != "tweet":
            continue
        tw = (e.get("content") or {}).get("tweet") or {}
        tid = str(tw.get("id_str") or "")
        if not tid or tid in seen:
            continue
        seen.add(tid)
        out.append(tw)
        if len(out) >= per_source:
            break
    return out


def _avatar_for(handle: str, url: str | None, avatars: Path) -> str | None:
    """按 handle 缓存头像（已存在则复用），返回文件名。"""
    for ext in (".jpg", ".png"):
        if (avatars / f"{handle}{ext}").is_file():
            return f"{handle}{ext}"
    if not url:
        return None
    try:
        st, body = _http_get(url.replace("_normal", "_bigger"), timeout=20, retries=2)
    except Exception:
        return None
    if st != 200 or len(body) < 300:
        return None
    ext = ".png" if body[:4] == b"\x89PNG" else ".jpg"
    (avatars / f"{handle}{ext}").write_bytes(body)
    return f"{handle}{ext}"


def _avatar_data_uri(avatar_name: str | None, avatars: Path) -> str:
    if not avatar_name:
        return ""
    f = avatars / avatar_name
    if not f.is_file():
        return ""
    ct = "image/png" if f.suffix.lower() == ".png" else "image/jpeg"
    return f"data:{ct};base64," + base64.b64encode(f.read_bytes()).decode()


def _media_one(m: dict) -> tuple[str, str] | None:
    u = m["url"] + ("?name=small" if m["type"] == "photo" else "")
    try:
        st, body = _http_get(u, timeout=10, retries=2)
    except Exception:
        return None
    if st != 200 or len(body) < 400:
        return None
    ct = "image/png" if body[:4] == b"\x89PNG" else "image/jpeg"
    return f"data:{ct};base64," + base64.b64encode(body).decode(), m["type"]


def _media_data(tw: dict) -> list[tuple[str, str]]:
    urls = _media_urls(tw)
    if not urls:
        return []
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(4, len(urls))) as ex:
        res = list(ex.map(_media_one, urls))
    return [r for r in res if r]


# --------------------------------------------------------------------------- #
# card rendering
# --------------------------------------------------------------------------- #
CARD_CSS = """
* { box-sizing: border-box; }
body { margin: 0; background: #ffffff; }
.card {
  width: 600px; padding: 16px; background: #ffffff; color: #0f1419;
  border: 1px solid #cfd9de; border-radius: 16px;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, "Noto Color Emoji", sans-serif;
}
.top { display: flex; align-items: center; gap: 12px; margin-bottom: 6px; }
.avatar { width: 48px; height: 48px; border-radius: 50%; object-fit: cover; flex: none; background: #eff3f4; }
.names { min-width: 0; line-height: 20px; }
.name { font-weight: 700; font-size: 15px; display: flex; align-items: center; gap: 4px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.check { flex: none; }
.handle { color: #536471; font-size: 15px; }
.text { font-size: 17px; line-height: 24px; white-space: pre-wrap; word-wrap: break-word; margin: 6px 0 12px; }
.media { border-radius: 16px; overflow: hidden; border: 1px solid #cfd9de; display: grid; gap: 2px; }
.media.n2, .media.n3, .media.n4 { grid-template-columns: 1fr 1fr; }
.mi { position: relative; background: #e7ecf0; overflow: hidden; }
.mi img { display: block; width: 100%; height: 100%; max-height: 340px; object-fit: cover; }
.media.n1 .mi img { max-height: 400px; }
.play { position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%); width: 48px; height: 48px; border-radius: 50%; background: rgba(0,0,0,.6); display: flex; align-items: center; justify-content: center; }
.footer { margin-top: 12px; color: #536471; font-size: 14px; }
"""

CHECK_SVG = ('<svg class="check" viewBox="0 0 24 24" width="18" height="18" fill="#1d9bf0">'
             '<path d="M22.25 12c0-1.43-.88-2.67-2.19-3.34.46-1.39.2-2.9-.81-3.91s-2.52-1.27-3.91-.81'
             'c-.66-1.31-1.91-2.19-3.34-2.19s-2.67.88-3.33 2.19c-1.4-.46-2.91-.2-3.92.81s-1.26 2.52-.8 3.91'
             'c-1.31.67-2.2 1.91-2.2 3.34s.89 2.67 2.2 3.34c-.46 1.39-.21 2.9.8 3.91s2.52 1.26 3.91.81'
             'c.67 1.31 1.91 2.19 3.34 2.19s2.68-.88 3.34-2.19c1.39.45 2.9.2 3.91-.81s1.27-2.52.81-3.91'
             'c1.31-.67 2.19-1.91 2.19-3.34zm-11.71 4.2L6.8 12.46l1.41-1.42 2.26 2.26 4.8-5.23 1.47 1.36-6.2 6.77z"/></svg>')

PLAY_SVG = ('<div class="play"><svg viewBox="0 0 24 24" width="28" height="28" fill="#ffffff">'
            '<path d="M8 5v14l11-7z"/></svg></div>')


def _fmt_count(n) -> str:
    try:
        n = int(n)
    except Exception:
        return ""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def card_html(rec: dict, tw: dict, media: list[tuple[str, str]], avatar_uri: str) -> str:
    user = tw.get("user") or {}
    name = html.escape(user.get("name") or rec["author_name"] or "")
    handle = html.escape("@" + (user.get("screen_name") or rec["author_id"].lstrip("@")))
    text = html.escape(_display_text(tw))
    verified = CHECK_SVG if rec.get("verified_badge") else ""
    av = f'<img class="avatar" src="{avatar_uri}">' if avatar_uri else '<div class="avatar"></div>'
    media_html = ""
    if media:
        imgs = []
        for uri, typ in media:
            badge = PLAY_SVG if typ != "photo" else ""
            imgs.append(f'<div class="mi"><img src="{uri}">{badge}</div>')
        media_html = f'<div class="media n{len(media)}">' + "".join(imgs) + "</div>"
    dt = _parse_dt(tw.get("created_at"))
    when = dt.strftime("%-I:%M %p · %b %d, %Y") if dt else ""
    stats = []
    if tw.get("favorite_count") is not None:
        stats.append(f"{_fmt_count(tw.get('favorite_count'))} Likes")
    if tw.get("retweet_count") is not None:
        stats.append(f"{_fmt_count(tw.get('retweet_count'))} Reposts")
    if tw.get("reply_count") is not None:
        stats.append(f"{_fmt_count(tw.get('reply_count'))} Replies")
    footer = " · ".join([x for x in [when] + stats if x])
    return (
        '<!doctype html><html><head><meta charset="utf-8"><style>' + CARD_CSS + '</style></head><body>'
        '<div id="card" class="card">'
        f'<div class="top">{av}<div class="names"><div class="name">{name}{verified}</div>'
        f'<div class="handle">{handle}</div></div></div>'
        f'<div class="text">{text}</div>'
        f'{media_html}'
        f'<div class="footer">{html.escape(footer)}</div>'
        '</div></body></html>'
    )


async def _render_worker(browser, queue: "asyncio.Queue", out: Path, avatars: Path, stats: dict) -> None:
    ctx = await browser.new_context(viewport={"width": 640, "height": 900}, device_scale_factor=2)
    page = await ctx.new_page()
    try:
        while True:
            job = await queue.get()
            if job is None:
                return
            rec, tw = job["rec"], job["tw"]
            try:
                media = await asyncio.to_thread(_media_data, tw)
                avatar_uri = _avatar_data_uri(job.get("avatar"), avatars)
                doc = card_html(rec, tw, media, avatar_uri)
                await page.set_content(doc, wait_until="load")
                await page.evaluate(
                    "() => Promise.all([...document.images].map(i => i.complete ? 1 : new Promise(r => { i.onload = r; i.onerror = r; })))"
                )
                shot = out / "shots" / rec["screenshot_path"]
                await page.locator("#card").screenshot(path=str(shot), animations="disabled", timeout=15000)
                rec["sha256"] = _sha256(shot)
            except Exception as e:
                rec["_render_error"] = f"{type(e).__name__}: {str(e)[:120]}"
            stats["done"] += 1
            if stats["done"] % 10 == 0 or stats["done"] == stats["total"]:
                print(f"[render] {stats['done']}/{stats['total']} cards", flush=True)
    finally:
        await ctx.close()


async def render_cards(jobs: list[dict], out: Path, avatars: Path, workers: int = 3) -> None:
    """jobs: [{"rec":..., "tw":..., "avatar":...}]；截图写入 out/shots/<screenshot_path>。"""
    if not jobs:
        return
    q: asyncio.Queue = asyncio.Queue()
    for j in jobs:
        q.put_nowait(j)
    stats = {"done": 0, "total": len(jobs)}
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=[
            "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
        ])
        try:
            n = max(1, min(workers, len(jobs)))
            for _ in range(n):
                q.put_nowait(None)
            await asyncio.gather(*[_render_worker(browser, q, out, avatars, stats) for _ in range(n)])
        finally:
            await browser.close()


# --------------------------------------------------------------------------- #
# merge / prune
# --------------------------------------------------------------------------- #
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
            it["fetched_at"] = old.get("fetched_at") or it["fetched_at"]
            if old.get("translated_text"):
                it["translated_text"] = old["translated_text"]
                it["translation_status"] = old.get("translation_status") or "done"
            if not it.get("avatar_path"):
                it["avatar_path"] = old.get("avatar_path")
        by_id[it["id"]] = it
    return sorted(by_id.values(), key=lambda x: _parse_ts(x.get("fetched_at")), reverse=True)


def prune_files(items: list[dict], out: Path) -> None:
    keep_shots = {it["screenshot_path"] for it in items if it.get("screenshot_path")}
    keep_avatars = {it["avatar_path"] for it in items if it.get("avatar_path")}
    for d, keep in ((out / "shots", keep_shots), (out / "avatars", keep_avatars)):
        if not d.is_dir():
            continue
        for f in d.iterdir():
            if f.is_file() and f.name not in keep:
                f.unlink()


# --------------------------------------------------------------------------- #
# main pipeline
# --------------------------------------------------------------------------- #
def collect(sources: list[dict], per_source: int, out: Path, prev_items: dict[str, dict]) -> tuple[list[dict], list[dict]]:
    """顺序抓取各源，复用上一轮已有截图，返回 (results, render_jobs)。"""
    shots = out / "shots"
    avatars = out / "avatars"
    results: list[dict] = []
    jobs: list[dict] = []
    for idx, src in enumerate(sources):
        handle = (src.get("handle") or "").strip().lstrip("@")
        sid = f"x:{handle}"
        err = None
        items: list[dict] = []
        t0 = time.time()
        try:
            tws = fetch_tweets(handle, per_source)
            if not tws:
                raise RuntimeError("时间线为空（账号受保护或无公开推文）")
            for tw in tws:
                user = tw.get("user") or {}
                real_handle = user.get("screen_name") or handle
                author_id = "@" + real_handle
                message_id = str(tw.get("id_str") or "")
                if not message_id:
                    continue
                iid = item_id("x", author_id, message_id)
                shot_name = f"x_{re.sub(r'[^A-Za-z0-9_-]', '_', author_id)}_{message_id}.png"
                shot_path = shots / shot_name
                prev = prev_items.get(iid)
                rec = {
                    "id": iid,
                    "platform": "x",
                    "domain": src.get("domain", "其他"),
                    "author_id": author_id,
                    "author_name": user.get("name") or handle,
                    "message_id": message_id,
                    "original_text": _display_text(tw),
                    "translated_text": None,
                    "translation_status": "pending",
                    "screenshot_path": shot_name,
                    "sha256": None,
                    "source_url": f"https://x.com/{real_handle}/status/{message_id}",
                    "posted_at": _iso(tw.get("created_at")),
                    "fetched_at": now_iso(),
                    "verified_badge": 1 if (user.get("is_blue_verified") or user.get("verified_type")) else 0,
                    "verified_type": user.get("verified_type") or ("Blue" if user.get("is_blue_verified") else None),
                    "avatar_path": _avatar_for(real_handle, user.get("profile_image_url_https"), avatars),
                    "proxy": "",
                }
                if shot_path.is_file() and shot_path.stat().st_size > 400:
                    # 上一轮截图已复制过来，直接复用
                    rec["sha256"] = prev.get("sha256") if prev and prev.get("sha256") else _sha256(shot_path)
                    if prev and prev.get("fetched_at"):
                        rec["fetched_at"] = prev["fetched_at"]
                else:
                    jobs.append({"rec": rec, "tw": tw, "avatar": rec.get("avatar_path")})
                items.append(rec)
        except Exception as e:
            err = f"{type(e).__name__}: {str(e)[:180]}"
        results.append({"id": sid, "status": "ok" if not err else "error", "error": err, "items": items})
        print(f"[fetch] {idx + 1}/{len(sources)} {sid} items={len(items)} "
              f"status={'ok' if not err else 'ERR ' + (err or '')[:90]} {time.time() - t0:.1f}s", flush=True)
        if idx + 1 < len(sources):
            time.sleep(FETCH_DELAY)
    return results, jobs


def run(sources: list[dict], per_source: int, out: Path, prev_dir: Path | None) -> dict:
    (out / "shots").mkdir(parents=True, exist_ok=True)
    (out / "avatars").mkdir(parents=True, exist_ok=True)
    prev_items_list: list[dict] = []
    prev_file = (prev_dir / "latest.json") if prev_dir else None
    if prev_file and prev_file.is_file():
        try:
            prev_items_list = json.loads(prev_file.read_text(encoding="utf-8")).get("items", [])
        except Exception:
            prev_items_list = []
        for sub in ("shots", "avatars"):
            src_dir = prev_dir / sub
            dst_dir = out / sub
            if src_dir.is_dir():
                for f in src_dir.iterdir():
                    if f.is_file() and not (dst_dir / f.name).exists():
                        shutil.copy2(f, dst_dir / f.name)

    prev_by_id = {it["id"]: it for it in prev_items_list if it.get("id")}
    results, jobs = collect(sources, per_source, out, prev_by_id)
    asyncio.run(render_cards(jobs, out, out / "avatars"))

    fresh = []
    for r in results:
        for it in r["items"]:
            if it.get("_render_error"):
                continue
            if it.get("screenshot_path") and (out / "shots" / it["screenshot_path"]).is_file():
                fresh.append(it)
    items = merge_items(prev_items_list, fresh, out / "shots")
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
    sources = [s for s in cfg.get("sources", []) if s.get("handle")]
    per_source = int(cfg.get("max_items_per_source", 8))
    out = Path(args.out)
    prev = Path(args.prev) if args.prev else None
    payload = run(sources, per_source, out, prev)
    print(f"FETCH_DONE sources={payload['sources']} ok={payload['ok']} "
          f"errors={len(payload['errors'])} items={payload['count']} "
          f"generated_at={payload['generated_at']}", flush=True)
    for e in payload["errors"][:12]:
        print("  ERR", e["id"], (e["error"] or "")[:120], flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
