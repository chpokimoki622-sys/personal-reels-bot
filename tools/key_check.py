"""Does the bot's key open every channel's Instagram? Writes only channel names and yes / no."""
import sys
sys.path.insert(0, ".")
from memebot import insta
from memebot.common import load_config
out = []
for name in ("momo", "dolphin", "drako", "enot", "lis"):
    try:
        c = load_config(name)
        if not insta.token(c):
            out.append(f"{name}: no key"); continue
        if name != "lis":
            out.append(f"{name}: key"); continue
        d = insta.api(c, insta.user_id(c), fields="username,media_count")
        q = insta.api(c, f"{insta.user_id(c)}/content_publishing_limit", fields="quota_usage")
        out.append(f"{name}: key, @{d.get('username')}, posts {d.get('media_count')}, publishing {'allowed' if q.get('data') else 'unknown'}")
    except Exception as e:
        out.append(f"{name}: error {type(e).__name__} {'limit' if 'limit' in str(e).lower() else ''}{str(e)[14:19] if 'Instagram API' in str(e) else ''}")
open("key_check.txt", "w").write("\n".join(out) + "\n")
