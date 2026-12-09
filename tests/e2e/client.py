"""HLS playback client. Args: base URL, start seconds, comma list of steps:
i = init segment, sK = segment K, sN+K = K-th segment after the one containing the start.
Prints "REQ <name> <status> <bytes> <sha256>" per response; exits 1 if any was not 200 or empty."""
import hashlib
import http.client
import json
import sys
import time
import urllib.parse
import uuid

base = urllib.parse.urlsplit(sys.argv[1])
START = float(sys.argv[2])
STEPS = sys.argv[3].split(",")
TICKS = 10_000_000
DEV = "e2e-" + uuid.uuid4().hex[:8]
token = None
bad = []
conn = http.client.HTTPConnection(base.hostname, base.port, timeout=180)


def req(method, path, body=None, name=None):
    auth = f'MediaBrowser Client="e2e", Device="e2e", DeviceId="{DEV}", Version="1.0"'
    h = {"Authorization": auth + (f', Token="{token}"' if token else ""), "Accept": "*/*"}
    data = None
    if body is not None:
        data, h["Content-Type"] = json.dumps(body).encode(), "application/json"
    conn.request(method, path, body=data, headers=h)
    r = conn.getresponse()
    payload = r.read()
    if name:
        print(f"REQ {name} {r.status} {len(payload)} {hashlib.sha256(payload).hexdigest()}", flush=True)
        if r.status != 200 or not payload:
            bad.append(name)
    return r.status, payload


def url(u, vbase):
    return u if u.startswith("/") else vbase + u


st, d = req("POST", "/Users/AuthenticateByName", {"Username": "e2e", "Pw": "e2epw"}, "login")
d = json.loads(d)
token, uid = d["AccessToken"], d["User"]["Id"]
_, its = req("GET", "/Items?Recursive=true&IncludeItemTypes=Movie")
item = json.loads(its)["Items"][0]["Id"]
profile = {
    "Name": "e2e", "MaxStreamingBitrate": 20000000, "MaxStaticBitrate": 20000000,
    "DirectPlayProfiles": [],
    "TranscodingProfiles": [{"Container": "mp4", "Type": "Video", "VideoCodec": "h264",
                             "AudioCodec": "aac", "Protocol": "hls", "Context": "Streaming",
                             "MaxAudioChannels": "2", "MinSegments": "1", "BreakOnNonKeyFrames": True}],
    "ContainerProfiles": [], "CodecProfiles": [], "SubtitleProfiles": [],
}
ps = None
try:
    _, pi = req("POST", f"/Items/{item}/PlaybackInfo?UserId={uid}", {
        "UserId": uid, "MaxStreamingBitrate": 20000000, "StartTimeTicks": int(START * TICKS),
        "IsPlayback": True, "AutoOpenLiveStream": True, "EnableDirectPlay": False, "EnableDirectStream": False,
        "EnableTranscoding": True, "AudioStreamIndex": 1, "SubtitleStreamIndex": -1,
        "AllowVideoStreamCopy": False, "AllowAudioStreamCopy": True, "DeviceProfile": profile}, "playbackinfo")
    pi = json.loads(pi)
    ms = pi["MediaSources"][0]
    ps = pi["PlaySessionId"]
    turl = ms["TranscodingUrl"]
    req("POST", "/Sessions/Playing", {"ItemId": item, "MediaSourceId": ms["Id"], "PlaySessionId": ps,
                                      "PlayMethod": "Transcode", "PositionTicks": int(START * TICKS)})
    _, master = req("GET", turl, name="master.m3u8")
    tbase = turl.split("?")[0].rsplit("/", 1)[0] + "/"
    variant = next(l for l in master.decode().splitlines() if l and not l.startswith("#"))
    vurl = url(variant, tbase)
    _, vpl = req("GET", vurl, name="main.m3u8")
    vbase = vurl.split("?")[0].rsplit("/", 1)[0] + "/"
    segs, dur, init = [], 0.0, None
    for l in vpl.decode().splitlines():
        if l.startswith("#EXT-X-MAP:"):
            init = url(l.split('URI="', 1)[1].split('"', 1)[0], vbase)
        elif l.startswith("#EXTINF:"):
            dur = float(l[8:].split(",")[0])
        elif l and not l.startswith("#"):
            segs.append((dur, url(l, vbase)))
    n, acc = 0, 0.0
    while n < len(segs) - 1 and acc + segs[n][0] <= START:
        acc += segs[n][0]
        n += 1
    for s in STEPS:
        if s == "i":
            req("GET", init, name="init")
        else:
            k = n + int(s[3:]) if s.startswith("sN+") else int(s[1:])
            req("GET", segs[k][1], name=f"seg{k}")
finally:
    if ps:
        req("POST", "/Sessions/Playing/Stopped", {"ItemId": item, "PlaySessionId": ps, "PositionTicks": int(START * TICKS)})
        req("DELETE", "/Videos/ActiveEncodings?" + urllib.parse.urlencode({"deviceId": DEV, "playSessionId": ps}))
    req("POST", "/Sessions/Logout")
sys.exit(1 if bad else 0)
