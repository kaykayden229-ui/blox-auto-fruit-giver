"""Вход в Playerok по почте и коду из письма (как на сайте): без ручного копирования cookies.

1) send_code(email) — Playerok присылает на почту код.
2) verify(email, code) — проверяем код, Playerok отдаёт cookies входа (token и др.), мы их сохраняем.
Код и почта нигде не хранятся, сохраняются только cookies (как и раньше при ручной вставке).
"""
import json
import logging
import re

import store as S

log = logging.getLogger("autogive.playerok_auth")

URL = "https://playerok.com/graphql"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/146.0.0.0 Safari/537.36")
Q_SEND = "mutation getEmailAuthCode($email: String!) {\n  getEmailAuthCode(input: {email: $email})\n}"
Q_CHECK = ("mutation checkEmailAuthCode($input: CheckEmailAuthCodeInput!) {\n  checkEmailAuthCode(input: $input) {\n"
           "    id\n    username\n    email\n    __typename\n  }\n}")
AUTH_COOKIES = ("token", "access", "refresh", "__ddg5_", "__ddg1_", "__ddg2_", "__ddg8_", "__ddg9_", "__ddg10_")
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class AuthError(Exception):
    pass


def _session():
    proxy = S.get_setting("playerok_proxy").strip() or None
    if proxy and "://" not in proxy:
        proxy = "http://" + proxy
    try:  # как сам PlayerokAPI: curl_cffi притворяется настоящим Chrome, иначе защита сайта может не пустить
        from curl_cffi import requests as creq
        s = creq.Session(impersonate="chrome")
        if proxy:
            s.proxies = {"http": proxy, "https": proxy}
        return s
    except Exception:  # noqa: BLE001
        import requests
        s = requests.Session()
        if proxy:
            s.proxies = {"http": proxy, "https": proxy}
        return s


# одна сессия на весь вход: между «прислать код» и «проверить код» сохраняются cookies защиты сайта
_sessions: dict[str, object] = {}


def _post(sess, op: str, query: str, variables: dict) -> dict:
    headers = {
        "accept": "*/*",
        "accept-language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "apollo-require-preflight": "true",
        "apollographql-client-name": "web",
        "content-type": "application/json",
        "origin": "https://playerok.com",
        "referer": "https://playerok.com/",
        "user-agent": S.get_setting("playerok_user_agent").strip() or UA,
        "x-gql-op": op,
        "x-apollo-operation-name": op,
        "x-gql-path": "/",
    }
    r = sess.post(URL, headers=headers, data=json.dumps({"operationName": op, "variables": variables, "query": query}),
                  timeout=30)
    text = r.text or ""
    if r.status_code >= 400 and ("ddos-guard" in text.lower() or "just a moment" in text.lower()):
        raise AuthError("Playerok не пустил запрос (защита от ботов). Укажи прокси или User-Agent своего браузера и попробуй ещё раз")
    try:
        data = r.json()
    except ValueError as e:
        raise AuthError(f"Playerok ответил {r.status_code}, не JSON") from e
    if data.get("errors"):
        msg = data["errors"][0].get("message") or "ошибка"
        raise AuthError(f"Playerok: {msg}")
    return data.get("data") or {}


def send_code(email: str) -> None:
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email):
        raise AuthError("Это не похоже на почту")
    sess = _session()
    _sessions[email] = sess
    data = _post(sess, "getEmailAuthCode", Q_SEND, {"email": email})
    if not data.get("getEmailAuthCode"):
        raise AuthError("Playerok не отправил код. Проверь почту и попробуй ещё раз через минуту")


def _cookies_of(sess) -> dict:
    out = {}
    jar = getattr(sess, "cookies", None)
    try:
        items = jar.items() if hasattr(jar, "items") else [(c.name, c.value) for c in jar]
    except Exception:  # noqa: BLE001
        items = []
    for k, v in items:
        if k in AUTH_COOKIES and v:
            out[k] = v
    return out


def verify(email: str, code: str) -> dict:
    """Проверяет код. Возвращает {'username': ...} и сохраняет cookies входа в настройки."""
    email = (email or "").strip().lower()
    code = re.sub(r"\D+", "", code or "")
    if not code:
        raise AuthError("Введи код из письма")
    sess = _sessions.get(email) or _session()
    data = _post(sess, "checkEmailAuthCode", Q_CHECK, {"input": {"email": email, "code": code}})
    user = data.get("checkEmailAuthCode")
    if not isinstance(user, dict):
        raise AuthError("Код не подошёл")
    cookies = _cookies_of(sess)
    if not cookies.get("token") and not cookies.get("refresh"):
        raise AuthError("Код принят, но Playerok не выдал cookies входа. Попробуй ещё раз или вставь cookies вручную")
    S.set_setting("playerok_cookies", "; ".join(f"{k}={v}" for k, v in cookies.items()))
    _sessions.pop(email, None)
    log.info("Playerok: вошли по почте как %s", user.get("username"))
    return {"username": user.get("username") or ""}
