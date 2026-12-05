"""Проверка: видит ли бот ролики личных (не бизнес) аккаунтов Instagram через вход левого аккаунта (cookie sessionid).
Пробует несколько способов. Ничего не публикует; значения ключей в лог не попадают."""
import os
import re
import sys
import time

import requests

SID = re.sub(r"\s+", "", os.environ.get("IG_SESSIONID", ""))
APP_ID = "936619743392459"
WEB_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/131.0.0.0 Safari/537.36")
APP_UA = ("Instagram 361.0.0.35.82 Android (34/14; 420dpi; 1080x2340; samsung; SM-S918B; dm3q; qcom; ru_RU; "
          "674675098)")
users = sys.argv[1:] or ["wolf_breathe", "prikol_v_kruge2", "fertuzster"]


def sess(ua):
    s = requests.Session()
    s.headers.update({"User-Agent": ua, "x-ig-app-id": APP_ID, "Accept-Language": "ru-RU,ru;q=0.9",
                      "Referer": "https://www.instagram.com/"})
    if SID:
        s.cookies.set("sessionid", SID, domain=".instagram.com")
        m = re.match(r"(\d+)", requests.utils.unquote(SID))
        if m:
            s.cookies.set("ds_user_id", m.group(1), domain=".instagram.com")
    s.get("https://www.instagram.com/", timeout=30)
    if s.cookies.get("csrftoken"):
        s.headers["x-csrftoken"] = s.cookies.get("csrftoken")
    return s


def show(label, r):
    body = r.text[:160].replace("\n", " ")
    print(f"  {label}: {r.status_code} {body!r}")


web, app = sess(WEB_UA), sess(APP_UA)
print("== вход действует? ==")
show("current_user (web)", web.get("https://www.instagram.com/api/v1/accounts/current_user/?edit=true", timeout=30))
time.sleep(3)
show("current_user (app)", app.get("https://i.instagram.com/api/v1/accounts/current_user/?edit=true", timeout=30))
time.sleep(3)
u = users[0]
print(f"== профиль @{u} разными способами ==")
for label, s, url in [
    ("web_profile_info i.instagram (app)", app, f"https://i.instagram.com/api/v1/users/web_profile_info/?username={u}"),
    ("usernameinfo (app)", app, f"https://i.instagram.com/api/v1/users/{u}/usernameinfo/"),
    ("search (web)", web, f"https://www.instagram.com/api/v1/web/search/topsearch/?query={u}"),
    ("profile page ?__a=1 (web)", web, f"https://www.instagram.com/{u}/?__a=1&__d=dis"),
    ("web_profile_info www (web)", web, f"https://www.instagram.com/api/v1/users/web_profile_info/?username={u}"),
]:
    try:
        show(label, s.get(url, timeout=30))
    except requests.RequestException as e:
        print(f"  {label}: ошибка {e}")
    time.sleep(4)
