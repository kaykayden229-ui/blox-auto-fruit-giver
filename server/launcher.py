"""Запуск аккаунтов Roblox по куки (только Windows) и перезапуск при вылете.

Как это работает:
  1. По куки .ROBLOSECURITY берём одноразовый билет входа у Roblox.
  2. Открываем ссылку roblox-player:… с этим билетом и нужным местом (Blox Fruits или приватный сервер).
  3. Чтобы окон Roblox могло быть несколько, сервер держит «одиночный» мьютекс Roblox
     (так делают Bloxstrap и Roblox Account Manager). Roblox, открытый ДО сервера, это ломает.
  4. Скрипт в игре запускается автозапуском Saiko и сам включает автовыдачу.
  5. Если аккаунт пропал со связи дольше restart_after секунд, окно закрывается и аккаунт заходит заново.
"""
import json
import logging
import os
import random
import re
import subprocess
import sys
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import store as S
import tg
import vault

log = logging.getLogger("autogive.launcher")
IS_WIN = sys.platform == "win32"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
# .ROBLOSECURITY: "_|WARNING:...|_" + токен (hex или base64). Двоеточие в токене не встречается,
# поэтому строка "Ник:Пароль:Куки:Фрукт" разбирается правильно.
COOKIE_RE = re.compile(r"(_\|WARNING:[^|\s]*\|_[^\s;:\"'<>,]+)")

# acc_id -> {"pid": int|None, "launched_at": float, "status": str, "error": str}
procs: dict[int, dict] = {}
_lock = threading.Lock()
_last_launch = 0.0
_backoff_until = 0.0
_login_jobs: dict[int, str] = {}


class RateLimited(Exception):
    pass


# ---------------- куки ----------------
def extract_cookie(text: str) -> str | None:
    m = COOKIE_RE.search(text or "")
    return m.group(1) if m else None


def get_cookie(acc: dict) -> str:
    try:
        return vault.decrypt(acc.get("roblox_cookie") or "")
    except Exception:  # noqa: BLE001
        return ""


def set_cookie(acc_id: int, cookie: str, user_id: str = ""):
    S.execute("UPDATE accounts SET roblox_cookie=?, roblox_user_id=? WHERE id=?", (vault.encrypt(cookie), str(user_id or ""), acc_id))


def _request(url: str, cookie: str, data: bytes | None = None, csrf: str | None = None, method: str = "GET"):
    headers = {"Cookie": f".ROBLOSECURITY={cookie}", "User-Agent": UA, "Referer": "https://www.roblox.com/",
               "Origin": "https://www.roblox.com", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if csrf:
        headers["X-CSRF-TOKEN"] = csrf
    return opener().open(urllib.request.Request(url, data=data, headers=headers, method=method), timeout=15)


def opener():
    """urllib с прокси из настроек (Roblox в РФ заблокирован, запросы можно пустить через VPN/прокси)."""
    proxy = (S.get_setting("roblox_proxy") or "").strip()
    if proxy:
        if "://" not in proxy:
            proxy = "http://" + proxy
        return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener()


MODERATED_MSG = "аккаунт под модерацией Roblox (бан или предупреждение)"


class AccountModerated(Exception):
    """Roblox ответил «User is moderated»: куки рабочие, но на аккаунте модерация."""


def _http_body(e) -> str:
    try:
        return e.read(300).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return ""


class RobloxUnreachable(Exception):
    """Roblox не ответил по-нормальному (блокировка, VPN, Cloudflare). Куки при этом могут быть рабочими."""


def whoami(cookie: str) -> dict:
    """{'id': ..., 'name': ...} аккаунта, которому принадлежит куки."""
    try:
        with _request("https://users.roblox.com/v1/users/authenticated", cookie) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise RuntimeError("куки недействительны или устарели") from e
        body = _http_body(e)
        if "moderated" in body.lower():
            raise AccountModerated(MODERATED_MSG) from e
        hint = " (похоже, Roblox заблокирован в этой сети: включи VPN или укажи прокси в настройках)" if e.code in (403, 451) else ""
        raise RobloxUnreachable(f"Roblox ответил {e.code}{hint}{': ' + body[:120] if body else ''}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RobloxUnreachable(f"нет связи с Roblox ({e}): включи VPN или укажи прокси в настройках") from e


def presence(cookie: str, user_id: str) -> dict:
    """Где сейчас пользователь Roblox. gameId есть, только если он разрешил присоединяться к себе."""
    url = "https://presence.roblox.com/v1/presence/users"
    body = json.dumps({"userIds": [int(user_id)]}).encode()
    csrf = None
    for _ in range(2):
        try:
            with _request(url, cookie, body, csrf, "POST") as r:
                data = json.loads(r.read().decode())
            return (data.get("userPresences") or [{}])[0]
        except urllib.error.HTTPError as e:
            if e.code == 403 and e.headers.get("x-csrf-token") and not csrf:
                csrf = e.headers.get("x-csrf-token")
                continue
            raise RuntimeError(f"Roblox ответил {e.code}") from e
    return {}


def auth_ticket(cookie: str) -> str:
    url = "https://auth.roblox.com/v1/authentication-ticket"
    csrf = None
    for _ in range(3):
        try:
            with _request(url, cookie, b"{}", csrf, "POST") as r:
                ticket = r.headers.get("rbx-authentication-ticket")
            if ticket:
                return ticket
            raise RuntimeError("Roblox не выдал билет входа")
        except urllib.error.HTTPError as e:
            if e.code == 403 and e.headers.get("x-csrf-token") and csrf != e.headers.get("x-csrf-token"):
                csrf = e.headers.get("x-csrf-token")
                continue
            if e.code == 401:
                raise RuntimeError("куки устарели: войди в аккаунт заново") from e
            if e.code == 429:
                raise RateLimited() from e
            body = _http_body(e)
            if "moderated" in body.lower():
                raise RuntimeError(MODERATED_MSG) from e
            raise RuntimeError(f"Roblox ответил {e.code}{': ' + body[:120] if body else ''}") from e
    raise RuntimeError("не удалось получить билет входа")


# ---------------- запуск ----------------
def _private_code(link: str) -> str | None:
    m = re.search(r"privateServerLinkCode=([\w-]+)", link or "")
    return m.group(1) if m else None


def launch_uri(ticket: str, place_id: str, link_code: str | None = None) -> str:
    bt = str(random.randint(10**11, 10**12 - 1))
    if link_code:
        pl = (f"https://www.roblox.com/Game/PlaceLauncher.ashx?request=RequestPrivateGame&placeId={place_id}"
              f"&linkCode={link_code}")
    else:
        pl = (f"https://www.roblox.com/Game/PlaceLauncher.ashx?request=RequestGame&browserTrackerId={bt}"
              f"&placeId={place_id}&isPlayTogetherGame=false")
    return ("roblox-player:1+launchmode:play+gameinfo:" + ticket + "+launchtime:" + str(int(time.time() * 1000))
            + "+placelauncherurl:" + urllib.parse.quote(pl, safe="") + "+browsertrackerid:" + bt
            + "+robloxLocale:ru_ru+gameLocale:ru_ru+channel:")


def _roblox_pids() -> set[int]:
    try:
        import psutil
    except ImportError:
        return set()
    out = set()
    for p in psutil.process_iter(["name"]):
        if (p.info.get("name") or "").lower() == "robloxplayerbeta.exe":
            out.add(p.pid)
    return out


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        import psutil
        return psutil.pid_exists(pid) and psutil.Process(pid).name().lower() == "robloxplayerbeta.exe"
    except Exception:  # noqa: BLE001
        return False


def close(acc_id: int):
    info = procs.get(acc_id) or {}
    pid = info.get("pid")
    if pid_alive(pid):
        try:
            import psutil
            psutil.Process(pid).terminate()
        except Exception as e:  # noqa: BLE001
            log.warning("Не закрылось окно %s: %s", pid, e)
    procs[acc_id] = {**info, "pid": None, "status": "закрыт"}


def launch(acc_id: int) -> str:
    """Запускает аккаунт. Возвращает текст статуса или бросает исключение."""
    global _last_launch, _backoff_until
    if not IS_WIN:
        raise RuntimeError("Запуск Roblox работает только на Windows")
    acc = S.row("SELECT * FROM accounts WHERE id=?", (acc_id,))
    if not acc:
        raise RuntimeError("аккаунт не найден")
    cookie = get_cookie(acc)
    if not cookie:
        raise RuntimeError("нет куки: вставь куки или войди через браузер")
    with _lock:
        now = time.time()
        if now < _backoff_until:
            raise RuntimeError(f"Roblox просит подождать, повтор через {int(_backoff_until - now)} c")
        gap = float(S.get_setting("launch_gap") or 10)
        if now - _last_launch < gap:
            time.sleep(gap - (now - _last_launch))
        if pid_alive((procs.get(acc_id) or {}).get("pid")):
            close(acc_id)
            time.sleep(2)
        try:
            ticket = auth_ticket(cookie)
        except RateLimited:
            _backoff_until = time.time() + 90
            raise RuntimeError("Roblox ограничил частоту входов, подожду 90 c") from None
        place = re.sub(r"\D", "", S.get_setting("launch_place_id") or "") or "2753915549"
        before = _roblox_pids()
        os.startfile(launch_uri(ticket, place, _private_code(acc.get("join_link") or "")))  # noqa: S606
        _last_launch = time.time()
        procs[acc_id] = {"pid": None, "launched_at": _last_launch, "status": "запускается", "error": ""}
    # ждём, какой процесс появится
    for _ in range(40):
        time.sleep(1)
        new = _roblox_pids() - before - {p.get("pid") for p in procs.values() if p.get("pid")}
        if new:
            procs[acc_id]["pid"] = min(new)
            procs[acc_id]["status"] = "запущен"
            return "запущен"
    procs[acc_id]["status"] = "запущен (окно не найдено)"
    return procs[acc_id]["status"]


def launch_async(acc_id: int):
    def run():
        try:
            launch(acc_id)
        except Exception as e:  # noqa: BLE001
            procs[acc_id] = {**procs.get(acc_id, {}), "status": "ошибка", "error": str(e)}
            log.warning("Запуск аккаунта %s: %s", acc_id, e)
    threading.Thread(target=run, daemon=True).start()


# ---------------- мьютекс для нескольких окон ----------------
def hold_singleton():
    if not IS_WIN:
        return

    def run():
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateEventW.restype = ctypes.c_void_p
        h = k32.CreateMutexW(None, True, "ROBLOX_singletonMutex")
        if k32.GetLastError() == 183:
            k32.WaitForSingleObject(ctypes.c_void_p(h), 0)
        k32.CreateEventW(None, True, False, "ROBLOX_singletonEvent")
        while True:
            time.sleep(3600)

    threading.Thread(target=run, daemon=True, name="RobloxSingletonHolder").start()


# ---------------- вход через браузер ----------------
# Входы идут строго по одному: одно окно браузера за раз, чтобы Roblox не ругался и человеку
# было понятно, где решать капчу. Пароли живут только в этой очереди в памяти и после входа забываются.
_login_queue: "queue.Queue[tuple[int, str, str]]" = queue.Queue()
_login_worker_started = False
_login_worker_lock = threading.Lock()


def login_status(acc_id: int) -> str:
    return _login_jobs.get(acc_id, "")


def browser_login(acc_id: int, username: str, password: str = "") -> bool:
    """Ставит аккаунт в очередь на вход. Возвращает False, если он уже в очереди."""
    global _login_worker_started
    st = _login_jobs.get(acc_id, "")
    if st.startswith("в очереди") or st.startswith("открываю") or st.startswith("жду вход"):
        return False
    _login_jobs[acc_id] = "в очереди на вход"
    _login_queue.put((acc_id, username, password))
    with _login_worker_lock:
        if not _login_worker_started:
            _login_worker_started = True
            threading.Thread(target=_login_worker, daemon=True, name="roblox-login").start()
    return True


def _login_worker():
    while True:
        acc_id, username, password = _login_queue.get()
        try:
            _do_login(acc_id, username, password)
        finally:
            password = ""  # noqa: F841  пароль больше не нужен
            _login_queue.task_done()
            time.sleep(3)


def _do_login(acc_id: int, username: str, password: str):
    """Открывает окно Chrome со страницей входа Roblox. Логин и пароль подставляются, капчу и код
    подтверждения человек вводит сам. Пароль нигде не сохраняется, сохраняется только куки."""
    _login_jobs[acc_id] = "открываю браузер"
    drv = None
    try:
        from selenium import webdriver
        from selenium.webdriver.common.by import By

        opts = webdriver.ChromeOptions()
        opts.add_argument("--incognito")
        drv = webdriver.Chrome(options=opts)
        drv.get("https://www.roblox.com/login")
        time.sleep(3)
        try:
            drv.find_element(By.ID, "login-username").send_keys(username)
            if password:
                drv.find_element(By.ID, "login-password").send_keys(password)
                drv.find_element(By.ID, "login-button").click()
        except Exception:  # noqa: BLE001
            pass
        _login_jobs[acc_id] = "жду вход: реши капчу или введи код в окне браузера"
        deadline = time.time() + 300
        while time.time() < deadline:
            c = drv.get_cookie(".ROBLOSECURITY")
            if c and c.get("value"):
                try:
                    info = whoami(c["value"])
                except AccountModerated:
                    set_cookie(acc_id, c["value"])
                    S.execute("UPDATE accounts SET enabled=0 WHERE id=?", (acc_id,))
                    _login_jobs[acc_id] = f"вошёл, но {MODERATED_MSG}: аккаунт выключен до снятия модерации"
                    return
                if info.get("name") and info["name"].lower() != username.lower():
                    _login_jobs[acc_id] = f"ошибка: вошли в другой аккаунт ({info['name']}), куки не сохранены"
                    return
                set_cookie(acc_id, c["value"], info.get("id", ""))
                _login_jobs[acc_id] = f"готово: вошёл как {info.get('name')}"
                return
            time.sleep(2)
        _login_jobs[acc_id] = "не дождался входа за 5 минут"
    except Exception as e:  # noqa: BLE001
        _login_jobs[acc_id] = f"ошибка: {e}"
    finally:
        if drv is not None:
            try:
                drv.quit()
            except Exception:  # noqa: BLE001
                pass


# ---------------- автозапуск Saiko ----------------
AUTOEXEC_NAMES = ("autoexec", "AutoExec", "autoexecute", "auto-exec")
_saiko_cache: tuple[float, list[str]] = (0.0, [])


def _autoexec_dir(base: str) -> str | None:
    for n in AUTOEXEC_NAMES:
        p = os.path.join(base, n)
        if os.path.isdir(p):
            return p
    return None


def find_saiko_dirs() -> list[str]:
    """Ищет папку Saiko в обычных местах (Рабочий стол, Загрузки, Документы, AppData). Не глубже 3 уровней."""
    global _saiko_cache
    if time.time() - _saiko_cache[0] < 60:
        return _saiko_cache[1]
    home = os.path.expanduser("~")
    roots = [os.path.join(home, x) for x in ("Desktop", "Downloads", "Documents", "OneDrive\\Desktop",
                                               "OneDrive\\Рабочий стол", "Рабочий стол")]
    roots += [os.environ.get(x, "") for x in ("LOCALAPPDATA", "APPDATA", "ProgramFiles", "ProgramFiles(x86)")]
    found: list[str] = []
    for root in [r for r in roots if r and os.path.isdir(r)]:
        base_depth = root.rstrip("\\/").count(os.sep)
        for dirpath, dirnames, _ in os.walk(root):
            if dirpath.count(os.sep) - base_depth >= 3:
                dirnames[:] = []
            if "saiko" in os.path.basename(dirpath).lower() and dirpath not in found:
                found.append(dirpath)
                dirnames[:] = []
            elif len(found) >= 10:
                break
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d.lower() not in ("node_modules", "windows", "$recycle.bin")]
    found.sort(key=lambda d: (_autoexec_dir(d) is None, len(d)))
    _saiko_cache = (time.time(), found)
    return found


def install_autoexec(base: str, snippet: str) -> str:
    """Кладёт строки автовыдачи в autoexec Saiko. Если папки autoexec нет, создаёт её."""
    if not os.path.isdir(base):
        raise RuntimeError(f"папки «{base}» нет")
    target = _autoexec_dir(base) or os.path.join(base, "autoexec")
    os.makedirs(target, exist_ok=True)
    file = os.path.join(target, "autogive.lua")
    with open(file, "w", encoding="utf-8") as f:
        f.write("-- Автовыдача: этот файл создала панель. Не публикуй его: здесь ключ фермы.\n" + snippet + "\n")
    return file


def refresh_autoexec(snippet: str):
    """При запуске сервера обновляем файл в autoexec (вдруг поменялся адрес или ключ фермы)."""
    base = S.get_setting("saiko_dir")
    if base and os.path.isdir(base):
        try:
            install_autoexec(base, snippet)
        except Exception as e:  # noqa: BLE001
            log.warning("Не обновил автозапуск Saiko: %s", e)


# ---------------- сторож ----------------
def _has_fruit(acc: dict) -> bool:
    return any(int(n or 0) > 0 for n in S.account_fruits(acc).values())


def _demand() -> dict[str, int]:
    """Сколько заказов ждут каждый фрукт. Считаем и тех, кто ещё пишет ник: аккаунт успеет загрузиться."""
    out: dict[str, int] = {}
    for o in S.rows("SELECT fruit FROM orders WHERE fruit IS NOT NULL AND account_id IS NULL AND status IN (?,?,?,?)",
                    (S.AWAITING_NICK, S.AWAITING_MODE, S.AWAITING_OFFER, S.QUEUED)):
        out[o["fruit"]] = out.get(o["fruit"], 0) + 1
    return out


def _busy(acc: dict) -> bool:
    return bool(S.row("SELECT id FROM orders WHERE account_id=? AND status IN (?,?) LIMIT 1",
                      (acc["id"], S.ASSIGNED, S.TRADING)))


def _try_launch(acc: dict, reason: str):
    try:
        log.info("Запускаю %s: %s", acc["username"], reason)
        launch(acc["id"])
    except Exception as e:  # noqa: BLE001
        procs[acc["id"]] = {**procs.get(acc["id"], {}), "status": "ошибка", "error": str(e), "launched_at": time.time()}
        tg.notify("problem", f"❗ Не запустился {acc['username']}: {e}",
                  dedupe_key=f"launchfail:{acc['id']}", dedupe_sec=3600)


def _tick_always(accs: list[dict], restart_after: float):
    only_fruit = S.get_setting("launch_only_with_fruit") == "1"
    for acc in accs:
        if S.account_online(acc) or (only_fruit and not _has_fruit(acc)):
            continue
        info = procs.get(acc["id"]) or {}
        if time.time() - (info.get("launched_at") or 0) < restart_after:
            continue  # ещё загружается
        if info.get("launched_at"):
            tg.notify("problem", f"🔄 Аккаунт {acc['username']} без связи, перезапускаю",
                      dedupe_key=f"restart:{acc['id']}", dedupe_sec=1800)
        _try_launch(acc, "держу в игре")


def _tick_on_demand(accs: list[dict], restart_after: float):
    """Полная автовыдача: пришёл заказ — запускаем аккаунт с этим фруктом, выдал и без дела — закрываем."""
    now = time.time()
    need = _demand()
    idle_close = float(S.get_setting("idle_close") or 300)
    # кто уже может закрыть спрос: в сети и свободен, или запускается прямо сейчас
    for acc in accs:
        info = procs.get(acc["id"]) or {}
        have = [f for f, n in S.account_fruits(acc).items() if n > 0]
        online, busy = S.account_online(acc), _busy(acc)
        starting = not online and now - (info.get("launched_at") or 0) < restart_after and info.get("status") != "ошибка"
        wanted = next((f for f in have if need.get(f, 0) > 0), None)
        if busy or wanted:
            info["busy_at"] = now
            procs[acc["id"]] = {**procs.get(acc["id"], {}), **info}
        if wanted and not busy and (online or starting):
            need[wanted] -= 1
    # не хватает аккаунтов — запускаем
    for acc in accs:
        if not any(v > 0 for v in need.values()):
            break
        info = procs.get(acc["id"]) or {}
        if S.account_online(acc) or now - (info.get("launched_at") or 0) < restart_after:
            continue
        have = [f for f, n in S.account_fruits(acc).items() if n > 0]
        wanted = next((f for f in have if need.get(f, 0) > 0), None)
        if not wanted:
            continue
        need[wanted] -= 1
        _try_launch(acc, f"заказ на {wanted}")
        procs[acc["id"]]["busy_at"] = time.time()
    for acc in accs:
        h = launch_hint(acc)
        if h:
            info = procs.get(acc["id"]) or {}
            if not info.get("hint_sent"):
                procs[acc["id"]] = {**info, "hint_sent": True}
                log.warning("%s: %s", acc["username"], h)
                tg.notify("problem", f"⚠️ {acc['username']}: {h}", dedupe_key=f"hint:{acc['id']}", dedupe_sec=3600)
    # без дела — закрываем окно, которое мы сами открыли
    for acc in accs:
        info = procs.get(acc["id"]) or {}
        if not pid_alive(info.get("pid")):
            continue
        if now - (info.get("busy_at") or info.get("launched_at") or now) > idle_close and not _busy(acc):
            log.info("Закрываю %s: заказов на его фрукт нет", acc["username"])
            close(acc["id"])
            procs[acc["id"]]["status"] = "закрыт (нет заказов)"


def watchdog():
    while True:
        try:
            if IS_WIN and S.get_setting("autolaunch_enabled") == "1":
                restart_after = float(S.get_setting("restart_after") or 180)
                accs = S.rows("SELECT * FROM accounts WHERE enabled=1 AND autolaunch=1 AND roblox_cookie!=''")
                if S.get_setting("launch_mode") == "always":
                    _tick_always(accs, restart_after)
                else:
                    _tick_on_demand(accs, restart_after)
        except Exception:  # noqa: BLE001
            log.exception("watchdog")
        time.sleep(10)


def start():
    hold_singleton()
    threading.Thread(target=watchdog, daemon=True, name="launcher").start()


def launch_hint(acc: dict) -> str:
    """Почему запущенный аккаунт так и не вышел на связь (подсказка в панели)."""
    info = procs.get(acc["id"]) or {}
    started = info.get("launched_at") or 0
    if not started or info.get("status") in ("ошибка", "закрыт", "закрыт (нет заказов)"):
        return ""
    if (acc.get("last_seen") or 0) >= started or time.time() - started < 90:
        return ""
    if pid_alive(info.get("pid")):
        return ("Roblox открыт, но скрипт не подключился: Saiko не внедрился в игру или нет автозапуска. "
                "Включи в Saiko auto attach и нажми «Подключить Saiko»")
    return ("Roblox закрылся после запуска: аккаунт мог не пустить в игру (модерация/бан, ошибка Roblox). "
            "Нажми «Запустить» и посмотри, что пишет Roblox")


def status(acc: dict) -> dict:
    info = procs.get(acc["id"]) or {}
    return {
        "has_cookie": bool(acc.get("roblox_cookie")),
        "status": info.get("status", ""),
        "error": info.get("error", ""),
        "pid": info.get("pid") if pid_alive(info.get("pid")) else None,
        "login": _login_jobs.get(acc["id"], ""),
        "hint": launch_hint(acc),
    }
