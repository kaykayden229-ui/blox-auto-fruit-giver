"""Названия фруктов Blox Fruits и распознавание фрукта по названию товара."""
import re

# Каноническое имя -> русские/старые варианты, которые встречаются в названиях товаров.
# Сверь со списком в игре: если фрукт переименуют, добавь новое имя сюда
# или заведи правило в панели (вкладка «Товары»), правила панели важнее.
FRUITS: dict[str, list[str]] = {
    "Rocket": ["ракета"],
    "Spin": ["спин", "вращение"],
    "Blade": ["клинок", "блейд"],
    "Spring": ["пружина"],
    "Bomb": ["бомба"],
    "Smoke": ["дым"],
    "Spike": ["шип", "спайк"],
    "Flame": ["огонь", "флейм", "пламя"],
    "Ice": ["лёд", "лед", "айс"],
    "Sand": ["песок"],
    "Dark": ["тьма", "дарк"],
    "Eagle": ["орёл", "орел", "falcon", "сокол"],
    "Diamond": ["алмаз", "даймонд"],
    "Light": ["свет", "лайт"],
    "Rubber": ["резина", "rubber"],
    "Ghost": ["призрак", "гост"],
    "Magma": ["магма"],
    "Quake": ["землетрясение", "квейк"],
    "Buddha": ["будда"],
    "Love": ["любовь", "лав"],
    "Creation": ["созидание", "barrier", "барьер"],
    "Spider": ["паук", "string", "стринг"],
    "Sound": ["звук", "саунд"],
    "Phoenix": ["феникс"],
    "Portal": ["портал"],
    "Lightning": ["молния", "rumble", "рамбл"],
    "Pain": ["боль", "пейн", "paw"],
    "Blizzard": ["метель", "близзард"],
    "Gravity": ["гравитация"],
    "Mammoth": ["мамонт"],
    "T-Rex": ["t-rex", "trex", "ти-рекс", "тирекс", "рекс"],
    "Dough": ["тесто", "доу"],
    "Shadow": ["тень", "шадоу"],
    "Venom": ["яд", "веном"],
    "Gas": ["газ"],
    "Control": ["контроль"],
    "Spirit": ["дух", "спирит"],
    "Tiger": ["тигр", "леопард", "leopard"],
    "Yeti": ["йети"],
    "Kitsune": ["кицунэ", "кицуне", "китсуне"],
    "Dragon": ["дракон", "драгон"],
}

_LOOKUP: dict[str, str] = {}
for _name, _aliases in FRUITS.items():
    _LOOKUP[_name.lower()] = _name
    for _a in _aliases:
        _LOOKUP[_a.lower()] = _name


def canonical(name: str | None) -> str | None:
    """'Tiger-Tiger', 'tiger', 'Тигр' -> 'Tiger'. Неизвестное имя возвращается как есть (с заглавной)."""
    if not name:
        return None
    s = str(name).strip()
    # игровой формат "Tiger-Tiger" (но не "T-Rex")
    m = re.fullmatch(r"(.+)-\1", s, flags=re.IGNORECASE)
    if m:
        s = m.group(1)
    hit = _LOOKUP.get(s.lower())
    if hit:
        return hit
    return s[:1].upper() + s[1:]


def _words(text: str) -> str:
    return " " + re.sub(r"[^0-9a-zа-яё\-]+", " ", text.lower()) + " "


def detect(title: str | None, rules: list[tuple[str, str]] | None = None) -> str | None:
    """Ищет фрукт в названии товара. rules: [(ключевое слово, фрукт)] из панели, проверяются первыми.
    Если найдено несколько разных фруктов — возвращает None (пусть решает человек)."""
    if not title:
        return None
    low = title.lower()
    for keyword, fruit in rules or []:
        if keyword and keyword.lower() in low:
            return canonical(fruit)
    text = _words(title)
    found = set()
    for alias, name in _LOOKUP.items():
        if f" {alias} " in text:
            found.add(name)
    if len(found) == 1:
        return found.pop()
    return None


NICK_RE = re.compile(r"^[A-Za-z0-9_]{3,20}$")


def parse_nick(text: str | None) -> str | None:
    """Достаёт ник Roblox из сообщения покупателя: 'ник: Player_123' / '@Player_123' / 'Player_123'."""
    if not text:
        return None
    t = text.strip()
    t = re.sub(r"^(мой\s+)?(ник(нейм)?|nick(name)?|username|юзернейм|логин)\s*(в\s+roblox|в\s+роблоксе?)?\s*[:\-–—=]?\s*", "", t, flags=re.IGNORECASE)
    t = t.strip().lstrip("@").strip(" .,!\"'«»`")
    if NICK_RE.fullmatch(t) and not t.startswith("_") and not t.endswith("_") and t.count("_") <= 1:
        return t
    return None


def is_known(name: str) -> bool:
    s = str(name or "").strip().lower()
    m = re.fullmatch(r"(.+)-\1", s)
    return (m.group(1) if m else s) in _LOOKUP


def parse_account_line(line: str) -> tuple[str | None, dict[str, int], list[str]]:
    """Строка из панели -> (ник, {фрукт: кол-во}, нераспознанные куски).
    Понимает: 'Ник Тигр', 'Ник - Тигр', 'Ник: Tiger, Gas x2', 'Ник | Дракон'.
    Пароли и прочее не сохраняются: всё, что не похоже на фрукт, попадает в нераспознанное."""
    line = line.strip().lstrip("@")
    if not line:
        return None, {}, []
    m = re.match(r"^([A-Za-z0-9_]{3,20})(?:\s*[:;|\t,—–]\s*|\s+-\s+|\s+|$)(.*)$", line)
    if not m:
        return None, {}, [line]
    nick, rest = m.group(1), m.group(2)
    found: dict[str, int] = {}
    unknown: list[str] = []
    for part in re.split(r"[,;:|/]+", rest):
        part = part.strip(" -—–:\t")
        if not part:
            continue
        cnt = 1
        mm = re.fullmatch(r"(.+?)\s*[x×х\*]\s*(\d+)", part, flags=re.IGNORECASE) or re.fullmatch(r"(\d+)\s*[x×х\*]?\s*(.+)", part)
        if mm:
            a, b = mm.group(1), mm.group(2)
            if a.isdigit():
                cnt, part = int(a), b
            else:
                part, cnt = a, int(b)
        # "Тигр Газ" через пробел
        words = [part] if is_known(part) else part.split()
        for w in words:
            if is_known(w):
                c = canonical(w)
                found[c] = found.get(c, 0) + cnt
            else:
                unknown.append(w)
    return nick, found, unknown


def _only_fruits(text: str) -> dict[str, int] | None:
    """Если текст целиком состоит из фруктов ("Gas", "Тигр x2, Газ") — вернёт их, иначе None."""
    _, fr, unknown = parse_account_line("X_X " + text)
    return fr if fr and not unknown else None


def parse_login_line(line: str) -> tuple[str, str, dict[str, int]] | None:
    """'Ник:Пароль' или 'Ник:Пароль:Фрукт' -> (ник, пароль, {фрукт: кол-во}).
    Возвращает None, если строка не в этом формате (например 'Ник: Tiger, Gas')."""
    line = line.strip().lstrip("@")
    sep = "\t" if "\t" in line else ":"
    if sep not in line:
        return None
    parts = line.split(sep)
    nick = parts[0].strip()
    if not NICK_RE.match(nick):
        return None
    rest = parts[1:]
    if _only_fruits(sep.join(rest)) is not None:
        return None  # это старый формат "Ник: фрукты"
    fr: dict[str, int] = {}
    if len(rest) >= 2:
        last = _only_fruits(rest[-1])
        if last is not None:
            fr, rest = last, rest[:-1]
    pw = sep.join(rest).strip()
    if not pw:
        return None
    return nick, pw, fr


# Цена фрукта у дилера в Beli (примерно, для правила «разница в трейде не больше 40%»).
# Настоящую разницу бот видит в окне трейда, эти цифры нужны только чтобы заранее подсказать покупателю.
PRICES = {
    "Rocket": 5_000, "Spin": 7_500, "Blade": 30_000, "Spring": 60_000, "Bomb": 80_000, "Smoke": 100_000,
    "Spike": 180_000, "Flame": 250_000, "Eagle": 300_000, "Ice": 350_000, "Sand": 420_000, "Dark": 500_000,
    "Ghost": 940_000, "Diamond": 600_000, "Light": 650_000, "Rubber": 750_000, "Creation": 1_400_000,
    "Magma": 850_000, "Quake": 1_000_000, "Buddha": 1_200_000, "Love": 1_300_000, "Spider": 1_500_000,
    "Sound": 1_700_000, "Phoenix": 1_800_000, "Portal": 1_900_000, "Lightning": 2_100_000, "Pain": 2_300_000,
    "Blizzard": 2_400_000, "Gravity": 2_500_000, "Mammoth": 2_700_000, "T-Rex": 2_700_000, "Dough": 2_800_000,
    "Shadow": 2_900_000, "Venom": 3_000_000, "Yeti": 3_000_000, "Gas": 3_200_000, "Control": 3_200_000,
    "Spirit": 3_400_000, "Dragon": 3_500_000, "Tiger": 5_000_000, "Kitsune": 8_000_000,
}


def price(name: str | None) -> int | None:
    return PRICES.get(canonical(name) or "") if name else None


def parse_fruit_list(text: str) -> dict[str, int]:
    """«Spin, Bomb x2 и газ» -> {'Spin': 1, 'Bomb': 2, 'Gas': 1}."""
    out: dict[str, int] = {}
    for part in re.split(r"[,;\n/|+]+|\s+и\s+|\s+and\s+", text or "", flags=re.IGNORECASE):
        part = part.strip(" .!-—–:\t")
        if not part:
            continue
        cnt = 1
        mm = re.fullmatch(r"(.+?)\s*[x×х\*]\s*(\d+)", part, flags=re.IGNORECASE) or re.fullmatch(r"(\d+)\s*[x×х\*]?\s*(.+)", part)
        if mm:
            a, b = mm.group(1), mm.group(2)
            cnt, part = (int(a), b) if a.isdigit() else (int(b), a)
        words = [part] if is_known(part) else part.split()
        for w in words:
            if is_known(w):
                c = canonical(w)
                out[c] = out.get(c, 0) + min(cnt, 10)
    return out


def _norm(t: str) -> str:
    return re.sub(r"[^0-9a-zа-яё]+", "", (t or "").lower())


def in_category(wanted: str, *texts: str | None) -> bool | None:
    """Относится ли товар к нужному разделу (например «Blox Fruits»).
    None — данных о разделе нет. Пустой wanted — фильтр выключен (True)."""
    w = _norm(wanted)
    if not w:
        return True
    joined = _norm(" ".join(t for t in texts if t))
    if not joined:
        return None
    if w in joined:
        return True
    if w == "bloxfruits":  # частые написания по-русски и слитно
        return any(a in joined for a in ("блоксфрутс", "блоксфрут", "bloxfruit", "блоксфрукт"))
    return False
