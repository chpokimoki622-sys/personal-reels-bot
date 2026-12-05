"""Cuts the meme out of a «мем в круге» video from another account: finds the circle (the same place in
every frame) and crops a square around it, so their background, banner and captions are dropped."""
import subprocess

import numpy as np

from .common import log, probe


def _frames(src, dur, n=10, width=360):
    out = []
    for i in range(n):
        t = dur * (0.08 + 0.84 * i / max(1, n - 1))
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", str(src), "-frames:v", "1",
                              "-vf", f"scale={width}:-2,format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
        out.append(raw)
    return out


def find(src):
    """(cx, cy, r) of the meme circle in source pixels, or None when there is no steady circle."""
    import cv2
    dur, w, h, _ = probe(src)
    if not (dur and w and h):
        return None
    sw = 360
    sh = int(round(h * sw / w / 2) * 2)
    found = []
    for raw in _frames(src, dur, width=sw):
        if len(raw) < sw * sh:
            continue
        g = np.frombuffer(raw[:sw * sh], np.uint8).reshape(sh, sw)
        g = cv2.medianBlur(g, 5)
        c = cv2.HoughCircles(g, cv2.HOUGH_GRADIENT, dp=1.2, minDist=sw, param1=90, param2=40,
                             minRadius=int(sw * 0.28), maxRadius=int(sw * 0.52))
        if c is not None:
            found.append(c[0][0])
    if len(found) < 4:
        return None
    a = np.array(found)
    med = np.median(a, axis=0)
    near = a[np.all(np.abs(a - med) < [sw * 0.04, sw * 0.04, sw * 0.04], axis=1)]
    if len(near) < max(4, len(found) * 0.6):
        return None
    cx, cy, r = np.median(near, axis=0) * (w / sw)
    return float(cx), float(cy), float(r)


def cut(src, out):
    """Square video of just the circle (slightly inside its rim). Returns True when a circle was found."""
    c = find(src)
    if not c:
        return False
    cx, cy, r = c
    _, w, h, _ = probe(src)
    r *= 0.97
    side = int(min(2 * r, w, h)) // 2 * 2
    x = int(min(max(0, cx - side / 2), w - side))
    y = int(min(max(0, cy - side / 2), h - side))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", f"crop={side}:{side}:{x}:{y}",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-c:a", "copy", str(out)], check=True)
    log.info("  круг найден: центр %.0f,%.0f, радиус %.0f", cx, cy, r)
    return True
