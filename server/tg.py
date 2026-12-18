"""Уведомления продавцу в Telegram через своего бота (токен от @BotFather)."""
import json
import logging
import queue
import threading
import time
import urllib.parse
import urllib.request

import store as S

log = logging.getLogger("autogive.tg")
_q: "queue.Queue[str]" = queue.Queue(maxsize=500)
_last: dict[str, float] = {}

# Виды уведомлений -> настройка, которая их включает
KINDS = {"new": "tg_on_new", "done": "tg_on_done", "problem": "tg_on_problem", "stock": "tg_on_stock"}


def _api(method: str, params: dict | None = None, token: str | None = None) -> dict:
    token = token or S.get_setting("tg_token").strip()
    if not token:
        raise RuntimeError("Не задан токен бота Telegram")
    data = urllib.parse.urlencode(params or {}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=data)
    with urllib.request.urlopen(req, timeout=15) as r:
        res = json.loads(r.read().decode())
    if not res.get("ok"):
        raise RuntimeError(res.get("description") or "Telegram вернул ошибку")
    return res["result"]


def notify(kind: str, text: str, dedupe_key: str | None = None, dedupe_sec: int = 600):
    """Ставит уведомление в очередь. dedupe_key: не повторять одно и то же чаще dedupe_sec."""
    if not S.get_setting("tg_token") or not S.get_setting("tg_chat_id"):
        return
    if S.get_setting(KINDS.get(kind, "tg_on_problem")) != "1":
        return
    if dedupe_key:
        now = time.time()
        if now - _last.get(dedupe_key, 0) < dedupe_sec:
            return
        _last[dedupe_key] = now
    try:
        _q.put_nowait(text)
    except queue.Full:
        pass


def send_now(text: str):
    _api("sendMessage", {"chat_id": S.get_setting("tg_chat_id").strip(), "text": text, "disable_web_page_preview": "true"})


def find_chat() -> dict:
    """Ищет чат, где человек последним написал боту (/start). Возвращает {id, name}."""
    updates = _api("getUpdates", {"limit": 50, "timeout": 0})
    for u in reversed(updates):
        msg = u.get("message") or u.get("my_chat_member") or {}
        chat = msg.get("chat")
        if chat:
            name = chat.get("title") or " ".join(x for x in [chat.get("first_name"), chat.get("last_name")] if x) or chat.get("username") or ""
            return {"id": str(chat["id"]), "name": name}
    raise RuntimeError("Бот ещё не получал сообщений. Открой своего бота в Telegram, нажми Start и попробуй снова.")


def _worker():
    while True:
        text = _q.get()
        for attempt in range(3):
            try:
                send_now(text)
                break
            except Exception as e:  # noqa: BLE001
                log.warning("Telegram: %s", e)
                time.sleep(5 * (attempt + 1))
        time.sleep(0.5)


def start():
    threading.Thread(target=_worker, daemon=True, name="telegram").start()
