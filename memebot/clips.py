"""Twitch clips of Russian gaming streamers → vertical Shorts for FunPay ClipHub («Нарезки игровых стримеров»):
the advertiser's banner at the top, the streamer's webcam under it, the game below, word-by-word subtitles."""
import collections
import json
import subprocess
import time
from pathlib import Path

import cv2
import numpy as np

from .common import BASE, log, probe

W, H = 1080, 1920
BANNER_CY = 335              # banner a bit higher than on the meme pages, right under the Shorts top bar
TOP_Y = 580                  # everything under the banner starts here
GAME_Y, GAME_H = TOP_Y, 780  # the game right under the banner
CAM_Y = GAME_Y + GAME_H      # the streamer's webcam at the bottom
CAM_H = H - CAM_Y
SUB_Y = CAM_Y                # subtitles sit on the seam between game and webcam

NOT_GAMES = {"just chatting", "общение", "slots", "slots & casino", "virtual casino", "poker", "irl", "music", "музыка",
             "asmr", "talk shows & podcasts", "pools, hot tubs, and beaches", "art", "special events", "sports",
             "travel & outdoors", "food & drink", "watch party", "makers & crafting", "science & technology"}
# FunPay does not pay for games of Lesta, MY.GAMES and Innova
BANNED_GAMES = ("world of tanks", "мир танков", "world of warships", "мир кораблей", "warface", "allods", "аллоды",
                "skyforge", "lineage", "perfect world", "tanki", "war thunder")


def _ytdlp(*args, timeout=180):
    r = subprocess.run(["yt-dlp", *args], capture_output=True, text=True, timeout=timeout)
    return r.stdout


def candidates(cfg, state):
    """Most watched clips of the week from the streamers in cfg.twitch_channels (cached for 6 hours)."""
    cache = state.data.setdefault("tw_cache", {})
    out = []
    for ch in cfg.twitch_channels or []:
        c = cache.get(ch)
        if not c or time.time() - c["at"] > 6 * 3600:
            try:
                d = json.loads(_ytdlp("--flat-playlist", "-J", "--playlist-end", "25",
                                      f"https://www.twitch.tv/{ch}/clips?filter=clips&range=7d") or "{}")
                es = [{"id": e["id"], "url": e["url"], "views": e.get("view_count") or 0, "dur": e.get("duration") or 0,
                       "title": e.get("title") or "", "ts": e.get("timestamp") or 0} for e in d.get("entries") or []]
            except Exception as e:
                log.warning("  twitch/%s: список клипов не получен (%s)", ch, e)
                es = c["clips"] if c else []
            c = cache[ch] = {"at": time.time(), "clips": es}
        for e in c["clips"]:
            out.append({**e, "channel": ch, "post": f"tw/{ch}/{e['id']}"})
        log.info("  twitch/%s: %d клипов за неделю", ch, len(c["clips"]))
    lo, hi = float(cfg.min_seconds or 24), float(cfg.max_seconds or 75)
    out = [c for c in out if lo <= c["dur"] <= hi and c["views"] >= int(cfg.min_clip_views or 1000)]
    out.sort(key=lambda c: -c["views"])
    return out


def game_of(url):
    try:
        d = json.loads(_ytdlp("-J", url) or "{}")
    except Exception:
        return None, None
    cats = d.get("categories") or []
    return (cats[0] if cats else None), d.get("creator") or d.get("uploader")


def is_game(cat):
    c = (cat or "").lower()
    return bool(c) and c not in NOT_GAMES and not any(b in c for b in BANNED_GAMES)


def download(url, dst):
    _ytdlp("-f", "best[height<=1080]/best", "-o", str(dst), "--no-part", url, timeout=300)
    return dst.exists() and dst.stat().st_size > 10000


# ------------------------------------------------------------------ webcam detection
_casc = None


def _cascade():
    global _casc
    if _casc is None:
        p = BASE / "models" / "haar_face.xml"
        if not p.exists():
            p = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        _casc = cv2.CascadeClassifier(str(p))
    return _casc


def find_cam(src, dur, vw, vh):
    """Where the streamer's webcam is: (x, y, w, h) in the clip, or None when the face is not a small overlay."""
    cap = cv2.VideoCapture(str(src))
    hits = []
    for k in range(10):
        cap.set(cv2.CAP_PROP_POS_MSEC, (0.5 + k * (dur - 1) / 10) * 1000)
        ok, f = cap.read()
        if not ok:
            continue
        sc = 960 / f.shape[1]
        g = cv2.cvtColor(cv2.resize(f, None, fx=sc, fy=sc), cv2.COLOR_BGR2GRAY)
        fs = _cascade().detectMultiScale(g, 1.1, 6, minSize=(26, 26))
        for x, y, w, h in fs:
            if w / g.shape[1] < 0.22:  # a face filling the screen is not a webcam overlay
                hits.append((x / sc, y / sc, w / sc, h / sc))
    cap.release()
    if len(hits) < 4:
        return None
    # the face that keeps appearing in the same place
    cells = collections.Counter((int(x // (vw / 8)), int(y // (vh / 6))) for x, y, w, h in hits)
    (cx_, cy_), n = cells.most_common(1)[0]
    if n < 4:
        return None
    same = [h for h in hits if (int(h[0] // (vw / 8)), int(h[1] // (vh / 6))) == (cx_, cy_)]
    x, y, w, h = np.median(np.array(same), axis=0)
    fx, fy = x + w / 2, y + h / 2
    cw, ch = w * 3.4, w * 3.4 * CAM_H / W  # strip with the face in it, same shape as the webcam slot
    cx = min(max(fx - cw / 2, 0), vw - cw)
    cy = min(max(fy - ch * 0.45, 0), vh - ch)
    return int(cx), int(cy), int(cw) // 2 * 2, int(ch) // 2 * 2


# ------------------------------------------------------------------ speech → word-by-word subtitles
_model = None


def transcribe(src):
    global _model
    from faster_whisper import WhisperModel
    import wave
    if _model is None:
        _model = WhisperModel("small", device="cpu", compute_type="int8")
    wav = Path(src).with_suffix(".wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", str(wav)], check=True)
    with wave.open(str(wav)) as w:
        audio = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    segs, _ = _model.transcribe(audio, language="ru", vad_filter=True, word_timestamps=True, beam_size=1)
    words = [(wd.start, wd.end, wd.word.strip()) for s in segs for wd in (s.words or []) if wd.word.strip()]
    return words


def _ass_time(t):
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def write_ass(words, path, y=SUB_Y):
    """Groups of up to 3 words; the word being said is yellow, the rest white, thick black outline."""
    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 2\n\n[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
            "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
            "MarginR, MarginV, Encoding\n"
            "Style: S,Montserrat ExtraBold,74,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,7,2,5,40,40,0,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    groups, cur = [], []
    for w in words:
        if cur and (len(cur) >= 3 or w[0] - cur[-1][1] > 0.6 or len(" ".join(x[2] for x in cur + [w])) > 22):
            groups.append(cur)
            cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    lines = []
    for gi, g in enumerate(groups):
        end_g = groups[gi + 1][0][0] if gi + 1 < len(groups) else g[-1][1] + 0.4
        end_g = min(end_g, g[-1][1] + 0.8)
        for k, (a, b, _) in enumerate(g):
            nb = g[k + 1][0] if k + 1 < len(g) else end_g
            txt = " ".join(("{\\c&H00E1FF&}" + x[2].upper() + "{\\c&HFFFFFF&}") if j == k else x[2].upper()
                           for j, x in enumerate(g))
            lines.append(f"Dialogue: 0,{_ass_time(a)},{_ass_time(nb)},S,,0,0,0,,{{\\pos(540,{y})}}{txt}")
    Path(path).write_text(head + "\n".join(lines) + "\n", encoding="utf-8")


# ------------------------------------------------------------------ render
def _game_crop(vw, vh, out_w, out_h, cam=None, zoom=1.22):
    """Middle of the game, a bit zoomed in so the stream's corner overlays (webcam, alerts, sponsors) stay out;
    moved away from the webcam when it would still be inside."""
    gh = int(vh / zoom) // 2 * 2
    gw = int(gh * out_w / out_h) // 2 * 2
    if gw > vw:
        gw = vw // 2 * 2
        gh = int(gw * out_h / out_w) // 2 * 2
    gx, gy = (vw - gw) // 2, int((vh - gh) * 0.4)
    if cam:
        x, y, w, h = cam
        if x + w < vw / 2 and gx < x + w:      # webcam on the left — slide right
            gx = min(vw - gw, x + w)
        elif x > vw / 2 and gx + gw > x:       # webcam on the right — slide left
            gx = max(0, x - gw)
    return gw, gh, gx, gy


SWEARS = ("бля", "хуй", "хуе", "хуё", "хуя", "хую", "хуи", "пизд", "ебат", "ебан", "ёбан", "ебал", "ебл", "ебу", "ёбн",
          "ебн", "заеб", "заёб", "уеб", "уёб", "выеб", "наеб", "наёб", "проеб", "проёб", "отъеб", "долбоеб", "долбоёб",
          "сука", "суки", "сучк", "сучар", "пидор", "пидар", "гандон", "шлюх", "мудак", "мудил", "залуп", "манда")


def is_swear(word):
    w = word.lower().strip(".,!?…:;\"'«»()-")
    return any(sw in w for sw in SWEARS)


def _clean(word):
    """Bleep swearing in the subtitles (YouTube limits videos with written profanity)."""
    if is_swear(word):
        return word[0] + "*" * max(1, len(word.rstrip(".,!?…")) - 2) + word.rstrip(".,!?…")[-1] + word[len(word.rstrip(".,!?…")):]
    return word


def render(src, out, banner_mov, banner_info, work, words):
    dur, vw, vh, has_audio = probe(src)
    cam = find_cam(src, dur, vw, vh)
    ass = work / "subs.ass"
    write_ass([(a, b, _clean(t)) for a, b, t in words], ass)
    by = BANNER_CY - banner_info["center_y"]
    if cam:
        x, y, w, h = cam
        gh = GAME_H
        cw, chh, cx, cy = _game_crop(vw, vh, W, gh, cam)
        vf = (f"[0:v]split=3[a][b][c];"
              f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},gblur=sigma=30,eq=brightness=-0.15[bg];"
              f"[b]crop={w}:{h}:{x}:{y},scale={W}:{CAM_H}[cam];"
              f"[c]crop={cw}:{chh}:{cx}:{cy},scale={W}:{gh}[game];"
              f"[bg][game]overlay=0:{GAME_Y}[t1];[t1][cam]overlay=0:{CAM_Y}[t2];")
        layout = "webcam"
    else:
        gh = H - TOP_Y
        cw, chh, cx, cy = _game_crop(vw, vh, W, gh, None, zoom=1.0)
        vf = (f"[0:v]split=2[a][c];"
              f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},gblur=sigma=30,eq=brightness=-0.15[bg];"
              f"[c]crop={cw}:{chh}:{cx}:{cy},scale={W}:{gh}[game];[bg][game]overlay=0:{TOP_Y}[t2];")
        layout = "game"
    fonts = str(BASE / "fonts")
    vf += (f"[1:v]setpts=PTS-STARTPTS[ban];[t2][ban]overlay={banner_info['x']}:{by}:shortest=1,"
           f"subtitles={ass}:fontsdir={fonts},fps=30,format=yuv420p[v]")
    # swearing in the streamer's voice: muted and covered with a beep (YouTube restricts videos with profanity)
    bad = [(max(0.0, a - 0.06), b + 0.06) for a, b, t in words if is_swear(t)]
    if bad:
        cond = "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in bad)
        af = (f"[0:a]aresample=48000,aformat=channel_layouts=stereo,volume=0:enable='{cond}'[m];"
              f"sine=frequency=1000:sample_rate=48000:duration={dur:.2f},aformat=channel_layouts=stereo,volume=0.18,"
              f"volume=0:enable='not({cond})'[beep];"
              f"[m][beep]amix=inputs=2:normalize=0:duration=first,loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]")
    else:
        af = "[0:a]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-stream_loop", "-1", "-i", str(banner_mov),
                    "-filter_complex", vf + ";" + af, "-map", "[v]", "-map", "[a]", "-t", f"{dur:.3f}",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-maxrate", "9M", "-bufsize", "18M", "-profile:v", "high",
                    "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)], check=True)
    return layout
