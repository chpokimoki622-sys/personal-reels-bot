"""Playerok banner: download the current one from their public Yandex Disk folder, cut out the coloured
background (chroma key) and keep a ready-to-overlay copy with transparency."""
import datetime as dt
import json
import subprocess
import urllib.parse

import numpy as np

from .common import BASE, WORK, get, log

API = "https://cloud-api.yandex.net/v1/disk/public/resources"
OUT_W = 1080


def current_path(cfg):
    paths = cfg.banner_paths or {}
    return paths.get(dt.date.today().strftime("%Y-%m")) or paths.get("default")


def download(cfg, path):
    folder = WORK / "banner"
    folder.mkdir(parents=True, exist_ok=True)
    dst = folder / ("src_" + path.strip("/").replace("/", "_").replace(" ", "_"))
    if dst.exists() and dst.stat().st_size > 1000:
        return dst
    q = urllib.parse.urlencode({"public_key": cfg.banner_disk, "path": path})
    import time
    for n in range(4):  # Yandex Disk sometimes answers 429 (too many requests) — wait and ask again
        try:
            link = json.loads(get(f"{API}/download?{q}"))["href"]
            break
        except Exception as e:
            if n == 3:
                raise
            log.warning("Яндекс Диск не отдал баннер (%s) — повторю через %d с", e, 30 * (n + 1))
            time.sleep(30 * (n + 1))
    data = get(link, timeout=600)
    log.info("Баннер: %s (%.0f МБ)", path, len(data) / 1e6)
    dst.write_bytes(data)
    return dst


def _analyze(src):
    """Background colour and the area where the banner ever appears."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                        "-of", "csv=p=0", str(src)], capture_output=True, text=True)
    W, H = map(int, r.stdout.strip().split(",")[:2])
    sw, sh = 500, int(500 * H / W) // 2 * 2
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-vf", f"fps=4,scale={sw}:{sh}", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    fr = np.frombuffer(raw, np.uint8).reshape(-1, sh, sw, 3).astype(int)
    corners = np.concatenate([fr[:, :8, :8], fr[:, :8, -8:], fr[:, -8:, :8], fr[:, -8:, -8:]], axis=1)
    bg = np.median(corners.reshape(-1, 3), axis=0)
    mask = (np.abs(fr - bg).sum(-1) > 60).any(0)
    ys, xs = np.where(mask)
    k = W / sw
    x0, x1 = int(xs.min() * k), int((xs.max() + 1) * k)
    y0, y1 = int(ys.min() * k), int((ys.max() + 1) * k)
    pad = int(0.02 * W)
    return W, H, tuple(int(c) for c in bg), (max(0, x0 - pad), max(0, y0 - pad), min(W, x1 + pad), min(H, y1 + pad))


def _probe_wh(src):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                        "-of", "csv=p=0", str(src)], capture_output=True, text=True)
    return tuple(map(int, r.stdout.strip().split(",")[:2]))


def _probe_dur(src):
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                 str(src)], capture_output=True, text=True).stdout.strip())


def _prepare_plain(ad, src):
    """An advertiser's own banner (a video kept in the repository, with its own background, not a chroma key):
    the whole frame, scaled to «width» of the screen, with rounded corners."""
    from PIL import Image, ImageDraw
    ready = WORK / "banner" / (src.stem + "_plain_ready.mov")
    info_p = ready.with_suffix(".json")
    if ready.exists() and info_p.exists():
        return ready, json.loads(info_p.read_text())
    ready.parent.mkdir(parents=True, exist_ok=True)
    W, H = _probe_wh(src)
    dur = _probe_dur(src)
    out_w = int(OUT_W * float(ad.get("width") or 0.84)) // 2 * 2
    out_h = int(H * out_w / W) // 2 * 2
    rad = int(out_h * 0.12)
    mask = ready.with_name(src.stem + "_mask.png")
    big = Image.new("L", (out_w * 2, out_h * 2), 0)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, out_w * 2 - 1, out_h * 2 - 1), rad * 2, fill=255)
    big.resize((out_w, out_h), Image.LANCZOS).save(mask)
    vf = (f"[0:v]fps=30,scale={out_w}:{out_h}:flags=bicubic,format=rgba[b];[1:v]format=gray[m];"
          f"[b][m]alphamerge,format=yuva444p10le[v]")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-loop", "1", "-i", str(mask), "-filter_complex", vf,
                    "-map", "[v]", "-t", f"{dur:.3f}", "-an", "-c:v", "prores_ks", "-profile:v", "4444", "-q:v", "12",
                    str(ready)], check=True)
    info = {"w": out_w, "h": out_h, "x": (OUT_W - out_w) // 2, "center_y": out_h // 2, "src": str(src.name)}
    info_p.write_text(json.dumps(info))
    log.info("Баннер рекламодателя готов: %s, %dx%d", src.name, out_w, out_h)
    return ready, info


def _prepare_alpha(ad, src):
    """A banner that already has transparency (ggsel: a 1080×1920 canvas, kept in the repository cropped around
    the banner). Kept at «scale» of its original size (ggsel allows at most −15 %), optionally sped up («speed»,
    ggsel allows up to ×1.40 — so the whole animation fits into a short meme). «anchor_y» — the banner's middle
    inside the cropped file, «screen_cy» — where on the 1080×1920 screen that middle goes."""
    scale, speed = float(ad.get("scale") or 1.0), float(ad.get("speed") or 1.0)
    ready = WORK / "banner" / f"{src.stem}_a{int(scale * 100)}_s{int(speed * 100)}_ready.mov"
    info_p = ready.with_suffix(".json")
    if ready.exists() and info_p.exists():
        return ready, _place(ad, json.loads(info_p.read_text()))
    ready.parent.mkdir(parents=True, exist_ok=True)
    W, H = _probe_wh(src)
    out_w, out_h = int(W * scale) // 2 * 2, int(H * scale) // 2 * 2
    dec = ["-c:v", "libvpx-vp9"] if src.suffix == ".webm" else []  # the VP9 decoder keeps the alpha channel
    vf = f"setpts=PTS/{speed},fps=30,scale={out_w}:{out_h}:flags=bicubic,format=yuva444p10le"
    subprocess.run(["ffmpeg", "-v", "error", "-y", *dec, "-i", str(src), "-vf", vf, "-an", "-c:v", "prores_ks",
                    "-profile:v", "4444", "-q:v", "12", str(ready)], check=True)
    info = {"w": out_w, "h": out_h, "x": (OUT_W - out_w) // 2, "center_y": int(float(ad.get("anchor_y") or H / 2) * scale),
            "screen_cy": int(ad.get("screen_cy") or 390), "src": src.name, "loop_s": round(_probe_dur(src) / speed, 2)}
    info_p.write_text(json.dumps(info))
    log.info("Баннер %s готов: %dx%d, ×%.2f (полный цикл %.1f с)", src.name, out_w, out_h, speed, info["loop_s"])
    return ready, _place(ad, info)


def _place(ad, info):
    """Where the banner stands on the screen comes from the config each time (not from the cache):
    «screen_x» — its left edge (a corner, BinoDex), otherwise it is centred; «screen_cy» — its middle."""
    if ad.get("screen_x") is not None:
        info["x"] = int(ad["screen_x"])
    else:
        info["x"] = (OUT_W - info["w"]) // 2
    info["screen_cy"] = int(ad.get("screen_cy") or 390)
    return info


def prepare(cfg):
    """Ready banner with transparency, scaled for a 1080-wide video. Returns (path, info)."""
    ad = cfg.ad_banner or {}
    if ad.get("file"):  # the channel shows an advertiser's banner kept in the repository instead of Playerok's
        src = BASE / ad["file"]
        if ad.get("alpha"):
            return _prepare_alpha(ad, src)
        if ad.get("key") is False:
            return _prepare_plain(ad, src)
        path = str(ad["file"])
    else:
        path = current_path(cfg)
        src = download(cfg, path)
    ready = src.with_name(src.stem + "_ready.mov")
    info_p = src.with_name(src.stem + "_ready.json")
    if ready.exists() and info_p.exists():
        return ready, json.loads(info_p.read_text())
    W, H, bg, (x0, y0, x1, y1) = _analyze(src)
    cw, ch = (x1 - x0), (y1 - y0)
    # same proportions as the original banner canvas on a 1080-wide video — or, when the advertiser asks for it
    # (FunPay: 90–100 % of the screen width), the banner itself stretched to that share of the width
    scale = OUT_W * float(cfg.banner_width) / cw if cfg.banner_width else OUT_W / W
    out_w, out_h = int(cw * scale) // 2 * 2, int(ch * scale) // 2 * 2
    key = "0x%02x%02x%02x" % bg
    vf = (f"crop={cw}:{ch}:{x0}:{y0},fps=30,format=rgb24,colorkey={key}:0.22:0.06,"
          f"scale={out_w}:{out_h}:flags=bicubic,format=yuva444p10le")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", vf, "-an", "-c:v", "prores_ks",
                    "-profile:v", "4444", "-q:v", "12", str(ready)], check=True)
    x = (OUT_W - out_w) // 2 if cfg.banner_width else int(x0 * scale)
    info = {"w": out_w, "h": out_h, "x": x, "center_y": int(((y0 + y1) / 2 - y0) * scale),
            "src": path, "bg": bg}
    info_p.write_text(json.dumps(info))
    log.info("Баннер готов: %dx%d, фон %s", out_w, out_h, key)
    return ready, info
