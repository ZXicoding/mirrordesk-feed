import json, time, urllib.request, urllib.error, urllib.parse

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

st, body = http("https://raw.githubusercontent.com/fa0311/twitter-openapi/main/src/config/placeholder.json")
cfg = json.loads(body)

def guest():
    st, b = http("https://api.x.com/1.1/guest/activate.json", {"Authorization": f"Bearer {BEARER}", "User-Agent": UA}, "POST")
    return json.loads(b).get("guest_token", "") if st == 200 else ""

gt = guest()

def gql(op, variables, features, field_toggles=None):
    qid = cfg[op]["queryId"]
    q = urllib.parse.urlencode({
        "variables": json.dumps(variables, separators=(",", ":")),
        "features": json.dumps(features, separators=(",", ":")),
        "fieldToggles": json.dumps(field_toggles or {}, separators=(",", ":")),
    })
    url = f"https://api.x.com/graphql/{qid}/{op}?{q}"
    return http(url, {
        "Authorization": f"Bearer {BEARER}", "x-guest-token": gt, "User-Agent": UA,
        "x-twitter-active-user": "yes", "x-twitter-client-language": "en",
        "Accept": "*/*", "Referer": "https://x.com/", "Origin": "https://x.com",
    })

def get_user(handle):
    op = cfg["UserByScreenName"]
    v = dict(op["variables"]); v["screen_name"] = handle
    st, b = gql("UserByScreenName", v, op["features"], op.get("fieldToggles"))
    if st != 200: return st, None
    return st, json.loads(b)["data"]["user"]["result"]

def get_tweets(uid, count=10):
    op = cfg["UserTweets"]
    v = dict(op["variables"]); v["userId"] = uid; v["count"] = count
    for k in ("includePromotedContent", "withQuickPromoteEligibilityTweetFields", "withVoice"):
        if k in v: v[k] = False
    st, b = gql("UserTweets", v, op["features"], op.get("fieldToggles"))
    if st != 200: return st, None
    return st, json.loads(b)

st, r = get_user("POTUS")
print("POTUS user keys", sorted(r.keys())[:40], flush=True)
print("AVATAR", json.dumps(r.get("avatar"), ensure_ascii=False)[:300], flush=True)
print("VERIFICATION", json.dumps(r.get("verification"), ensure_ascii=False)[:300], flush=True)
print("IS_BLUE", r.get("is_blue_verified"), "rest_id", r.get("rest_id"), flush=True)

st, d = get_tweets(r["rest_id"], 5)
tw = d["data"]["user"]["result"]["timeline"]["timeline"]["instructions"]
for ins in tw:
    for e in ins.get("entries", []) or []:
        if str(e.get("entryId", "")).startswith("tweet-"):
            res = e["content"]["itemContent"]["tweet_results"]["result"]
            ur = res["core"]["user_results"]["result"]
            print("TWEET USER keys", sorted(ur.keys())[:40], flush=True)
            print("TWEET USER avatar", json.dumps(ur.get("avatar"), ensure_ascii=False)[:200], flush=True)
            print("TWEET USER verification", json.dumps(ur.get("verification"), ensure_ascii=False)[:200], "is_blue", ur.get("is_blue_verified"), flush=True)
            break
    else:
        continue
    break

def find_instr(obj, depth=0):
    if depth > 6: return None
    if isinstance(obj, dict):
        if "instructions" in obj and isinstance(obj["instructions"], list):
            return obj["instructions"]
        for v in obj.values():
            r = find_instr(v, depth + 1)
            if r: return r
    elif isinstance(obj, list):
        for v in obj[:3]:
            r = find_instr(v, depth + 1)
            if r: return r
    return None

for h in ("WhiteHouse", "SecState", "IMFNews", "SEC_News", "elonmusk", "OpenAI", "sama", "NATO", "MFA_China", "UN"):
    st, r = get_user(h)
    if st != 200 or not r:
        print("BATCH", h, "user", st, flush=True); continue
    st2, d2 = get_tweets(r["rest_id"], 5)
    if st2 != 200 or not d2:
        print("BATCH", h, "tweets", st2, str(d2)[:100], flush=True); continue
    instr = find_instr(d2)
    n = 0
    if instr:
        for ins in instr:
            for e in ins.get("entries", []) or []:
                if str(e.get("entryId", "")).startswith("tweet-"): n += 1
    res = d2.get("data", {}).get("user", {}).get("result", {})
    print("BATCH", h, "user", st, "tweets", st2, "result_keys", sorted(res.keys())[:8], "entries", n, flush=True)
    time.sleep(0.8)
