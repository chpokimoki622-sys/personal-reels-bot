"""Settings, paths, state and small helpers."""
import json
import logging
import os
import re
import subprocess
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
WORK = BASE / "work"
OUT = BASE / "out"
FONTS = BASE / "fonts"
log = logging.getLogger("meme")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}

DEFAULTS = {
    "channels": ["community_memy", "video_smeshnye", "yu6_6kan", "kruglyashiki", "Fun_vidos", "degrag"],
    # Instagram «кружок» accounts (business/creator ones — the API sees only those)
    "ig_accounts": ["kloperisos"],
    "ig_check_banner": [],       # accounts whose videos are skipped when the original shows a Playerok banner
    "min_views": 50000,          # take only memes that already took off
    "min_seconds": 5,
    "max_seconds": 75,
    # Playerok banners (public Yandex Disk folder from the Playerok UGC rules)
    "banner_disk": "https://disk.yandex.ru/d/D_g2CsSWXOLs0g",
    "banner_paths": {"default": "/MP4/Instagram/instagram1.mp4", "2026-11": "/MP4/GTA VI/gta1.mp4"},
    "gemini_api_key": "",
    "gemini_model": "gemini-flash-lite-latest",  # ~3 s per check instead of ~2 min
    "telegram_token": "",
    "telegram_chat": "",
    "instagram_token": "",
    "instagram_user_id": "",
    "posts_per_run": 1,
    "caption_on_video": False,   # white plate with a caption on the video (off: the text goes only to the post)
}


class Config(dict):
    def __getattr__(self, k):
        return self.get(k)


SECRET_KEYS = ("instagram_token", "instagram_user_id", "gemini_api_key", "telegram_token", "telegram_chat")


def parse_secret(text):
    """The GitHub secret BOT_CONFIG is pasted by hand, so a long key may wrap onto a new line or get spaces:
    known fields are read line by line — the value is everything up to the next field, without spaces and quotes."""
    import yaml
    out = {}
    try:
        d = yaml.safe_load(text)
        if isinstance(d, dict):
            out.update(d)
    except yaml.YAMLError:
        pass
    marks = list(re.finditer(r"^[ \t]*(" + "|".join(SECRET_KEYS) + r")[ \t]*:", text, re.M))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        val = re.sub(r"\s+", "", text[m.end():end]).strip("\"'")
        if val:
            out[m.group(1)] = val
    return out


_PAGE_TOKEN = {}


_PAGES = {}


def _pages(tok):
    """Our Facebook Pages with their keys — asked once per run for all channels (fewer calls to Meta).
    Meta sometimes does not answer or says «too many calls»: then ask again a little later.
    None when it still fails (the next call tries again)."""
    if tok in _PAGES:
        return _PAGES[tok]
    import time as _time
    import urllib.error
    import urllib.parse
    q = urllib.parse.urlencode({"fields": "access_token,instagram_business_account", "limit": 100, "access_token": tok})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(f"https://graph.facebook.com/v27.0/me/accounts?{q}", timeout=60) as r:
                _PAGES[tok] = json.load(r).get("data", [])
                return _PAGES[tok]
        except urllib.error.HTTPError as e:
            why = f"HTTP {e.code}: {e.read()[:200].decode('utf-8', 'replace')}"
            if e.code in (400, 401, 403) and b"#4" not in why.encode() and "limit" not in why.lower():
                print(f"Страницы Facebook не получены ({why}) — ключ, видимо, страницы, а не пользователя", flush=True)
                _PAGES[tok] = None
                return None
        except Exception as e:
            why = type(e).__name__
        print(f"Facebook не ответил про страницы ({why}), попытка {attempt + 1} из 4", flush=True)
        if attempt < 3:
            _time.sleep(10 * (attempt + 1))
    return None


def page_token(data, strict=False):
    """The secret may hold the long-lived user key (from «Продлить маркер доступа»): then take from it the
    never-expiring key of the Page our Instagram is linked to. A Page key stays as it is.
    strict — for an extra channel: no Page linked to its Instagram yet → no key (the channel waits quietly)."""
    tok, ig = data.get("instagram_token"), str(data.get("instagram_user_id") or "")
    if not tok or not ig:
        return tok
    if (tok, ig, strict) in _PAGE_TOKEN:
        return _PAGE_TOKEN[(tok, ig, strict)]
    res = None
    pages = _pages(tok)
    for pg in pages or []:
        if str((pg.get("instagram_business_account") or {}).get("id")) == ig and pg.get("access_token"):
            res = pg["access_token"]
            break
    if res is None:
        res = "" if strict else tok
        if strict and pages is not None:   # say what Meta does show, so a dropped Page is easy to spot (no keys here)
            seen = ", ".join(f"{pg.get('name')} → {(pg.get('instagram_business_account') or {}).get('id', 'нет Instagram')}"
                             f"{'' if pg.get('access_token') else ' (без ключа)'}" for pg in pages)
            print(f"Instagram {ig} не найден среди страниц, которые видит ключ: {seen or 'ни одной'}", flush=True)
    if res and os.environ.get("GITHUB_ACTIONS"):
        print(f"::add-mask::{res}", flush=True)  # the repository is public: keys must never reach the logs
    if pages is not None or res:
        _PAGE_TOKEN[(tok, ig, strict)] = res
    return res


def load_config(profile=None):
    """Channel settings: config.yaml (public) + the GitHub secret BOT_CONFIG (keys)."""
    import yaml
    data = dict(DEFAULTS)
    p = BASE / "config.yaml"
    if p.exists():
        data.update(yaml.safe_load(p.read_text(encoding="utf-8")) or {})
    # scheduled changes (e.g. an advertiser's new banner from a given date): from the moment «at» the keys in «set»
    # replace the common settings; a channel's own settings (profiles) still win over them
    import datetime as _dt
    for sw in data.get("scheduled") or []:
        at = _dt.datetime.fromisoformat(str(sw["at"]))
        if _dt.datetime.now(_dt.timezone.utc) >= at:
            data.update(sw.get("set") or {})
    secret = os.environ.get("BOT_CONFIG") or ""
    if secret.strip():
        data.update({k: v for k, v in parse_secret(secret).items() if v not in (None, "")})
        if os.environ.get("GITHUB_ACTIONS"):
            for k in ("instagram_token", "gemini_api_key", "telegram_token"):
                if data.get(k):
                    print(f"::add-mask::{data[k]}", flush=True)
    data["_user_token"] = data.get("instagram_token")
    data["instagram_token"] = page_token(data)
    if profile:
        over = (data.get("profiles") or {}).get(profile) or {}
        main_token = data.get("instagram_token")
        data.update(over)
        data["profile"] = profile
        if data.get("instagram_token") == main_token and data.get("platform") != "youtube":
            data["instagram_token"] = ""  # an extra Instagram channel never borrows the main channel's key
        if not data.get("instagram_token") and data.get("_user_token") and over.get("instagram_user_id"):
            # the same user key from the secret gives the key of the Page this channel's Instagram is linked to
            data["instagram_token"] = page_token({"instagram_token": data["_user_token"],
                                                  "instagram_user_id": over["instagram_user_id"]}, strict=True)
        # (a YouTube channel only reads the meme sources through Momo's key, it never posts to Instagram)
    return Config(data)


class State:
    def __init__(self, name="state.json"):
        self.path = BASE / name
        self.data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self.data.setdefault("used", [])      # telegram posts already taken ("channel/123")
        self.data.setdefault("hashes", [])    # picture fingerprints, so the same meme from another channel is skipped
        self.data.setdefault("rejected", [])  # posts the AI filter rejected
        self.data.setdefault("posted", [])    # what went to Instagram

    def save(self):
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")


def get(url, timeout=60, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def probe(path):
    """(duration, width, height, has_audio)."""
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration",
                        "-of", "json", str(path)], capture_output=True, text=True)
    d = json.loads(r.stdout or "{}")
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), {})
    a = any(s.get("codec_type") == "audio" for s in d.get("streams", []))
    return float(d.get("format", {}).get("duration") or 0), int(v.get("width") or 0), int(v.get("height") or 0), a


def loudness(path):
    """Mean volume in dB (-91 = silence)."""
    import re
    r = subprocess.run(["ffmpeg", "-v", "info", "-i", str(path), "-af", "volumedetect", "-vn", "-f", "null", "-"],
                       capture_output=True, text=True).stderr
    m = re.search(r"mean_volume:\s*(-?[\d.]+) dB", r)
    return float(m.group(1)) if m else -91.0


_tg_unsent = []  # messages Telegram did not take at once: sent again when the run is over


def _tg_send(url, body, timeout=20):
    get(url, data=body, timeout=timeout)


def _tg_flush():
    """End of the run: one Telegram hiccup must not lose the owner's report about a new Reel."""
    import time
    for pause in (0, 5, 15, 30):
        if not _tg_unsent:
            return
        time.sleep(pause)
        for m in list(_tg_unsent):
            try:
                _tg_send(*m)
                _tg_unsent.remove(m)
            except Exception as e:
                log.warning("Telegram (повтор): %s", e)
                break


def tg(cfg, text):
    """Message to the owner's Telegram; never breaks or delays the bot."""
    if not (cfg.telegram_token and cfg.telegram_chat):
        return
    import atexit
    import urllib.parse
    url = f"https://api.telegram.org/bot{cfg.telegram_token}/sendMessage"
    body = urllib.parse.urlencode({"chat_id": cfg.telegram_chat, "text": text[:4000],
                                   "disable_web_page_preview": "true"}).encode()
    try:
        _tg_send(url, body)
    except Exception as e:
        log.warning("Telegram: %s — отправлю ещё раз в конце запуска", e)
        if not _tg_unsent:
            atexit.unregister(_tg_flush)
            atexit.register(_tg_flush)
        _tg_unsent.append((url, body))
