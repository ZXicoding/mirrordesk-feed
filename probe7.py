import json, re, urllib.request, urllib.error, urllib.parse

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36")
BEARER = ("AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA")

def http(url, headers=None, method="GET", data=None, timeout=20):
    req = urllib.request.Request(url, method=method, headers=headers or {}, data=data)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return 0, str(e).encode()

st, html = http("https://x.com/POTUS", {"User-Agent": UA, "Accept": "*/*"})
print("shell", st, len(html), flush=True)
text = html.decode("utf-8", "ignore")
scripts = re.findall(r'src="(https://abs\.twimg\.com/[^"]+\.js)"', text)
print("scripts", len(scripts), scripts[:2], flush=True)

found, meta = {}, {}
for u in scripts[:30]:
    st2, js = http(u, {"User-Agent": UA})
    if st2 != 200:
        continue
    t = js.decode("utf-8", "ignore")
    for name in ("UserByScreenName", "UserTweets", "TweetResultByRestId"):
        if name in found:
            continue
        i = t.find(f'operationName:"{name}"')
        if i < 0:
            continue
        seg = t[max(0, i - 350):i + 900]
        mq = re.search(r'queryId:"([A-Za-z0-9_-]+)"', seg)
        if mq:
            found[name] = mq.group(1)
            meta[name] = seg
    if len(found) >= 2:
        break
print("FOUND", found, flush=True)
for k, v in meta.items():
    print("META", k, v[:520].replace("\n", " "), flush=True)

st, body = http("https://api.x.com/1.1/guest/activate.json",
                {"Authorization": f"Bearer {BEARER}", "User-Agent": UA}, "POST")
print("guest", st, body[:100], flush=True)
gt = ""
try:
    gt = json.loads(body).get("guest_token", "")
except Exception:
    pass

def gql(name, variables, features):
    qid = found.get(name)
    if not qid or not gt:
        return 0, b"no qid/guest"
    url = (f"https://api.x.com/graphql/{qid}/{name}"
           f"?variables={urllib.parse.quote(json.dumps(variables, separators=(',', ':')))}"
           f"&features={urllib.parse.quote(json.dumps(features, separators=(',', ':')))}")
    return http(url, {
        "Authorization": f"Bearer {BEARER}", "x-guest-token": gt, "User-Agent": UA,
        "x-twitter-active-user": "yes", "x-twitter-client-language": "en",
        "Accept": "*/*", "Referer": "https://x.com/", "Origin": "https://x.com",
    })

# 从 bundle 的 featureSwitches 提取 features（若有）
feats = {}
for name, seg in meta.items():
    m = re.search(r'featureSwitches:\[([^\]]*)\]', seg)
    if m:
        keys = re.findall(r'"([^"]+)"', m.group(1))
        feats[name] = {k: True for k in keys}
        print("FEATKEYS", name, len(keys), keys[:8], flush=True)

st, b = gql("UserByScreenName", {"screen_name": "POTUS", "withSafetyModeUserFields": True},
            feats.get("UserByScreenName") or {"hidden_profile_subscriptions_enabled": True})
print("UBSN", st, b[:300], flush=True)

uid = ""
try:
    d = json.loads(b)
    uid = d["data"]["user"]["result"]["rest_id"]
    print("UID", uid, "name", d["data"]["user"]["result"]["legacy"]["screen_name"], flush=True)
except Exception as e:
    print("UID parse fail", e, flush=True)

if uid:
    st, b = gql("UserTweets", {"userId": uid, "count": 20, "includeProfileInterstitialState": True, "withCommunity": False},
                feats.get("UserTweets") or {})
    print("UTWEETS", st, len(b), b[:300], flush=True)
    try:
        d = json.loads(b)
        entries = d["data"]["user"]["result"]["timeline_v2"]["timeline"]["instructions"]
        n = 0
        for ins in entries:
            for e in ins.get("entries", []):
                tid = e.get("entryId", "")
                if tid.startswith("tweet-"):
                    n += 1
        print("TWEET ENTRIES", n, flush=True)
    except Exception as e:
        print("UTWEETS parse fail", e, flush=True)
