"""Fetch latest posts from whitelisted X sources and build a static feed.

Runs on GitHub Actions. x.com web and the syndication timeline are behind
Cloudflare / IP rate limits for datacenter IPs, but X's guest GraphQL API
(api.x.com) is reachable: guest token + UserByScreenName + UserTweets, with
queryId/features taken from the community-maintained
fa0311/twitter-openapi placeholder.json (a snapshot is bundled as x_graphql.json).

Each tweet is rendered into a Twitter-style card with Playwright and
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
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

from playwright.async_api import async_playwright

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36")
BEARER = ("AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA")

CFG_URLS = [
    "https://raw.githubusercontent.com/fa0311/twitter-openapi/main/src/config/placeholder.json",
    "https://cdn.jsdelivr.net/gh/fa0311/twitter-openapi@main/src/config/placeholder.json",
]
CFG_SNAPSHOT = Path(__file__).with_name("x_graphql.json")

KEEP_HOURS = 72
HTTP_TIMEOUT = 15
SOURCE_DELAY = 0.8
RENDER_WORKERS = 3


# --------------------------------------------------------------------------- #
# generic helpers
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


def _http(url: str, headers: dict | None = None, method: str = "GET",
          timeout: int = HTTP_TIMEOUT, retries: int = 2) -> tuple[int, bytes]:
    last = "request failed"
    for i in range(retries):
        req = urllib.request.Request(url, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code in (429, 503) and i + 1 < retries:
                time.sleep(3)
                continue
            return e.code, e.read()
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:100]}"
            if i + 1 < retries:
                time.sleep(1)
    raise RuntimeError(last)


def _download(url: str, timeout: int = 12) -> bytes | None:
    try:
        st, body = _http(url, timeout=timeout, retries=2)
    except Exception:
        return None
    return body if st == 200 else None


# --------------------------------------------------------------------------- #
# X guest GraphQL client
# --------------------------------------------------------------------------- #
class XGuest:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.gt = ""
        self.refresh()

    def refresh(self) -> None:
        st, body = _http("https://api.x.com/1.1/guest/activate.json", {
            "Authorization": f"Bearer {BEARER}", "User-Agent": UA,
        }, method="POST", retries=3)
        if st != 200:
            raise RuntimeError(f"guest activate HTTP {st}")
        self.gt = json.loads(body)["guest_token"]

    def gql(self, op: str, variables: dict, features: dict, field_toggles: dict | None = None) -> dict:
        spec = self.cfg[op]
        qid = spec["queryId"]
        q = urllib.parse.urlencode({
            "variables": json.dumps(variables, separators=(",", ":")),
            "features": json.dumps(features, separators=(",", ":")),
            "fieldToggles": json.dumps(field_toggles or {}, separators=(",", ":")),
        })
        url = f"https://api.x.com/graphql/{qid}/{op}?{q}"
        headers = {
            "Authorization": f"Bearer {BEARER}", "x-guest-token": self.gt, "User-Agent": UA,
            "x-twitter-active-user": "yes", "x-twitter-client-language": "en",
            "Accept": "*/*", "Referer": "https://x.com/", "Origin": "https://x.com",
        }
        for attempt in range(2):
            st, body = _http(url, headers, retries=1)
            if st == 200:
                return json.loads(body)
            if st in (401, 403, 429) and attempt == 0:
                self.refresh()
                headers["x-guest-token"] = self.gt
                time.sleep(2)
                continue
            raise RuntimeError(f"{op} HTTP {st}: {body[:120].decode('utf-8', 'ignore')}")
        raise RuntimeError(f"{op} failed after guest refresh")


def load_graphql_cfg() -> dict:
    for u in CFG_URLS:
        try:
            st, body = _http(u, {"User-Agent": UA}, timeout=15, retries=1)
            if st == 200 and len(body) > 10000:
                cfg = json.loads(body)
                if "UserByScreenName" in cfg and "UserTweets" in cfg:
                    print(f"[cfg] queryId config from {u.split('/')[2]} ops={len(cfg)}", flush=True)
                    return cfg
        except Exception as e:
            print(f"[cfg] fetch failed {u.split('/')[2]}: {type(e).__name__}", flush=True)
    if CFG_SNAPSHOT.is_file():
        cfg = json.loads(CFG_SNAPSHOT.read_text(encoding="utf-8"))
        print(f"[cfg] fallback to bundled snapshot ops={len(cfg)}", flush=True)
        return cfg
    raise RuntimeError("no queryId config available")


def _find_instructions(obj, depth: int = 0):
    """Locate the timeline instructions list regardless of timeline/timeline_v2 wrapper."""
    if depth > 6:
        return None
    if isinstance(obj, dict):
        if isinstance(obj.get("instructions"), list):
            return obj["instructions"]
        for v in obj.values():
            r = _find_instructions(v, depth + 1)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj[:4]:
            r = _find_instructions(v, depth + 1)
            if r:
                return r
    return None


def _normalize_tweet(res: dict, via_rt: bool = False) -> dict | None:
    if not isinstance(res, dict):
        return None
    if res.get("__typename") == "TweetWithVisibilityResults":
        res = res.get("tweet") or {}
    leg = res.get("legacy") or {}
    text_raw = leg.get("full_text") or ""
    if not leg.get("id_str") or not text_raw:
        return None
    if leg.get("retweeted_status_result") or text_raw.startswith("RT @"):
        # 转推：解析原推并归因到原作者（去重后保留，源头内容更完整）
        rr = leg.get("retweeted_status_result") or {}
        rr = rr.get("result") or {}
        if rr.get("__typename") == "TweetWithVisibilityResults":
            rr = rr.get("tweet") or {}
        inner = _normalize_tweet(rr, via_rt=True)
        return inner
    rng = leg.get("display_text_range")
    text = text_raw[:rng[1]] if isinstance(rng, list) and len(rng) == 2 and 0 <= rng[1] <= len(text_raw) else text_raw
    ents = leg.get("entities") or {}
    for u in ents.get("urls") or []:
        short = u.get("url") or ""
        if short:
            text = text.replace(short, u.get("display_url") or u.get("expanded_url") or short)
    text = html.unescape(text).strip()
    ext = leg.get("extended_entities") or ents
    media = []
    for m in (ext.get("media") or [])[:4]:
        u = m.get("media_url_https")
        if not u:
            continue
        media.append({"type": "photo" if m.get("type") == "photo" else "video", "url": u})
    user = ((res.get("core") or {}).get("user_results") or {}).get("result") or {}
    ucore = user.get("core") or {}
    ver = user.get("verification") or {}
    vtype = ver.get("verified_type")
    blue = bool(user.get("is_blue_verified"))
    return {
        "id_str": str(leg.get("id_str")),
        "created_at": leg.get("created_at"),
        "text": text,
        "media": media,
        "favorite_count": leg.get("favorite_count"),
        "retweet_count": leg.get("retweet_count"),
        "reply_count": leg.get("reply_count"),
        "screen_name": ucore.get("screen_name") or "",
        "name": ucore.get("name") or "",
        "avatar_url": (user.get("avatar") or {}).get("image_url") or ucore.get("profile_image_url_https") or "",
        "verified_badge": 1 if (ver.get("verified") or vtype or blue) else 0,
        "verified_type": vtype or ("Blue" if blue else None),
        "via_rt": via_rt,
    }


def fetch_user_tweets(client: XGuest, handle: str, per_source: int) -> list[dict]:
    spec = client.cfg["UserByScreenName"]
    v = dict(spec["variables"])
    v["screen_name"] = handle
    d = client.gql("UserByScreenName", v, spec["features"], spec.get("fieldToggles"))
    result = ((d.get("data") or {}).get("user") or {}).get("result") or {}
    if result.get("__typename") != "User" or not result.get("rest_id"):
        raise RuntimeError(f"用户不可用（{result.get('__typename') or 'no result'}）")
    uid = result["rest_id"]

    spec = client.cfg["UserTweets"]
    v = dict(spec["variables"])
    v["userId"] = uid
    v["count"] = max(per_source * 3, 20)
    for k in ("includePromotedContent", "withQuickPromoteEligibilityTweetFields", "withVoice"):
        if k in v:
            v[k] = False
    out, seen = [], set()
    for op in ("UserTweets", "UserOriginalsTimeline"):
        if op not in client.cfg:
            continue
        spec = client.cfg[op]
        v = dict(spec["variables"])
        v["userId"] = uid
        v["count"] = max(per_source * 3, 20)
        for k in ("includePromotedContent", "withQuickPromoteEligibilityTweetFields", "withVoice", "withCommunity"):
            if k in v:
                v[k] = False
        try:
            d = client.gql(op, v, spec["features"], spec.get("fieldToggles"))
        except Exception as e:
            print(f"[fetch] {handle} {op} failed: {str(e)[:120]}", flush=True)
            continue
        instr = _find_instructions((d.get("data") or {}).get("user") or {}) or []
        for ins in instr:
            for e in ins.get("entries", []) or []:
                eid = str(e.get("entryId") or "")
                if not eid.startswith("tweet-"):
                    continue
                res = (((e.get("content") or {}).get("itemContent") or {}).get("tweet_results") or {}).get("result")
                tw = _normalize_tweet(res or {})
                if not tw or tw["id_str"] in seen:
                    continue
                # 非转推内容必须是本人推文（时间线里不应出现推荐）；转推已归因原作者，保留
                if not tw.get("via_rt") and tw["screen_name"] and tw["screen_name"].lower() != handle.lower():
                    continue
                seen.add(tw["id_str"])
                out.append(tw)
                if len(out) >= per_source:
                    break
            if len(out) >= per_source:
                break
        if len(out) >= per_source:
            break
    return out


# --------------------------------------------------------------------------- #
# avatar / media helpers
# --------------------------------------------------------------------------- #
def _avatar_for(handle: str, url: str, avatars: Path) -> str | None:
    for ext in (".jpg", ".png"):
        if (avatars / f"{handle}{ext}").is_file():
            return f"{handle}{ext}"
    if not url:
        return None
    body = _download(url.replace("_normal", "_bigger"), timeout=12)
    if not body or len(body) < 300:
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
    body = _download(u, timeout=10)
    if not body or len(body) < 400:
        return None
    ct = "image/png" if body[:4] == b"\x89PNG" else "image/jpeg"
    return f"data:{ct};base64," + base64.b64encode(body).decode(), m["type"]


def _media_data(media: list[dict]) -> list[tuple[str, str]]:
    if not media:
        return []
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(4, len(media))) as ex:
        res = list(ex.map(_media_one, media[:4]))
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
.mi img { display: block; width: 100%; height: auto; max-height: 510px; object-fit: contain; }
.media.n2 .mi img, .media.n3 .mi img, .media.n4 .mi img { height: 300px; object-fit: cover; }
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
    name = html.escape(tw.get("name") or rec["author_name"] or "")
    handle = html.escape("@" + (tw.get("screen_name") or rec["author_id"].lstrip("@")))
    text = html.escape(tw.get("text") or "")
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
                media = await asyncio.to_thread(_media_data, tw.get("media") or [])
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


async def render_cards(jobs: list[dict], out: Path, avatars: Path, workers: int = RENDER_WORKERS) -> None:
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
def collect(client: XGuest, sources: list[dict], per_source: int, out: Path,
            prev_items: dict[str, dict]) -> tuple[list[dict], list[dict]]:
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
            tws = fetch_user_tweets(client, handle, per_source)
            if not tws:
                raise RuntimeError("时间线为空（账号受保护或无公开推文）")
            for tw in tws:
                real_handle = tw.get("screen_name") or handle
                author_id = "@" + real_handle
                message_id = tw["id_str"]
                iid = item_id("x", author_id, message_id)
                shot_name = f"x_{re.sub(r'[^A-Za-z0-9_-]', '_', author_id)}_{message_id}.png"
                shot_path = shots / shot_name
                prev = prev_items.get(iid)
                rec = {
                    "id": iid,
                    "platform": "x",
                    "domain": src.get("domain", "其他"),
                    "author_id": author_id,
                    "author_name": tw.get("name") or handle,
                    "message_id": message_id,
                    "original_text": tw["text"],
                    "translated_text": None,
                    "translation_status": "pending",
                    "screenshot_path": shot_name,
                    "sha256": None,
                    "source_url": f"https://x.com/{real_handle}/status/{message_id}",
                    "posted_at": _iso(tw.get("created_at")),
                    "fetched_at": now_iso(),
                    "verified_badge": tw["verified_badge"],
                    "verified_type": tw["verified_type"],
                    "avatar_path": _avatar_for(real_handle, tw.get("avatar_url") or "", avatars),
                    "proxy": "",
                }
                if shot_path.is_file() and shot_path.stat().st_size > 400:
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
            time.sleep(SOURCE_DELAY)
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

    cfg = load_graphql_cfg()
    client = XGuest(cfg)
    prev_by_id = {it["id"]: it for it in prev_items_list if it.get("id")}
    results, jobs = collect(client, sources, per_source, out, prev_by_id)
    print(f"[render] starting {len(jobs)} card(s)", flush=True)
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
    per_source = int(cfg.get("max_items_per_source", 5))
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
