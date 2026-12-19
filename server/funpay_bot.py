"""Подключение к FunPay через FunPayAPI (часть проекта FunPayCardinal, https://github.com/sidor0912/FunPayCardinal).

Вход по cookie golden_key. Слушает новые заказы и сообщения, отправляет сообщения из outbox.
На FunPay продавец не может сам подтвердить заказ: это делает покупатель, поэтому бот только пишет ему.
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

log = logging.getLogger("autogive.funpay")
PLATFORM = "funpay"

state = {"running": False, "username": "", "error": "", "started_at": 0.0}


def _chat_key(a: int, b: int) -> str:
    x, y = sorted([int(a), int(b)])
    return f"users-{x}-{y}"


def _order_nick(acc, order_id) -> str:
    """Ник, который покупатель указал при оплате на FunPay («Имя персонажа», «Ник» в полях лота)."""
    try:
        full = acc.get_order(order_id)
    except Exception as e:  # noqa: BLE001
        log.warning("Не открыл заказ FunPay %s: %s", order_id, e)
        return ""
    fields = []
    if getattr(full, "player", None):
        fields.append(("ник персонажа", full.player))
    for f in (getattr(full, "fields", None) or {}).values():
        v = getattr(f, "value", "")
        if isinstance(v, str):
            fields.append((getattr(f, "name", "") or "", v))
    return logic.nick_from_order(fields)


def _handle_event(acc, event):
    from FunPayAPI.common.enums import EventTypes

    t = event.type
    if t is EventTypes.NEW_ORDER:
        o = event.order
        if o.buyer_id == acc.id or (o.buyer_username and o.buyer_username == acc.username):
            return  # наша покупка, а не продажа
        title = o.description or ""
        log.info("FunPay: новый заказ %s от %s: %s", o.id, o.buyer_username, title[:80])
        sub = getattr(o, "subcategory", None)
        category = " ".join(x for x in [getattr(o, "subcategory_name", "") or "", getattr(sub, "fullname", "") if sub else ""] if x)
        logic.on_new_order(PLATFORM, o.id, str(o.chat_id), o.buyer_username or "", title, getattr(o, "amount", 1) or 1,
                           category=category, nick=_order_nick(acc, o.id))
    elif t is EventTypes.NEW_MESSAGE:
        m = event.message
        if not m.text or m.by_bot or not m.author_id or m.author_id == acc.id:
            return  # своё сообщение, системное сообщение FunPay (author_id 0) или картинка
        node = m.node_name if isinstance(m.node_name, str) and m.node_name.startswith("users-") else _chat_key(m.author_id, acc.id)
        logic.on_buyer_message(PLATFORM, node, m.text)
    elif t is EventTypes.ORDER_STATUS_CHANGED:
        from FunPayAPI.common.enums import OrderStatuses

        if event.order.status == OrderStatuses.REFUNDED:
            logic.on_order_cancelled(PLATFORM, event.order.id, "возврат на FunPay")


def _ts(d) -> float | None:
    try:
        return d.timestamp() if d else None
    except Exception:  # noqa: BLE001
        return None


def _paid_after_start(o) -> bool:
    d = getattr(o, "date", None)
    started = state.get("started_at") or 0
    try:
        return bool(d and started and d.timestamp() >= started - 5)
    except Exception:  # noqa: BLE001
        return False


def _scan_once(acc):
    _, orders, *_ = acc.get_sales(state="paid", include_closed=False, include_refunded=False)
    found = 0
    for o in orders:
        if o.buyer_id == acc.id:
            continue
        sub = getattr(o, "subcategory", None)
        category = " ".join(x for x in [getattr(o, "subcategory_name", "") or "", getattr(sub, "fullname", "") if sub else ""] if x)
        chat = str(o.chat_id) if getattr(o, "chat_id", None) else _chat_key(o.buyer_id, acc.id)
        if _paid_after_start(o) and not S.row("SELECT 1 FROM orders WHERE platform=? AND external_id=?", (PLATFORM, str(o.id))) \
                and not S.row("SELECT 1 FROM pending WHERE platform=? AND external_id=?", (PLATFORM, str(o.id))):
            # заказ пришёл, пока бот работал, но событие о нём потерялось: начинаем выдачу сразу, без команды
            log.info("FunPay: заказ %s пришёл при работающем боте, но события не было. Беру его сейчас", o.id)
            if logic.on_new_order(PLATFORM, o.id, chat, o.buyer_username or "", o.description or "",
                                  getattr(o, "amount", 1) or 1, category=category, nick=_order_nick(acc, o.id)):
                S.event(PLATFORM, f"Заказ {o.id} пойман проверкой (уведомление FunPay не пришло), выдача началась")
                logic._report(PLATFORM, o.id, o.buyer_username or "", o.description or "", category, "взят в работу")
                found += 1
                continue
        found += 1 if logic.on_old_deal(PLATFORM, o.id, chat, o.buyer_username or "", o.description or "",
                                        category=category, amount=getattr(o, "amount", 1) or 1,
                                        paid_at=_ts(getattr(o, "date", None))) else 0
    return len(orders), found


def _scan_old_orders(acc, stop):
    """Оплаченные заказы, пришедшие, пока бот был выключен: просим покупателя написать команду."""
    logic.rescan_hooks[PLATFORM] = lambda: _scan_once(acc)
    while not stop.is_set():
        try:
            total, found = _scan_once(acc)
            log.info("FunPay: оплаченных заказов %s, новых для автовыдачи %s", total, found)
        except Exception:  # noqa: BLE001
            log.warning("Не проверил старые заказы: %s", traceback.format_exc(limit=2))
        stop.wait(120)


def _run():
    while True:
        if S.get_setting("funpay_enabled") != "1":
            state.update(running=False, error="Выключено в настройках")
            time.sleep(5)
            continue
        stop = threading.Event()
        try:
            import vendor

            vendor.ensure_funpayapi()
            from FunPayAPI.account import Account
            from FunPayAPI.updater.runner import Runner

            key = S.get_setting("funpay_golden_key").strip()
            if key.startswith("golden_key="):
                key = key.split("=", 1)[1].strip()
            if not key:
                raise RuntimeError("Не задан golden_key FunPay (Настройки в панели)")
            acc = Account(key, user_agent=S.get_setting("funpay_user_agent").strip() or None).get()
            state.update(running=True, username=acc.username or "", error="", started_at=time.time())
            log.info("FunPay: вошли как %s", acc.username)

            def send(chat_id: str, text: str):
                acc.send_message(chat_id, text)

            threading.Thread(target=outbox.run, args=(PLATFORM, send, {}, stop), daemon=True).start()
            threading.Thread(target=stock_sync.loop, args=(PLATFORM, stock_sync.sync_funpay, acc, stop), daemon=True).start()
            threading.Thread(target=_scan_old_orders, args=(acc, stop), daemon=True).start()
            runner = Runner(acc)
            for event in runner.listen(requests_delay=4):
                try:
                    _handle_event(acc, event)
                except Exception:  # noqa: BLE001
                    log.error("Ошибка обработки события FunPay: %s", traceback.format_exc())
                if S.get_setting("funpay_enabled") != "1":
                    break
        except Exception as e:  # noqa: BLE001
            state.update(running=False, error=f"{type(e).__name__}: {e}")
            log.error("FunPay упал: %s", traceback.format_exc())
            tg.notify("problem", f"❗ FunPay отключился: {e}", dedupe_key="fp-down", dedupe_sec=3600)
        finally:
            stop.set()
        state["running"] = False
        time.sleep(30)


def start():
    threading.Thread(target=_run, daemon=True, name="funpay").start()
