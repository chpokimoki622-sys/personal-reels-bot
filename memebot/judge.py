"""AI check of a meme before it goes out: rules of Playerok and Instagram, and whether it is actually funny."""
import base64
import json
import re
import subprocess
import time
import urllib.error

from .common import get, log

PROMPT = """Ты модератор русскоязычной мем-страницы в Instagram Reels. Вот кадры из короткого видео, его звук и подпись из поста:
«{text}»

Внимательно прочитай весь текст на кадрах (субтитры, надписи) и послушай речь.
Ответь, можно ли брать это видео. Бери почти всё — отказывай ТОЛЬКО если есть что-то из этого:
- явная реклама чужого сервиса/приложения/казино/ставок (рекламный баннер, промокод, призыв купить);
- откровенные сексуальные сцены или голые люди;
- политика, война, армия, военные;
- наркотики в любом виде — употребление, или слова про них в субтитрах и речи («обдолбан», «накурился» и т.п.);
- кровь, жестокость, насилие над людьми или животными.
Несмешное видео, водяные знаки, полиция в кадре, алкоголь, мат — это НЕ причины отказа.
Обычный мат в речи или субтитрах МОЖНО — это не причина отказа.
Ещё оцени funny — насколько это смешно для подростков и молодёжи СНГ от 1 до 10.
caption — короткая смешная подпись на русском до 60 символов в мем-стиле («Когда…», «POV:…» или фраза из поста),
только если она точно по смыслу видео; подпись должна быть безобидной: без намёков на секс, без мата и грубости;
убери из подписи ссылки, эмодзи, названия каналов, «подписаться»;
если подпись не нужна или не уверен — пустая строка.
games — true, если видео про видеоигры: игровой процесс, игровые персонажи, мем про игру или геймеров; иначе false.
Ответь только JSON: {{"ok": true, "reason": "коротко почему", "funny": 7, "caption": "...", "games": false}}"""


def frames(path, dur, n=4):
    out = []
    for i in range(n):
        t = dur * (i + 0.5) / n
        jpg = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1",
                              "-vf", "scale=640:-2", "-f", "image2", "-c:v", "mjpeg", "-q:v", "5", "-"],
                             capture_output=True).stdout
        if jpg:
            out.append(jpg)
    return out


def audio(path, max_s=90):
    """Speech for the AI to listen to (mono, small mp3)."""
    return subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-t", str(max_s), "-vn", "-ac", "1", "-ar", "16000",
                           "-b:a", "32k", "-f", "mp3", "-"], capture_output=True).stdout


def check(cfg, path, dur, text):
    """{"ok", "reason", "funny", "caption"}; without an AI key nothing is allowed (safety first)."""
    if not cfg.gemini_api_key:
        return {"ok": False, "reason": "нет ключа Gemini", "funny": 0, "caption": ""}
    parts = [{"text": PROMPT.format(text=(text or "")[:300])}]
    parts += [{"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(j).decode()}}
              for j in frames(path, dur, 8 if dur > 20 else 6)]
    snd = audio(path)
    if snd:
        parts.append({"inline_data": {"mime_type": "audio/mp3", "data": base64.b64encode(snd).decode()}})
    body = json.dumps({"contents": [{"parts": parts}],
                       "generationConfig": {"responseMimeType": "application/json", "temperature": 0.3}}).encode()
    models = list(dict.fromkeys([cfg.gemini_model or "gemini-flash-latest", "gemini-flash-latest",
                                 "gemini-flash-lite-latest"]))
    last = None
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(3):
            try:
                data = json.loads(get(url, timeout=120, data=body,
                                      headers={"content-type": "application/json", "x-goog-api-key": cfg.gemini_api_key}))
                txt = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
                res = json.loads(re.search(r"\{.*\}", txt, re.S).group(0))
                res["caption"] = re.sub(r"[\U00010000-\U0010ffff☀-➿️#@]", "",
                                        str(res.get("caption") or "")).strip()[:70]
                return res
            except urllib.error.HTTPError as e:
                last = e
                if e.code in (429, 500, 503) and attempt < 2:
                    time.sleep(15 * (attempt + 1))
                    continue
                break
            except Exception as e:
                last = e
                break
    log.warning("ИИ-проверка не ответила: %s", last)
    return {"ok": False, "reason": f"ИИ не ответил: {last}", "funny": 0, "caption": ""}


BANNER_PROMPT = """Это кадры из чужого Reels (мем в круге на фоне, сверху рекламный баннер). Есть ли на каком-нибудь кадре
рекламный баннер Playerok — например надписи «Игры и донат», «Нейросети и другие сервисы», «Покупай GTA VI первым»,
логотип или название Playerok? Баннеры других сервисов (например «DRAGON», «Инфа в шапке») — это НЕ Playerok.
Ответь только JSON: {"playerok": true} или {"playerok": false}"""


def playerok_banner(cfg, path, dur):
    """True when the source shows a Playerok banner — its author takes part in Playerok, and Playerok forbids
    re-uploading other participants' videos. None when the AI could not say."""
    if not cfg.gemini_api_key:
        return None
    parts = [{"text": BANNER_PROMPT}]
    parts += [{"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(j).decode()}}
              for j in frames(path, dur, 5)]
    body = json.dumps({"contents": [{"parts": parts}],
                       "generationConfig": {"responseMimeType": "application/json", "temperature": 0}}).encode()
    for model in dict.fromkeys([cfg.gemini_model or "gemini-flash-latest", "gemini-flash-latest",
                                "gemini-flash-lite-latest"]):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            data = json.loads(get(url, timeout=90, data=body,
                                  headers={"content-type": "application/json", "x-goog-api-key": cfg.gemini_api_key}))
            txt = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
            return bool(json.loads(re.search(r"\{.*\}", txt, re.S).group(0)).get("playerok"))
        except Exception:
            continue
    return None


CLIP_PROMPT = """Это клип со стрима русскоязычного стримера {ch}, игра: {game}. Название клипа на Twitch: «{title}».
Расшифровка речи: «{text}». Кадры прилагаются.
Можно ли выложить его в YouTube Shorts на игровой канал? Отказывай ТОЛЬКО если есть:
- казино, слоты, ставки или реклама на экране (баннеры спонсоров, промокоды, QR-коды);
- откровенные сексуальные сцены или голые люди;
- политика, война, армия;
- наркотики;
- жестокость к реальным людям или животным;
- на экране почти ничего не происходит и речь неинтересна.
Мат и крики — НЕ причина отказа.
title — цепляющее название для Shorts на русском до 70 символов: ник стримера и что случилось, интригующе,
но без вранья, без мата; можно одно эмодзи в конце.
Ответь только JSON: {{"ok": true, "reason": "коротко почему", "title": "..."}}"""


def clip_check(cfg, path, dur, ch, game, title, text):
    if not cfg.gemini_api_key:
        return {"ok": False, "reason": "нет ключа Gemini", "title": ""}
    parts = [{"text": CLIP_PROMPT.format(ch=ch, game=game, title=title, text=(text or "")[:1500])}]
    parts += [{"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(j).decode()}} for j in frames(path, dur, 6)]
    body = json.dumps({"contents": [{"parts": parts}],
                       "generationConfig": {"responseMimeType": "application/json", "temperature": 0.5}}).encode()
    last = None
    for model in dict.fromkeys([cfg.gemini_model or "gemini-flash-lite-latest", "gemini-flash-latest"]):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(3):
            try:
                data = json.loads(get(url, timeout=120, data=body,
                                      headers={"content-type": "application/json", "x-goog-api-key": cfg.gemini_api_key}))
                txt = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
                res = json.loads(re.search(r"\{.*\}", txt, re.S).group(0))
                res["title"] = re.sub(r"\s+", " ", str(res.get("title") or "")).strip()[:90]
                return res
            except urllib.error.HTTPError as e:
                last = e
                if e.code in (429, 500, 503) and attempt < 2:
                    time.sleep(15 * (attempt + 1))
                    continue
                break
            except Exception as e:
                last = e
                break
    return {"ok": False, "reason": f"ИИ не ответил: {last}", "title": ""}
