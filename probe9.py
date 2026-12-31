import base64, json, urllib.request, urllib.error, urllib.parse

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

# 1) queryId/features 配置（社区维护）
st, body = http("https://raw.githubusercontent.com/fa0311/twitter-openapi/main/src/config/placeholder.json")
print("placeholder raw", st, len(body), flush=True)
if st != 200:
    st, body = http("https://api.github.com/repos/fa0311/twitter-openapi/contents/src/config/placeholder.json",
                    {"User-Agent": UA, "Accept": "application/vnd.github+json"})
    print("placeholder api", st, len(body), flush=True)
    body = base64.b64decode(json.loads(body)["content"])
cfg = json.loads(body)
print("cfg ops:", len(cfg), "UBSN qid", cfg["UserByScreenName"]["queryId"], "UT qid", cfg["UserTweets"]["queryId"], flush=True)

# 2) guest token
st, body = http("https://api.x.com/1.1/guest/activate.json",
                {"Authorization": f"Bearer {BEARER}", "User-Agent": UA}, "POST")
gt = json.loads(body).get("guest_token", "") if st == 200 else ""
print("guest", st, gt, flush=True)

def gql(op, variables, features, field_toggles=None, host="https://api.x.com"):
    qid = cfg[op]["queryId"]
    q = urllib.parse.urlencode({
        "variables": json.dumps(variables, separators=(",", ":")),
        "features": json.dumps(features, separators=(",", ":")),
        "fieldToggles": json.dumps(field_toggles or {}, separators=(",", ":")),
    })
    url = f"{host}/graphql/{qid}/{op}?{q}"
    return http(url, {
        "Authorization": f"Bearer {BEARER}", "x-guest-token": gt, "User-Agent": UA,
        "x-twitter-active-user": "yes", "x-twitter-client-language": "en",
        "Accept": "*/*", "Referer": "https://x.com/", "Origin": "https://x.com",
    })

op = cfg["UserByScreenName"]
vars_ = dict(op["variables"]); vars_["screen_name"] = "POTUS"
st, b = gql("UserByScreenName", vars_, op["features"], op.get("fieldToggles"))
print("UBSN", st, b[:240], flush=True)
uid = ""
try:
    d = json.loads(b)
    uid = d["data"]["user"]["result"]["rest_id"]
    print("UID", uid, flush=True)
except Exception as e:
    print("UID parse fail", e, flush=True)

if uid:
    op = cfg["UserTweets"]
    vars_ = dict(op["variables"]); vars_["userId"] = uid; vars_["count"] = 20
    for k in list(vars_):
        if k in ("includePromotedContent", "withQuickPromoteEligibilityTweetFields", "withVoice"):
            vars_[k] = False
    st, b = gql("UserTweets", vars_, op["features"], op.get("fieldToggles"))
    print("UTWEETS", st, len(b), b[:200], flush=True)
    try:
        d = json.loads(b)
        instr = d["data"]["user"]["result"]["timeline_v2"]["timeline"]["instructions"]
        tweets = []
        for ins in instr:
            for e in ins.get("entries", []):
                if e.get("entryId", "").startswith("tweet-"):
                    res = (((e.get("content") or {}).get("itemContent") or {}).get("tweet_results") or {}).get("result") or {}
                    tw = res.get("legacy") or {}
                    if tw.get("full_text"):
                        tweets.append((res.get("rest_id"), tw.get("full_text", "")[:60], len(tw.get("extended_entities", {}).get("media", []) or [])))
        print("TWEETS", len(tweets), tweets[:3], flush=True)
    except Exception as e:
        print("UTWEETS parse fail", e, flush=True)
