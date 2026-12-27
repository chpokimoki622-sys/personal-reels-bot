"""9:16 video: blurred background from the meme itself, the meme in the middle (round ones in a circle),
an optional caption, and the Playerok banner looped over the whole video at the top."""
import subprocess

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .common import FONTS, probe

W, H = 1080, 1920
BANNER_CENTER_Y = 390   # below Instagram's top bar, above the meme
TOP = 700               # the meme area starts here (round / wide videos)
BOTTOM = 1590           # Instagram covers the lower part with the caption and buttons
CIRCLE_D = 980          # the meme circle, like in popular «кружок» meme pages
CIRCLE_CY = 1140


def _caption_png(text, path, max_w=960):
    font = ImageFont.truetype(str(FONTS / "Montserrat-ExtraBold.ttf"), 50)
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if font.getlength(t) <= max_w - 60 or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    lines = (lines + [cur])[:3]
    lh = 62
    bw = int(max(font.getlength(l) for l in lines)) + 60
    bh = lh * len(lines) + 34
    img = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, bw - 1, bh - 1), 26, fill=(255, 255, 255, 245))
    for i, l in enumerate(lines):
        d.text((bw / 2, 17 + lh * i + lh / 2), l, font=font, fill=(15, 15, 20, 255), anchor="mm")
    img.save(path)
    return bw, bh


def _shadow_png(d, path):
    pad = 60
    m = Image.new("L", (d + 2 * pad, d + 2 * pad), 0)
    ImageDraw.Draw(m).ellipse((pad, pad + 14, pad + d, pad + d + 14), fill=170)
    m = m.filter(ImageFilter.GaussianBlur(26))
    img = Image.new("RGBA", m.size, (0, 0, 0, 0))
    img.putalpha(m)
    img.save(path)


def _circle_png(d, path):
    big = Image.new("L", (d * 4, d * 4), 0)
    ImageDraw.Draw(big).ellipse((0, 0, d * 4 - 1, d * 4 - 1), fill=255)
    big.resize((d, d), Image.LANCZOS).save(path)


def _ring_png(d, width, color, path):
    """A coloured outline around the meme circle; it covers the circle's edge by 2 px, so that no gap shows."""
    pad = width + 2
    size = d + 2 * pad
    m = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(m).ellipse((8, 8, size * 4 - 9, size * 4 - 9), outline=255, width=(width + 2) * 4)
    img = Image.new("RGBA", (size, size), color)
    img.putalpha(m.resize((size, size), Image.LANCZOS))
    img.save(path)
    return pad


def render(src, out, banner_mov, banner_info, caption="", round_video=None, work=None, background=None, ring=None):
    """Meme in a circle over a slowly moving background picture (Minecraft-style landscapes);
    the Playerok banner loops at the top. Without a background picture, the blurred meme itself is used.
    ring — {width, color}: an outline around the circle (config: ring)."""
    dur, vw, vh, has_audio = probe(src)
    work = work or out.parent
    ar = vw / vh if vh else 1
    inputs = ["-i", str(src), "-stream_loop", "-1", "-i", str(banner_mov)]
    idx = 2
    frames = int(dur * 30) + 30
    if background:
        inputs += ["-loop", "1", "-framerate", "30", "-t", f"{dur + 1:.2f}", "-i", str(background)]
        vf = (f"[{idx}:v]scale={W * 2}:{H * 2},zoompan=z='1+0.10*on/{frames}':x='iw/2-(iw/zoom/2)':"
              f"y='ih/2-(ih/zoom/2)':d=1:s={W}x{H}:fps=30,setsar=1[bg];")
        idx += 1
    else:
        vf = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,"
              f"gblur=sigma=38,eq=brightness=-0.12:saturation=1.15[bg];")
    d = CIRCLE_D
    _circle_png(d, work / "circle.png")
    _shadow_png(d, work / "shadow.png")
    inputs += ["-i", str(work / "circle.png"), "-i", str(work / "shadow.png")]
    mk, sh = idx, idx + 1
    idx += 2
    # square from the meme: wide — the middle, tall — a bit above the middle (faces are usually there)
    if ar >= 1:
        crop = "crop='min(iw,ih)':'min(iw,ih)':'(iw-min(iw,ih))/2':0"
    else:
        crop = "crop=iw:iw:0:'(ih-iw)*0.45'"
    cy = CIRCLE_CY - d // 2
    vf += (f"[0:v]{crop},scale={d}:{d},setsar=1,format=rgba[sq];[{mk}:v]format=gray[mk];[sq][mk]alphamerge[fg];"
           f"[bg][{sh}:v]overlay=(W-w)/2:{cy - 30}[bs];[bs][fg]overlay=(W-w)/2:{cy}:shortest=1[v1];")
    last = "v1"
    if ring:
        pad = _ring_png(d, int(ring["width"]), ring["color"], work / "ring.png")
        inputs += ["-i", str(work / "ring.png")]
        vf += f"[v1][{idx}:v]overlay=(W-w)/2:{cy - pad}[v2];"
        last = "v2"
        idx += 1
    by = banner_info.get("screen_cy", BANNER_CENTER_Y) - banner_info["center_y"]
    vf += (f"[1:v]setpts=PTS-STARTPTS[ban];[{last}][ban]overlay={banner_info['x']}:{by}:shortest=1,"
           f"fps=30,format=yuv420p[v]")
    if has_audio:
        af = "[0:a]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]"
    else:
        inputs += ["-f", "lavfi", "-t", f"{dur:.2f}", "-i", "anullsrc=r=48000:cl=stereo"]
        af = f"[{idx}:a]anull[a]"
    cmd = ["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", vf + ";" + af, "-map", "[v]", "-map", "[a]",
           "-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-maxrate", "9M", "-bufsize", "18M", "-profile:v", "high",
           "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True)
    return out, "circle"


def _round_mask(w, h, r, path):
    big = Image.new("L", (w * 2, h * 2), 0)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, w * 2 - 1, h * 2 - 1), r * 2, fill=255)
    big.resize((w, h), Image.LANCZOS).save(path)


def _rect_shadow(w, h, r, path):
    pad = 60
    m = Image.new("L", (w + 2 * pad, h + 2 * pad), 0)
    ImageDraw.Draw(m).rounded_rectangle((pad, pad + 14, pad + w, pad + h + 14), r, fill=170)
    m = m.filter(ImageFilter.GaussianBlur(26))
    img = Image.new("RGBA", m.size, (0, 0, 0, 0))
    img.putalpha(m)
    img.save(path)


BOX_W, BOX_H, BOX_CX, BOX_TOP = 880, 1040, 520, 660  # meme frame below the banner, clear of the Shorts buttons


def _content_box(src, dur):
    """The meme without the black bars around it (most memes are 9:16 with the picture in the middle)."""
    import collections
    import re
    r = subprocess.run(["ffmpeg", "-v", "info", "-i", str(src), "-t", f"{min(dur, 20):.1f}", "-vf",
                        "fps=2,cropdetect=limit=24:round=2:reset=1", "-an", "-f", "null", "-"],
                       capture_output=True, text=True)
    crops = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", r.stderr)
    if not crops:
        return None
    w, h, x, y = map(int, collections.Counter(crops).most_common(1)[0][0])
    return (w, h, x, y) if w > 100 and h > 100 else None


def _segment(src, out, background, work, n):
    """One meme as it is (with its own caption), in a rounded frame over a slowly moving background, no banner."""
    dur, vw, vh, has_audio = probe(src)
    box = _content_box(src, dur)
    crop = ""
    if box and (box[0] < vw - 8 or box[1] < vh - 8):
        crop = f"crop={box[0]}:{box[1]}:{box[2]}:{box[3]},"
        vw, vh = box[0], box[1]
    k = min(BOX_W / vw, BOX_H / vh)
    w, h = int(vw * k) // 2 * 2, int(vh * k) // 2 * 2
    x, y = BOX_CX - w // 2, BOX_TOP + (BOX_H - h) // 2
    mask, shadow = work / f"mask{n}.png", work / f"shadow{n}.png"
    _round_mask(w, h, 36, mask)
    _rect_shadow(w, h, 36, shadow)
    frames = int(dur * 30) + 30
    inputs = ["-i", str(src), "-loop", "1", "-framerate", "30", "-t", f"{dur + 1:.2f}", "-i", str(background),
              "-i", str(mask), "-i", str(shadow)]
    vf = (f"[1:v]scale={W * 2}:{H * 2},zoompan=z='1+0.08*on/{frames}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
          f"d=1:s={W}x{H}:fps=30,setsar=1[bg];"
          f"[0:v]{crop}scale={w}:{h},setsar=1,fps=30,format=rgba[m];[2:v]format=gray[mk];[m][mk]alphamerge[fg];"
          f"[bg][3:v]overlay={x - 60}:{y - 60}[bs];[bs][fg]overlay={x}:{y}:shortest=1,format=yuv420p[v]")
    if has_audio:
        af = "[0:a]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,aformat=channel_layouts=stereo[a]"
    else:
        inputs += ["-f", "lavfi", "-t", f"{dur:.2f}", "-i", "anullsrc=r=48000:cl=stereo"]
        af = "[4:a]anull[a]"
    subprocess.run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", vf + ";" + af, "-map", "[v]", "-map", "[a]",
                    "-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-r", "30",
                    "-c:a", "aac", "-b:a", "160k", "-ar", "48000", str(out)], check=True)
    return dur


def render_compilation(srcs, out, banner_mov, banner_info, backgrounds, work):
    """Several memes one after another (a «подборка»), the advertiser's banner looping over all of them."""
    segs = []
    for n, (src, bg) in enumerate(zip(srcs, backgrounds)):
        seg = work / f"seg{n}.mp4"
        _segment(src, seg, bg, work, n)
        segs.append(seg)
    lst = work / "segs.txt"
    lst.write_text("".join(f"file '{s}'\n" for s in segs))
    by = banner_info.get("screen_cy", BANNER_CENTER_Y) - banner_info["center_y"]
    vf = (f"[1:v]setpts=PTS-STARTPTS[ban];[0:v][ban]overlay={banner_info['x']}:{by}:shortest=1,fps=30,format=yuv420p[v]")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-stream_loop", "-1", "-i", str(banner_mov), "-filter_complex", vf, "-map", "[v]", "-map", "0:a",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-maxrate", "9M", "-bufsize", "18M", "-profile:v", "high",
                    "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(out)], check=True)
    return out
