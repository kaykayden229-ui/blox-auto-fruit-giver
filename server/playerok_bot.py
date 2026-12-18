"""Подключение к Playerok через неофициальную библиотеку PlayerokAPI (https://github.com/alleexxeeyy/PlayerokAPI).

Слушает новые сделки и сообщения, отправляет сообщения из outbox и отмечает сделки выполненными.
"""
import json
import logging
import threading
import time
import traceback

import logic
import store as S

log = logging.getLogger("autogive.playerok")
PLATFORM = "playerok"

state = {"running": False, "username": "", "error": "", "started_at": 0.0}


def _save_cookies(cookies: dict):
    try:
        S.set_setting("playerok_cookies", "; ".join(f"{k}={v}" for k, v in cookies.items() if v))
        log.info("Playerok обновил cookies, сохранил")
    except Exception:  # noqa: BLE001
        log.exception("Не удалось сохранить cookies")


def _session_ended():
    state["error"] = "Playerok завершил сессию: зайди на сайт заново и вставь новые cookies в настройках панели"
    log.error(state["error"])


def _connect():
    from playerokapi.account import Account

    cookies = S.get_setting("playerok_cookies").strip()
    if not cookies:
        raise RuntimeError("Не заданы cookies Playerok (Настройки в панели)")
    if "=" not in cookies:
        cookies = f"token={cookies}"  # вставили только значение token
    acc = Account(
        cookies=cookies,
        user_agent=S.get_setting("playerok_user_agent").strip(),
        proxy=S.get_setting("playerok_proxy").strip() or None,
        on_cookies_update=_save_cookies,
        on_session_ended=_session_ended,
    ).get()
    return acc


def _handle_event(acc, event):
    from playerokapi.enums import EventTypes

    t = event.type
    if t is EventTypes.NEW_DEAL:
        deal = event.deal
        buyer = getattr(deal, "user", None)
        if buyer is not None and getattr(buyer, "id", None) == acc.id:
            return  # это наша собственная покупка
        item = getattr(deal, "item", None)
        title = getattr(item, "name", "") or ""
        chat_id = event.chat.id if event.chat else (deal.chat.id if getattr(deal, "chat", None) else None)
        logic.on_new_order(PLATFORM, deal.id, chat_id, getattr(buyer, "username", "") or "", title)
    elif t is EventTypes.NEW_MESSAGE:
        msg = event.message
        if not msg or not msg.text or not msg.user or msg.user.id == acc.id:
            return
        if msg.text.startswith("{{") and msg.text.endswith("}}"):
            return  # системное сообщение Playerok
        logic.on_buyer_message(PLATFORM, event.chat.id, msg.text)
    elif t is EventTypes.DEAL_ROLLED_BACK:
        logic.on_order_cancelled(PLATFORM, event.deal.id, "возврат средств на Playerok")


def _outbox_worker(acc, stop: threading.Event):
    from playerokapi.enums import ItemDealStatuses

    while not stop.is_set():
        try:
            for m in S.rows("SELECT * FROM outbox WHERE platform=? AND sent_at IS NULL AND tries<5 ORDER BY id LIMIT 10", (PLATFORM,)):
                try:
                    acc.send_message(chat_id=m["chat_id"], text=m["text"])
                    S.execute("UPDATE outbox SET sent_at=? WHERE id=?", (S.now(), m["id"]))
                except Exception as e:  # noqa: BLE001
                    S.execute("UPDATE outbox SET tries=tries+1, error=? WHERE id=?", (str(e)[:300], m["id"]))
                    log.warning("Не отправилось сообщение #%s: %s", m["id"], e)
                time.sleep(1.2)  # не спамим площадку
            if S.get_setting("playerok_mark_sent") == "1":
                for a in S.rows("SELECT * FROM actions WHERE platform=? AND done_at IS NULL AND tries<5 ORDER BY id LIMIT 5", (PLATFORM,)):
                    p = json.loads(a["payload"])
                    try:
                        if a["kind"] == "mark_sent":
                            acc.update_deal(p["external_id"], ItemDealStatuses.SENT)
                            if p.get("order_id"):
                                S.add_history(p["order_id"], "На Playerok заказ отмечен как выполненный")
                        S.execute("UPDATE actions SET done_at=? WHERE id=?", (S.now(), a["id"]))
                    except Exception as e:  # noqa: BLE001
                        S.execute("UPDATE actions SET tries=tries+1, error=? WHERE id=?", (str(e)[:300], a["id"]))
                        log.warning("Не удалось отметить сделку: %s", e)
        except Exception:  # noqa: BLE001
            log.exception("outbox")
        stop.wait(2)


def _run():
    while True:
        if S.get_setting("playerok_enabled") != "1":
            state.update(running=False, error="Выключено в настройках")
            time.sleep(5)
            continue
        stop = threading.Event()
        try:
            from playerokapi.listener.listener import EventListener

            acc = _connect()
            state.update(running=True, username=acc.username or "", error="", started_at=time.time())
            log.info("Playerok: вошли как %s", acc.username)
            threading.Thread(target=_outbox_worker, args=(acc, stop), daemon=True).start()
            listener = EventListener(acc)
            for event in listener.listen(get_new_review_events=False):
                try:
                    _handle_event(acc, event)
                except Exception:  # noqa: BLE001
                    log.error("Ошибка обработки события: %s", traceback.format_exc())
                if S.get_setting("playerok_enabled") != "1":
                    break
        except ImportError:
            state.update(running=False, error="Не установлена библиотека PlayerokAPI (запусти start.bat заново)")
        except Exception as e:  # noqa: BLE001
            state.update(running=False, error=f"{type(e).__name__}: {e}")
            log.error("Playerok упал: %s", traceback.format_exc())
        finally:
            stop.set()
        state["running"] = False
        time.sleep(30)


def start():
    threading.Thread(target=_run, daemon=True, name="playerok").start()
