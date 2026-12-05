"""YouTube Shorts upload (Data API v3) with the channel's lasting OAuth key (Google project in production)."""
import json
import os

from .common import log


def _creds(cfg):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    raw = (os.environ.get(cfg.yt_token_env) if cfg.yt_token_env else "") or cfg.yt_token
    t = json.loads(raw) if isinstance(raw, str) else dict(raw)
    c = Credentials(**{k: t[k] for k in ("token", "refresh_token", "token_uri", "client_id", "client_secret", "scopes")})
    if not c.valid:
        c.refresh(Request())
    return c


def connected(cfg):
    return bool(cfg.yt_token or (cfg.yt_token_env and os.environ.get(cfg.yt_token_env)))


def upload(cfg, path, title, description, tags=()):
    """Publishes a Short. Returns (video_id, link)."""
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
    yt = build("youtube", "v3", credentials=_creds(cfg), cache_discovery=False)
    body = {"snippet": {"title": title[:100], "description": description[:4900], "tags": list(tags),
                        "categoryId": str(cfg.yt_category or 20), "defaultLanguage": "ru", "defaultAudioLanguage": "ru"},
            "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False, "embeddable": True}}
    req = yt.videos().insert(part="snippet,status", body=body,
                             media_body=MediaFileUpload(str(path), mimetype="video/mp4", chunksize=8 * 1024 * 1024,
                                                        resumable=True))
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    vid = resp["id"]
    log.info("YouTube принял ролик: %s", vid)
    return vid, f"https://youtube.com/shorts/{vid}"
