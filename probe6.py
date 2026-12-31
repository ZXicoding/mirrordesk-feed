import json, re, time, urllib.request, urllib.error

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36")
SYND = "https://syndication.twitter.com/srv/timeline-profile/screen-name/{handle}"

def get(url, timeout=12):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,*/*", "Accept-Language": "en-US,en;q=0.9"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            return r.status, body, time.time() - t0
    except urllib.error.HTTPError as e:
        return e.code, e.read(), time.time() - t0
    except Exception as e:
        return 0, str(e).encode(), time.time() - t0

cfg = json.loads(open("sources.json").read())
handles = [s["handle"] for s in cfg["sources"] if s.get("handle")]
delay = float(__import__("os").environ.get("DELAY", "2.0"))
print("handles", len(handles), "delay", delay, flush=True)
codes = []
t_all = time.time()
for i, h in enumerate(handles):
    st, body, dt = get(SYND.format(handle=h))
    n = 0
    if st == 200:
        m = re.search(rb'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', body, re.S)
        if m:
            try:
                d = json.loads(m.group(1))
                entries = ((d.get("props") or {}).get("pageProps") or {}).get("timeline", {}).get("entries") or []
                n = sum(1 for e in entries if e.get("type") == "tweet")
            except Exception:
                n = -1
    codes.append(st)
    print(f"{i+1:2d} {h:20s} status={st} entries={n} {dt:.1f}s", flush=True)
    if i + 1 < len(handles):
        time.sleep(delay)
print("SUMMARY ok=%d 429=%d other=%d total=%.0fs" % (
    codes.count(200), codes.count(429), len(codes) - codes.count(200) - codes.count(429), time.time() - t_all), flush=True)
