"""Playerok banner: download the current one from their public Yandex Disk folder, cut out the coloured
background (chroma key) and keep a ready-to-overlay copy with transparency."""
import datetime as dt
import json
import subprocess
import urllib.parse

import numpy as np

from .common import WORK, get, log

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


def prepare(cfg):
    """Ready banner with transparency, scaled for a 1080-wide video. Returns (path, info)."""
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
