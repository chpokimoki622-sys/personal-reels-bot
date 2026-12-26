"""Where memes come from: round-video meme accounts on Instagram (Graph API, only videos that already took off)
and public Telegram channels (their web preview: t.me/s/<channel>)."""
import base64
import html
import re
import statistics
import subprocess

import numpy as np

from .common import get, log


def _views(s):
    s = s.strip().replace(",", ".")
    m = re.match(r"([\d.]+)\s*([KM]?)", s)
    if not m:
        return 0
    v = float(m.group(1))
    return int(v * {"K": 1_000, "M": 1_000_000}.get(m.group(2), 1))


def channel_posts(ch, pages=2):
    """Video posts of a channel: [{post, video, views, text, round}] (newest pages)."""
    out, before = [], None
    for _ in range(pages):
        url = f"https://t.me/s/{ch}" + (f"?before={before}" if before else "")
        try:
            page = get(url, timeout=40).decode("utf-8", "ignore")
        except Exception as e:
            log.warning("Telegram %s: %s", ch, e)
            break
        posts = re.split(r'<div class="tgme_widget_message_wrap', page)[1:]
        if not posts:
            break
        ids = []
        for p in posts:
            post = re.search(r'data-post="([^"]+)"', p)
            vid = re.search(r'<video[^>]+src="([^"]+)"', p)
            v = re.search(r'tgme_widget_message_views">([^<]+)<', p)
            txt = re.search(r'tgme_widget_message_text[^>]*>(.*?)</div>', p, re.S)
            if post:
                ids.append(int(post.group(1).split("/")[-1]))
            if not (post and vid):
                continue
            text = re.sub(r"<br\s*/?>", "\n", html.unescape(txt.group(1))) if txt else ""
            text = re.sub(r"<[^>]+>", "", text)
            out.append({"post": post.group(1), "video": html.unescape(vid.group(1)),
                        "views": _views(v.group(1)) if v else 0, "text": text.strip(),
                        "round": "roundvideo" in p, "channel": ch,
                        "has_link": bool(re.search(r"https?://|t\.me/", p.split("tgme_widget_message_text")[-1][:3000]))})
        before = min(ids) if ids else None
        if not before:
            break
    return out


class MetaBlocked(RuntimeError):
    pass


def _link_alive(url, now, margin=1800):
    """Instagram's CDN links carry their expiry (oe=, hex Unix time); an expired link gives 403."""
    import re
    m = re.search(r"[?&]oe=([0-9A-Fa-f]+)", url or "")
    return not m or int(m.group(1), 16) > now + margin


def link_seconds(url):
    """Whole seconds of the video (rounded down) from Instagram's own download link; None if the link does not say."""
    import base64
    import json
    import re
    from urllib.parse import unquote
    m = re.search(r"[?&]efg=([^&]+)", url or "")
    try:
        e = unquote(m.group(1))
        return json.loads(base64.urlsafe_b64decode(e + "=" * (-len(e) % 4))).get("duration_s")
    except Exception:
        return None


LIST_BUDGET = 70   # listing pages one run may ask Meta for; the rest of the accounts are refreshed in later runs
_list_calls = 0


def _ig_page(cfg, username, after=None):
    """One page (50 newest after the cursor) of an account's videos: (media, next_cursor). Raises on API errors."""
    global _list_calls
    from . import insta
    if _list_calls >= LIST_BUDGET:
        raise RuntimeError("(#4) свой лимит списков на этот запуск — обновлю в следующий")
    _list_calls += 1
    page = f".after({after})" if after else ""
    f = (f"business_discovery.username({username}){{media.limit(50){page}"
         "{id,media_type,view_count,media_url,permalink,timestamp}}")
    d = insta.api(cfg, insta.user_id(cfg), fields=f)["business_discovery"]["media"]
    media = [{k: m.get(k) for k in ("id", "view_count", "media_url", "permalink", "timestamp")}
             for m in d.get("data", []) if m.get("media_type") == "VIDEO" and m.get("media_url")]
    nxt = d.get("paging", {}).get("cursors", {}).get("after")
    return media, (nxt if d.get("data") else None)


def ig_posts(cfg, username, pages=6, state=None, check_banner=False):
    """Videos of an Instagram «кружок» account with their view counts (newest ~300: our channels use up
    the fresh hits, so older ones that took off are taken too — still only from min_views).
    Meta allows the app ~200 calls an hour for all our bots together, so the listing is kept in state:
    a full listing (up to 6 pages) about once a day per account (spread over 6 hours), in between only the
    newest page every 12 hours, merged into what is known; videos whose download link has expired are skipped. An account Instagram does not show is remembered
    as empty for 12 hours too. When Meta refuses for a while, the last known listing is used."""
    import time as _t
    import zlib
    cache = state.data.setdefault("ig_cache", {}) if state is not None else {}
    got = cache.get(username)
    now = _t.time()
    if (got and now - got["t"] < 12 * 3600 and got.get("pages", 2) >= pages
            and all("timestamp" in m for m in got["media"])):
        media = got["media"]
    else:
        full_t = (got or {}).get("full_t", (got or {}).get("t", 0))
        spread = zlib.crc32(username.encode()) % (24 * 3600)
        # Instagram's video links live ~1.5 days, so the whole listing is re-read about daily (spread over 6 hours)
        full = (not got or got.get("pages", 2) < pages or not all("timestamp" in m for m in got["media"])
                or now - full_t > 30 * 3600 - spread % (6 * 3600))
        fresh, after, err = [], None, None
        for _ in range(pages if full else 1):
            try:
                m, after = _ig_page(cfg, username, after)
            except Exception as e:
                if "Cannot call API" in str(e):
                    raise MetaBlocked(str(e)) from None
                log.warning("Instagram %s: %s", username, str(e)[:160])
                err = e
                break
            fresh += m
            if not after:
                break
        transient = err is not None and ("(#4)" in str(err) or "limit" in str(err).lower()
                                         or "is_transient\":true" in str(err))
        if transient:
            media = (got or {}).get("media", [])  # Meta is busy — the last known listing will do
        elif err is not None and not fresh:  # Instagram does not show the account (any more): empty for 12 hours
            media = []
            cache[username] = {"t": now, "media": [], "pages": max(pages, (got or {}).get("pages", 0)),
                               "full_t": full_t}
        else:
            if full:
                media = fresh
            else:  # newest page merged into the known listing: new videos added, view counts refreshed
                ids = {m["id"] for m in fresh}
                media = fresh + [m for m in got["media"] if m["id"] not in ids]
            cache[username] = {"t": now, "media": media, "pages": max(pages, (got or {}).get("pages", 0)),
                               "full_t": now if full else full_t}
        if state is not None:
            state.save()  # a run that gets stopped later still keeps what it has read (no re-reading next time)
    media = [m for m in media if _link_alive(m.get("media_url"), now)]
    return [{"post": f"ig/{username}/{m['id']}", "video": m["media_url"], "views": m.get("view_count") or 0,
             "text": "", "round": True, "cut": True, "check_banner": check_banner, "channel": username,
             "link": m.get("permalink"), "when": m.get("timestamp") or ""} for m in media]


def candidates(cfg, state=None):
    """Videos that already took off (≥ min_views), the newest first. Instagram «кружок» accounts go first:
    their memes are already in a circle and their counts are real Reels views."""
    min_views = int(cfg.min_views or 0)
    ig = []
    if insta_ready(cfg):
        for u in cfg.ig_accounts or []:
            ps = ig_posts(cfg, u, state=state, check_banner=u in (cfg.ig_check_banner or []))
            for p in ps:
                p["trim_top"] = float((cfg.ig_trim_top or {}).get(u, 0))
            need = int((cfg.ig_min_views or {}).get(u, min_views))  # a source may have its own bar (kloperisos: none)
            hits = [p for p in ps if p["views"] >= need]
            log.info("  @%s: %d видео, из них %d набрали от %d просмотров", u, len(ps), len(hits), need)
            ig += hits
    # fresh hits first: memes that took off in the last days are what people are watching right now
    ig.sort(key=lambda p: p.get("when") or "", reverse=True)
    # sources the owner wants used up first (ig_priority, in that order); the rest follow when they run out
    prio = {u: i for i, u in enumerate(cfg.ig_priority or [])}
    ig.sort(key=lambda p: prio.get(p["post"].split("/")[1], len(prio)))
    # real hits first; memes between min_views and prefer_views fill in only when the hits have run out
    prefer = int(cfg.prefer_views or 0)
    ig.sort(key=lambda p: p["views"] < prefer)
    for p in ig:
        p["score"] = p["views"] / max(1, min_views)
    allp = []
    for ch in cfg.channels or []:
        ps = channel_posts(ch)
        if not ps:
            continue
        med = statistics.median([p["views"] for p in ps]) or 1
        for p in ps:
            p["score"] = p["views"] / med * (1.5 if p["round"] else 1.0)  # «кружки» fit the circle best
        hits = [p for p in ps if p["views"] >= min_views]
        log.info("  %s: %d видео, обычно %d просмотров, от %d — %d", ch, len(ps), med, min_views, len(hits))
        allp += hits
    allp.sort(key=lambda p: -p["score"])
    return ig + allp


def _reel_code(link):
    import re
    m = re.search(r"/(?:reel|p)/([^/?]+)", link or "")
    return m.group(1) if m else None


def own_views(cfg, state, names):
    """Views of the Reels on our own channels: {reel code: (views, published, channel)}. The whole channel is read about
    once a day, in between only its newest 50 Reels every 6 hours (Meta's limit is shared by all the channels)."""
    import time as _t
    from . import insta
    global _list_calls
    cache = state.data.setdefault("own_views", {})
    now = _t.time()
    for u in names:
        got = cache.get(u) or {"t": 0, "full_t": 0, "reels": {}}
        if now - got["t"] < 6 * 3600:
            continue
        full = now - got["full_t"] > 24 * 3600
        reels, after, ok = dict(got["reels"]), None, False
        for _ in range(10 if full else 1):
            if _list_calls >= LIST_BUDGET:
                ok = False
                break
            _list_calls += 1
            page = f".after({after})" if after else ""
            try:
                d = insta.api(cfg, insta.user_id(cfg), fields=f"business_discovery.username({u}){{media.limit(50){page}"
                              "{id,view_count,permalink,timestamp}}")["business_discovery"].get("media", {})
            except Exception as e:
                log.warning("Наш канал %s: %s", u, str(e)[:160])
                ok = False
                break
            for m in d.get("data", []):
                if _reel_code(m.get("permalink")):
                    reels[_reel_code(m["permalink"])] = [m.get("view_count") or 0, m.get("timestamp") or ""]
            ok = True
            after = d.get("paging", {}).get("cursors", {}).get("after")
            if not after or not d.get("data"):
                break
        if reels != got["reels"] or ok:
            cache[u] = {"t": now if ok else got["t"], "full_t": now if ok and full else got["full_t"], "reels": reels}
            state.save()
    return {c: (v[0], v[1], u) for u in names for c, v in (cache.get(u) or {}).get("reels", {}).items()}


def own_hits(cfg, state, posted):
    """For a channel that repeats what took off on OUR other channels (repost_own): the original memes behind those
    Reels, the most viewed first. posted — {reel code: source post} from the channels' states. The original is taken
    again from its source (clean, without our banner); a Reel whose original is no longer listed is skipped."""
    import calendar
    import time as _t
    opt = cfg.repost_own or {}
    need, age = int(opt.get("min_views") or 10000), float(opt.get("min_age_days") or 0) * 86400
    now = _t.time()
    cache = state.data.get("ig_cache") or {}  # only sources still in use: the owner drops those with banners in the circle
    listed = {f"ig/{u}/{m['id']}": (u, m) for u in cfg.ig_accounts or [] for m in (cache.get(u) or {}).get("media", [])}
    out, hits, gone, length = {}, 0, 0, 0
    for code, (views, when, chan) in own_views(cfg, state, opt.get("channels") or []).items():
        if views < need or code not in posted:
            continue
        try:
            born = calendar.timegm(_t.strptime(when[:19], "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            born = 0
        if now - born < age:  # let it finish growing on the channel it was made for
            continue
        hits += 1
        u, m = listed.get(posted[code], (None, None))
        if not m or not _link_alive(m.get("media_url"), now):
            gone += 1
            continue
        d = link_seconds(m.get("media_url"))
        if d is not None and (d + 1 <= cfg.min_seconds or d > cfg.max_seconds):  # too short / long for this banner
            length += 1
            continue
        if posted[code] not in out or out[posted[code]]["views"] < views:
            out[posted[code]] = {"post": posted[code], "video": m["media_url"], "views": views, "text": "", "round": True,
                                 "cut": True, "check_banner": False, "channel": u, "link": m.get("permalink"),
                                 "when": when, "score": views / need, "own": chan,
                                 "trim_top": float((cfg.ig_trim_top or {}).get(u, 0))}
    log.info("  Хиты наших каналов от %d просмотров: %d; не подходят по длине: %d; оригинал сейчас недоступен: %d; "
             "годятся: %d", need, hits, length, gone, len(out))
    return sorted(out.values(), key=lambda c: -c["views"])


def insta_ready(cfg):
    from . import insta
    return bool(insta.token(cfg))


def fingerprint(path, at=1.0):
    """64-bit picture hash of one frame (the same meme from another channel gives a close hash)."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{at:.2f}", "-i", str(path), "-frames:v", "1",
                          "-vf", "scale=9:8,format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
    if len(raw) < 72:
        return None
    a = np.frombuffer(raw[:72], np.uint8).reshape(8, 9).astype(int)
    bits = (a[:, 1:] > a[:, :-1]).flatten()
    return "%016x" % int("".join("1" if b else "0" for b in bits), 2)


def frame_hashes(path, step=0.5, limit=48):
    """Picture hashes of a frame every `step` s, middle of the picture only (flat frames — black screens, fades —
    skipped). The same meme re-uploaded by another account, trimmed or framed a bit differently, shares many."""
    # only the middle of the picture: the corners around a cut-out circle are the uploader's own background
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf",
                          f"fps=1/{step},crop=trunc(iw*0.68/2)*2:trunc(ih*0.68/2)*2,scale=9:8,format=gray",
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    out = []
    for i in range(0, len(raw) - 71, 72):
        a = np.frombuffer(raw[i:i + 72], np.uint8).reshape(8, 9).astype(int)
        if a.std() < 6:
            continue
        bits = (a[:, 1:] > a[:, :-1]).flatten()
        if not 10 < bits.sum() < 54:  # a plain wall or a soft gradient — says nothing about which meme it is
            continue
        out.append("%016x" % int("".join("1" if b else "0" for b in bits), 2))
    if len(out) > limit:  # long meme — keep an even spread
        out = [out[round(k * (len(out) - 1) / (limit - 1))] for k in range(limit)]
    return out


def same_meme(new, old, limit=6):
    """`new` — hashes every 0.25 s of a candidate, `old` — stored hashes of a meme we posted (every ~0.5 s).
    The same meme when enough of the old frames reappear in the new one."""
    if not new or not old:
        return False
    a = [int(x, 16) for x in new]
    hits = sum(1 for y in (int(x, 16) for x in old) if any(bin(x ^ y).count("1") <= limit for x in a))
    # checked on real re-uploads: the same meme from two accounts matched 38–42 of 48 frames, different memes up to 10
    return hits >= 4 and hits >= 0.4 * min(len(old), len(new) / 2)


def audio_print(path, seconds=30, phase=0):
    """Coarse audio fingerprint (Haitsma–Kalker style): 16 bits every 1/8 s — signs of how the energy in 17 bands
    from 300 Hz to 3 kHz changes. The same meme keeps its sound whatever crop, zoom or background another account
    gave the picture. Base64 text (~640 chars for 30 s)."""
    pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-t", str(seconds), "-vn", "-ac", "1", "-ar", "8000",
                          "-f", "s16le", "-"], capture_output=True).stdout
    x = np.frombuffer(pcm[:len(pcm) // 2 * 2], np.int16).astype(np.float32)[phase:]
    n, hop = 2048, 1000
    if len(x) < n + hop * 24:  # under ~3 s of sound
        return None
    freqs = np.fft.rfftfreq(n, 1 / 8000)
    edges = np.geomspace(300, 3000, 18)
    bands = [np.where((freqs >= lo) & (freqs < hi))[0] for lo, hi in zip(edges[:-1], edges[1:])]
    frames = np.lib.stride_tricks.sliding_window_view(x, n)[::hop] * np.hanning(n)
    spec = np.abs(np.fft.rfft(frames, axis=1)) ** 2
    e = np.log(np.stack([spec[:, b].sum(1) for b in bands], 1) + 1.0)
    d = e[:, :-1] - e[:, 1:]
    bits = (d[1:] - d[:-1]) > 0
    words = (bits * (1 << np.arange(16))).sum(1).astype(np.uint16)
    return base64.b64encode(words.tobytes()).decode()


def audio_prints(path, seconds=30):
    """The fingerprint taken from 4 starting points 1/32 s apart — a candidate is compared with all of them, so a
    re-upload trimmed at any moment still lines up with what we stored."""
    return [p for p in (audio_print(path, seconds, ph) for ph in (0, 250, 500, 750)) if p]


_POP = np.array([bin(i).count("1") for i in range(256)], np.uint16)


def audio_distance(p1, p2, min_overlap=40, max_shift=96):
    """Lowest share of differing bits over all alignments (±12 s): ~0.5 for unrelated sound, low for the same."""
    if not p1 or not p2:
        return 1.0
    a = np.frombuffer(base64.b64decode(p1), np.uint16)
    b = np.frombuffer(base64.b64decode(p2), np.uint16)
    best = 1.0
    for k in range(-max_shift, max_shift + 1):
        x, y = (a[k:], b) if k >= 0 else (a, b[-k:])
        m = min(len(x), len(y))
        if m < min_overlap:
            continue
        v = x[:m] ^ y[:m]
        best = min(best, float((_POP[v & 255] + _POP[v >> 8]).sum()) / (16 * m))
    return best


def audio_match(cands, stored, limit=0.25, min_overlap=40, max_shift=64, length=240):
    """Is the sound of a candidate (its prints from audio_prints) the same as of any stored meme? Unrelated sound
    differs in ~45 % of bits, the same meme re-uploaded (trimmed, quieter, re-encoded) in under 10 %."""
    stored = [p for p in stored if p]
    if not cands or not stored:
        return False
    m = np.zeros((len(stored), length), np.uint16)
    ok = np.zeros((len(stored), length), bool)
    for i, p in enumerate(stored):
        a = np.frombuffer(base64.b64decode(p), np.uint16)[:length]
        m[i, :len(a)] = a
        ok[i, :len(a)] = True
    for c in cands:
        b = np.frombuffer(base64.b64decode(c), np.uint16)[:length]
        for k in range(-max_shift, max_shift + 1):  # stored[j + k] against candidate[j]
            j0, j1 = max(0, -k), min(len(b), length - k)
            if j1 - j0 < min_overlap:
                continue
            x = m[:, j0 + k:j1 + k] ^ b[j0:j1]
            v = ok[:, j0 + k:j1 + k]
            n = v.sum(1)
            bad = ((_POP[x & 255] + _POP[x >> 8]) * v).sum(1)
            if ((n >= min_overlap) & (bad < limit * 16 * np.maximum(n, 1))).any():
                return True
    return False


def close(h1, h2, limit=8):
    return h1 and h2 and bin(int(h1, 16) ^ int(h2, 16)).count("1") <= limit
