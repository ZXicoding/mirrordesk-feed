import json, re, urllib.request, urllib.error, urllib.parse

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36")
BEARER = ("AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA")

def http(url, headers=None, method="GET", data=None, timeout=25):
    req = urllib.request.Request(url, method=method, headers=headers or {}, data=data)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return 0, str(e).encode()

st, body = http("https://api.x.com/1.1/guest/activate.json",
                {"Authorization": f"Bearer {BEARER}", "User-Agent": UA}, "POST")
print("guest", st, body[:120], flush=True)
gt = ""
try:
    gt = json.loads(body)["guest_token"]
except Exception:
    pass

st, html = http("https://x.com/POTUS", {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
print("shell", st, len(html), flush=True)
text = html.decode("utf-8", "ignore")
scripts = re.findall(r'src="(https://abs\.twimg\.com/[^"]+\.js)"', text)
print("scripts", len(scripts), scripts[:4], flush=True)
found = {}
ctx = {}
for u in scripts[:30]:
    st2, js = http(u, {"User-Agent": UA})
    if st2 != 200:
        continue
    t = js.decode("utf-8", "ignore")
    for m in re.finditer(r'queryId:"([A-Za-z0-9_-]+)",operationName:"(UserByScreenName|UserTweets|UserTweetsAndReplies|TweetResultByRestId)"', t):
        found.setdefault(m.group(2), m.group(1))
    for name in ("UserByScreenName", "UserTweets"):
        if name in found and name not in ctx:
            i = t.find(f'operationName:"{name}"')
            if i >= 0:
                ctx[name] = t[max(0, i - 60):i + 520].replace("\n", " ")
    if len(found) >= 2 and len(ctx) >= 2:
        break
print("FOUND", found, flush=True)
for k, v in ctx.items():
    print("CTX", k, v[:560], flush=True)

if gt and "UserByScreenName" in found:
    qid = found["UserByScreenName"]
    variables = json.dumps({"screen_name": "POTUS"})
    url = f"https://api.x.com/graphql/{qid}/UserByScreenName?variables={urllib.parse.quote(variables)}&features=%7B%7D"
    st3, b3 = http(url, {"Authorization": f"Bearer {BEARER}", "x-guest-token": gt, "User-Agent": UA,
                          "x-twitter-active-user": "yes", "x-twitter-client-language": "en"})
    print("UBSN", st3, b3[:400], flush=True)
