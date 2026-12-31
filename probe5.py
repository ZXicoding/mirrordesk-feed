import json, re, time, urllib.request, urllib.error

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36")

def get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return 0, str(e).encode()

def timeline(handle):
    url = f"https://syndication.twitter.com/srv/timeline-profile/screen-name/{handle}"
    st, body = get(url)
    if st != 200:
        return st, None
    html = body.decode("utf-8", "ignore")
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
    if not m:
        return st, None
    d = json.loads(m.group(1))
    tl = d.get("props", {}).get("pageProps", {}).get("timeline") or {}
    return st, tl.get("entries") or []

st, entries = timeline("POTUS")
print("POTUS", st, len(entries or []), flush=True)
if entries:
    tw = entries[0]["content"]["tweet"]
    print("TWEET KEYS:", sorted(tw.keys()), flush=True)
    print("USER KEYS:", sorted((tw.get("user") or {}).keys()), flush=True)
    print("SAMPLE:", json.dumps({k: tw.get(k) for k in ("id_str", "conversation_id_str", "created_at", "full_text", "display_text_range", "favorite_count", "retweet_count", "lang", "source")}, ensure_ascii=False)[:600], flush=True)
    print("USER SAMPLE:", json.dumps({k: (tw.get("user") or {}).get(k) for k in ("screen_name", "name", "profile_image_url_https", "verified", "verified_type", "is_blue_verified")}, ensure_ascii=False)[:400], flush=True)
    print("ENTITIES KEYS:", sorted((tw.get("entities") or {}).keys()), flush=True)
    media = (tw.get("entities") or {}).get("media") or []
    print("MEDIA N:", len(media), "first:", json.dumps(media[0], ensure_ascii=False)[:700] if media else None, flush=True)
    # download avatar + first photo
    av = (tw.get("user") or {}).get("profile_image_url_https")
    if av:
        st2, b2 = get(av.replace("_normal", "_bigger"))
        print("AVATAR", st2, len(b2), av[:100], flush=True)
    if media:
        mu = media[0].get("media_url_https")
        if mu:
            st3, b3 = get(mu + "?name=small")
            print("MEDIA", st3, len(b3), mu[:100], flush=True)

for h in ("WhiteHouse", "SecState", "IMFNews", "SEC_News", "elonmusk", "OpenAI"):
    st, e = timeline(h)
    n = len(e) if e else 0
    txt = ""
    if e:
        try:
            txt = (e[0]["content"]["tweet"].get("full_text") or "")[:50].replace("\n", " ")
        except Exception:
            pass
    print(f"BATCH {h}: status={st} entries={n} first={txt!r}", flush=True)
    time.sleep(1.2)
