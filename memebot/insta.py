"""Instagram through the official Graph API (Instagram API with Facebook Login).

The token is the never-expiring token of the Facebook Page linked to the Instagram account (from the BOT_CONFIG secret).
It lives in the GitHub secret IG_TOKEN (env), never in files. It reads round-video meme accounts
(business_discovery) and publishes Reels with a resumable upload straight from the bot."""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from .common import BASE, UA, get, log

GRAPH = "https://graph.facebook.com/v27.0"


BUSY = False   # Meta refuses READS for now (listings, statuses): none are asked until the next run. Publishing goes on.
USAGE = 0      # how full Meta's app-wide limit is, % (the largest of calls / time / CPU in the x-app-usage header)


class MetaBusy(RuntimeError):
    """Meta's limit is used up. There are two separate ones: the app-wide one for reads (other accounts' videos, the
    status of an upload) — counted in calls AND in the time Meta spends on them, over a rolling hour — and each
    account's own one for publishing. The first must never stop publishing.
    cid — a Reel that was already uploaded when this happened: it is kept as «ready» and published next time."""
    cid = None


class NotReady(RuntimeError):
    """Instagram is still processing the uploaded video."""


def _busy(body):
    return ('"code":4,' in body or '"code":4}' in body or '"code":17,' in body or '"code":32,' in body
            or '"code":613,' in body or "request limit" in body.lower())


def _note_usage(headers):
    global USAGE
    try:
        u = json.loads(headers.get("x-app-usage") or "{}")
        if u:
            USAGE = max(float(v) for v in u.values())
    except Exception:
        pass


def _call(url, data=None, headers=None, timeout=120, publish=False):
    """publish — a publishing call (upload, media_publish): it has the account's own limit, so a full app-wide limit
    does not hold it back."""
    global BUSY
    if BUSY and not publish and "graph.facebook.com" in url:
        raise MetaBusy("(#4) Meta просит подождать: лимит чтения этого запуска исчерпан")
    try:
        req = urllib.request.Request(url, data=data, headers={**UA, **(headers or {})})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            _note_usage(r.headers)
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        _note_usage(e.headers)
        body = e.read().decode("utf-8", "ignore")
        tok = os.environ.get("IG_TOKEN") or ""
        if tok:
            body = body.replace(tok, "***")
        if '"code":9007' in body or "not ready for publishing" in body.lower():
            raise NotReady(f"Instagram API {e.code}: {body[:300]}") from None
        if _busy(body):
            if not publish:
                if not BUSY:
                    log.warning("Meta: лимит чтения исчерпан (%d %%) — списки обновлю в следующий запуск", USAGE)
                BUSY = True
            raise MetaBusy(f"Instagram API {e.code}: {body[:300]}") from None
        raise RuntimeError(f"Instagram API {e.code}: {body[:500]}") from None


def token(cfg, state=None):
    if cfg.profile:  # an extra channel: its own key (GitHub secret or its line in config)
        return (os.environ.get(cfg.token_env) if cfg.token_env else "") or cfg.instagram_token or ""
    return os.environ.get("IG_TOKEN") or cfg.instagram_token or ""


def user_id(cfg):
    return str(cfg.instagram_user_id or "")


def api(cfg, path, data=None, **params):
    params["access_token"] = token(cfg)
    q = urllib.parse.urlencode(params)
    if data is not None:
        return _call(f"{GRAPH}/{path}", data=q.encode(), publish=True)
    return _call(f"{GRAPH}/{path}?{q}")


def token_days_left(cfg):
    """Days until Meta asks to re-confirm access (the Page token itself never expires, data access lasts 90 days)."""
    try:
        d = api(cfg, "debug_token", input_token=token(cfg))["data"]
    except Exception as e:
        log.warning("Не удалось проверить токен: %s", e)
        return None
    if not d.get("is_valid"):
        return 0
    ends = [t for t in (d.get("expires_at"), d.get("data_access_expires_at")) if t]
    return min((t - time.time()) / 86400 for t in ends) if ends else 999


def account_videos(cfg, username, limit=50):
    """Videos of a public business/creator account: [{id, like_count, comments_count, media_url, permalink, caption, timestamp}]."""
    f = (f"business_discovery.username({username}){{followers_count,"
         f"media.limit({limit}){{id,media_type,like_count,comments_count,media_url,permalink,caption,timestamp}}}}")
    d = api(cfg, user_id(cfg), fields=f)["business_discovery"]
    return [m for m in d.get("media", {}).get("data", []) if m.get("media_type") == "VIDEO" and m.get("media_url")]


def cover_url(cfg, state):
    """Public link to brand/cover.jpg (Instagram downloads the cover by URL). Uploaded once, then reused."""
    if cfg.cover_url:
        return cfg.cover_url
    cover = BASE / (cfg.cover_file or "brand/cover.jpg")
    if not cover.exists():
        return None
    stamp = f"{cover.stat().st_size}"
    saved = state.data.get("cover")
    if saved and saved.get("stamp") == stamp:
        return saved["url"]
    import subprocess
    import re
    import subprocess
    hosts = [  # free image hosts that work from GitHub Actions (catbox and 0x0 refuse uploads now)
        ["curl", "-sf", "-m", "60", "-F", f"source=@{cover}", "-F", "key=6d207e02198a847aa98d0a2a901485a5",
         "-F", "format=txt", "https://freeimage.host/api/1/upload"],
        ["curl", "-sf", "-m", "60", "-F", f"files[]=@{cover}", "https://uguu.se/upload"],
    ]
    for cmd in hosts:
        try:
            txt = subprocess.run(cmd, capture_output=True, text=True, timeout=90).stdout.replace("\\/", "/")
        except Exception:
            txt = ""
        m = re.search(r"https://[^\s\"]+\.jpe?g", txt)
        if m:
            url = m.group(0)
            if "freeimage" in cmd[-1]:  # permanent link — remember it
                state.data["cover"] = {"url": url, "stamp": stamp}
                state.save()
            return url
    log.warning("Не удалось выложить обложку — публикую без неё")
    return None


def _upload_once(cfg, uid, tok, data, caption, cover, wait=True):
    params = {"media_type": "REELS", "upload_type": "resumable", "caption": caption, "share_to_feed": "true"}
    if cover:  # the same cover picture on every Reel, so the profile grid looks like one design
        params["cover_url"] = cover
    c = api(cfg, f"{uid}/media", data=True, **params)
    cid = c["id"]
    uri = c.get("uri") or f"https://rupload.facebook.com/ig-api-upload/v27.0/{cid}"
    _call(uri, data=data, headers={"Authorization": f"OAuth {tok}", "offset": "0", "file_size": str(len(data))},
          timeout=600, publish=True)
    if not wait:
        return cid
    st = wait_ready(cfg, cid)
    if st == "FINISHED":
        return cid
    if st is None and BUSY:  # uploaded, but Meta won't tell its status now — it can be published next run
        e = MetaBusy("Meta просит подождать — ролик загружен, опубликую в следующий запуск")
        e.cid = cid
        raise e
    if st in ("ERROR", "EXPIRED"):
        raise RuntimeError(f"Instagram не принял видео: ProcessingFailed ({st})")
    raise RuntimeError("Instagram слишком долго обрабатывает видео")


def _plain_copy(video_path):
    """The same video in the most ordinary format Instagram knows (H.264 main, 30 fps, AAC 44.1 kHz) and light:
    refused uploads were mostly long memes of 30–55 MB, so the copy is kept to about 20 MB (bitrate 2.5–6 Mbps)."""
    import subprocess
    from pathlib import Path
    out = Path(video_path).with_name(Path(video_path).stem + "_plain.mp4")
    try:
        dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                    str(video_path)], capture_output=True, text=True).stdout.strip())
    except ValueError:
        dur = 30.0
    kbps = int(min(6000, max(2500, 20 * 8000 / max(dur, 1) - 140)))
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video_path), "-c:v", "libx264", "-preset", "veryfast",
                        "-profile:v", "main", "-level", "4.0", "-pix_fmt", "yuv420p", "-r", "30", "-b:v", f"{kbps}k",
                        "-maxrate", f"{kbps}k", "-bufsize", f"{2 * kbps}k", "-c:a", "aac", "-b:a", "128k",
                        "-ar", "44100", "-ac", "2", "-movflags", "+faststart", str(out)], capture_output=True)
    if r.returncode or not out.exists():
        return None
    log.info("Перекодировал ролик для Instagram (%.1f МБ, %d кбит/с)", out.stat().st_size / 1e6, kbps)
    return out.read_bytes()


def upload(cfg, state, video_path, caption, cover=None, wait=True):
    """Uploads a Reel — but does not publish it yet. Returns the container id (valid for 24 h).
    wait=False: returns right after the file is accepted — Instagram processes it while the runner is already gone
    (the next run checks the status), which saves GitHub minutes. Instagram's upload server sometimes answers
    «ProcessingFailedError» (right away, at upload): then a fresh container is made and a lighter plain copy sent."""
    tok = token(cfg)
    uid = user_id(cfg)
    data = open(video_path, "rb").read()
    tries = 4
    for n in range(1, tries + 1):
        if n == 2:  # a second try of the very same file almost never helps — send a lighter plain copy instead
            data = _plain_copy(video_path) or data
        try:
            # the cover is not what Instagram trips on (plain copies without it fail the same way) — keep it,
            # only the very last try goes without it, just in case
            return _upload_once(cfg, uid, tok, data, caption, cover if n < tries else None, wait)
        except MetaBusy:
            raise
        except RuntimeError as e:
            if n == tries:
                raise
            log.warning("Загрузка в Instagram не удалась (попытка %d): %s — повторяю", n, str(e)[:160])
            time.sleep(5 * n)  # the error is not about timing — long pauses only burned minutes


def wait_ready(cfg, cid, limit_s=600):
    """Waits until Instagram has processed a container. Returns its final status."""
    st = None
    for _ in range(max(1, limit_s // 10)):
        st = status(cfg, cid)
        if st in ("FINISHED", "ERROR", "EXPIRED") or (st is None and BUSY):  # never keep asking a busy Meta
            return st
        time.sleep(10)
    return st


def status(cfg, cid):
    try:
        return api(cfg, cid, fields="status_code").get("status_code")
    except Exception as e:
        log.warning("Не удалось узнать статус контейнера %s: %s", cid, e)
        return None


def finalize(cfg, cid, patience=0):
    """Publishes an uploaded container. Returns (media_id, permalink). patience — how many more times (every 20 s) to
    try while Instagram is still processing the video: used when its status cannot be asked."""
    while True:
        try:
            mid = api(cfg, f"{user_id(cfg)}/media_publish", data=True, creation_id=cid)["id"]
            break
        except NotReady:
            if patience <= 0:
                raise
            patience -= 1
            time.sleep(20)
    try:
        link = api(cfg, mid, fields="permalink").get("permalink", "")
    except Exception:
        link = ""
    return mid, link


def publish(cfg, state, video_path, caption, cover=None):
    """Upload + publish at once. Returns (media_id, permalink)."""
    return finalize(cfg, upload(cfg, state, video_path, caption, cover))
