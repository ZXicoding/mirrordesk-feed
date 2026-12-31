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
print("ops:", [k for k in cfg if "User" in k or "Tweet" in k][:15], flush=True)
st, b = http("https://api.x.com/1.1/guest/activate.json", {"Authorization": f"Bearer {BEARER}", "User-Agent": UA}, "POST")
gt = json.loads(b)["guest_token"]
def gql(op, v, f, ft=None):
    q = urllib.parse.urlencode({"variables": json.dumps(v, separators=(",", ":")), "features": json.dumps(f, separators=(",", ":")), "fieldToggles": json.dumps(ft or {}, separators=(",", ":"))})
    return http(f"https://api.x.com/graphql/{cfg[op]['queryId']}/{op}?{q}", {"Authorization": f"Bearer {BEARER}", "x-guest-token": gt, "User-Agent": UA, "x-twitter-active-user": "yes", "x-twitter-client-language": "en", "Accept": "*/*", "Referer": "https://x.com/", "Origin": "https://x.com"})
def uid_of(h):
    s = cfg["UserByScreenName"]; v = dict(s["variables"]); v["screen_name"] = h
    st, b = gql("UserByScreenName", v, s["features"], s.get("fieldToggles"))
    try:
        return json.loads(b)["data"]["user"]["result"].get("rest_id")
    except Exception:
        return None
def count_entries(op, uid):
    s = cfg[op]; v = dict(s["variables"]); v["userId"] = uid; v["count"] = 20
    for k in ("includePromotedContent", "withQuickPromoteEligibilityTweetFields", "withVoice"):
        if k in v: v[k] = False
    st, b = gql(op, v, s["features"], s.get("fieldToggles"))
    if st != 200: return st, -1, None
    d = json.loads(b)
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
    total = rt = orig = 0
    first_rt = None
    for ins in instr:
        for e in ins.get("entries", []) or []:
            if str(e.get("entryId", "")).startswith("tweet-"):
                total += 1
                res = (((e.get("content") or {}).get("itemContent") or {}).get("tweet_results") or {}).get("result") or {}
                if res.get("__typename") == "TweetWithVisibilityResults": res = res.get("tweet") or {}
                leg = res.get("legacy") or {}
                if leg.get("retweeted_status_result") or (leg.get("full_text") or "").startswith("RT @"):
                    rt += 1
                    if first_rt is None:
                        rr = leg.get("retweeted_status_result") or {}
                        rr = rr.get("result") or {}
                        if rr.get("__typename") == "TweetWithVisibilityResults": rr = rr.get("tweet") or {}
                        first_rt = {"orig_id": (rr.get("legacy") or {}).get("id_str"), "orig_user": (((rr.get("core") or {}).get("user_results") or {}).get("result") or {}).get("core", {}).get("screen_name"), "orig_text": ((rr.get("legacy") or {}).get("full_text") or "")[:60]}
                else:
                    orig += 1
    return st, (total, rt, orig), first_rt
for h in ("POTUS", "SecState", "US_SpaceForce"):
    uid = uid_of(h)
    print("== ", h, "uid", uid, flush=True)
    if not uid: continue
    for op in ("UserTweets", "UserTweetsAndReplies"):
        if op not in cfg: print(op, "not in cfg"); continue
        st, stats, rt0 = count_entries(op, uid)
        print(f"  {op}: st={st} total/rt/orig={stats} first_rt={rt0}", flush=True)
        time.sleep(0.6)
