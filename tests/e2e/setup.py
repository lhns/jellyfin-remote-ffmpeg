"""Jellyfin first-run setup: wizard, user "e2e", a Movies library over /media/movies. Arg: base URL."""
import json
import sys
import time
import urllib.error
import urllib.request

B = sys.argv[1].rstrip("/")
AUTH = 'MediaBrowser Client="e2e", Device="e2e", DeviceId="e2e-setup", Version="1.0"'


def rq(method, path, body=None, tok=None):
    h = {"Authorization": AUTH + (f', Token="{tok}"' if tok else ""), "Content-Type": "application/json"}
    r = urllib.request.Request(B + path, data=None if body is None else json.dumps(body).encode(),
                               method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=60) as x:
            d = x.read()
            return x.status, (json.loads(d) if d[:1] in (b"{", b"[") else d)
    except urllib.error.HTTPError as e:
        return e.code, e.read()


for _ in range(180):
    try:
        st, pub = rq("GET", "/System/Info/Public")
        if st == 200 and isinstance(pub, dict) and "Version" in pub:  # the startup page answers first
            break
    except OSError:
        pass
    time.sleep(2)
else:
    sys.exit("jellyfin did not come up")
print("jellyfin", pub.get("Version"))
if not pub.get("StartupWizardCompleted"):
    rq("POST", "/Startup/Configuration", {"UICulture": "en-US", "MetadataCountryCode": "US", "PreferredMetadataLanguage": "en"})
    rq("GET", "/Startup/User")
    rq("POST", "/Startup/User", {"Name": "e2e", "Password": "e2epw"})
    rq("POST", "/Startup/RemoteAccess", {"EnableRemoteAccess": True, "EnableAutomaticPortMapping": False})
    rq("POST", "/Startup/Complete")
st, a = rq("POST", "/Users/AuthenticateByName", {"Username": "e2e", "Pw": "e2epw"})
if st != 200:
    sys.exit(f"login failed: {st} {a}")
tok = a["AccessToken"]
# One encoder thread: libx264 is then byte-stable, which the init cache's compare needs (README.md,
# "Init cache"). Several threads give other bytes on every run, and every hit would evict.
st, enc = rq("GET", "/System/Configuration/encoding", tok=tok)
if st != 200:
    sys.exit(f"encoding options: {st} {enc}")
enc["EncodingThreadCount"] = 1
st, r = rq("POST", "/System/Configuration/encoding", enc, tok=tok)
if st not in (200, 204):
    sys.exit(f"encoding options: {st} {r}")
st, r = rq("POST", "/Library/VirtualFolders?name=Movies&collectionType=movies&refreshLibrary=true",
           {"LibraryOptions": {"PathInfos": [{"Path": "/media/movies"}], "EnableRealtimeMonitor": False}}, tok=tok)
if st not in (200, 204):
    sys.exit(f"library failed: {st} {r}")
for i in range(120):
    st, it = rq("GET", "/Items?Recursive=true&IncludeItemTypes=Movie", tok=tok)
    if st == 200 and it["TotalRecordCount"] >= 1:
        print("item", it["Items"][0]["Id"])
        break
    # Jellyfin 12.4 can finish the library's first scan without the item; scan again.
    if i % 10 == 9:
        rq("POST", "/Library/Refresh", tok=tok)
    time.sleep(2)
else:
    sys.exit("movie was not scanned")
