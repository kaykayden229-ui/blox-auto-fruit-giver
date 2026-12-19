"""Сервер автовыдачи: панель (браузер) + API для скрипта в игре + бот Playerok.

Запуск: python app.py  (или start.bat на Windows). Панель: http://127.0.0.1:8000
"""
import hashlib
import json
import re
import logging
import os
import secrets
import threading
import time

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel

import fruits
import funpay_bot
import launcher
import logic
import playerok_auth
import playerok_bot
import store as S
import tg

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("autogive")

HOST = os.environ.get("AUTOGIVE_HOST", "127.0.0.1")
PORT = int(os.environ.get("AUTOGIVE_PORT", "8000"))
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

app = FastAPI(title="Автовыдача Blox Fruits", docs_url=None, redoc_url=None)
_sessions: dict[str, float] = {}


# ---------------- авторизация панели ----------------
def _hash(pw: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000).hex()


def _check_password(pw: str) -> bool:
    stored = S.get_setting("panel_password")
    if not stored or "$" not in stored:
        return False
    salt, h = stored.split("$", 1)
    return secrets.compare_digest(_hash(pw, salt), h)


def panel_auth(request: Request):
    tok = request.cookies.get("ag_session", "")
    if tok and _sessions.get(tok, 0) > time.time():
        return True
    raise HTTPException(401, "Нужно войти")


class PasswordIn(BaseModel):
    password: str


@app.get("/api/auth")
def auth_state(request: Request):
    tok = request.cookies.get("ag_session", "")
    return {"has_password": bool(S.get_setting("panel_password")), "logged_in": _sessions.get(tok, 0) > time.time()}


@app.post("/api/setup")
def setup(body: PasswordIn, response: Response):
    if S.get_setting("panel_password"):
        raise HTTPException(400, "Пароль уже задан")
    if len(body.password) < 6:
        raise HTTPException(400, "Пароль минимум 6 символов")
    salt = secrets.token_hex(8)
    S.set_setting("panel_password", f"{salt}${_hash(body.password, salt)}")
    return login(body, response)


@app.post("/api/login")
def login(body: PasswordIn, response: Response):
    if not _check_password(body.password):
        time.sleep(1)
        raise HTTPException(403, "Неверный пароль")
    tok = secrets.token_urlsafe(24)
    _sessions[tok] = time.time() + 30 * 86400
    response.set_cookie("ag_session", tok, httponly=True, samesite="strict", max_age=30 * 86400)
    return {"ok": True}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    _sessions.pop(request.cookies.get("ag_session", ""), None)
    response.delete_cookie("ag_session")
    return {"ok": True}


# ---------------- данные для панели ----------------
SECRET_SETTINGS = {"panel_password", "playerok_cookies", "funpay_golden_key", "tg_token", "farm_key"}


def _public_account(a: dict) -> dict:
    a = dict(a)
    a["roblox"] = launcher.status(a)
    a.pop("roblox_cookie", None)  # куки никогда не отдаём в браузер
    a["fruits"] = S.account_fruits(a)
    a["online"] = S.account_online(a)
    return a


def _public_order(o: dict) -> dict:
    o = dict(o)
    o["history"] = json.loads(o.get("history") or "[]")
    return o


def _stats() -> dict:
    lt = time.localtime()
    day_start = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    today = S.rows("SELECT status, platform FROM orders WHERE created_at>=?", (day_start,))
    done = S.rows("SELECT created_at, assigned_at, done_at FROM orders WHERE status=? AND done_at IS NOT NULL ORDER BY id DESC LIMIT 50", (S.DONE,))
    durations = [d["done_at"] - (d["assigned_at"] or d["created_at"]) for d in done if d["done_at"]]
    by_platform: dict[str, int] = {}
    for o in today:
        by_platform[o["platform"]] = by_platform.get(o["platform"], 0) + 1
    return {
        "today_orders": len(today),
        "today_done": sum(1 for o in today if o["status"] == S.DONE),
        "today_failed": sum(1 for o in today if o["status"] == S.FAILED),
        "today_by_platform": by_platform,
        "total_done": (S.row("SELECT COUNT(*) n FROM orders WHERE status=?", (S.DONE,)) or {"n": 0})["n"],
        "avg_delivery_min": round(sum(durations) / len(durations) / 60, 1) if durations else None,
    }


def _feed(limit: int = 40) -> list:
    items = []
    for o in S.rows("SELECT id, fruit, nick, platform, history FROM orders ORDER BY updated_at DESC LIMIT 60"):
        for ts, text in json.loads(o["history"] or "[]")[-6:]:
            items.append({"ts": ts, "order": o["id"], "fruit": o["fruit"], "platform": o["platform"], "text": text})
    for e in S.rows("SELECT * FROM events ORDER BY id DESC LIMIT 40"):
        items.append({"ts": e["ts"], "order": None, "fruit": None, "platform": e["platform"], "text": e["text"]})
    items.sort(key=lambda x: x["ts"], reverse=True)
    return items[:limit]


def _server_url() -> str:
    return f"http://{'127.0.0.1' if HOST in ('0.0.0.0', '') else HOST}:{PORT}"


def autoexec_snippet() -> str:
    return ("getgenv().AUTOGIVE = { url = \"%s\", farm = \"%s\" }\n"
            "loadstring(game:HttpGet(\"%s/script.lua\"))()") % (_server_url(), S.get_setting("farm_key"), _server_url())


class PokEmailIn(BaseModel):
    email: str
    code: str = ""


@app.post("/api/playerok/send_code", dependencies=[Depends(panel_auth)])
def playerok_send_code(body: PokEmailIn):
    try:
        playerok_auth.send_code(body.email)
    except playerok_auth.AuthError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Не удалось связаться с Playerok: {e}")
    return {"ok": True}


@app.post("/api/playerok/verify", dependencies=[Depends(panel_auth)])
def playerok_verify(body: PokEmailIn):
    try:
        r = playerok_auth.verify(body.email, body.code)
    except playerok_auth.AuthError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Не удалось связаться с Playerok: {e}")
    S.set_setting("playerok_enabled", "1")
    playerok_bot.reconnect()
    return {"ok": True, **r}


class SaikoIn(BaseModel):
    path: str = ""


@app.get("/api/saiko/find", dependencies=[Depends(panel_auth)])
def saiko_find():
    return {"dirs": launcher.find_saiko_dirs() if launcher.IS_WIN else []}


@app.post("/api/saiko/install", dependencies=[Depends(panel_auth)])
def saiko_install(body: SaikoIn):
    """Кладёт скрипт автовыдачи в автозапуск Saiko: аккаунты подключаются сами, без ключей и вставки скрипта."""
    path = body.path.strip().strip('"')
    if path and not os.path.isdir(path):
        raise HTTPException(400, f"Папки «{path}» нет")
    launcher.find_saiko_dirs(fresh=True)
    files = launcher.install_everywhere(autoexec_snippet(), path or S.get_setting("saiko_dir") or "")
    if not files:
        raise HTTPException(400, "Не нашёл Saiko. Открой Saiko и нажми ещё раз, или укажи папку, где лежит saiko.exe")
    S.set_setting("saiko_dir", path or os.path.dirname(os.path.dirname(files[0])))
    return {"ok": True, "file": "; ".join(files), "files": files}


@app.get("/api/state", dependencies=[Depends(panel_auth)])
def state():
    settings = S.all_settings()
    for k in SECRET_SETTINGS:
        settings[k] = "••••• задано" if settings.get(k) else ""
    accounts = [_public_account(a) for a in S.rows("SELECT * FROM accounts ORDER BY id")]
    stock: dict[str, int] = {}
    for a in accounts:
        if a["enabled"]:
            for f, n in a["fruits"].items():
                stock[f] = stock.get(f, 0) + n
    return {
        "server_url": _server_url(),
        "platforms": {"playerok": playerok_bot.state, "funpay": funpay_bot.state},
        "stats": _stats(),
        "feed": _feed(),
        "settings": settings,
        "accounts": accounts,
        "stock": stock,
        "rules": S.rows("SELECT * FROM rules ORDER BY id"),
        "autoreplies": S.rows("SELECT * FROM autoreplies ORDER BY id"),
        "lots": S.rows("SELECT * FROM lots ORDER BY platform, fruit, title"),
        "available": S.available(),
        "active": [_public_order(o) for o in S.rows(
            f"SELECT * FROM orders WHERE status IN ({','.join('?' * len(S.ACTIVE))}) ORDER BY id", S.ACTIVE)],
        "history": [_public_order(o) for o in S.rows(
            f"SELECT * FROM orders WHERE status NOT IN ({','.join('?' * len(S.ACTIVE))}) ORDER BY id DESC LIMIT 200", S.ACTIVE)],
        "fruit_names": sorted(fruits.FRUITS),
        "autoexec": autoexec_snippet(),
        "is_windows": launcher.IS_WIN,
    }


class AccountsIn(BaseModel):
    text: str  # строки вида "Ник", "Ник: Dragon x2, Kitsune", "Ник:Пароль" или "Ник:Пароль:Газ"
    fruit: str = ""  # фрукт для строк, где фрукт не указан ("склад с 1 газом")
    login: bool = True  # сразу войти в аккаунты с паролем через браузер


@app.post("/api/accounts", dependencies=[Depends(panel_auth)])
def add_accounts(body: AccountsIn):
    added, skipped, ignored = [], [], 0
    default_fr: dict[str, int] = {}
    if body.fruit.strip():
        if not fruits.is_known(body.fruit):
            raise HTTPException(400, f"Не знаю фрукт «{body.fruit}»")
        default_fr = {fruits.canonical(body.fruit): 1}
    logins: list[tuple[int, str, str]] = []
    unchecked: list[str] = []
    moderated: list[str] = []
    for line in body.text.splitlines():
        if not line.strip():
            continue
        cookie = launcher.extract_cookie(line)
        password = ""
        if cookie:
            before, after = line.split(cookie, 1)
            if ":" in before or "\t" in before:
                # "Ник:Пароль:Куки[:Фрукт]" — пароль отбрасываем, входим только по куки
                sep = "\t" if "\t" in before else ":"
                nick_part = before.split(sep, 1)[0].strip()
                line = nick_part + " " + cookie + " " + after.strip(" :\t")
        lp = None if cookie else fruits.parse_login_line(line)
        if lp:  # "Ник:Пароль[:Фрукт]" — пароль только для входа, в базу не попадает
            nick, password, fr = lp
            line = nick + (" " + ", ".join(f"{k} x{v}" for k, v in fr.items()) if fr else "")
        if cookie:
            line = line.replace(cookie, " ")
            if not fruits.parse_account_line(line)[0]:  # только куки без ника: узнаем ник у Roblox
                try:
                    line = launcher.whoami(cookie)["name"] + " " + line
                except launcher.AccountModerated as e:
                    skipped.append(f"{e}, ник по куки не узнать. Напиши строку как Ник:Пароль:Куки")
                    continue
                except Exception as e:  # noqa: BLE001
                    skipped.append(f"не узнал ник по куки: {e}. Напиши строку как Ник:Пароль:Куки")
                    continue
        nick, fr, unknown = fruits.parse_account_line(line)
        if not nick:
            skipped.append(f"«{line.strip()[:30]}»: не похоже на ник Roblox")
            continue
        user_id = ""
        if cookie:  # проверяем, что куки живые и от этого же аккаунта
            try:
                info = launcher.whoami(cookie)
                if info.get("name") and info["name"].lower() != nick.lower():
                    skipped.append(f"{nick}: куки от другого аккаунта ({info['name']})")
                    continue
                user_id = str(info.get("id") or "")
            except launcher.AccountModerated:
                moderated.append(nick)
            except RuntimeError as e:
                skipped.append(f"{nick}: {e}")
                continue
            except Exception as e:  # noqa: BLE001  Roblox недоступен — сохраним, проверим при запуске
                unchecked.append(f"{nick}: {e}")
        ignored += len(unknown)  # непонятные куски не сохраняем и не показываем
        ex = S.row("SELECT * FROM accounts WHERE lower(username)=lower(?)", (nick,))
        if ex:
            if not fr and default_fr and cookie:
                fr = dict(default_fr)
            if fr:  # аккаунт уже есть: обновим, что на нём лежит
                S.execute("UPDATE accounts SET fruits=? WHERE id=?", (json.dumps(fr, ensure_ascii=False), ex["id"]))
            if cookie:
                launcher.set_cookie(ex["id"], cookie, user_id)
            if password and not ex.get("roblox_cookie"):
                logins.append((ex["id"], ex["username"], password))
            if fr or cookie or password:
                added.append(f"{nick} (обновлён)")
            else:
                skipped.append(f"{nick}: уже есть")
            continue
        acc_id = S.add_account(nick, fr or dict(default_fr))
        if cookie:
            launcher.set_cookie(acc_id, cookie, user_id)
        if password:
            logins.append((acc_id, nick, password))
        added.append(nick + (" + куки" if cookie else ""))
    for nick in moderated:  # такие аккаунты не берут заказы, пока модерацию не снимут
        S.execute("UPDATE accounts SET enabled=0 WHERE lower(username)=lower(?)", (nick,))
    queued = 0
    if body.login:
        for acc_id, nick, pw in logins:
            queued += 1 if launcher.browser_login(acc_id, nick, pw) else 0
    logins.clear()
    return {"added": added, "skipped": skipped, "ignored": ignored, "logins_queued": queued,
            "unchecked": unchecked[:3], "unchecked_count": len(unchecked), "moderated": moderated}


class AccountPatch(BaseModel):
    enabled: bool | None = None
    join_link: str | None = None
    note: str | None = None
    fruits: dict[str, int] | None = None
    regenerate_key: bool = False


@app.patch("/api/accounts/{acc_id}", dependencies=[Depends(panel_auth)])
def patch_account(acc_id: int, body: AccountPatch):
    if not S.row("SELECT id FROM accounts WHERE id=?", (acc_id,)):
        raise HTTPException(404)
    if body.enabled is not None:
        S.execute("UPDATE accounts SET enabled=? WHERE id=?", (1 if body.enabled else 0, acc_id))
    if body.join_link is not None:
        S.execute("UPDATE accounts SET join_link=? WHERE id=?", (body.join_link.strip(), acc_id))
    if body.note is not None:
        S.execute("UPDATE accounts SET note=? WHERE id=?", (body.note, acc_id))
    if body.fruits is not None:
        fr = {fruits.canonical(k): int(v) for k, v in body.fruits.items() if int(v) > 0}
        S.execute("UPDATE accounts SET fruits=? WHERE id=?", (json.dumps(fr, ensure_ascii=False), acc_id))
    if body.regenerate_key:
        S.execute("UPDATE accounts SET agent_key=? WHERE id=?", (S.new_agent_key(), acc_id))
    return {"ok": True}


class CookieIn(BaseModel):
    cookie: str


@app.post("/api/accounts/{acc_id}/cookie", dependencies=[Depends(panel_auth)])
def account_cookie(acc_id: int, body: CookieIn):
    acc = S.row("SELECT * FROM accounts WHERE id=?", (acc_id,))
    if not acc:
        raise HTTPException(404)
    cookie = launcher.extract_cookie(body.cookie) or body.cookie.strip()
    try:
        info = launcher.whoami(cookie)
    except launcher.AccountModerated:  # куки рабочие, просто аккаунт под модерацией
        launcher.set_cookie(acc_id, cookie, acc.get("roblox_user_id") or "")
        S.execute("UPDATE accounts SET enabled=0 WHERE id=?", (acc_id,))
        return {"ok": True, "name": acc["username"], "warning": launcher.MODERATED_MSG + ". Аккаунт выключен до снятия модерации"}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Куки не подошли: {e}")
    if str(info.get("name", "")).lower() != acc["username"].lower():
        raise HTTPException(400, f"Это куки от аккаунта {info.get('name')}, а не {acc['username']}")
    launcher.set_cookie(acc_id, cookie, info.get("id", ""))
    return {"ok": True, "name": info.get("name")}


class LoginIn(BaseModel):
    password: str = ""


@app.post("/api/accounts/{acc_id}/browser_login", dependencies=[Depends(panel_auth)])
def account_browser_login(acc_id: int, body: LoginIn):
    acc = S.row("SELECT * FROM accounts WHERE id=?", (acc_id,))
    if not acc:
        raise HTTPException(404)
    launcher.browser_login(acc_id, acc["username"], body.password)
    return {"ok": True}


class LaunchIn(BaseModel):
    action: str  # launch | close | autolaunch_on | autolaunch_off | forget_cookie


@app.post("/api/accounts/{acc_id}/roblox", dependencies=[Depends(panel_auth)])
def account_roblox(acc_id: int, body: LaunchIn):
    if not S.row("SELECT id FROM accounts WHERE id=?", (acc_id,)):
        raise HTTPException(404)
    if body.action == "launch":
        if not launcher.IS_WIN:
            raise HTTPException(400, "Запуск Roblox работает только на Windows")
        launcher.launch_async(acc_id)
    elif body.action == "close":
        launcher.close(acc_id)
    elif body.action in ("autolaunch_on", "autolaunch_off"):
        S.execute("UPDATE accounts SET autolaunch=? WHERE id=?", (1 if body.action == "autolaunch_on" else 0, acc_id))
    elif body.action == "forget_cookie":
        launcher.close(acc_id)
        S.execute("UPDATE accounts SET roblox_cookie='' WHERE id=?", (acc_id,))
    else:
        raise HTTPException(400, "Неизвестное действие")
    return {"ok": True}


@app.delete("/api/accounts/{acc_id}", dependencies=[Depends(panel_auth)])
def delete_account(acc_id: int):
    for o in S.rows("SELECT id FROM orders WHERE account_id=? AND status=?", (acc_id, S.ASSIGNED)):
        S.update_order(o["id"], "Аккаунт удалён, заказ вернулся в очередь", status=S.QUEUED, account_id=None)
    S.execute("DELETE FROM accounts WHERE id=?", (acc_id,))
    return {"ok": True}


class RuleIn(BaseModel):
    keyword: str
    fruit: str


@app.post("/api/rules", dependencies=[Depends(panel_auth)])
def add_rule(body: RuleIn):
    if not body.keyword.strip() or not body.fruit.strip():
        raise HTTPException(400, "Заполни оба поля")
    S.execute("INSERT INTO rules(keyword,fruit) VALUES(?,?)", (body.keyword.strip(), fruits.canonical(body.fruit)))
    return {"ok": True}


@app.delete("/api/rules/{rule_id}", dependencies=[Depends(panel_auth)])
def delete_rule(rule_id: int):
    S.execute("DELETE FROM rules WHERE id=?", (rule_id,))
    return {"ok": True}


@app.get("/api/detect", dependencies=[Depends(panel_auth)])
def detect(title: str):
    return {"fruit": fruits.detect(title, logic.rules())}


class ManualOrderIn(BaseModel):
    fruit: str
    nick: str
    note: str = ""


@app.post("/api/scan", dependencies=[Depends(panel_auth)])
def scan_now():
    """Сразу проверяет оплаченные заказы на площадках и показывает, что бот решил по каждому."""
    result = {}
    for name, st in (("playerok", playerok_bot.state), ("funpay", funpay_bot.state)):
        info = {"connected": bool(st.get("running")), "error": st.get("error") or "", "total": None, "orders": []}
        hook = logic.rescan_hooks.get(name)
        if not st.get("running") or not hook:
            info["error"] = info["error"] or "площадка не подключена"
        else:
            try:
                total, _found = hook()
                info["total"] = total
            except Exception as e:  # noqa: BLE001
                info["error"] = f"не получилось запросить заказы: {e}"
        cutoff = time.time() - 15
        rep = logic.scan_report.get(name) or {}
        info["orders"] = sorted([v for v in rep.values() if v.get("ts", 0) >= cutoff], key=lambda v: v["id"], reverse=True)
        result[name] = info
    return result


@app.post("/api/orders", dependencies=[Depends(panel_auth)])
def manual_order(body: ManualOrderIn):
    nick = body.nick.strip().lstrip("@")
    if not fruits.NICK_RE.fullmatch(nick):
        raise HTTPException(400, "Неверный ник Roblox")
    oid = S.create_order("manual", None, None, body.note or "вручную", body.note or "Ручной заказ",
                         fruits.canonical(body.fruit), nick, S.QUEUED)
    return {"id": oid}


class OrderAction(BaseModel):
    action: str  # requeue | cancel | set_fruit | set_nick | done
    value: str = ""


@app.post("/api/orders/{order_id}", dependencies=[Depends(panel_auth)])
def order_action(order_id: int, body: OrderAction):
    o = S.order(order_id)
    if not o:
        raise HTTPException(404)
    a = body.action
    if a == "requeue":
        if not o["nick"] or not o["fruit"]:
            raise HTTPException(400, "Сначала укажи ник и фрукт")
        S.update_order(order_id, "Возвращён в очередь из панели", status=S.QUEUED, account_id=None, error="")
    elif a == "cancel":
        S.update_order(order_id, "Отменён в панели", status=S.CANCELLED)
    elif a == "done":
        S.update_order(order_id, "Отмечен выданным вручную", status=S.DONE, done_at=S.now())
    elif a == "set_fruit":
        logic.set_fruit(order_id, body.value)
    elif a == "set_nick":
        nick = body.value.strip().lstrip("@")
        if not fruits.NICK_RE.fullmatch(nick):
            raise HTTPException(400, "Неверный ник Roblox")
        logic.set_nick(order_id, nick)
    else:
        raise HTTPException(400, "Неизвестное действие")
    return {"ok": True}


class SettingsIn(BaseModel):
    values: dict[str, str]


@app.post("/api/settings", dependencies=[Depends(panel_auth)])
def save_settings(body: SettingsIn):
    for k, v in body.values.items():
        if k == "panel_password":
            if v:
                if len(v) < 6:
                    raise HTTPException(400, "Пароль минимум 6 символов")
                salt = secrets.token_hex(8)
                S.set_setting(k, f"{salt}${_hash(v, salt)}")
            continue
        if k in S.DEFAULT_SETTINGS:
            S.set_setting(k, v)
    return {"ok": True, "note": "Ключи площадок и прокси применятся после перезапуска start.bat"}


# ---------------- автоответы ----------------
class AutoreplyIn(BaseModel):
    keywords: str
    answer: str
    enabled: bool = True


@app.post("/api/autoreplies", dependencies=[Depends(panel_auth)])
def add_autoreply(body: AutoreplyIn):
    if not body.keywords.strip() or not body.answer.strip():
        raise HTTPException(400, "Заполни слова и ответ")
    S.execute("INSERT INTO autoreplies(keywords,answer,enabled) VALUES(?,?,?)", (body.keywords.strip(), body.answer.strip(), int(body.enabled)))
    return {"ok": True}


@app.put("/api/autoreplies/{rid}", dependencies=[Depends(panel_auth)])
def edit_autoreply(rid: int, body: AutoreplyIn):
    S.execute("UPDATE autoreplies SET keywords=?, answer=?, enabled=? WHERE id=?", (body.keywords.strip(), body.answer.strip(), int(body.enabled), rid))
    return {"ok": True}


@app.delete("/api/autoreplies/{rid}", dependencies=[Depends(panel_auth)])
def delete_autoreply(rid: int):
    S.execute("DELETE FROM autoreplies WHERE id=?", (rid,))
    return {"ok": True}


@app.get("/api/autoreply_test", dependencies=[Depends(panel_auth)])
def autoreply_test(text: str):
    r = logic.match_autoreply(text)
    return {"match": r}


# ---------------- Telegram ----------------
class TgIn(BaseModel):
    token: str = ""


@app.post("/api/telegram/find_chat", dependencies=[Depends(panel_auth)])
def tg_find_chat(body: TgIn):
    if body.token.strip():
        S.set_setting("tg_token", body.token.strip())
    try:
        chat = tg.find_chat()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e))
    S.set_setting("tg_chat_id", chat["id"])
    return chat


@app.post("/api/telegram/test", dependencies=[Depends(panel_auth)])
def tg_test():
    try:
        tg.send_now("✅ Уведомления автовыдачи работают")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Не отправилось: {e}")
    return {"ok": True}


# ---------------- API для скрипта в игре ----------------
# Всё через GET с параметрами: так работает даже game:HttpGet, если в executor'е нет request().
def agent(key: str) -> dict:
    acc = S.account_by_key(key)
    if not acc:
        raise HTTPException(403, "Неверный ключ аккаунта")
    return acc


@app.get("/agent/poll")
def agent_poll(key: str, want: int = 0, fruits_json: str = "", place: str = "", server: str = "",
               status: str = "", user: str = "", wait: int = 10):
    acc = agent(key)
    fr = None
    if fruits_json:
        try:
            fr = json.loads(fruits_json)
        except ValueError:
            fr = None
    logic.heartbeat(acc, fr, place, server, status)
    acc = S.account_by_key(key)
    warn = ""
    if user and user.lower() != acc["username"].lower():
        warn = f"Ключ выдан для {acc['username']}, а в игре {user}"
    job = logic.claim(acc, wait) if want and not warn else logic.current_job(acc)
    return JSONResponse({
        "ok": True,
        "account": acc["username"],
        "warn": warn,
        "order": {"id": job["id"], "fruit": job["fruit"], "nick": job["nick"], "status": job["status"],
                  "mode": job.get("join_mode") or S.TO_BOT, "offer": logic.offer_list(job),
                  "eat": S.get_setting("offer_eat") == "1"} if job else None,
        "tables": _tables().get(str(place), []) if place else [],
    })


def _tables() -> dict:
    try:
        d = json.loads(S.get_setting("table_positions") or "{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


@app.get("/agent/save_table")
def agent_save_table(key: str, place: str, x: float, y: float, z: float):
    """Кнопка «Запомнить стол» в игре: координаты стола для этого моря, общие для всех аккаунтов."""
    agent(key)
    place = re.sub(r"\D", "", place)[:20]
    if not place:
        raise HTTPException(400, "нет place")
    d = _tables()
    lst = d.setdefault(place, [])
    p = [round(x, 1), round(y, 1), round(z, 1)]
    if not any(abs(q[0] - p[0]) < 4 and abs(q[1] - p[1]) < 4 and abs(q[2] - p[2]) < 4 for q in lst):
        lst.append(p)  # тот же стол второй раз не добавляем
    d[place] = lst[-30:]
    S.set_setting("table_positions", json.dumps(d))
    return {"ok": True, "count": len(d[place])}


@app.get("/agent/whoami")
def agent_whoami(farm: str, user: str):
    """Автозапуск: скрипт знает только общий ключ фермы и свой ник, а ключ аккаунта получает здесь."""
    fk = S.get_setting("farm_key")
    if not fk or not secrets.compare_digest(farm, fk):
        raise HTTPException(403, "Неверный ключ фермы")
    acc = S.row("SELECT * FROM accounts WHERE lower(username)=lower(?)", (user.strip(),))
    if not acc:
        if S.get_setting("auto_register") != "1" or not fruits.NICK_RE.match(user.strip()):
            raise HTTPException(404, f"Аккаунта {user} нет в панели")
        acc_id = S.add_account(user.strip(), {})  # что лежит на аккаунте, скрипт пришлёт сам
        log.info("Аккаунт %s подключился сам", user.strip())
        acc = S.row("SELECT * FROM accounts WHERE id=?", (acc_id,))
    return {"key": acc["agent_key"], "account": acc["username"]}


@app.get("/agent/target")
def agent_target(key: str, order: int):
    """Для режима «бот заходит к покупателю»: на каком сервере покупатель."""
    return logic.buyer_target(agent(key), order)


@app.get("/agent/switch_to_bot")
def agent_switch(key: str, order: int, reason: str = ""):
    return {"ok": logic.switch_to_bot(agent(key), order, reason[:200])}


@app.get("/agent/report")
def agent_report(key: str, order: int, status: str, msg: str = ""):
    acc = agent(key)
    ok = logic.report(acc, order, status, msg[:300])
    return {"ok": ok}


# ---------------- статика ----------------
@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"))


@app.get("/script.lua")
def script_loader(request: Request):
    """Скрипт для executor'а прямо с этого сервера (последняя версия из папки проекта).
    Если Roblox запущен на этом же компьютере, в скрипт сразу подставляются адрес сервера и ключ фермы:
    аккаунт подключается к выдаче сам, без ключа и кнопок."""
    path = os.path.abspath(os.path.join(os.path.dirname(STATIC), "..", "auto_give_fruit.lua"))
    with open(path, encoding="utf-8") as f:
        body = f.read()
    host = request.client.host if request.client else ""
    if host in ("127.0.0.1", "::1", "localhost") and S.get_setting("farm_key"):
        head = ("do local g = (type(getgenv) == \"function\" and getgenv()) or _G\n"
                "if type(g.AUTOGIVE) ~= \"table\" then g.AUTOGIVE = { url = %s, farm = %s } end end\n") % (
                    json.dumps(_server_url()), json.dumps(S.get_setting("farm_key")))
        body = head + body
    return PlainTextResponse(body, media_type="text/plain; charset=utf-8")


def _maintenance_loop():
    while True:
        try:
            logic.maintenance()
        except Exception:  # noqa: BLE001
            log.exception("maintenance")
        time.sleep(10)


def main():
    S.conn()
    S.seed_defaults()
    tg.start()
    launcher.start()
    launcher.snippet_fn = autoexec_snippet
    threading.Thread(target=launcher.refresh_autoexec, args=("",), daemon=True).start()
    threading.Thread(target=_maintenance_loop, daemon=True).start()
    playerok_bot.start()
    funpay_bot.start()
    log.info("Панель: http://%s:%s", "127.0.0.1" if HOST == "0.0.0.0" else HOST, PORT)
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
