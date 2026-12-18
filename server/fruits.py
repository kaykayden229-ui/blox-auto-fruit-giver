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
