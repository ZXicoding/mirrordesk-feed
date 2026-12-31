import json, urllib.request, urllib.error, urllib.parse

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
print("guest", bool(gt), flush=True)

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
    d = json.loads(b)
    r = d["data"]["user"]["result"]
    return st, r

def get_tweets(uid, count=10):
    op = cfg["UserTweets"]
    v = dict(op["variables"]); v["userId"] = uid; v["count"] = count
    for k in ("includePromotedContent", "withQuickPromoteEligibilityTweetFields", "withVoice"):
        if k in v: v[k] = False
    st, b = gql("UserTweets", v, op["features"], op.get("fieldToggles"))
    if st != 200: return st, None
    return st, json.loads(b)

st, r = get_user("POTUS")
print("user", st, r["__typename"] if r else None, r.get("rest_id") if r else None, flush=True)
st, d = get_tweets(r["rest_id"], 10)
print("tweets status", st, flush=True)
instr = d["data"]["user"]["result"]["timeline"]["timeline"]["instructions"]
items = []
for ins in instr:
    t = ins.get("type")
    if t == "TimelineAddEntries":
        for e in ins.get("entries", []):
            items.append(e)
print("instructions", [i.get("type") for i in instr], "entries", len(items), flush=True)
for e in items[:6]:
    print(" entryId", e.get("entryId"), flush=True)
tw_entry = next((e for e in items if str(e.get("entryId", "")).startswith("tweet-")), None)
if tw_entry:
    res = tw_entry["content"]["itemContent"]["tweet_results"]["result"]
    print("RESULT KEYS", sorted(res.keys()), "typename", res.get("__typename"), flush=True)
    tw = res.get("tweet") if res.get("__typename") == "TweetWithVisibilityResults" else res
    print("TWEET KEYS", sorted(tw.keys()), flush=True)
    leg = tw.get("legacy") or {}
    print("LEGACY KEYS", sorted(leg.keys()), flush=True)
    print("LEGACY SAMPLE", json.dumps({k: leg.get(k) for k in ("id_str", "full_text", "created_at", "favorite_count", "retweet_count", "reply_count", "conversation_id_str", "lang")}, ensure_ascii=False)[:500], flush=True)
    ents = leg.get("extended_entities") or leg.get("entities") or {}
    print("MEDIA", json.dumps((ents.get("media") or [])[:1], ensure_ascii=False)[:500], flush=True)
    core = tw.get("core") or {}
    print("CORE KEYS", sorted(core.keys()), flush=True)
    ur = (core.get("user_results") or {}).get("result") or {}
    print("USER_RESULT KEYS", sorted(ur.keys()), flush=True)
    uleg = ur.get("legacy") or {}
    print("USER LEGACY", json.dumps({k: uleg.get(k) for k in ("screen_name", "name", "profile_image_url_https", "verified_type", "is_blue_verified")}, ensure_ascii=False)[:400], flush=True)
    print("USER CORE", json.dumps({k: (ur.get("core") or {}).get(k) for k in ("screen_name", "name", "profile_image_url_https")}, ensure_ascii=False)[:300], flush=True)

# 复用同一 guest token 连续抓 8 个账号，观察限流
import time
handles = ["WhiteHouse", "SecState", "IMFNews", "SEC_News", "elonmusk", "OpenAI", "sama", "NATO"]
for h in handles:
    st, r = get_user(h)
    if st != 200 or not r:
        print("BATCH", h, "user status", st, flush=True); time.sleep(1); continue
    st2, d2 = get_tweets(r["rest_id"], 5)
    n = 0
    if st2 == 200:
        for ins in d2["data"]["user"]["result"]["timeline"]["timeline"]["instructions"]:
            for e in ins.get("entries", []) or []:
                if str(e.get("entryId", "")).startswith("tweet-"): n += 1
    print("BATCH", h, "user", st, "tweets", st2, "entries", n, flush=True)
    time.sleep(1.0)
