"""Хранилище на SQLite: настройки, аккаунты Roblox, заказы, исходящие сообщения."""
import json
import os
import secrets
import sqlite3
import threading
import time

DATA_DIR = os.environ.get("AUTOGIVE_DATA", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
DB_PATH = os.path.join(DATA_DIR, "autogive.db")

# Статусы заказа
AWAITING_NICK = "awaiting_nick"   # ждём ник Roblox от покупателя
AWAITING_MODE = "awaiting_mode"   # ждём ответ: бот заходит к покупателю или покупатель к боту
AWAITING_OFFER = "awaiting_offer" # ждём, какие свои фрукты покупатель положит в трейд (правило 40%)
NEEDS_FRUIT = "needs_fruit"       # не поняли, какой фрукт, нужно указать в панели
QUEUED = "queued"                 # в очереди на выдачу
ASSIGNED = "assigned"             # взят аккаунтом, ждём покупателя в игре
TRADING = "trading"               # покупатель в игре, идёт трейд
DONE = "done"
FAILED = "failed"
CANCELLED = "cancelled"
ACTIVE = (AWAITING_NICK, AWAITING_MODE, AWAITING_OFFER, NEEDS_FRUIT, QUEUED, ASSIGNED, TRADING)

# Кто к кому заходит
TO_BOT = "to_bot"       # покупатель заходит на сервер бота по ссылке
TO_BUYER = "to_buyer"   # бот заходит на сервер покупателя

DEFAULT_SETTINGS = {
    "panel_password": "",
    "playerok_enabled": "0",
    "playerok_cookies": "",
    "playerok_user_agent": "",
    "playerok_proxy": "",
    "playerok_mark_sent": "1",
    "funpay_enabled": "0",
    "funpay_golden_key": "",
    "funpay_user_agent": "",
    "check_nick_roblox": "1",
    "autohide_enabled": "1",
    "autohide_interval": "60",
    "tg_token": "",
    "tg_chat_id": "",
    "tg_on_new": "1",
    "tg_on_done": "1",
    "tg_on_problem": "1",
    "tg_on_stock": "1",
    "autoreply_enabled": "1",
    "farm_key": "",
    "autolaunch_enabled": "0",
    "launch_place_id": "2753915549",
    "launch_gap": "10",
    "restart_after": "180",
    "launch_only_with_fruit": "1",
    "table_positions": "{}",     # запомненные торговые столы: {"placeId": [[x, y, z], ...]}
    "auto_register": "1",        # аккаунт, запустивший скрипт с ключом фермы, сам появляется в панели
    "saiko_dir": "",             # папка Saiko: сервер сам кладёт скрипт в её autoexec
    "launch_mode": "on_demand",  # on_demand — запускать аккаунт, когда пришёл заказ на его фрукт; always — держать все в игре
    "idle_close": "300",         # on_demand: закрывать игру, если аккаунт без дела столько секунд
    "autoreply_cooldown": "300",
    "agent_offline_after": "60",
    "saiko_roblox": "",  # путь к RobloxPlayerBeta.exe от Saiko; пусто = найти в %LOCALAPPDATA%\\Saiko\\Roblox
    "roblox_proxy": "",  # http://127.0.0.1:порт — если Roblox открывается только через VPN/прокси
    "category_filter": "Blox Fruits",   # заказы и товары только из этого раздела площадки (пусто = все)
    "join_mode": "ask",          # ask | to_bot | to_buyer
    "join_mode_default": "to_bot",
    "old_orders_hours": "24",    # старые оплаченные заказы берём, только если оплачены не раньше, чем столько часов назад
    "old_orders_enabled": "1",  # оплаченные до запуска бота заказы: попросить покупателя написать команду
    "start_command": "!выдача",
    "msg_no_order": (
        "Не нашёл у тебя оплаченного заказа на фрукт Blox Fruits, который бот может выдать сам. "
        "Если заказ есть, продавец скоро ответит."
    ),
    "msg_old_order": (
        "Привет! Вижу твой оплаченный заказ: {title}. Автовыдача уже работает 🤖\n"
        "Напиши в этот чат команду {command}, и бот начнёт выдавать твой заказ."
    ),
    "offer_enabled": "1",       # спрашивать, какие фрукты покупатель положит в трейд (правило 40%)
    "offer_ratio": "0.6",
    "offer_eat": "1",           # после трейда бот съедает фрукты покупателя по одному       # с его стороны нужно не меньше этой доли цены фрукта (40% разницы -> 0.6)
    "msg_ask_offer": (
        "Игра не даёт отдать фрукт бесплатно: в трейде разница ценности должна быть не больше 40%.\n"
        "Поэтому с твоей стороны нужно положить свои фрукты примерно на {need} Beli или дороже.\n"
        "Напиши, какие фрукты из твоего инвентаря положишь (например: Spin, Bomb). Бот их заберёт и съест, тебе они не вернутся."
    ),
    "msg_offer_low": "Этого мало: {have} Beli, а нужно примерно {need} Beli. Добавь ещё фрукт и напиши весь список заново.",
    "msg_offer_none": (
        "Без фруктов с твоей стороны игра не даст провести обмен. Купи любой дешёвый фрукт у дилера "
        "(на сумму от {need} Beli) и напиши его название."
    ),
    "msg_offer_ok": "Принято: положишь в трейд {offer}. Бот их заберёт и съест.",
    "msg_ask_mode": (
        "Как тебе удобнее получить фрукт?\n"
        "1 — бот сам зайдёт к тебе на сервер (в Roblox: Настройки → Конфиденциальность → «Кто может присоединиться ко мне» = Все)\n"
        "2 — ты зайдёшь к боту по ссылке\n"
        "Ответь цифрой 1 или 2."
    ),
    "msg_bad_mode": "Ответь, пожалуйста, цифрой: 1 — бот зайдёт к тебе, 2 — ты зайдёшь к боту.",
    "msg_assigned_to_buyer": (
        "Бот {account} идёт к тебе за выдачей {fruit} 🚀\n"
        "Будь в Blox Fruits и не меняй сервер. Когда бот появится, он сядет за торговый стол: подойди и сядь напротив. "
        "Трейд откроется сам, ничего не клади, просто прими."
    ),
    "msg_cant_join_buyer": (
        "Не получается зайти к тебе на сервер (возможно, закрыты приглашения или ты не в игре). "
        "Давай наоборот: заходи к боту по ссылке: {link}"
    ),
    "msg_greeting": (
        "Привет! Спасибо за покупку: {fruit} 🍏\n"
        "Выдача автоматическая. Напиши одним сообщением свой ник в Roblox (Username, не отображаемое имя)."
    ),
    "msg_greeting_nick": (
        "Привет! Спасибо за покупку: {fruit} 🍏\n"
        "Выдача автоматическая. Ник из заказа: {nick}. Если он неверный, сразу напиши правильный ник сюда."
    ),
    "msg_bad_nick": "Не похоже на ник Roblox 🤔 Напиши только ник (Username), например: Player_123",
    "msg_nick_not_found": "Ник {nick} в Roblox не найден. Проверь написание и пришли ещё раз.",
    "msg_queued": "Принято! Ник: {nick}. Ты в очереди на выдачу (перед тобой: {position}). Я напишу, когда бот будет готов.",
    "msg_unknown_fruit": "Принято! Ник: {nick}. Продавец уточнит заказ и бот начнёт выдачу.",
    "msg_assigned": (
        "Бот готов выдать {fruit} 🎁\n"
        "1. Зайди в Blox Fruits на этот сервер: {link}\n"
        "2. Аккаунт бота: {account}\n"
        "3. Подойди к торговому столу, где сидит бот, и сядь напротив. Трейд откроется сам, ничего не клади, просто прими.\n"
        "Жду {wait} мин."
    ),
    "msg_done": "Готово ✅ {fruit} выдан на аккаунт {nick}. Подтверди, пожалуйста, заказ и оставь отзыв 🙏",
    "msg_failed": "Не получилось выдать автоматически ({reason}). Продавец скоро свяжется с тобой.",
}

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None


def now() -> float:
    return time.time()


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        os.makedirs(DATA_DIR, exist_ok=True)
        _conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _init(_conn)
        _migrate(_conn)
    return _conn


def _migrate(c: sqlite3.Connection):
    cols = {r[1] for r in c.execute("PRAGMA table_info(orders)").fetchall()}
    for name, ddl in [("lot_id", "TEXT"), ("join_mode", "TEXT DEFAULT ''"), ("buyer_user_id", "TEXT DEFAULT ''"),
                       ("offer_fruits", "TEXT DEFAULT ''")]:
        if name not in cols:
            c.execute(f"ALTER TABLE orders ADD COLUMN {name} {ddl}")
    acols = {r[1] for r in c.execute("PRAGMA table_info(accounts)").fetchall()}
    for name, ddl in [("roblox_cookie", "TEXT DEFAULT ''"), ("roblox_user_id", "TEXT DEFAULT ''"),
                      ("autolaunch", "INTEGER DEFAULT 1")]:
        if name not in acols:
            c.execute(f"ALTER TABLE accounts ADD COLUMN {name} {ddl}")
    pcols = {r[1] for r in c.execute("PRAGMA table_info(pending)").fetchall()}
    if pcols and "nick" not in pcols:
        c.execute("ALTER TABLE pending ADD COLUMN nick TEXT DEFAULT ''")


def _init(c: sqlite3.Connection):
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            agent_key TEXT NOT NULL UNIQUE,
            join_link TEXT DEFAULT '',
            note TEXT DEFAULT '',
            enabled INTEGER DEFAULT 1,
            fruits TEXT DEFAULT '{}',
            last_seen REAL DEFAULT 0,
            place_id TEXT DEFAULT '',
            server_id TEXT DEFAULT '',
            status_text TEXT DEFAULT '',
            created_at REAL
        );
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            external_id TEXT,
            chat_id TEXT,
            buyer TEXT DEFAULT '',
            item_title TEXT DEFAULT '',
            fruit TEXT,
            nick TEXT,
            status TEXT NOT NULL,
            account_id INTEGER,
            error TEXT DEFAULT '',
            attempts INTEGER DEFAULT 0,
            history TEXT DEFAULT '[]',
            created_at REAL,
            updated_at REAL,
            assigned_at REAL,
            done_at REAL,
            UNIQUE(platform, external_id)
        );
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL,
            platform TEXT,
            text TEXT
        );
        CREATE TABLE IF NOT EXISTS pending (
            platform TEXT NOT NULL,
            external_id TEXT NOT NULL,
            chat_id TEXT,
            buyer TEXT,
            title TEXT,
            lot_id TEXT,
            category TEXT,
            amount INTEGER DEFAULT 1,
            notified_at REAL,
            nick TEXT DEFAULT '',
            PRIMARY KEY (platform, external_id)
        );
        CREATE TABLE IF NOT EXISTS outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            chat_id TEXT NOT NULL,
            text TEXT NOT NULL,
            order_id INTEGER,
            created_at REAL,
            sent_at REAL,
            tries INTEGER DEFAULT 0,
            error TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at REAL,
            done_at REAL,
            tries INTEGER DEFAULT 0,
            error TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS lots (
            platform TEXT NOT NULL,
            lot_id TEXT NOT NULL,
            title TEXT DEFAULT '',
            fruit TEXT,
            state TEXT DEFAULT '',
            hidden_by_bot INTEGER DEFAULT 0,
            updated_at REAL,
            PRIMARY KEY (platform, lot_id)
        );
        CREATE TABLE IF NOT EXISTS autoreplies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            keywords TEXT NOT NULL,
            answer TEXT NOT NULL,
            enabled INTEGER DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            keyword TEXT NOT NULL,
            fruit TEXT NOT NULL
        );
        """
    )


DEFAULT_AUTOREPLIES = [
    ("когда, скоро, долго, сколько ждать, где фрукт, где мой, ну что",
     "Статус твоего заказа: {status}."),
    ("как зайти, ссылк, какой сервер, не могу зайти, не пускает, сервер полный",
     "Ссылка на сервер бота: {link}\nЕсли не получается зайти, напиши сюда, продавец поможет."),
    ("как получить, куда садиться, за стол, какой стол, трейд",
     "Зайди на сервер бота, подойди к торговому столу, где сидит {account}, и сядь напротив. "
     "Трейд откроется сам: ничего не клади, просто подтверди."),
    ("не пришло, не выдали, не получил, обман",
     "Статус твоего заказа: {status}. Если что-то пошло не так, продавец скоро ответит лично."),
]


def seed_defaults():
    if not get_setting("farm_key"):
        set_setting("farm_key", secrets.token_urlsafe(16))
    if get_setting("autoreplies_seeded") != "1":
        if not rows("SELECT id FROM autoreplies LIMIT 1"):
            for k, a in DEFAULT_AUTOREPLIES:
                execute("INSERT INTO autoreplies(keywords, answer) VALUES(?,?)", (k, a))
        set_setting("autoreplies_seeded", "1")


def rows(sql: str, args=()) -> list[dict]:
    with _lock:
        return [dict(r) for r in conn().execute(sql, args).fetchall()]


def row(sql: str, args=()) -> dict | None:
    r = rows(sql, args)
    return r[0] if r else None


def execute(sql: str, args=()) -> int:
    with _lock:
        cur = conn().execute(sql, args)
        return cur.lastrowid


# ---------- настройки ----------
def get_setting(key: str) -> str:
    r = row("SELECT value FROM settings WHERE key=?", (key,))
    if r is None:
        return DEFAULT_SETTINGS.get(key, "")
    return r["value"]


def set_setting(key: str, value: str):
    execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def all_settings() -> dict:
    out = dict(DEFAULT_SETTINGS)
    for r in rows("SELECT key,value FROM settings"):
        out[r["key"]] = r["value"]
    return out


# ---------- аккаунты ----------
def new_agent_key() -> str:
    return secrets.token_urlsafe(18)


def add_account(username: str, fruits: dict | None = None, join_link: str = "", note: str = "") -> int:
    return execute(
        "INSERT INTO accounts(username,agent_key,join_link,note,fruits,created_at) VALUES(?,?,?,?,?,?)",
        (username, new_agent_key(), join_link, note, json.dumps(fruits or {}, ensure_ascii=False), now()),
    )


def account_by_key(key: str) -> dict | None:
    if not key:
        return None
    return row("SELECT * FROM accounts WHERE agent_key=?", (key,))


def account_online(acc: dict) -> bool:
    return now() - (acc.get("last_seen") or 0) <= float(get_setting("agent_offline_after") or 60)


def account_fruits(acc: dict) -> dict:
    try:
        return json.loads(acc.get("fruits") or "{}")
    except ValueError:
        return {}


def stock() -> dict[str, int]:
    """Сколько каждого фрукта лежит на включённых аккаунтах."""
    out: dict[str, int] = {}
    for a in rows("SELECT * FROM accounts WHERE enabled=1"):
        for f, n in account_fruits(a).items():
            out[f] = out.get(f, 0) + int(n or 0)
    return out


def available() -> dict[str, int]:
    """Свободный остаток: лежит на аккаунтах минус уже купленное, но ещё не выданное."""
    out = stock()
    for o in rows(f"SELECT fruit FROM orders WHERE fruit IS NOT NULL AND status IN ({','.join('?' * len(ACTIVE))})", ACTIVE):
        out[o["fruit"]] = out.get(o["fruit"], 0) - 1
    return out


# ---------- заказы ----------
def order(order_id: int) -> dict | None:
    return row("SELECT * FROM orders WHERE id=?", (order_id,))


def add_history(order_id: int, text: str):
    with _lock:
        o = order(order_id)
        if not o:
            return
        h = json.loads(o["history"] or "[]")
        h.append([now(), text])
        execute("UPDATE orders SET history=?, updated_at=? WHERE id=?", (json.dumps(h[-50:], ensure_ascii=False), now(), order_id))


def update_order(order_id: int, note: str | None = None, **fields):
    if fields:
        fields["updated_at"] = now()
        cols = ", ".join(f"{k}=?" for k in fields)
        execute(f"UPDATE orders SET {cols} WHERE id=?", (*fields.values(), order_id))
    if note:
        add_history(order_id, note)


def create_order(platform: str, external_id: str | None, chat_id: str | None, buyer: str, item_title: str,
                 fruit: str | None, nick: str | None, status: str) -> int | None:
    with _lock:
        if external_id:
            ex = row("SELECT id FROM orders WHERE platform=? AND external_id=?", (platform, external_id))
            if ex:
                return None
        oid = execute(
            "INSERT INTO orders(platform,external_id,chat_id,buyer,item_title,fruit,nick,status,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (platform, external_id, chat_id, buyer, item_title, fruit, nick, status, now(), now()),
        )
    add_history(oid, f"Заказ создан ({platform}): «{item_title}»")
    return oid


def queue_position(order_id: int) -> int:
    r = row("SELECT COUNT(*) AS n FROM orders WHERE status=? AND id<?", (QUEUED, order_id))
    return r["n"] if r else 0


def status_after_nick(fruit: str | None) -> str:
    return QUEUED if fruit else NEEDS_FRUIT


# ---------- исходящие сообщения и действия на площадке ----------
def send_to_buyer(o: dict, text: str):
    if not o.get("chat_id") or not text:
        return
    execute("INSERT INTO outbox(platform,chat_id,text,order_id,created_at) VALUES(?,?,?,?,?)",
            (o["platform"], o["chat_id"], text, o["id"], now()))


def platform_action(platform: str, kind: str, payload: dict):
    execute("INSERT INTO actions(platform,kind,payload,created_at) VALUES(?,?,?,?)",
            (platform, kind, json.dumps(payload), now()))


def event(platform: str, text: str):
    """Событие без заказа (пропущенный заказ, команда без заказа и т. п.) — видно в ленте на сводке."""
    try:
        execute("INSERT INTO events(ts,platform,text) VALUES(?,?,?)", (now(), platform, text[:300]))
        execute("DELETE FROM events WHERE id < (SELECT MAX(id) - 300 FROM events)")
    except Exception:  # noqa: BLE001
        pass


def template(key: str, **kw) -> str:
    text = get_setting(key)
    try:
        return text.format(**kw)
    except (KeyError, IndexError, ValueError):
        return text
