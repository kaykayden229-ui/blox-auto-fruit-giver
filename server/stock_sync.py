"""Снимает товары с продажи, когда фрукт кончился, и возвращает, когда он снова есть.

Playerok: проданный товар сам уходит в «Проданные». Бот выставляет его обратно (только с бесплатным
приоритетом), пока свободных фруктов больше, чем активных товаров с этим фруктом.
Активные товары на Playerok бот не удаляет: следи, чтобы их было не больше, чем фруктов.

FunPay: у лота есть переключатель «активен». Бот выключает лот, когда свободных фруктов 0,
и включает обратно только те лоты, которые выключил сам.
"""
import json
import logging
import re
import threading

import fruits
import logic
import store as S
import tg

log = logging.getLogger("autogive.stock")


def _save_lot(platform: str, lot_id, title: str, fruit: str | None, state: str, hidden: int | None = None):
    cur = S.row("SELECT * FROM lots WHERE platform=? AND lot_id=?", (platform, str(lot_id)))
    hb = hidden if hidden is not None else (cur["hidden_by_bot"] if cur else 0)
    S.execute(
        "INSERT INTO lots(platform,lot_id,title,fruit,state,hidden_by_bot,updated_at) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(platform,lot_id) DO UPDATE SET title=excluded.title, fruit=excluded.fruit, state=excluded.state, "
        "hidden_by_bot=excluded.hidden_by_bot, updated_at=excluded.updated_at",
        (platform, str(lot_id), title or "", fruit, state, hb, S.now()),
    )


def _event(platform: str, text: str):
    log.info("[%s] %s", platform, text)
    tg.notify("stock", f"📦 {platform}: {text}", dedupe_key=f"stock:{platform}:{text}", dedupe_sec=1800)


# ---------------- Playerok ----------------
def remember_playerok_section(*_args, **_kw):
    """Оставлено для совместимости: раздел теперь проверяется по каждому товару."""


def _item_category(it) -> str:
    game = getattr(it, "game", None)
    cat = getattr(it, "category", None)
    return " ".join(str(x) for x in [getattr(game, "name", ""), getattr(game, "slug", ""),
                                     getattr(cat, "name", ""), getattr(cat, "slug", "")] if x)


def sync_playerok(acc):
    from playerokapi.enums import ItemStatuses

    rules = logic.rules()
    avail = S.available()
    def fetch(statuses, pages=5):
        out, cursor = [], None
        for _ in range(pages):
            page = acc.get_my_items(statuses=statuses, count=24, after_cursor=cursor)
            # только товары из раздела Blox Fruits, остальные не трогаем
            out.extend(it for it in page.items if logic.section_ok(_item_category(it), it.name or ""))
            if not page.page_info or not page.page_info.has_next_page:
                break
            cursor = page.page_info.end_cursor
        return out

    active = fetch([ItemStatuses.APPROVED, ItemStatuses.PENDING_APPROVAL, ItemStatuses.PENDING_MODERATION])
    sold = fetch([ItemStatuses.SOLD, ItemStatuses.EXPIRED], pages=3)

    active_by_fruit: dict[str, int] = {}
    for it in active:
        f = fruits.detect(it.name, rules)
        _save_lot("playerok", it.id, it.name, f, "в продаже")
        if f:
            active_by_fruit[f] = active_by_fruit.get(f, 0) + 1
    for f, n in active_by_fruit.items():
        if n > max(avail.get(f, 0), 0):
            _event("playerok", f"{f}: в продаже {n} шт., а свободных фруктов {max(avail.get(f, 0), 0)}. Сними лишние товары вручную")

    for it in sold:
        f = fruits.detect(it.name, rules)
        state = "продан" if it.status == ItemStatuses.SOLD else "истёк"
        # возвращаем только товары, которые продались через бота (старые чужие продажи не трогаем)
        if it.status != ItemStatuses.SOLD or not S.row("SELECT 1 AS x FROM orders WHERE platform='playerok' AND lot_id=?", (str(it.id),)):
            _save_lot("playerok", it.id, it.name, f, state)
            continue
        if not f:
            _save_lot("playerok", it.id, it.name, None, state)
            continue
        free = avail.get(f, 0) - active_by_fruit.get(f, 0)
        if free <= 0:
            _save_lot("playerok", it.id, it.name, f, f"{state}, ждёт фрукт", hidden=1)
            continue
        statuses = acc.get_item_priority_statuses(it.id, it.price)
        free_status = next((s for s in statuses if s.price == 0), None)
        if not free_status:
            _save_lot("playerok", it.id, it.name, f, f"{state}: нет бесплатного размещения")
            continue
        acc.publish_item(it.id, free_status.id)
        active_by_fruit[f] = active_by_fruit.get(f, 0) + 1
        _save_lot("playerok", it.id, it.name, f, "в продаже (вернул бот)", hidden=0)
        _event("playerok", f"«{it.name}» снова в продаже ({f})")


# ---------------- FunPay ----------------
def sync_funpay(acc):
    rules = logic.rules()
    avail = S.available()
    profile = acc.get_user(acc.id)
    active_ids = set()
    for lot in profile.get_lots():
        title = lot.description or ""
        sub = getattr(lot, "subcategory", None)
        if not logic.section_ok(getattr(sub, "fullname", "") if sub else "", title):
            continue  # лот из другого раздела (не Blox Fruits): не трогаем
        f = fruits.detect(title, rules)
        if f and avail.get(f, 0) <= 0:
            fields = acc.get_lot_fields(lot.id)
            if fields.active:
                fields.active = False
                fields.renew_fields()
                acc.save_lot(fields)
                _save_lot("funpay", lot.id, title, f, "снят ботом: нет фрукта", hidden=1)
                _event("funpay", f"«{title}» снят с продажи: закончился {f}")
                continue
        active_ids.add(str(lot.id))
        _save_lot("funpay", lot.id, title, f, "в продаже")
    # вернуть лоты, которые снимал сам бот
    for row in S.rows("SELECT * FROM lots WHERE platform='funpay' AND hidden_by_bot=1"):
        if row["lot_id"] in active_ids:
            S.execute("UPDATE lots SET hidden_by_bot=0 WHERE platform='funpay' AND lot_id=?", (row["lot_id"],))
            continue
        f = row["fruit"]
        if f and avail.get(f, 0) > 0:
            fields = acc.get_lot_fields(int(row["lot_id"]))
            fields.active = True
            fields.renew_fields()
            acc.save_lot(fields)
            _save_lot("funpay", row["lot_id"], row["title"], f, "в продаже (вернул бот)", hidden=0)
            _event("funpay", f"«{row['title']}» снова в продаже ({f})")


def loop(platform: str, fn, acc, stop: threading.Event):
    while not stop.is_set():
        if S.get_setting("autohide_enabled") == "1":
            try:
                fn(acc)
            except Exception as e:  # noqa: BLE001
                log.warning("[%s] синхронизация наличия: %s", platform, e)
        try:
            interval = max(30, int(S.get_setting("autohide_interval") or 60))
        except ValueError:
            interval = 60
        stop.wait(interval)
