"""Подключение к Playerok через неофициальную библиотеку PlayerokAPI (https://github.com/alleexxeeyy/PlayerokAPI).

Слушает новые сделки и сообщения, отправляет сообщения из outbox и отмечает сделки выполненными.
"""
import logging
import threading
import time
import traceback

import logic
import outbox
import stock_sync
import store as S
import tg

log = logging.getLogger("autogive.playerok")
PLATFORM = "playerok"

_wake = threading.Event()  # разбудить и переподключиться сразу (например, после входа по почте)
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
    tg.notify("problem", "❗ " + state["error"], dedupe_key="pok-session", dedupe_sec=3600)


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


def _scan_once(acc):
    from playerokapi.enums import ItemDealDirections, ItemDealStatuses

    page = acc.get_deals(statuses=[ItemDealStatuses.PAID, ItemDealStatuses.PENDING],
                         direction=ItemDealDirections.OUT, count=24)
    deals = getattr(page, "deals", None) or []
    found = 0
    for deal in deals:
        known = (logic.scan_report.get(PLATFORM) or {}).get(str(deal.id))
        if known and (S.row("SELECT 1 FROM orders WHERE platform=? AND external_id=?", (PLATFORM, str(deal.id))) or
                      S.row("SELECT 1 FROM pending WHERE platform=? AND external_id=?", (PLATFORM, str(deal.id)))):
            known["ts"] = S.now()
            continue
        if getattr(deal, "chat", None) is None or getattr(deal, "item", None) is None:
            deal = acc.get_deal(deal.id)  # в списке сделки неполные
        item = getattr(deal, "item", None)
        game = getattr(item, "game", None)
        cat = getattr(item, "category", None)
        category = " ".join(str(x) for x in [getattr(game, "name", ""), getattr(game, "slug", ""),
                                             getattr(cat, "name", ""), getattr(cat, "slug", "")] if x)
        chat = getattr(deal, "chat", None)
        buyer = getattr(deal, "user", None)
        found += 1 if logic.on_old_deal(PLATFORM, str(deal.id), getattr(chat, "id", None), getattr(buyer, "username", "") or "",
                                        getattr(item, "name", "") or "", getattr(item, "id", None), category,
                                        nick=_deal_nick(deal), paid_at=_iso_ts(getattr(deal, "created_at", None))) else 0
    return len(deals), found


def _scan_old_deals(acc, stop):
    """Оплаченные сделки, которые пришли, пока бот был выключен: просим покупателя написать команду."""
    logic.rescan_hooks[PLATFORM] = lambda: _scan_once(acc)
    while not stop.is_set():
        try:
            total, found = _scan_once(acc)
            log.info("Playerok: оплаченных сделок %s, новых для автовыдачи %s", total, found)
        except Exception:  # noqa: BLE001
            log.warning("Не проверил старые сделки: %s", traceback.format_exc(limit=2))
        stop.wait(120)


def _iso_ts(v) -> float | None:
    """Дата сделки Playerok ('2026-12-19T10:00:00.000Z') в секундах."""
    if not v:
        return None
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _deal_nick(deal) -> str:
    fields = [(getattr(f, "label", "") or "", getattr(f, "value", "") or "") for f in (getattr(deal, "obtaining_fields", None) or [])]
    fields += [(getattr(f, "name", "") or getattr(f, "code", "") or "", getattr(f, "value", "") or "")
               for f in (getattr(deal, "automation_obtaining_fields", None) or [])]
    return logic.nick_from_order(fields, getattr(deal, "comment_from_buyer", "") or "")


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
        log.info("Playerok: новая сделка %s: %s", deal.id, title[:80])
        chat_id = event.chat.id if event.chat else (deal.chat.id if getattr(deal, "chat", None) else None)
        game = getattr(item, "game", None)
        cat = getattr(item, "category", None)
        category = " ".join(str(x) for x in [getattr(game, "name", ""), getattr(game, "slug", ""),
                                             getattr(cat, "name", ""), getattr(cat, "slug", "")] if x)
        nick = _deal_nick(deal)
        if not nick and not getattr(deal, "obtaining_fields", None):
            try:  # в событии сделка бывает неполной: поля покупателя берём из полной сделки
                nick = _deal_nick(acc.get_deal(deal.id))
            except Exception as e:  # noqa: BLE001
                log.warning("Не получил поля сделки %s: %s", deal.id, e)
        logic.on_new_order(PLATFORM, deal.id, chat_id, getattr(buyer, "username", "") or "", title,
                           lot_id=getattr(item, "id", None), category=category, nick=nick)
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

    def mark_sent(p: dict):
        acc.update_deal(p["external_id"], ItemDealStatuses.SENT)
        if p.get("order_id"):
            S.add_history(p["order_id"], "На Playerok заказ отмечен как выполненный")

    outbox.run(PLATFORM, lambda chat_id, text: acc.send_message(chat_id=chat_id, text=text),
               {"mark_sent": mark_sent}, stop, lambda: S.get_setting("playerok_mark_sent") == "1")


def _run():
    while True:
        if S.get_setting("playerok_enabled") != "1":
            state.update(running=False, error="Выключено в настройках")
            time.sleep(5)
            continue
        stop = threading.Event()
        try:
            try:
                from playerokapi.listener.listener import EventListener
            except ImportError:
                # pip не ставит папку listener (в ней нет __init__.py), берём свою копию
                from pok_listener import EventListener

            acc = _connect()
            state.update(running=True, username=acc.username or "", error="", started_at=time.time())
            log.info("Playerok: вошли как %s", acc.username)
            threading.Thread(target=_outbox_worker, args=(acc, stop), daemon=True).start()
            threading.Thread(target=_scan_old_deals, args=(acc, stop), daemon=True).start()
            threading.Thread(target=stock_sync.loop, args=(PLATFORM, stock_sync.sync_playerok, acc, stop), daemon=True).start()
            listener = EventListener(acc)
            for event in listener.listen(get_new_review_events=False):
                try:
                    _handle_event(acc, event)
                except Exception:  # noqa: BLE001
                    log.error("Ошибка обработки события: %s", traceback.format_exc())
                if S.get_setting("playerok_enabled") != "1":
                    break
        except ImportError as e:
            msg = f"Библиотека PlayerokAPI не загрузилась: {e}. Закрой окно и запусти start.bat заново, он переустановит её"
            state.update(running=False, error=msg)
            log.error("%s\n%s", msg, traceback.format_exc())
        except Exception as e:  # noqa: BLE001
            state.update(running=False, error=f"{type(e).__name__}: {e}")
            log.error("Playerok упал: %s", traceback.format_exc())
            tg.notify("problem", f"❗ Playerok отключился: {e}", dedupe_key="pok-down", dedupe_sec=3600)
        finally:
            stop.set()
        state["running"] = False
        _wake.wait(30)
        _wake.clear()


def reconnect():
    _wake.set()


def start():
    threading.Thread(target=_run, daemon=True, name="playerok").start()
