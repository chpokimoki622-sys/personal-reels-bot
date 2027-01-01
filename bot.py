"""Meme bot: popular Russian meme videos → AI check → 9:16 with the Playerok banner → Instagram Reels.

  python bot.py make 2   — make 2 videos (no posting), they land in out/
  python bot.py run      — make posts_per_run videos and publish them to Instagram (if a token is set)
"""
import json
import logging
import os
import random
import re
import sys
import time
import traceback

from memebot import banner, circle, clips, insta, judge, render, sources, youtube
from memebot.common import BASE, OUT, WORK, State, get, load_config, log, loudness, probe, tg

HASHTAGS = "#мемы #приколы #юмор #смешноевидео #мем #рилс #смешно"


SHARED = []         # states of our channels that live in another repository (old meme bots <-> Bomba)
SHARED_FAILED = []


def load_shared(cfg):
    """Fetches, once per run, what our channels in the other repository already took. The public repository is
    read without a key; the private one needs a read-only key (its name is in token_env)."""
    for src in cfg.shared_states or []:
        tok = os.environ.get(src.get("token_env") or "") or ""
        for name in src.get("files") or ["state.json"]:
            if tok:
                url = f"https://api.github.com/repos/{src['repo']}/contents/{name}?ref=main"
                hdr = {"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github.raw"}
            else:
                url = f"https://raw.githubusercontent.com/{src['repo']}/main/{name}"
                hdr = {}
            try:
                d = json.loads(get(url, timeout=30, headers=hdr))
                SHARED.append(d if isinstance(d, dict) else {"frames": d})  # frames_extra.json is a bare list
            except Exception as e:
                log.warning("Не прочитал %s/%s: %s", src["repo"], name, e)
                SHARED_FAILED.append(f"{src['repo']}/{name}")
    if cfg.shared_states:
        log.info("Сверка с каналами другого репозитория: прочитано %d, не прочитано %d", len(SHARED), len(SHARED_FAILED))


def seed_ig_cache(state):
    """Source listings the other bot already fetched are taken from its state instead of asking Meta again
    (Meta allows the app ~200 calls an hour for all our bots together)."""
    own = state.data.setdefault("ig_cache", {})
    n = 0
    for d in SHARED:
        for u, c in (d.get("ig_cache") or {}).items():
            if (isinstance(c, dict) and c.get("t", 0) > (own.get(u) or {}).get("t", 0)
                    and time.time() - c.get("t", 0) < 12 * 3600):  # only listings that are still fresh
                own[u] = c
                n += 1
    if n:
        log.info("Взял у соседнего бота свежие списки роликов: %d источников", n)


def other_short(state):
    """Memes our other channels skipped as shorter than their minimum, and the real length of those we measured."""
    out, secs = set(), {}
    for f in BASE.glob("state*.json"):
        if f.resolve() != state.path.resolve():
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                out |= set(d.get("short", []))
                secs.update(d.get("short_s", {}))
            except Exception:
                pass
    return out, secs


def known_short(c, cfg, listed, secs):
    """Is this meme known to be shorter than THIS channel needs? The bar differs between banners (2koda 20 s, Disco 15 s,
    Playerok 13.5 s), so a meme once too short for one of them must stay available for the others.
    Real length if we measured it, otherwise the whole seconds Instagram puts into the download link."""
    if c["post"] not in listed:
        return False
    if c["post"] in secs:
        return secs[c["post"]] < cfg.min_seconds
    d = sources.link_seconds(c.get("video"))
    return d is None or d + 1 <= cfg.min_seconds


def taken_elsewhere(state):
    """Memes and fingerprints already used by our other channels — one meme never goes to two of our pages."""
    used, hashes, frames = set(), [], []
    datas = []
    for f in BASE.glob("state*.json"):
        if f.resolve() == state.path.resolve():
            continue
        try:
            datas.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception:
            continue
    for d in datas + SHARED:
        used |= set(d.get("used", []))
        used |= set(d.get("rejected", []))  # no sound, no circle, too long, unfunny… — same verdict for every channel
        hashes += d.get("hashes", [])
        frames += d.get("frames", [])
    try:  # fingerprints of memes posted before the multi-frame check existed (tools/backfill_frames.py)
        frames += json.loads((BASE / "frames_extra.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    return used, hashes, frames


def make_compilation(cfg, state, want, cache_state=None):
    """For channels that need longer videos (FunPay: from 24 s): 2–3 short memes in a row = one video.
    Memes are taken as they are (their own caption on top), not cut into a circle."""
    ban, info = banner.prepare(cfg)
    log.info("Ищу мемы для подборки…")
    cands = sources.candidates(cfg, cache_state or state)
    other_used, other_hashes, other_frames = taken_elsewhere(state)
    done = set(state.data["used"]) | set(state.data["rejected"]) | other_used
    target, most = float(cfg.compile_to), int(cfg.compile_max or 3)
    made, pieces, tries = [], [], 0
    for c in cands:
        if len(made) >= want or tries >= want * 20:
            break
        if c["post"] in done:
            continue
        tries += 1
        key = c["post"].replace("/", "_")
        work = WORK / key
        work.mkdir(parents=True, exist_ok=True)
        src = work / "src.mp4"
        try:
            src.write_bytes(get(c["video"], timeout=180))
        except Exception as e:
            log.warning("  %s: не скачалось (%s)", c["post"], e)
            continue
        dur, w, h, has_audio = probe(src)
        if not has_audio or loudness(src) < -50:
            log.info("  %s: без звука — пропускаю", c["post"])
            state.data["rejected"].append(c["post"])
            continue
        if not (4 <= dur <= cfg.max_seconds):
            log.info("  %s: %.0f с — не подходит по длине", c["post"], dur)
            state.data["rejected"].append(c["post"])
            continue
        fp = sources.fingerprint(src, min(1.0, dur / 2))
        if any(sources.close(fp, h2) for h2 in state.data["hashes"] + other_hashes + [p["fp"] for p in pieces]):
            log.info("  %s: этот мем уже был", c["post"])
            state.data["rejected"].append(c["post"])
            continue
        verdict = judge.check(cfg, src, dur, c["text"])
        log.info("  %s (%d просм.): %s, про игры: %s — %s", c["post"], c["views"], "OK" if verdict.get("ok") else "НЕТ",
                 "да" if verdict.get("games") else "нет", verdict.get("reason"))
        if not verdict.get("ok") or (cfg.require_games and not verdict.get("games")):
            if "ИИ не ответил" not in str(verdict.get("reason")):
                state.data["rejected"].append(c["post"])
            continue
        pieces.append({"post": c["post"], "src": src, "dur": dur, "fp": fp, "caption": verdict.get("caption") or "",
                       "views": c["views"], "work": work})
        if sum(p["dur"] for p in pieces) < target and len(pieces) < most:
            continue
        if sum(p["dur"] for p in pieces) < target:  # three memes and still too short — drop the shortest, keep looking
            pieces.sort(key=lambda p: -p["dur"])
            pieces.pop()
            continue
        out = OUT / f"{pieces[0]['post'].replace('/', '_')}_mix.mp4"
        OUT.mkdir(exist_ok=True)
        bgs = sorted((BASE / (cfg.backgrounds or "backgrounds")).glob("*.jpg"))
        render.render_compilation([p["src"] for p in pieces], out.resolve(), ban, info,
                                  [random.choice(bgs) for _ in pieces], pieces[0]["work"].resolve())
        meta = {"post": pieces[0]["post"], "posts": [p["post"] for p in pieces], "views": pieces[0]["views"],
                "caption": next((p["caption"] for p in pieces if p["caption"]), ""),
                "seconds": round(sum(p["dur"] for p in pieces), 1)}
        (OUT / f"{out.stem}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        for p in pieces:
            state.data["used"].append(p["post"])
            state.data["hashes"].append(p["fp"])
        state.save()
        made.append((out, meta))
        log.info("Готово: %s (%d мема, %.0f с)", out.name, len(pieces), meta["seconds"])
        pieces = []
    if not made and pieces:
        log.info("Набралось только %d мема (%.0f с) — подожду новых", len(pieces), sum(p["dur"] for p in pieces))
    state.data["rejected"] = state.data["rejected"][-3000:]
    state.save()
    return made


def make_clips(cfg, state, want):
    """Streamer clips from Twitch (FunPay «Нарезки игровых стримеров»): banner, webcam, game, subtitles."""
    ban, info = banner.prepare(cfg)
    log.info("Ищу клипы стримеров…")
    cands = clips.candidates(cfg, state)
    state.save()
    other_used, _, _ = taken_elsewhere(state)
    done = set(state.data["used"]) | set(state.data["rejected"]) | other_used
    made, tries = [], 0
    for c in cands:
        if len(made) >= want or tries >= want * 8:
            break
        if c["post"] in done:
            continue
        tries += 1
        game, creator = clips.game_of(c["url"])
        if not clips.is_game(game):
            log.info("  %s: категория «%s» — не игра", c["post"], game)
            state.data["rejected"].append(c["post"])
            continue
        key = c["post"].replace("/", "_")
        work = WORK / key
        work.mkdir(parents=True, exist_ok=True)
        src = work / "src.mp4"
        if not clips.download(c["url"], src):
            log.warning("  %s: не скачался", c["post"])
            continue
        dur, w, h, has_audio = probe(src)
        if not has_audio or dur < float(cfg.min_seconds or 24):
            log.info("  %s: %.0f с, звук: %s — не подходит", c["post"], dur, has_audio)
            state.data["rejected"].append(c["post"])
            continue
        words = clips.transcribe(src)
        text = " ".join(x[2] for x in words)
        verdict = judge.clip_check(cfg, src, dur, creator or c["channel"], game, c["title"], text)
        log.info("  %s (%d просм., %s, %.0f с): %s — %s | %s", c["post"], c["views"], game, dur,
                 "OK" if verdict.get("ok") else "НЕТ", verdict.get("reason"), verdict.get("title"))
        if not verdict.get("ok") or not verdict.get("title"):
            if "ИИ не ответил" not in str(verdict.get("reason")):
                state.data["rejected"].append(c["post"])
            continue
        out = OUT / f"{key}.mp4"
        OUT.mkdir(exist_ok=True)
        layout = clips.render(src, out.resolve(), ban, info, work.resolve(), words)
        meta = {"post": c["post"], "views": c["views"], "caption": verdict["title"], "seconds": round(dur, 1),
                "game": game, "layout": layout,
                "credit": f"Стример: https://twitch.tv/{c['channel']}\nИгра: {game}"}
        (OUT / f"{key}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        state.data["used"].append(c["post"])
        state.save()
        made.append((out, meta))
        log.info("Готово: %s (%s)", out.name, layout)
    state.data["rejected"] = state.data["rejected"][-3000:]
    state.save()
    return made


def posted_by_us(state):
    """{Reel code: source meme} of everything our other channels have published."""
    out = {}
    for f in BASE.glob("state*.json"):
        if f.resolve() == state.path.resolve():
            continue
        try:
            for p in json.loads(f.read_text(encoding="utf-8")).get("posted", []):
                if str(p.get("post", "")).startswith("ig/"):
                    for key in (sources._reel_code(p.get("link")), str(p.get("media_id") or "")):
                        if key:
                            out[key] = p["post"]
        except Exception:
            continue
    return out


def make(cfg, state, want, cache_state=None):
    """Finds and renders `want` memes. Returns [(file, meta)]."""
    if cfg.source == "twitch":
        return make_clips(cfg, state, want)
    if cfg.compile_to:
        return make_compilation(cfg, state, want, cache_state)
    if cfg.repost_own:  # first what took off on our own channels, then (then_sources) new memes from the common sources
        made = make_memes(cfg, state, want, cache_state, own=True)
        if made or not cfg.repost_own.get("then_sources"):
            return made
        log.info("Хиты наших каналов кончились — беру новый мем из обычных источников")
    return make_memes(cfg, state, want, cache_state)


def shorter_than(c, limit, secs):
    """Is the meme certainly shorter than limit? By the length we measured, else by the seconds in the download link."""
    d = sources.link_seconds(c.get("video"))
    return secs[c["post"]] < limit if c["post"] in secs else d is not None and d + 1 <= limit


def make_memes(cfg, state, want, cache_state=None, own=False):
    ban, info = banner.prepare(cfg)
    log.info("Ищу мемы…")
    if own:  # this channel repeats the hits of our other channels: only its own past Reels count as «already was»
        cands = sources.own_hits(cfg, cache_state or state, posted_by_us(state))
        other_used, other_hashes, other_frames = set(), [], []
        rejected = state.data.setdefault("rejected_own", [])
    else:
        cands = sources.candidates(cfg, cache_state or state)
        other_used, other_hashes, other_frames = taken_elsewhere(state)
        rejected = state.data["rejected"]
        # short_first: among equally big hits, first the memes too short for every other channel's banner
        if cfg.short_first:
            known_secs = {**other_short(state)[1], **state.data.get("short_s", {})}
            cands.sort(key=lambda c: (c.get("tier", 0), not shorter_than(c, float(cfg.short_first), known_secs)
                                      or shorter_than(c, float(cfg.min_seconds or 0), known_secs)))
    short = state.data.setdefault("short", [])  # shorter than THIS channel's min_seconds: still fine for the others
    # the «too short» list only matters while this channel is long-only (2koda); otherwise those memes are fine again
    done = set(state.data["used"]) | set(rejected) | other_used
    secs = state.data.setdefault("short_s", {})
    if cfg.min_seconds >= 12:  # a channel already found these too short — no need to download them again
        listed, all_secs = other_short(state)
        listed, all_secs = listed | set(short), {**all_secs, **secs}
        back = [c["post"] for c in cands if c["post"] in listed and c["post"] not in done
                and not known_short(c, cfg, listed, all_secs)]
        if back:
            log.info("Из списка «коротких» этому каналу по длине подходят: %d", len(back))
        done |= {c["post"] for c in cands if known_short(c, cfg, listed, all_secs)}
    made, tries, loads = [], 0, 0
    for c in cands:
        if len(made) >= want or tries >= want * 12 or loads >= want * 40:
            break
        if c["post"] in done:
            continue
        tries += 1
        loads += 1
        key = c["post"].replace("/", "_")
        work = WORK / key
        work.mkdir(parents=True, exist_ok=True)
        src = work / "src.mp4"
        try:
            src.write_bytes(get(c["video"], timeout=180))
        except Exception as e:
            log.warning("  %s: не скачалось (%s)", c["post"], e)
            continue
        sdur0 = probe(src)[0] or 0
        if 0 < sdur0 < cfg.min_seconds and cfg.min_seconds > 12:
            # a channel with a higher bar (2koda: from 20 s) — skip it only for itself, the meme stays for the others
            log.info("  %s: %.0f с — коротковат для этого канала", c["post"], sdur0)
            if c["post"] not in short:
                short.append(c["post"])
            secs[c["post"]] = round(sdur0, 2)
            tries -= 1  # cheap skip (no AI, no cut) — does not use up the attempts
            continue
        if c.get("cut") and c.get("check_banner"):
            sdur = probe(src)[0] or 0
            pk = judge.playerok_banner(cfg, src, sdur) if sdur else None
            if pk is not False:  # Playerok banner (or the AI could not tell) — that author is a Playerok participant
                log.info("  %s: в исходнике баннер Playerok — не берём", c["post"])
                rejected.append(c["post"])
                continue
        if c.get("cut"):  # their circle without their background, banner and captions
            cut = work / "cut.mp4"
            try:
                found = circle.cut(src, cut, c.get("trim_top") or 0.0)
            except Exception as e:
                log.warning("  %s: не получилось вырезать круг (%s)", c["post"], e)
                found = False
            if not found:
                log.info("  %s: круг не найден — пропускаю", c["post"])
                rejected.append(c["post"])
                continue
            src = cut
        dur, w, h, has_audio = probe(src)
        if not has_audio or loudness(src) < -50:  # Instagram gives some Reels without their music — skip those
            log.info("  %s: без звука — пропускаю", c["post"])
            rejected.append(c["post"])
            continue
        if not (cfg.min_seconds <= dur <= cfg.max_seconds):
            log.info("  %s: %.0f с — не подходит по длине", c["post"], dur)
            rejected.append(c["post"])
            continue
        fp = sources.fingerprint(src, min(1.0, dur / 2))
        # the same meme re-uploaded by another account (trimmed, framed differently): by picture and by sound
        seen = state.data.get("frames", []) + other_frames
        dense = sources.frame_hashes(src, 0.25, 240)
        sound = sources.audio_prints(src)
        if any(sources.close(fp, h2) for h2 in state.data["hashes"] + other_hashes) or \
                any(sources.same_meme(dense, x.get("h")) for x in seen) or \
                sources.audio_match(sound, [x.get("a") for x in seen]):
            log.info("  %s: этот мем уже был", c["post"])
            rejected.append(c["post"])
            continue
        verdict = judge.check(cfg, src, dur, c["text"])
        log.info("  %s (%d просм., ×%.1f): %s, смешно %s/10 — %s", c["post"], c["views"], c["score"],
                 "OK" if verdict.get("ok") else "НЕТ", verdict.get("funny"), verdict.get("reason"))
        if not verdict.get("ok") or float(verdict.get("funny") or 0) < float(cfg.min_funny if cfg.min_funny is not None else 5):
            if "ИИ не ответил" not in str(verdict.get("reason")):
                rejected.append(c["post"])
            continue
        if cfg.require_games and not verdict.get("games"):  # FunPay pays only for videos about games
            log.info("  %s: не про игры — не для этого канала", c["post"])
            rejected.append(c["post"])
            continue
        out = OUT / f"{key}.mp4"
        OUT.mkdir(exist_ok=True)
        bgs = sorted((BASE / (cfg.backgrounds or "backgrounds")).glob("*.jpg"))
        bg = random.choice(bgs) if bgs else None
        render.render(src, out.resolve(), ban, info, background=bg,
                      caption=(verdict.get("caption") or "") if cfg.caption_on_video else "",
                      round_video=c["round"], work=work.resolve(), ring=cfg.ring)
        meta = {"post": c["post"], "views": c["views"], "caption": verdict.get("caption") or "",
                "funny": verdict.get("funny"), "seconds": round(dur, 1)}
        (OUT / f"{key}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        state.data["used"].append(c["post"])
        state.data["hashes"].append(fp)
        state.data["frames"] = (state.data.get("frames", []) + [{"post": c["post"], "h": sources.frame_hashes(src),
                                                                 "a": sound[0] if sound else None}])[-1000:]  # long memory: no old memes
        state.save()
        made.append((out, meta))
        # the YouTube copy (mirror channel) re-renders this same meme on the same background with its own banner
        MADE_NOW.append({"src": src, "round": c["round"], "bg": bg, "meta": meta, "who": cfg.name or "Бомба"})
        log.info("Готово: %s", out.name)
    state.data["rejected"] = state.data["rejected"][-3000:]
    state.data["short"] = state.data["short"][-3000:]
    state.data["short_s"] = dict(list(secs.items())[-3000:])
    state.save()
    return made


def _run_hour():
    """The hour of this run's slot by Tashkent time: runs start at hh:40, so hh:35–(hh+1):29 all count as hh."""
    import datetime
    from zoneinfo import ZoneInfo
    return (datetime.datetime.fromtimestamp(RUN_START, ZoneInfo("Asia/Tashkent")) - datetime.timedelta(minutes=30)).hour


RUN_START = time.time()


def gate(cfg, state, who):
    """Does this channel post in this run? (pause, keys, every N-th run, no two posts too close together)"""
    yt = cfg.platform == "youtube"
    if cfg.paused:
        log.info("%s: на паузе", who)
        return False
    if yt and not youtube.connected(cfg):
        log.info("%s: YouTube ещё не подключён — пропускаю запуск", who)
        return False
    if not yt and not insta.token(cfg, state):
        log.info("%s: Instagram ещё не подключён — пропускаю запуск", who)
        return False
    if cfg.post_hours and _run_hour() not in cfg.post_hours:  # posts only in the runs of these hours
        log.info("%s: в запуск %d:40 не публикую (только в %s:40)", who, _run_hour(),
                 ", ".join(str(h) for h in cfg.post_hours))
        return False
    every = int(cfg.every or 1)  # an extra channel may post only in every N-th run (saves GitHub minutes)
    if cfg.thrifty and SAVING:  # the month's free GitHub minutes would not last — this channel posts less for now
        every = max(every, 2)
    state.data["runs"] = int(state.data.get("runs", 0)) + 1
    state.save()
    if (state.data["runs"] - 1) % every:
        log.info("%s: в этот запуск не публикую (раз в %d запуска)", who, every)
        return False
    last = next((p.get("time") for p in reversed(state.data["posted"]) if not p.get("failed")), None)
    if last:  # two triggers close together (cron-job.org + GitHub) must not give two Reels in a row
        mins = (time.time() - time.mktime(time.strptime(last, "%Y-%m-%d %H:%M"))) / 60
        if mins < int(cfg.min_gap_minutes or 40):
            log.info("%s: последний ролик был %d мин назад — пропускаю запуск", who, mins)
            return False
    if not yt and state.data.get("token_checked") != time.strftime("%Y-%m-%d"):  # once a day is enough
        days = insta.token_days_left(cfg)
        state.data["token_checked"] = time.strftime("%Y-%m-%d")
        state.save()
        if days is not None and days < 14:
            tg(cfg, f"⚠️ {who}: доступ к Instagram закончится через {max(0, int(days))} дн. — попроси Claude продлить токен")
    return True


def _posted(cfg, state, who, post, mid, link, caption):
    state.data["posted"].append({"post": post, "media_id": mid, "link": link, "time": time.strftime("%Y-%m-%d %H:%M")})
    state.save()
    log.info("%s: опубликовано в Instagram: %s", who, link or mid)
    tg(cfg, f"😂 {who}: новый ролик в Instagram\n{caption or ''}\n{link}")


def post_ready(cfg, state, who):
    """Publishes the Reel uploaded in the previous run — takes seconds, so posts go out right on time."""
    p = state.data.get("ready")
    if not p:
        return False
    state.data["ready"] = None
    state.save()
    age_h = (time.time() - p.get("at", 0)) / 3600
    st = insta.status(cfg, p["cid"]) if age_h < 20 else "EXPIRED"
    if st == "IN_PROGRESS":  # uploaded without waiting last time — normally long done, but give it a moment
        st = insta.wait_ready(cfg, p["cid"], 120)
    blind = st is None and insta.BUSY  # the status cannot be asked now, but an hour-old upload is long processed
    if st != "FINISHED" and not blind:
        log.warning("%s: заготовленный ролик %s не годится (%s) — сделаю новый", who, p["post"], st)
        state.data["rejected"].append(p["post"])
        state.save()
        return False
    try:
        mid, link = insta.finalize(cfg, p["cid"])
    except (insta.MetaBusy, insta.NotReady) as e:
        state.data["ready"] = p
        state.save()
        note(who, e)
        return False
    except Exception as e:
        log.warning("%s: заготовленный ролик не опубликовался (%s) — сделаю новый", who, e)
        note(who, e)
        return False
    _posted(cfg, state, who, p["post"], mid, link, p.get("caption"))
    return True


def unuse(state, post):
    """The meme was made but never reached Instagram: give it back, or it would be lost for every channel."""
    d = state.data
    if post in d["used"]:
        d["used"].remove(post)
        fr = d.get("frames") or []
        if fr and isinstance(fr[-1], dict) and fr[-1].get("post") == post:
            fr.pop()
        if d.get("hashes"):
            d["hashes"].pop()
        state.save()


ERRORS = []  # what went wrong in this run; kept in state.json, so that it can be seen without the GitHub log


def note(who, e):
    ERRORS.append({"time": time.strftime("%Y-%m-%d %H:%M"), "who": who, "usage": round(insta.USAGE),
                   "error": re.sub(r"(access_token=|OAuth |EAA)[^&\s\"]+", r"\1***", str(e))[:260]})


def prepare(cfg, state, who, cache_state=None, publish_now=False):
    """Makes the next Reel and uploads it to Instagram. publish_now — publish right away (nothing was ready),
    otherwise it waits as «ready» for the next run. A video Instagram refuses is dropped and another one made."""
    cover = insta.cover_url(cfg, state)
    for attempt in range(2):
        made = make(cfg, state, 1, cache_state)
        if not made:
            tg(cfg, f"😂 {who}: не нашёл подходящих мемов, попробую в следующий запуск")
            return False
        out, meta = made[0]
        caption = (random.choice(cfg.post_captions or [meta["caption"] or ""]) + "\n\n" + (cfg.hashtags or "")).strip()
        blind = False
        try:
            cid = insta.upload(cfg, state, out, caption, cover=cover, wait=publish_now)
        except insta.MetaBusy as e:
            if not e.cid:
                unuse(state, meta["post"])  # the meme itself is fine: it stays for the next run
                raise
            cid, blind = e.cid, True  # uploaded, only its status cannot be asked
        except RuntimeError as e:
            note(who, e)
            if "ProcessingFailed" not in str(e):
                unuse(state, meta["post"])
                raise
            log.warning("%s: Instagram не принял ролик %s — беру другой", who, meta["post"])
            state.data["rejected"].append(meta["post"])
            state.save()
            continue
        if publish_now:
            try:
                mid, link = insta.finalize(cfg, cid, patience=9 if blind else 1)
            except (insta.MetaBusy, insta.NotReady) as e:
                state.data["ready"] = {"cid": cid, "post": meta["post"], "caption": meta["caption"], "at": time.time()}
                state.save()
                note(who, e)
                log.info("%s: Instagram просит подождать — ролик загружен, выйдет в следующий запуск", who)
                return True
            _posted(cfg, state, who, meta["post"], mid, link, meta["caption"])
        else:
            state.data["ready"] = {"cid": cid, "post": meta["post"], "caption": meta["caption"], "at": time.time()}
            state.save()
            log.info("%s: следующий ролик загружен и ждёт своего запуска (%s)", who, meta["post"])
        return True
    return False


MADE_NOW = []  # reels the Instagram channels rendered in this run: {src, round, bg, meta, who}
# words YouTube does not let through in titles (the owner's experience) — such an AI caption gets a stock title
YT_SKIP_WORDS = ("убий", "убил", "убит", "убива", "мёртв", "мертв", "труп", "смерт", "насил")


def _quota_day():
    """YouTube daily limits reset at midnight Pacific time (13:00 in Tashkent)."""
    import datetime
    from zoneinfo import ZoneInfo
    return datetime.datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")


def _yt_title(cfg, caption):
    t = (caption or "").strip()
    if not t or any(w in t.lower() for w in YT_SKIP_WORDS):
        t = random.choice(cfg.yt_titles or ["Мем дня 😂"])
    tail = " " + (cfg.yt_title_tags or "#мемы #приколы").strip()
    return t[:100 - len(tail)].rstrip() + tail


def run_mirror(cfg, state, who):
    """YouTube copy of our Instagram reels: the meme, circle and background an Instagram channel made in this run,
    rendered once more with this channel's own banner (Playerok instead of GGSel) and uploaded as a Short."""
    day = _quota_day()
    if state.data.get("yt_limit") == day:
        log.info("%s: YouTube на сегодня больше не принимает ролики — продолжу после 13:00", who)
        return
    per_day = int(cfg.yt_per_day or 0)
    if per_day and sum(1 for p in state.data["posted"] if p.get("qday") == day) >= per_day:
        log.info("%s: на сегодня уже %d Shorts — хватит", who, per_day)
        return
    done = {p["post"] for p in state.data["posted"]} | set(state.data["used"])
    pool = [m for m in MADE_NOW if m["meta"]["post"] not in done]
    if not pool:
        log.info("%s: Instagram-каналы в этот запуск не сделали новых роликов — копировать нечего", who)
        return
    pool.sort(key=lambda m: -(m["meta"].get("views") or 0))  # the meme that took off the most at its source
    ban, info = banner.prepare(cfg)
    for m in pool[:int(cfg.posts_per_run or 1)]:
        meta = m["meta"]
        key = meta["post"].replace("/", "_")
        work = WORK / key / "yt"
        work.mkdir(parents=True, exist_ok=True)
        OUT.mkdir(exist_ok=True)
        out = OUT / f"yt_{key}.mp4"
        render.render(m["src"], out.resolve(), ban, info, background=m["bg"], round_video=m["round"],
                      work=work.resolve())
        title = _yt_title(cfg, meta.get("caption"))
        desc = (cfg.yt_description or "Мемы и приколы каждый день 😂").strip()
        try:
            vid, link = youtube.upload(cfg, out, title, desc, cfg.yt_tags or [])
        except youtube.Limit as e:
            state.data["yt_limit"] = day
            state.save()
            log.warning("%s: YouTube упёрся в дневной лимит (%s) — продолжу после 13:00", who, e)
            tg(cfg, f"📺 {who}: YouTube на сегодня больше не принимает ролики ({e}). Продолжу после 13:00.")
            return
        state.data["posted"].append({"post": meta["post"], "media_id": vid, "link": link, "from": m["who"],
                                     "time": time.strftime("%Y-%m-%d %H:%M"), "qday": day})
        state.data["used"].append(meta["post"])
        state.save()
        log.info("%s: Shorts на YouTube: %s (мем из канала %s)", who, link, m["who"])
        tg(cfg, f"📺 {who}: новый Shorts\n{title}\n{link}")


def run_youtube(cfg, state, who, cache_state=None):
    if cfg.mirror:
        return run_mirror(cfg, state, who)
    made = make(cfg, state, int(cfg.posts_per_run or 1), cache_state)
    for out, meta in made:
        title = (meta["caption"] or random.choice(cfg.yt_titles or ["Игровой мем"])).strip()
        title = f"{title} #shorts"
        desc = (f"{meta['caption']}\n\n" if meta["caption"] else "") + (meta["credit"] + "\n\n" if meta.get("credit") else "") \
            + (cfg.hashtags or "")
        vid, link = youtube.upload(cfg, out, title, desc.strip(), cfg.yt_tags or [])
        state.data["posted"].append({"post": meta["post"], "media_id": vid, "link": link,
                                     "time": time.strftime("%Y-%m-%d %H:%M")})
        state.save()
        log.info("Опубликовано на YouTube: %s", link)
        tg(cfg, f"🎮 {who}: новый Shorts\n{title}\n{link}")
    if not made and state.data.get("empty_told") != time.strftime("%Y-%m-%d"):  # at most once a day
        state.data["empty_told"] = time.strftime("%Y-%m-%d")
        state.save()
        tg(cfg, f"🎮 {who}: не нашёл подходящих клипов, попробую в следующий запуск")


SAVING = False


def _gh(path):
    import json
    import urllib.request
    req = urllib.request.Request(f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/{path}",
                                 headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                                          "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def _billed(run):
    """Minutes GitHub counts for a finished run (one job per workflow here, rounded up to a whole minute)."""
    import calendar
    import math
    ts = lambda x: calendar.timegm(time.strptime(x, "%Y-%m-%dT%H:%M:%SZ"))
    return math.ceil(max(ts(run["updated_at"]) - ts(run["run_started_at"]), 1) / 60)


def minute_guard(cfg, state):
    """GitHub gives a fixed number of free Actions minutes a month (2000). Counts what this month's runs used and
    forecasts the rest of the month; if it would not last, «thrifty» channels post only every 2nd run until it does."""
    global SAVING
    import calendar
    import datetime as dt
    if cfg.minutes_guard is False:  # a public repository: GitHub Actions minutes are free and unlimited
        return
    SAVING = bool(state.data.get("saving"))
    if not os.environ.get("GITHUB_TOKEN") or not os.environ.get("GITHUB_REPOSITORY"):
        return
    now = dt.datetime.now(dt.timezone.utc)
    start = now.strftime("%Y-%m-01")
    try:
        runs, page = [], 1
        while True:
            d = _gh(f"actions/runs?created=>={start}&per_page=100&page={page}")
            runs += d.get("workflow_runs", [])
            if len(d.get("workflow_runs", [])) < 100 or page >= 10:
                break
            page += 1
    except Exception as e:
        log.warning("Минуты GitHub: не удалось посчитать (%s) — оставляю как было", e)
        return
    done = [r for r in runs if r.get("status") == "completed" and r.get("run_started_at")]
    used = sum(_billed(r) for r in done)
    mine = [_billed(r) for r in done if r.get("path", "").endswith("/run.yml")][:20]  # newest first
    guess, k = float(cfg.minutes_per_run_guess or 5), 10  # a few runs early in the month mustn't swing the forecast
    avg = (sum(mine) + guess * k) / (len(mine) + k)
    hours = [int(h) for h in (cfg.run_hours_utc or [6, 7, 9, 11, 13, 15, 16, 17, 18, 19])]
    last_day = calendar.monthrange(now.year, now.month)[1]
    left, t = 0, now.replace(minute=0, second=0, microsecond=0) + dt.timedelta(hours=1)
    while t.month == now.month:
        left += t.hour in hours
        t += dt.timedelta(hours=1)
    limit = int(cfg.minutes_limit or 2000) - int(cfg.minutes_reserve or 100)
    forecast = used + avg * (left + 1)
    extra = float(cfg.thrifty_minutes_per_run or 0.9)  # what thrifty channels add per run when posting every time
    was = SAVING
    if not SAVING and forecast > limit:
        SAVING = True
    elif SAVING and forecast + extra * left < limit - 50:
        SAVING = False
    log.info("Минуты GitHub: потрачено %d, прогноз до %d.%02d — %d из %d (%.1f мин за запуск, осталось запусков %d)%s",
             used, last_day, now.month, forecast, limit, avg, left, " — экономлю" if SAVING else "")
    if SAVING != was:
        state.data["saving"] = SAVING
        state.save()
        names = ", ".join(load_config(n).name or n for n in (cfg.profiles or {}) if (cfg.profiles[n] or {}).get("thrifty"))
        tg(cfg, (f"💸 Минут GitHub до конца месяца впритык — {names} временно выходит реже (раз в 2 запуска). "
                 if SAVING else f"✅ Минут GitHub снова хватает — {names} опять выходит каждый запуск. ")
           + f"Потрачено {used} из {limit + int(cfg.minutes_reserve or 100)}.")


def run_all(cfg, state):
    """1) every Instagram channel publishes the Reel it prepared last time (on time, seconds after the start);
    2) then each channel prepares the next one (and YouTube channels make and upload theirs)."""
    try:
        minute_guard(cfg, state)
    except Exception:
        log.error(traceback.format_exc())
    chans = [("main", cfg, state, None)]
    for name in (cfg.profiles or {}):
        chans.append((name, load_config(name), State(f"state_{name}.json"), state))
    live = []
    for name, c, st, cache in chans:
        who = f"Мем-бот ({c.name})" if c.name else "Мем-бот"
        try:
            if gate(c, st, who):
                live.append((name, c, st, cache, who))
        except sources.MetaBlocked:
            raise
        except Exception:
            log.error(traceback.format_exc())
            tg(cfg, f"⚠️ {who} упал:\n" + traceback.format_exc()[-1200:])
    done_now = {}
    for name, c, st, cache, who in live:  # step 1 — quick publishing
        if c.platform != "youtube":
            try:
                done_now[name] = post_ready(c, st, who)
            except sources.MetaBlocked:
                raise
            except Exception:
                log.error(traceback.format_exc())
                done_now[name] = False
    refused = 0
    for name, c, st, cache, who in live:  # step 2 — preparing
        if refused >= 2 and c.platform != "youtube":  # two channels in a row may not publish — it is Meta, not them
            log.info("%s: Meta просит подождать — продолжу в следующий запуск", who)
            continue
        try:
            if c.platform == "youtube":
                run_youtube(c, st, who, cache)
            else:
                if not done_now.get(name):  # nothing was ready — publish now, then prepare the next one
                    prepare(c, st, who, cache, publish_now=True)
                if not st.data.get("ready"):
                    prepare(c, st, who, cache, publish_now=False)
                refused = 0
        except sources.MetaBlocked:
            raise
        except insta.MetaBusy as e:
            refused += 1
            note(who, e)
            log.info("%s: Meta просит подождать — продолжу в следующий запуск", who)
        except Exception as e:
            note(who, e)
            log.error(traceback.format_exc())
            tg(cfg, f"⚠️ {who} упал:\n" + traceback.format_exc()[-1200:])
    # step 3 — only now, with everything published: refresh the listings for the next runs, within Meta's limit
    before = insta.USAGE
    readers = [(who, c) for name, c, st, cache, who in live if c.platform != "youtube"]
    if not readers:  # nobody posts in this run — any working channel will do
        readers = [(c.name, c) for name, c, st, cache in chans
                   if not c.paused and c.platform != "youtube" and insta.token(c, st)]
    for who, c in readers[:3]:  # refused through one account — ask through the next one
        try:
            sources.refresh(cfg, state, *wanted_memes(cfg, state), reader=c)
            break
        except sources.MetaBlocked:
            raise
        except Exception as e:
            note(f"списки через {who}", e)
            log.error(traceback.format_exc())
    have = {who: stock(c, st, cache) for name, c, st, cache, who in live if c.platform != "youtube"}
    state.data["stock"] = {**have, "time": time.strftime("%Y-%m-%d %H:%M")}
    if have and min(have.values()) < 60 and state.data.get("stock_told") != time.strftime("%Y-%m-%d"):
        state.data["stock_told"] = time.strftime("%Y-%m-%d")
        tg(cfg, "⚠️ Мемы заканчиваются, осталось подходящих: " + ", ".join(f"{w.split('(')[-1].strip(')')} {n}" for w, n in have.items())
           + ". Запас общий на все каналы. Нужны новые источники или порог просмотров ниже.")
    state.data["meta_usage"] = ((state.data.get("meta_usage") or []) + [
        [time.strftime("%Y-%m-%d %H:%M"), round(before), round(insta.USAGE), sources._list_calls]])[-40:]
    state.data["errors"] = ((state.data.get("errors") or []) + ERRORS)[-40:]
    state.save()


def stock(c, st, cache):
    """How many memes this channel can still take: liked enough, of a fitting length, not used by any channel."""
    listed, secs = other_short(st)
    listed, secs = listed | set(st.data.get("short", [])), {**secs, **st.data.get("short_s", {})}
    done = set(st.data["used"]) | set(st.data["rejected"]) | taken_elsewhere(st)[0]
    n = 0
    for x in sources.candidates(c, cache):
        d = secs.get(x["post"]) or sources.link_seconds(x.get("video"))
        n += x["post"] not in done and not known_short(x, c, listed, secs) and (d is None or c.min_seconds <= d + .99 and d <= c.max_seconds)
    return n


def wanted_memes(cfg, state):
    """(taken, own): posts no channel needs any more, and the originals behind our own Reels (repost_own needs their links)."""
    taken, own = set(), set()
    for f in BASE.glob("state*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        taken |= set(d.get("used", [])) | set(d.get("rejected", []))
    for name, p in (cfg.profiles or {}).items():
        if p and p.get("repost_own") and not p.get("paused"):
            c, st = load_config(name), State(f"state_{name}.json")
            have = set(st.data["used"]) | set(st.data.get("rejected_own", []))
            own |= {x for x in sources.own_hits(c, state, posted_by_us(st), any_link=True) if x not in have}
    return taken, own


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    for noisy in ("httpx", "huggingface_hub", "faster_whisper", "googleapiclient"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    cfg = load_config()
    state = State()
    args = sys.argv[1:] or ["run"]
    try:
        load_shared(cfg)
        seed_ig_cache(state)
    except Exception:
        log.error(traceback.format_exc())
    if SHARED_FAILED and state.data.get("shared_warned") != time.strftime("%Y-%m-%d"):  # at most once a day
        state.data["shared_warned"] = time.strftime("%Y-%m-%d")
        state.save()
        tg(cfg, f"⚠️ Мем-бот ({cfg.name or 'Момо'}): не смог сверить ролики с другими каналами ("
                + ", ".join(SHARED_FAILED) + ") — пока возможны повторы. Скажи Claude.")
    try:
        if args[0] == "make":  # make N [profile] — render only, nothing is published
            if len(args) > 2:
                make(load_config(args[2]), State(f"state_{args[2]}.json"), int(args[1]), cache_state=state)
            else:
                make(cfg, state, int(args[1]) if len(args) > 1 else 1)
        elif args[0] == "run":
            run_all(cfg, state)
        else:
            print(__doc__)
    except sources.MetaBlocked:
        log.error("Meta закрыла приложению доступ к аккаунту")
        tg(cfg, "⚠️ Мем-бот: Meta закрыла доступ («необычные действия в аккаунте разработчика»). Зайди на "
                "developers.facebook.com и нажми «Подтвердить аккаунт» — код придёт на почту, "
                "потом капча. После этого бот продолжит сам.")
        sys.exit(1)
    except Exception:
        log.error(traceback.format_exc())
        if args[0] == "make":  # test renders never alarm Telegram
            raise
        msg = traceback.format_exc()
        if "Cannot call API" in msg:
            msg = "Meta закрыла доступ — зайди на developers.facebook.com и подтверди аккаунт (код на почту, потом капча)."
        tg(cfg, "⚠️ Мем-бот упал:\n" + msg[-1500:])
        raise


if __name__ == "__main__":
    main()
