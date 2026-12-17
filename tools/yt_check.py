"""Checks the YouTube key from the YT_TOKEN secret: which channel it opens. Posts nothing."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from googleapiclient.discovery import build  # noqa: E402

from memebot import youtube  # noqa: E402
from memebot.common import load_config  # noqa: E402

cfg = load_config("mishka")
if not youtube.connected(cfg):
    sys.exit("Секрет YT_TOKEN пустой или без {…}")
yt = build("youtube", "v3", credentials=youtube._creds(cfg), cache_discovery=False)
for ch in yt.channels().list(part="snippet,statistics", mine=True).execute().get("items", []):
    print("Канал:", ch["snippet"]["title"], ch["snippet"].get("customUrl"), ch["id"],
          "подписчиков:", ch["statistics"].get("subscriberCount"))

# the channel's latest uploads: status and views
up = ch["contentDetails"]["relatedPlaylists"]["uploads"] if False else None
chs = yt.channels().list(part="contentDetails", mine=True).execute()["items"]
pl = chs[0]["contentDetails"]["relatedPlaylists"]["uploads"]
ids = [i["contentDetails"]["videoId"] for i in
       yt.playlistItems().list(part="contentDetails", playlistId=pl, maxResults=15).execute()["items"]]
for v in yt.videos().list(part="snippet,status,statistics", id=",".join(ids)).execute()["items"]:
    st, s = v["status"], v["statistics"]
    print(v["snippet"]["publishedAt"][:16], st.get("privacyStatus"), st.get("uploadStatus"),
          st.get("rejectionReason") or st.get("failureReason") or "", "views:", s.get("viewCount"),
          "likes:", s.get("likeCount"), "|", v["snippet"]["title"][:60])
