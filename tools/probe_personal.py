"""Проверка: видит ли бот ролики личных (не бизнес) аккаунтов Instagram через вход левого аккаунта (cookie sessionid).
Ничего не публикует и не скачивает. Значения ключей в лог не попадают."""
import os
import re
import sys
import time

import requests

SID = re.sub(r"\s+", "", os.environ.get("IG_SESSIONID", ""))
APP_ID = "936619743392459"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
users = sys.argv[1:] or ["wolf_breathe", "prikol_v_kruge2", "fertuzster"]


def session(with_login):
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "x-ig-app-id": APP_ID, "Accept-Language": "ru-RU,ru;q=0.9",
                      "Referer": "https://www.instagram.com/"})
    if with_login and SID:
        s.cookies.set("sessionid", SID, domain=".instagram.com")
        m = re.match(r"(\d+)", requests.utils.unquote(SID))
        if m:
            s.cookies.set("ds_user_id", m.group(1), domain=".instagram.com")
    r = s.get("https://www.instagram.com/", timeout=30)
    print(f"  главная: {r.status_code}, csrftoken: {'да' if s.cookies.get('csrftoken') else 'нет'}")
    return s


for mode in (["без входа", False], ["с входом", True]):
    if mode[1] and not SID:
        print("Секрет IG_SESSIONID пуст — проверка с входом пропущена")
        continue
    print(f"=== {mode[0]} ===")
    s = session(mode[1])
    for u in users:
        r = s.get("https://www.instagram.com/api/v1/users/web_profile_info/", params={"username": u}, timeout=30)
        if r.status_code != 200:
            print(f"@{u}: профиль {r.status_code} {r.text[:120]!r}")
            time.sleep(3)
            continue
        user = (r.json().get("data") or {}).get("user") or {}
        uid = user.get("id")
        print(f"@{u}: id={'есть' if uid else 'нет'}, закрытый={user.get('is_private')}, бизнес={user.get('is_business_account')}, "
              f"подписчиков={((user.get('edge_followed_by') or {}).get('count'))}")
        if not uid:
            continue
        time.sleep(2)
        r = s.post("https://www.instagram.com/api/v1/clips/user/",
                   data={"target_user_id": uid, "page_size": 12, "include_feed_video": "true"},
                   headers={"x-csrftoken": s.cookies.get("csrftoken", ""), "X-Requested-With": "XMLHttpRequest"},
                   timeout=30)
        if r.status_code != 200:
            print(f"   ролики: {r.status_code} {r.text[:120]!r}")
        else:
            items = [i.get("media", {}) for i in r.json().get("items", [])]
            plays = sorted((m.get("play_count") or m.get("ig_play_count") or 0 for m in items), reverse=True)
            urls = sum(1 for m in items if (m.get("video_versions") or [{}])[0].get("url"))
            print(f"   ролики: {len(items)} шт., ссылки на видео: {urls}, просмотры (топ): {plays[:6]}")
        time.sleep(4)
