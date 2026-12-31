import json, time, urllib.request, urllib.error, urllib.parse
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36")
BEARER = "AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA"
def http(url, headers=None, method="GET", timeout=20):
    req = urllib.request.Request(url, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return 0, str(e).encode()
cfg = json.loads(open("x_graphql.json").read())
st, b = http("https://api.x.com/1.1/guest/activate.json", {"Authorization": f"Bearer {BEARER}", "User-Agent": UA}, "POST")
gt = json.loads(b)["guest_token"]
def gql(op, v, f, ft=None):
    q = urllib.parse.urlencode({"variables": json.dumps(v, separators=(",", ":")), "features": json.dumps(f, separators=(",", ":")), "fieldToggles": json.dumps(ft or {}, separators=(",", ":"))})
    return http(f"https://api.x.com/graphql/{cfg[op]['queryId']}/{op}?{q}", {"Authorization": f"Bearer {BEARER}", "x-guest-token": gt, "User-Agent": UA, "x-twitter-active-user": "yes", "x-twitter-client-language": "en", "Accept": "*/*", "Referer": "https://x.com/", "Origin": "https://x.com"})
for h in ("POTUS", "SecState", "SEC_News", "US_SpaceForce", "DeptofDefense", "DeptofWar", "SECGov", "StateDept"):
    s = cfg["UserByScreenName"]; v = dict(s["variables"]); v["screen_name"] = h
    st, b = gql("UserByScreenName", v, s["features"], s.get("fieldToggles"))
    try:
        r = json.loads(b)["data"]["user"]["result"]
        tn = r.get("__typename"); uid = r.get("rest_id")
    except Exception:
        tn, uid = "parse-fail", None
    if tn != "User" or not uid:
        print("USER", h, st, tn, flush=True); time.sleep(0.7); continue
    s = cfg["UserTweets"]; v = dict(s["variables"]); v["userId"] = uid; v["count"] = 40
    for k in ("includePromotedContent", "withQuickPromoteEligibilityTweetFields", "withVoice"):
        if k in v: v[k] = False
    st2, b2 = gql("UserTweets", v, s["features"], s.get("fieldToggles"))
    total = rts = orig = 0
    if st2 == 200:
        d = json.loads(b2)
        def walk(o):
            if isinstance(o, dict):
                if isinstance(o.get("instructions"), list): return o["instructions"]
                for x in o.values():
                    r2 = walk(x)
                    if r2: return r2
            elif isinstance(o, list):
                for x in o[:4]:
                    r2 = walk(x)
                    if r2: return r2
            return None
        instr = walk(d.get("data", {}).get("user", {})) or []
        for ins in instr:
            for e in ins.get("entries", []) or []:
                if str(e.get("entryId", "")).startswith("tweet-"):
                    total += 1
                    res = (((e.get("content") or {}).get("itemContent") or {}).get("tweet_results") or {}).get("result") or {}
                    if res.get("__typename") == "TweetWithVisibilityResults": res = res.get("tweet") or {}
                    leg = res.get("legacy") or {}
                    if leg.get("retweeted_status_result") or (leg.get("full_text") or "").startswith("RT @"): rts += 1
                    else: orig += 1
    print("USER", h, "uid", uid, "tweets_st", st2, "total", total, "rt", rts, "orig", orig, flush=True)
    time.sleep(0.7)
