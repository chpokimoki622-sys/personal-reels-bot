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
