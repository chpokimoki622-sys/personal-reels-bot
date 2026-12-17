"""YouTube Shorts upload (Data API v3) with the channel's lasting OAuth key (Google project in production)."""
import json
import os

from .common import log


class Limit(RuntimeError):
    """YouTube takes no more uploads today (the project's daily upload limit or the channel's own)."""


def _raw(cfg):
    return (os.environ.get(cfg.yt_token_env) if cfg.yt_token_env else "") or cfg.yt_token


def _creds(cfg):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    raw = _raw(cfg)
    if isinstance(raw, str):
        # the key is pasted into the GitHub secret by hand: the whole config line (yt_token: '{…}') may come along,
        # and a long line may wrap — only the {…} part counts, line breaks are dropped
        raw = raw[raw.find("{"):raw.rfind("}") + 1].replace("\r", "").replace("\n", "")
        t = json.loads(raw)
    else:
        t = dict(raw)
    c = Credentials(**{k: t[k] for k in ("token", "refresh_token", "token_uri", "client_id", "client_secret", "scopes")})
    if not c.valid:
        c.refresh(Request())
    return c


def connected(cfg):
    raw = _raw(cfg)
    return bool(raw and "{" in str(raw))


def upload(cfg, path, title, description, tags=()):
    """Publishes a Short. Returns (video_id, link)."""
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload
    yt = build("youtube", "v3", credentials=_creds(cfg), cache_discovery=False)
    body = {"snippet": {"title": title[:100], "description": description[:4900], "tags": list(tags),
                        "categoryId": str(cfg.yt_category or 20), "defaultLanguage": "ru", "defaultAudioLanguage": "ru"},
            "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False, "embeddable": True}}
    req = yt.videos().insert(part="snippet,status", body=body,
                             media_body=MediaFileUpload(str(path), mimetype="video/mp4", chunksize=8 * 1024 * 1024,
                                                        resumable=True))
    resp = None
    try:
        while resp is None:
            _, resp = req.next_chunk()
    except HttpError as e:
        text = str(e)
        if any(r in text for r in ("quotaExceeded", "uploadLimitExceeded", "dailyLimitExceeded", "rateLimitExceeded")):
            raise Limit(next(r for r in ("quotaExceeded", "uploadLimitExceeded", "dailyLimitExceeded",
                                         "rateLimitExceeded") if r in text)) from None
        raise
    vid = resp["id"]
    log.info("YouTube принял ролик: %s", vid)
    return vid, f"https://youtube.com/shorts/{vid}"
