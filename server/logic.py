"""Логика заказов, общая для всех площадок (Playerok сейчас, FunPay/Bpro потом)."""
import json
import logging
import re
import urllib.request

import fruits
import store as S
import tg

log = logging.getLogger("autogive")

STOP_WORDS = {"ok", "okay", "hello", "hi", "hey", "yes", "no", "thanks", "thx", "spasibo", "privet", "da", "net", "plz", "pls"}


def roblox_lookup(nick: str) -> dict | None | bool:
    """Проверяет ник через публичный API Roblox. Возвращает {'name', 'id'}, None если не найден,
    False если проверить не удалось (сеть) — тогда принимаем ник как есть."""
    try:
        body = json.dumps({"usernames": [nick], "excludeBannedUsers": True}).encode()
        req = urllib.request.Request("https://users.roblox.com/v1/usernames/users", data=body,
                                     headers={"Content-Type": "application/json", "Accept": "application/json"})
        import launcher
        with launcher.opener().open(req, timeout=8) as r:
            data = json.loads(r.read().decode()).get("data") or []
        return {"name": data[0]["name"], "id": str(data[0]["id"])} if data else None
    except Exception as e:  # noqa: BLE001
        log.warning("Проверка ника в Roblox не удалась: %s", e)
        return False


def rules() -> list[tuple[str, str]]:
    return [(r["keyword"], r["fruit"]) for r in S.rows("SELECT keyword, fruit FROM rules ORDER BY length(keyword) DESC")]


# ---------- события площадки ----------
def section_ok(category: str | None, item_title: str = "") -> bool:
    """Товар из нужного раздела площадки (по умолчанию Blox Fruits)?"""
    wanted = S.get_setting("category_filter")
    ok = fruits.in_category(wanted, category)
    if ok is False and "roblox" in (category or "").lower() and "bloxfruits" in fruits._norm(wanted):
        rest = re.sub(r"roblox", "", fruits._norm(category), flags=re.I)
        if not re.search(r"[a-z]", rest):
            ok = None  # раздел общий («Roblox», «Предметы»): игру уточним по названию товара
    if ok is None:
        # Площадка не сказала раздел. Не теряем заказ: если в названии другая игра, пропустим,
        # а если там просто фрукт — берём (по фрукту всё равно видно, что это Blox Fruits).
        ok = fruits.in_category(wanted, item_title) or bool(fruits.detect(item_title, rules()))
    return bool(ok)


NICK_LABEL = re.compile(r"ник|nick|username|юзернейм|логин|roblox|роблокс|аккаунт", re.I)


def nick_from_order(fields, comment: str | None = "") -> str:
    """Ник Roblox, который покупатель указал при оплате (поле «Никнейм игрока» или комментарий)."""
    for label, value in fields or []:
        if value and NICK_LABEL.search(label or ""):
            n = fruits.parse_nick(str(value))
            if n and n.lower() not in STOP_WORDS:
                return n
    c = (comment or "").strip()
    if c and len(c.split()) == 1:
        n = fruits.parse_nick(c)
        if n and n.lower() not in STOP_WORDS:
            return n
    return ""


def on_new_order(platform: str, external_id: str, chat_id: str, buyer: str, item_title: str, amount: int = 1,
                 lot_id: str | None = None, category: str | None = None, nick: str = "") -> int | None:
    wanted = S.get_setting("category_filter")
    ok = section_ok(category, item_title)
    if not ok:
        log.info("Заказ %s %s не из раздела «%s» (%s), пропускаю", platform, external_id, wanted, category or item_title)
        S.event(platform, f"Заказ {external_id} пропущен: не из раздела «{wanted}» ({(category or item_title)[:80]})")
        return None
    fruit = fruits.detect(item_title, rules())
    oid = S.create_order(platform, external_id, chat_id, buyer, item_title, fruit, None, S.AWAITING_NICK)
    if not oid:
        return None
    if lot_id:
        S.execute("UPDATE orders SET lot_id=? WHERE id=?", (str(lot_id), oid))
    tg.notify("new", f"🛒 Новый заказ #{oid} ({platform}): {fruit or item_title}\nПокупатель: {buyer}")
    if not fruit:
        tg.notify("problem", f"⚠️ Заказ #{oid}: не понял, какой фрукт («{item_title}»). Укажи в панели.")
    if amount and amount > 1:
        S.add_history(oid, f"ВНИМАНИЕ: в заказе {amount} шт., бот выдаёт по одной, остальное выдай вручную или добавь заказы")
    if not fruit:
        S.add_history(oid, "Фрукт не распознан по названию товара: укажи его в панели или добавь правило")
    o = S.order(oid)
    log.info("Новый заказ #%s %s: %s -> %s (ник из заказа: %s)", oid, platform, item_title, fruit, nick or "нет")
    if nick:
        S.send_to_buyer(o, S.template("msg_greeting_nick", fruit=fruit or item_title, nick=nick))
        S.add_history(oid, f"Ник взят из заказа: {nick}")
        accept_nick(o, nick)
    else:
        S.send_to_buyer(o, S.template("msg_greeting", fruit=fruit or item_title))
    return oid


STATUS_TEXT = {
    S.AWAITING_NICK: "жду твой ник в Roblox, пришли его одним сообщением",
    S.NEEDS_FRUIT: "продавец уточняет заказ, скоро начнём",
    S.QUEUED: "в очереди на выдачу, перед тобой: {position}",
    S.ASSIGNED: "бот ждёт тебя на сервере: {link}",
    S.TRADING: "идёт выдача, прими трейд",
    S.DONE: "выдан ✅",
    S.FAILED: "возникла проблема, продавец скоро ответит",
    S.CANCELLED: "отменён",
}
_reply_cooldown: dict[tuple, float] = {}


def _order_vars(o: dict | None) -> dict:
    if not o:
        return {"status": "заказ не найден", "fruit": "", "nick": "", "position": "", "link": "пришлю, когда бот будет готов",
                "account": "бот"}
    acc = S.row("SELECT * FROM accounts WHERE id=?", (o["account_id"],)) if o.get("account_id") else None
    link = join_link(acc) if acc else "пришлю, когда бот будет готов"
    pos = S.queue_position(o["id"])
    v = {"fruit": o["fruit"] or o["item_title"], "nick": o["nick"] or "", "position": pos, "link": link,
         "account": acc["username"] if acc else "бот"}
    v["status"] = STATUS_TEXT.get(o["status"], o["status"]).format(**v)
    return v


def match_autoreply(text: str) -> dict | None:
    if S.get_setting("autoreply_enabled") != "1":
        return None
    low = (text or "").lower()
    for r in S.rows("SELECT * FROM autoreplies WHERE enabled=1 ORDER BY id"):
        for kw in r["keywords"].split(","):
            kw = kw.strip().lower()
            if kw and kw in low:
                return r
    return None


def autoreply(platform: str, chat_id: str, text: str, o: dict | None) -> bool:
    r = match_autoreply(text)
    if not r:
        return False
    key = (platform, chat_id, r["id"])
    try:
        cooldown = float(S.get_setting("autoreply_cooldown") or 300)
    except ValueError:
        cooldown = 300
    if S.now() - _reply_cooldown.get(key, 0) < cooldown:
        return True  # уже отвечали недавно, молчим
    _reply_cooldown[key] = S.now()
    try:
        answer = r["answer"].format(**_order_vars(o))
    except (KeyError, IndexError, ValueError):
        answer = r["answer"]
    S.execute("INSERT INTO outbox(platform,chat_id,text,order_id,created_at) VALUES(?,?,?,?,?)",
              (platform, chat_id, answer, o["id"] if o else None, S.now()))
    if o:
        S.add_history(o["id"], f"Автоответ на «{text[:60]}»")
    return True


def _mode_setting() -> str:
    m = S.get_setting("join_mode")
    if m == "ask" and not can_join_buyer():
        return S.TO_BOT  # бот не может искать покупателя без куки аккаунтов
    return m


def can_join_buyer() -> bool:
    return bool(S.row("SELECT id FROM accounts WHERE enabled=1 AND roblox_cookie!='' LIMIT 1"))


def parse_mode(text: str) -> str | None:
    t = (text or "").strip().lower()
    if re.fullmatch(r"\W*1\W*", t) or any(w in t for w in ("зайди ко мне", "заходи ко мне", "ко мне", "ты зайди", "приходи")):
        return S.TO_BUYER
    if re.fullmatch(r"\W*2\W*", t) or any(w in t for w in ("я зайду", "сам зайду", "по ссылке", "ссылк", "к тебе")):
        return S.TO_BOT
    return None


def set_mode(order_id: int, mode: str, notify: bool = True):
    o = S.order(order_id)
    if not o:
        return
    status = S.status_after_nick(o["fruit"]) if o["status"] == S.AWAITING_MODE else o["status"]
    S.update_order(order_id, "Встреча: " + ("бот заходит к покупателю" if mode == S.TO_BUYER else "покупатель заходит к боту"),
                   join_mode=mode, status=status)
    if notify:
        _after_ready(S.order(order_id))


def offer_need(fruit: str | None) -> int | None:
    pr = fruits.price(fruit)
    if not pr:
        return None
    try:
        ratio = float(S.get_setting("offer_ratio") or 0.6)
    except ValueError:
        ratio = 0.6
    return int(pr * ratio)


def _fmt_beli(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def _ask_offer(o: dict) -> bool:
    """Перед выдачей спрашиваем, какие фрукты покупатель положит в трейд. True — спросили."""
    if S.get_setting("offer_enabled") != "1" or o.get("offer_fruits") or not o.get("chat_id"):
        return False
    need = offer_need(o["fruit"])
    if not need:
        return False
    S.update_order(o["id"], "Ждём, какие фрукты покупатель положит в трейд", status=S.AWAITING_OFFER)
    S.send_to_buyer(o, S.template("msg_ask_offer", need=_fmt_beli(need), fruit=o["fruit"], nick=o["nick"]))
    return True


NO_WORDS = {"нет", "неа", "нету", "ничего", "no", "none", "не", "нет фруктов"}


def set_offer(order_id: int, offer: dict[str, int], notify: bool = True):
    o = S.order(order_id)
    if not o:
        return
    text = ", ".join(f"{k} x{v}" if v > 1 else k for k, v in offer.items())
    S.update_order(order_id, f"Покупатель положит в трейд: {text}" if offer else "Без фруктов покупателя",
                   offer_fruits=json.dumps(offer, ensure_ascii=False) if offer else "{}",
                   status=S.QUEUED if o["status"] == S.AWAITING_OFFER else o["status"])
    o = S.order(order_id)
    if notify:
        if offer:
            S.send_to_buyer(o, S.template("msg_offer_ok", offer=text, fruit=o["fruit"]))
        _after_ready(o)


def on_offer_message(o: dict, text: str) -> None:
    need = offer_need(o["fruit"]) or 0
    offer = fruits.parse_fruit_list(text)
    if not offer:
        if text.strip().lower().strip(".!") in NO_WORDS:
            S.send_to_buyer(o, S.template("msg_offer_none", need=_fmt_beli(need)))
        elif not autoreply(o["platform"], o["chat_id"], text, o):
            S.send_to_buyer(o, S.template("msg_ask_offer", need=_fmt_beli(need), fruit=o["fruit"], nick=o["nick"]))
        return
    have = sum((fruits.price(k) or 0) * v for k, v in offer.items())
    if need and have < need:
        S.send_to_buyer(o, S.template("msg_offer_low", have=_fmt_beli(have), need=_fmt_beli(need)))
        return
    set_offer(o["id"], offer)


def _after_ready(o: dict):
    if o["status"] == S.QUEUED and _ask_offer(o):
        return
    if o["status"] == S.QUEUED:
        S.send_to_buyer(o, S.template("msg_queued", nick=o["nick"], fruit=o["fruit"], position=S.queue_position(o["id"])))
    elif o["status"] == S.NEEDS_FRUIT:
        S.send_to_buyer(o, S.template("msg_unknown_fruit", nick=o["nick"]))


def _is_command(text: str) -> bool:
    cmd = (S.get_setting("start_command") or "!выдача").strip().lower().lstrip("!/")
    t = (text or "").strip().lower().lstrip("!/").strip(" .")
    return bool(cmd) and t == cmd


# платформа -> функция, которая сразу перепроверяет оплаченные заказы (ставят playerok_bot / funpay_bot)
rescan_hooks: dict = {}
_quiet_scan = False          # перепроверка по команде покупателя: не писать «напиши команду» второй раз
_skipped_seen: set = set()   # чтобы не засорять ленту одним и тем же пропущенным заказом каждые 10 минут


scan_report: dict = {}       # последняя проверка оплаченных заказов: что бот решил по каждому


def _report(platform: str, external_id: str, buyer: str, title: str, category: str | None, verdict: str):
    scan_report.setdefault(platform, {})[str(external_id)] = {
        "id": str(external_id), "buyer": buyer, "title": (title or "")[:120], "category": (category or "")[:80],
        "verdict": verdict, "ts": S.now()}


def revive_order(o: dict, why: str) -> None:
    """Заказ всё ещё оплачен на площадке, а у нас он «не выдан» (ошибка автовыдачи): начинаем заново."""
    S.execute("UPDATE orders SET status=?, account_id=NULL, error='', attempts=0, assigned_at=NULL, updated_at=? WHERE id=?",
              (S.AWAITING_NICK if not o.get("nick") else S.status_after_nick(o.get("fruit")), S.now(), o["id"]))
    S.add_history(o["id"], "Перезапущен: " + why)
    S.event(o["platform"], f"Заказ #{o['id']} перезапущен: {why}")
    o = S.order(o["id"])
    if o["status"] == S.AWAITING_NICK:
        S.send_to_buyer(o, S.template("msg_greeting", fruit=o.get("fruit") or o.get("item_title") or ""))
    else:
        _after_ready(o)


def on_old_deal(platform: str, external_id: str, chat_id: str, buyer: str, title: str,
                lot_id: str | None = None, category: str | None = None, amount: int = 1, nick: str = "",
                paid_at: float | None = None) -> bool:
    """Заказ оплачен, пока бота не было (или бот его пропустил). Не начинаем сами, а просим покупателя
    написать команду. True — написали покупателю."""
    ex = S.row("SELECT * FROM orders WHERE platform=? AND external_id=?", (platform, str(external_id)))
    if ex:
        verdict = f"уже в панели: заказ #{ex['id']}, статус «{ex['status']}»"
        if ex["status"] == S.FAILED:
            verdict += ". Всё ещё оплачен: покупатель может написать команду, и выдача начнётся заново"
        _report(platform, external_id, buyer, title, category, verdict)
        return False
    if S.row("SELECT 1 FROM pending WHERE platform=? AND external_id=?", (platform, str(external_id))):
        _report(platform, external_id, buyer, title, category, "ждём, когда покупатель напишет команду")
        return False
    try:
        max_h = float(S.get_setting("old_orders_hours") or 24)
    except ValueError:
        max_h = 24.0
    if paid_at and max_h > 0 and S.now() - paid_at > max_h * 3600:
        _report(platform, external_id, buyer, title, category,
                f"оплачен больше {max_h:g} ч назад ({int((S.now() - paid_at) // 3600)} ч): бот такие не берёт")
        return False
    S.execute("DELETE FROM pending WHERE notified_at < ?", (S.now() - max(max_h, 1) * 3600,))
    if S.get_setting("old_orders_enabled") != "1" or not chat_id:
        _report(platform, external_id, buyer, title, category,
                "старые заказы выключены в настройках" if chat_id else "площадка не дала чат покупателя")
        return False
    if not section_ok(category, title):
        _report(platform, external_id, buyer, title, category, f"не из раздела «{S.get_setting('category_filter')}»")
        why = "не из нужного раздела"
    elif not fruits.detect(title, rules()):
        _report(platform, external_id, buyer, title, category, "не понял, какой фрукт: добавь правило во вкладке «Товары»")
        why = "фрукт не распознан"
    else:
        why = ""
    if why:
        key = (platform, str(external_id))
        if key not in _skipped_seen:
            _skipped_seen.add(key)
            S.event(platform, f"Оплаченный заказ {external_id} бот не трогает ({why}): {title[:80]} [{(category or '')[:40]}]")
        return False
    S.execute("INSERT INTO pending(platform,external_id,chat_id,buyer,title,lot_id,category,amount,notified_at,nick) "
              "VALUES(?,?,?,?,?,?,?,?,?,?)",
              (platform, str(external_id), str(chat_id), buyer, title, lot_id, category, amount, S.now(), nick or ""))
    _report(platform, external_id, buyer, title, category, "нашёл: попросил покупателя написать команду")
    if _quiet_scan:
        S.event(platform, f"Нашёл оплаченный заказ {external_id} ({title[:60]}) по команде покупателя")
        return True
    S.event(platform, f"Нашёл оплаченный заказ {external_id} ({title[:60]}), попросил {buyer} написать команду")
    S.execute("INSERT INTO outbox(platform,chat_id,text,order_id,created_at) VALUES(?,?,?,?,?)",
              (platform, str(chat_id), S.template("msg_old_order", title=title, command=S.get_setting("start_command") or "!выдача",
                                                   buyer=buyer), None, S.now()))
    log.info("Старый заказ %s %s: попросил покупателя написать команду", platform, external_id)
    return True


def on_buyer_message(platform: str, chat_id: str, text: str) -> None:
    if _is_command(text):
        def _pending():
            return S.row("SELECT * FROM pending WHERE platform=? AND chat_id=? ORDER BY notified_at LIMIT 1", (platform, chat_id))
        p = _pending()
        if not p and platform in rescan_hooks:
            global _quiet_scan
            try:  # вдруг заказ пришёл, пока бот не смотрел: проверим прямо сейчас
                _quiet_scan = True
                rescan_hooks[platform]()
            except Exception as e:  # noqa: BLE001
                log.warning("Перепроверка заказов не удалась: %s", e)
            finally:
                _quiet_scan = False
            p = _pending()
        if p:
            S.execute("DELETE FROM pending WHERE platform=? AND external_id=?", (platform, p["external_id"]))
            on_new_order(platform, p["external_id"], p["chat_id"], p["buyer"] or "", p["title"] or "",
                         p["amount"] or 1, p["lot_id"], p["category"], nick=p.get("nick") or "")
            return
        active = S.row(f"SELECT * FROM orders WHERE platform=? AND chat_id=? AND status IN ({','.join('?' * len(S.ACTIVE))}) "
                       "ORDER BY id DESC LIMIT 1", (platform, chat_id, *S.ACTIVE))
        if not active:
            # заказ «не выдан» из-за ошибки, но на площадке он всё ещё оплачен: начинаем заново
            paid = {k for k, v in (scan_report.get(platform) or {}).items() if v.get("verdict", "").startswith("уже в панели")}
            failed = S.row("SELECT * FROM orders WHERE platform=? AND chat_id=? AND status=? ORDER BY id DESC LIMIT 1",
                           (platform, chat_id, S.FAILED))
            if failed and str(failed["external_id"]) in paid:
                revive_order(failed, "покупатель написал команду, заказ на площадке ещё оплачен")
                return
        if not active:
            S.event(platform, f"Покупатель написал команду, но оплаченного заказа на фрукт не нашлось (чат {chat_id})")
            S.execute("INSERT INTO outbox(platform,chat_id,text,order_id,created_at) VALUES(?,?,?,?,?)",
                      (platform, chat_id, S.template("msg_no_order"), None, S.now()))
            tg.notify("problem", f"❓ {platform}: покупатель написал команду, но заказ не найден")
            return
    oo = S.row("SELECT * FROM orders WHERE platform=? AND chat_id=? AND status=? ORDER BY id DESC LIMIT 1",
               (platform, chat_id, S.AWAITING_OFFER))
    if oo:
        on_offer_message(oo, text)
        return
    if _fix_order_nick(platform, chat_id, text):
        return
    om = S.row("SELECT * FROM orders WHERE platform=? AND chat_id=? AND status=? ORDER BY id DESC LIMIT 1",
               (platform, chat_id, S.AWAITING_MODE))
    if om:
        mode = parse_mode(text)
        if mode:
            set_mode(om["id"], mode)
        elif not autoreply(platform, chat_id, text, om):
            S.send_to_buyer(om, S.template("msg_bad_mode"))
        return
    o = S.row("SELECT * FROM orders WHERE platform=? AND chat_id=? AND status=? ORDER BY id DESC LIMIT 1",
              (platform, chat_id, S.AWAITING_NICK))
    if not o:
        last = S.row("SELECT * FROM orders WHERE platform=? AND chat_id=? ORDER BY id DESC LIMIT 1", (platform, chat_id))
        autoreply(platform, chat_id, text, last)
        return
    nick = fruits.parse_nick(text)
    if not nick or nick.lower() in STOP_WORDS:
        if not autoreply(platform, chat_id, text, o):
            S.send_to_buyer(o, S.template("msg_bad_nick"))
        return
    accept_nick(o, nick)


def _fix_order_nick(platform: str, chat_id: str, text: str) -> bool:
    """Ник взяли из заказа, а покупатель пишет другой ник одним словом: исправляем, пока бот ещё не начал выдачу."""
    o = S.row("SELECT * FROM orders WHERE platform=? AND chat_id=? AND status IN (?,?) ORDER BY id DESC LIMIT 1",
              (platform, chat_id, S.AWAITING_MODE, S.QUEUED))
    if not o or "Ник взят из заказа" not in (o.get("history") or ""):
        return False
    t = (text or "").strip().lstrip("@")
    if len(t.split()) != 1 or parse_mode(t) or _is_command(t):
        return False
    nick = fruits.parse_nick(t)
    if not nick or nick.lower() in STOP_WORDS or nick.lower() == (o.get("nick") or "").lower():
        return False
    if roblox_lookup(nick) is None:
        return False  # такого игрока нет: это просто сообщение, а не ник
    S.update_order(o["id"], f"Покупатель исправил ник: {nick}", status=S.AWAITING_NICK, nick=None)
    accept_nick(S.order(o["id"]), nick)
    return True


def accept_nick(o: dict, nick: str) -> None:
    user_id = ""
    if S.get_setting("check_nick_roblox") == "1" or _mode_setting() != S.TO_BOT:
        real = roblox_lookup(nick)
        if real is None:
            S.send_to_buyer(o, S.template("msg_nick_not_found", nick=nick))
            S.add_history(o["id"], f"Ник {nick}: в Roblox такого нет, ждём правильный")
            return
        if real:
            nick, user_id = real["name"], real["id"]
    set_nick(o["id"], nick, notify=True, user_id=user_id)


def set_nick(order_id: int, nick: str, notify: bool = False, user_id: str = ""):
    o = S.order(order_id)
    if not o:
        return
    fields = {"nick": nick}
    if user_id:
        fields["buyer_user_id"] = user_id
    if o["status"] in (S.AWAITING_NICK, S.NEEDS_FRUIT):
        mode = o.get("join_mode") or ""
        setting = _mode_setting()
        if not mode and setting in (S.TO_BOT, S.TO_BUYER):
            mode = setting
            fields["join_mode"] = mode
        fields["status"] = S.AWAITING_MODE if not mode and notify else S.status_after_nick(o["fruit"])
        if not mode and not notify:  # ник указали в панели: встречу берём по умолчанию
            fields["join_mode"] = S.get_setting("join_mode_default") or S.TO_BOT
    S.update_order(order_id, f"Ник покупателя: {nick}", **fields)
    if notify:
        o = S.order(order_id)
        if o["status"] == S.AWAITING_MODE:
            S.send_to_buyer(o, S.template("msg_ask_mode"))
        else:
            _after_ready(o)


def set_fruit(order_id: int, fruit: str):
    o = S.order(order_id)
    if not o:
        return
    fruit = fruits.canonical(fruit)
    status = o["status"]
    if status == S.NEEDS_FRUIT:
        status = S.QUEUED
    S.update_order(order_id, f"Фрукт указан вручную: {fruit}", fruit=fruit, status=status)


def on_order_cancelled(platform: str, external_id: str, reason: str):
    o = S.row("SELECT * FROM orders WHERE platform=? AND external_id=?", (platform, external_id))
    if o and o["status"] in S.ACTIVE:
        S.update_order(o["id"], f"Отменён: {reason}", status=S.CANCELLED)


# ---------- аккаунты-выдатчики (скрипт в игре) ----------
def join_link(acc: dict) -> str:
    if acc.get("join_link"):
        return acc["join_link"]
    if acc.get("place_id") and acc.get("server_id"):
        return f"https://www.roblox.com/games/start?placeId={acc['place_id']}&gameInstanceId={acc['server_id']}"
    return f"профиль {acc['username']} → «Присоединиться»"


def heartbeat(acc: dict, fruit_list: dict | None, place_id: str, server_id: str, status_text: str):
    fields = {"last_seen": S.now(), "status_text": status_text or ""}
    if place_id and server_id:
        fields["place_id"], fields["server_id"] = place_id, server_id
    if fruit_list is not None:
        norm: dict[str, int] = {}
        for name, cnt in fruit_list.items():
            c = fruits.canonical(name)
            if c:
                norm[c] = norm.get(c, 0) + int(cnt or 0)
        fields["fruits"] = json.dumps(norm, ensure_ascii=False)
    cols = ", ".join(f"{k}=?" for k in fields)
    S.execute(f"UPDATE accounts SET {cols} WHERE id=?", (*fields.values(), acc["id"]))


def offer_list(o: dict) -> list[str]:
    try:
        d = json.loads(o.get("offer_fruits") or "{}")
    except ValueError:
        return []
    out: list[str] = []
    for k, v in (d or {}).items():
        out += [k] * int(v or 0)
    return out


def current_job(acc: dict) -> dict | None:
    return S.row("SELECT * FROM orders WHERE account_id=? AND status IN (?,?) ORDER BY id LIMIT 1",
                 (acc["id"], S.ASSIGNED, S.TRADING))


def claim(acc: dict, wait_minutes: int = 10) -> dict | None:
    """Аккаунт просит задание. Отдаём старейший заказ в очереди с фруктом, который у него есть."""
    if not acc["enabled"]:
        return None
    cur = current_job(acc)
    if cur:
        return cur
    have = {k for k, v in S.account_fruits(acc).items() if v > 0}
    with S._lock:
        for o in S.rows("SELECT * FROM orders WHERE status=? AND nick IS NOT NULL AND fruit IS NOT NULL ORDER BY id", (S.QUEUED,)):
            if o["fruit"] not in have:
                continue
            S.update_order(o["id"], f"Взят аккаунтом {acc['username']}", status=S.ASSIGNED, account_id=acc["id"],
                           assigned_at=S.now(), error="", attempts=o["attempts"] + 1)
            o = S.order(o["id"])
            break
        else:
            return None
    if o.get("join_mode") == S.TO_BUYER:
        msg = S.template("msg_assigned_to_buyer", fruit=o["fruit"], account=acc["username"], nick=o["nick"])
    else:
        msg = S.template("msg_assigned", fruit=o["fruit"], link=join_link(acc), account=acc["username"],
                         nick=o["nick"], wait=wait_minutes)
    offer = offer_list(o)
    if offer:
        what = ", ".join(offer)
        if "ничего не клади, просто прими" in msg:
            msg = msg.replace("ничего не клади, просто прими", f"положи в трейд {what} и прими")
        else:
            msg += f"\nВ трейд положи: {what}."
    S.send_to_buyer(o, msg)
    return o


_target_cache: dict[int, tuple[float, dict]] = {}


def buyer_target(acc: dict, order_id: int) -> dict:
    """Где сейчас покупатель: {'state': 'found', 'place', 'job'} или state = not_in_game / hidden / no_cookie / error."""
    o = S.order(order_id)
    if not o or o["account_id"] != acc["id"] or o.get("join_mode") != S.TO_BUYER:
        return {"state": "not_needed"}
    cached = _target_cache.get(order_id)
    if cached and S.now() - cached[0] < 8:
        return cached[1]
    import launcher  # здесь, чтобы не тянуть зависимость в тесты логики

    res: dict
    uid = o.get("buyer_user_id") or ""
    if not uid:
        info = roblox_lookup(o["nick"])
        uid = info["id"] if info else ""
        if uid:
            S.execute("UPDATE orders SET buyer_user_id=? WHERE id=?", (uid, order_id))
    cookie = launcher.get_cookie(acc)
    if not cookie:
        other = S.row("SELECT * FROM accounts WHERE enabled=1 AND roblox_cookie!='' LIMIT 1")
        cookie = launcher.get_cookie(other) if other else ""
    if not uid:
        res = {"state": "error", "message": "не нашёл покупателя в Roblox"}
    elif not cookie:
        res = {"state": "no_cookie"}
    else:
        try:
            p = launcher.presence(cookie, uid)
            if p.get("userPresenceType") == 2 and p.get("gameId"):
                res = {"state": "found", "place": str(p.get("placeId") or p.get("rootPlaceId")), "job": p["gameId"]}
            elif p.get("userPresenceType") == 2:
                res = {"state": "hidden"}
            else:
                res = {"state": "not_in_game"}
        except Exception as e:  # noqa: BLE001
            res = {"state": "error", "message": str(e)}
    _target_cache[order_id] = (S.now(), res)
    return res


def switch_to_bot(acc: dict, order_id: int, reason: str) -> bool:
    """Не удалось зайти к покупателю: просим его зайти к боту."""
    o = S.order(order_id)
    if not o or o["account_id"] != acc["id"] or o.get("join_mode") != S.TO_BUYER:
        return False
    S.update_order(order_id, f"Не удалось зайти к покупателю ({reason}), отправил ссылку на сервер бота", join_mode=S.TO_BOT)
    acc = S.row("SELECT * FROM accounts WHERE id=?", (acc["id"],))
    S.send_to_buyer(S.order(order_id), S.template("msg_cant_join_buyer", link=join_link(acc), account=acc["username"]))
    return True


def report(acc: dict, order_id: int, status: str, message: str = "") -> bool:
    o = S.order(order_id)
    if not o or o["account_id"] != acc["id"] or o["status"] not in (S.ASSIGNED, S.TRADING):
        return False
    if status == "trading":
        S.update_order(order_id, f"Покупатель в игре, трейд: {message}".rstrip(": "), status=S.TRADING)
    elif status == "done":
        S.update_order(order_id, f"ВЫДАНО аккаунтом {acc['username']}. {message}".strip(), status=S.DONE, done_at=S.now())
        o = S.order(order_id)
        S.send_to_buyer(o, S.template("msg_done", fruit=o["fruit"], nick=o["nick"]))
        tg.notify("done", f"✅ Выдано #{order_id}: {o['fruit']} → {o['nick']} (аккаунт {acc['username']})")
        if o["external_id"]:
            S.platform_action(o["platform"], "mark_sent", {"external_id": o["external_id"], "order_id": order_id})
        # фрукт ушёл: уменьшим остаток, следующий heartbeat всё равно пришлёт точный
        fr = S.account_fruits(acc)
        if fr.get(o["fruit"], 0) > 0:
            fr[o["fruit"]] -= 1
            S.execute("UPDATE accounts SET fruits=? WHERE id=?", (json.dumps(fr, ensure_ascii=False), acc["id"]))
    elif status == "failed":
        reason = message or "неизвестная ошибка"
        S.update_order(order_id, f"Не выдано: {reason}", status=S.FAILED, error=reason)
        o = S.order(order_id)
        S.send_to_buyer(o, S.template("msg_failed", reason=reason, fruit=o["fruit"], nick=o["nick"]))
        tg.notify("problem", f"❌ Не выдано #{order_id}: {o['fruit']} → {o['nick']}\nПричина: {reason}")
    else:
        S.add_history(order_id, f"{acc['username']}: {status} {message}".strip())
    return True


def maintenance():
    """Возвращает в очередь заказы, чей аккаунт пропал (вылетел, закрыли игру), пока покупатель ещё не в трейде."""
    # покупатель долго не выбирает, кто к кому заходит: берём вариант по умолчанию
    for o in S.rows("SELECT * FROM orders WHERE status=? AND updated_at<?", (S.AWAITING_MODE, S.now() - 600)):
        set_mode(o["id"], S.get_setting("join_mode_default") or S.TO_BOT)
    # покупатель долго не пишет, какие фрукты положит: ставим в очередь, в игре бот подождёт, пока он доложит
    for o in S.rows("SELECT * FROM orders WHERE status=? AND updated_at<?", (S.AWAITING_OFFER, S.now() - 900)):
        set_offer(o["id"], {}, notify=True)
    for o in S.rows("SELECT * FROM orders WHERE status=?", (S.ASSIGNED,)):
        acc = S.row("SELECT * FROM accounts WHERE id=?", (o["account_id"],))
        if acc is None or not S.account_online(acc):
            S.update_order(o["id"], "Аккаунт отключился, заказ вернулся в очередь", status=S.QUEUED, account_id=None)
    for o in S.rows("SELECT * FROM orders WHERE status=?", (S.TRADING,)):
        acc = S.row("SELECT * FROM accounts WHERE id=?", (o["account_id"],))
        if acc is None or not S.account_online(acc):
            S.update_order(o["id"], "Аккаунт отключился во время трейда, проверь вручную", status=S.FAILED,
                           error="аккаунт отключился во время трейда")
            tg.notify("problem", f"❌ Заказ #{o['id']}: аккаунт отключился во время трейда, проверь вручную")
