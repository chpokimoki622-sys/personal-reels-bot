"""Cuts the meme out of a «мем в круге» video from another account.

The meme is the part of the frame that moves; their background picture and the ring around the meme stand still.
So the cutter looks at ~24 frames spread over the whole video, marks the pixels that change, and takes the
round (or rounded-square) moving patch in the middle — not the banner on top, which moves too but is wide and flat.
Then it crops a square that lies wholly inside that patch, so none of their background gets into our circle.
The old circle search (Hough) stays as a fallback for videos where nothing clear stands out."""
import subprocess

import numpy as np

from .common import log, probe

SW = 480          # analysis width
MOVE = 4.0        # a pixel «moves» when its brightness wobbles more than this over the video (std, 0..255)
INSET = 0.965     # keep a little inside the edge of the moving patch (blurred border, their ring)


def _frames(src, dur, w, h, n=24, width=SW):
    """n grey frames spread over the whole video, in one ffmpeg pass."""
    sh = int(round(h * width / w / 2) * 2)
    fps = n / max(dur, 0.5)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-vf",
                          f"fps={fps:.5f},scale={width}:{sh},format=gray", "-frames:v", str(n),
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    k = len(raw) // (width * sh)
    return np.frombuffer(raw[:k * width * sh], np.uint8).reshape(k, sh, width)


def _fit_circle(xs, ys):
    """Circle through the edge points that most of them agree on; a flickering ring, a still corner of the meme
    or the banner touching the circle only spoil a few rays and are left out."""
    rng = np.random.default_rng(0)
    n = len(xs)
    best, best_in = None, 0
    for _ in range(300):
        i = rng.choice(n, 3, replace=False)
        (x1, y1), (x2, y2), (x3, y3) = zip(xs[i], ys[i])
        dd = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
        if abs(dd) < 1e-6:
            continue
        ux = ((x1 ** 2 + y1 ** 2) * (y2 - y3) + (x2 ** 2 + y2 ** 2) * (y3 - y1) + (x3 ** 2 + y3 ** 2) * (y1 - y2)) / dd
        uy = ((x1 ** 2 + y1 ** 2) * (x3 - x2) + (x2 ** 2 + y2 ** 2) * (x1 - x3) + (x3 ** 2 + y3 ** 2) * (x2 - x1)) / dd
        r = np.hypot(x1 - ux, y1 - uy)
        inl = np.sum(np.abs(np.hypot(xs - ux, ys - uy) - r) < max(2.0, 0.02 * r))
        if inl > best_in:
            best, best_in = (ux, uy, r), inl
    if best is None or best_in < n * 0.5:
        return None
    ux, uy, r = best
    keep = np.abs(np.hypot(xs - ux, ys - uy) - r) < max(2.0, 0.02 * r)
    x, y = xs[keep], ys[keep]
    A = np.c_[2 * x, 2 * y, np.ones(len(x))]
    (cx, cy, c), *_ = np.linalg.lstsq(A, x * x + y * y, rcond=None)
    return cx, cy, float(np.median(np.hypot(x - cx, y - cy)))


def _fill_holes(m):
    """Still spots inside the meme (a sign, a dark corner of the room) belong to it too."""
    import cv2
    h, w = m.shape
    flood = m.copy() * 255
    pad = np.zeros((h + 2, w + 2), np.uint8)
    cv2.floodFill(flood, pad, (0, 0), 128)
    return ((flood != 128)).astype(np.uint8)


def _edges(sm, cx0, cy0, r0, calm):
    """Along 360 rays from the middle: where the movement dies down and stays down (their ring and background)."""
    import cv2
    sh, sw = sm.shape
    step = 0.5
    rs = np.arange(0.6 * r0, 1.5 * r0, step)
    run = int(8 / step)                               # 8 analysis pixels of calm in a row
    ang = np.linspace(0, 2 * np.pi, 360, endpoint=False)
    px = np.clip(cx0 + np.outer(np.cos(ang), rs), 0, sw - 1).astype(np.float32)
    py = np.clip(cy0 + np.outer(np.sin(ang), rs), 0, sh - 1).astype(np.float32)
    v = cv2.remap(sm, px, py, cv2.INTER_LINEAR) < calm
    c = np.cumsum(np.c_[np.zeros(len(ang)), v], axis=1)
    win = (c[:, run:] - c[:, :-run]) == run           # a calm stretch starts here
    d = np.full(len(ang), np.nan)
    has = win.any(axis=1)
    d[has] = rs[np.argmax(win[has], axis=1)]
    return ang, d


def _still_outside(std, kind, cx, cy, half):
    """A real meme edge: just outside it everything stands still, inside it nearly everything moves."""
    sh, sw = std.shape
    yy, xx = np.ogrid[:sh, :sw]
    if kind == "circle":
        rr = np.hypot(xx - cx, yy - cy)
    else:
        rr = np.maximum(np.abs(xx - cx), np.abs(yy - cy))
    inside = std[rr < half * 0.9]
    out = std[(rr > half * 1.03) & (rr < half * 1.10)]
    if len(out) < 50 or len(inside) < 50:
        return False
    return np.percentile(out, 75) < 2.5 * MOVE and np.mean(inside > MOVE) > 0.8


def _shape(ang, d, cx0, cy0):
    ok = ~np.isnan(d)
    if ok.sum() < 200:
        return None
    deg = np.degrees(ang)
    off_axis = np.abs(((deg + 45) % 90) - 45)                  # 0 on the axes, 45 on the diagonals
    A = np.nanmedian(np.where(off_axis < 15, d, np.nan))
    D = np.nanmedian(np.where(off_axis > 30, d, np.nan))
    if D > A * 1.12:
        # a (rounded) square: the distance to its side is half / max(|cos|, |sin|) near the four axes
        k = np.maximum(np.abs(np.cos(ang)), np.abs(np.sin(ang)))
        halves = []
        for c in (0, 90, 180, 270):
            sel = ok & (np.abs(((deg - c + 180) % 360) - 180) < 20)
            if sel.sum() < 20:
                return None
            halves.append(float(np.median(d[sel] * k[sel])))
        if max(halves) > min(halves) * 1.12:
            return None
        return "square", float(cx0), float(cy0), min(halves)
    xs, ys = cx0 + d[ok] * np.cos(ang[ok]), cy0 + d[ok] * np.sin(ang[ok])
    fit = _fit_circle(xs, ys)
    return None if fit is None else ("circle", *fit)


def _moving_patch(std):
    """(kind, cx, cy, half) in analysis pixels: kind «circle» → radius, «square» → half of the inner square side.
    None when there is no clear round or square moving patch."""
    import cv2
    sh, sw = std.shape
    mask = cv2.morphologyEx((std > MOVE).astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    mask[0, :] = mask[-1, :] = 0
    mask[:, 0] = mask[:, -1] = 0
    # the meme is the fattest moving patch: its middle is the point farthest from anything still
    dist = cv2.distanceTransform(_fill_holes(mask), cv2.DIST_L2, 5)
    _, r0, _, (cx0, cy0) = cv2.minMaxLoc(dist)
    if r0 < sw * 0.2:
        return None
    sm = cv2.GaussianBlur(std, (5, 5), 0)
    yy, xx = np.ogrid[:sh, :sw]
    level = float(np.median(std[np.hypot(xx - cx0, yy - cy0) < 0.7 * r0]))
    # the meme moves a lot (std 20-70); their ring may flicker (7-17: a see-through ring shows the meme dimly);
    # their background stands still (~1). Calm is first «well below the meme itself», then «below a flicker»,
    # then «still» — the later ones may land on the outer side of a ring, so they keep further in.
    for calm, extra in ((min(30.0, max(2.5 * MOVE, 0.45 * level)), 1.0), (2.5 * MOVE, 0.97), (MOVE, 0.95)):
        got = _shape(*_edges(sm, cx0, cy0, r0, calm), cx0, cy0)
        if got is None:
            continue
        kind, cx, cy, half = got
        if not (0.8 * r0 < half < 1.2 * r0):
            continue
        if _still_outside(std, kind, cx, cy, half):
            return _away_from_banner(sm, kind, cx, cy, half * extra)
    return None


def _away_from_banner(sm, kind, cx, cy, half, depth=0.15):
    """Their banner sometimes bounces over the edge of the meme (a sticker dipping into the circle from above).
    Where something keeps moving right outside the edge, move our cut away from it and make it a bit smaller."""
    sh, sw = sm.shape
    ang = np.radians(np.arange(0, 360, 5))
    hot = []
    for a in ang:
        k = 1.0 if kind == "circle" else 1.0 / max(abs(np.cos(a)), abs(np.sin(a)))
        f = np.arange(1.04, 1.15, 0.01) * k
        xs = np.clip((cx + half * f * np.cos(a)).astype(int), 0, sw - 1)
        ys = np.clip((cy + half * f * np.sin(a)).astype(int), 0, sh - 1)
        if np.median(sm[ys, xs]) > 2.5 * MOVE:
            hot.append(a)
    if len(hot) < 3:
        return kind, cx, cy, half
    ux, uy = np.mean(np.cos(hot)), np.mean(np.sin(hot))
    n = np.hypot(ux, uy)
    if n < 0.5:                                        # moving things all around — just keep further in
        return kind, cx, cy, half * (1 - depth)
    shift = half * depth / 2
    return kind, cx - ux / n * shift, cy - uy / n * shift, half * (1 - depth / 2)


def _hough(F):
    import cv2
    found = []
    sh, sw = F.shape[1:]
    for g in F[:: max(1, len(F) // 10)]:
        g = cv2.medianBlur(g, 5)
        c = cv2.HoughCircles(g, cv2.HOUGH_GRADIENT, dp=1.2, minDist=sw, param1=90, param2=40,
                             minRadius=int(sw * 0.28), maxRadius=int(sw * 0.52))
        if c is not None:
            found.append(c[0][0])
    if len(found) < 4:
        return None
    a = np.array(found)
    med = np.median(a, axis=0)
    near = a[np.all(np.abs(a - med) < sw * 0.04, axis=1)]
    if len(near) < max(4, len(found) * 0.6):
        return None
    cx, cy, r = np.median(near, axis=0)
    return "circle", cx, cy, r * 0.97


def _steady_ring(F, cx, cy, r):
    """For videos with an animated background, where movement tells nothing: the border between their background and
    the round meme is a brightness step that stays on the same circle in every frame, while both sides change.
    Average the step over the video, look for it along 120 rays around the circle found by Hough and refit.
    None unless the step is clear on most rays all around."""
    import cv2
    r = r / 0.97                                       # _hough already keeps 3 % inside
    sh, sw = F.shape[1:]
    lit = F[F.reshape(len(F), -1).mean(1) > 20]        # black tail frames say nothing about the edge
    if len(lit) < max(8, len(F) * 0.8):
        return None                                    # a long black tail would end up in our Reel too
    ang = np.radians(np.arange(0, 360, 3))
    rad = np.arange(r * 0.88, r * 1.10, 1.0)
    xs = (cx + np.outer(np.cos(ang), rad)).astype(np.float32)
    ys = (cy + np.outer(np.sin(ang), rad)).astype(np.float32)
    inside = (xs > 2) & (xs < sw - 3) & (ys > 2) & (ys < sh - 3)
    step = np.zeros((len(ang), len(rad)), np.float32)
    for g in lit:
        p = cv2.remap(cv2.GaussianBlur(g, (3, 3), 0), xs, ys, cv2.INTER_LINEAR).astype(np.float32)
        step[:, 2:-2] += np.abs(p[:, 4:] - p[:, :-4])
    step /= len(lit)
    step[~inside] = 0
    best = step.argmax(1)
    usual = np.array([np.median(row[row > 0]) if (row > 0).sum() > 10 else np.inf for row in step])
    clear = step.max(1) > 1.6 * usual
    if clear.sum() < len(ang) * 0.6:
        return None
    R = float(np.median(rad[best[clear]]))
    good = clear & (np.abs(rad[best] - R) < max(4.0, R * 0.025))
    quarters = [good[i:i + 30].mean() for i in (0, 30, 60, 90)]
    if good.sum() < len(ang) * 0.6 or min(quarters) < 0.35:
        return None
    x, y = cx + rad[best[good]] * np.cos(ang[good]), cy + rad[best[good]] * np.sin(ang[good])
    A = np.c_[2 * x, 2 * y, np.ones(len(x))]
    a, b, c = np.linalg.lstsq(A, x * x + y * y, rcond=None)[0]
    R = float(np.sqrt(max(c + a * a + b * b, 0)))
    if np.hypot(a - cx, b - cy) > sw * 0.03 or abs(R - r) > r * 0.06:
        return None
    return "circle", float(a), float(b), R * 0.97


def find(src):
    """(kind, cx, cy, half, how) in source pixels, or None when the meme can't be found."""
    dur, w, h, _ = probe(src)
    if not (dur and w and h):
        return None
    F = _frames(src, dur, w, h)
    if len(F) < 8:
        return None
    k = w / F.shape[2]
    std = F.astype(np.float32).std(0)
    got, how = _moving_patch(std), "движение"
    if got is None:
        got, how = _hough(F), "окружность"
        if got is not None and not _still_outside(std, *got):
            # their background moves too (boriscinov, matvey_goshov): the circle counts only when its edge
            # stands in the same place through the whole video, otherwise their background would get in
            got, how = _steady_ring(F, *got[1:]), "край круга"
    if got is None:
        return None
    kind, cx, cy, half = got
    return kind, cx * k, cy * k, half * k, how


def cut(src, out, trim_top=0.0):
    """Square video of just the meme (slightly inside its edge). Returns True when the meme was found.
    trim_top — for sources whose banner animates inside their circle from above (playr.ok): keep this share
    of the radius away from the top."""
    f = find(src)
    if not f:
        return False
    kind, cx, cy, half, how = f
    _, w, h, _ = probe(src)
    if trim_top:
        cy += half * trim_top / 2
        half *= 1 - trim_top / 2
    half *= INSET
    half = min(half, cx, w - cx, cy, h - cy)          # never slide the square off-centre at the frame edge
    side = int(2 * half) // 2 * 2
    if side < min(w, h) * 0.3:
        return False
    x, y = int(round(cx - side / 2)), int(round(cy - side / 2))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", f"crop={side}:{side}:{x}:{y}",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-c:a", "copy", str(out)], check=True)
    log.info("  мем найден (%s, %s): центр %.0f,%.0f, сторона %d", "квадрат" if kind == "square" else "круг",
             how, cx, cy, side)
    return True
