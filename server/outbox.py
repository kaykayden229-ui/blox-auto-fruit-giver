"""Общая доставка сообщений покупателям и действий на площадке (для всех площадок)."""
import json
import logging
import threading
import time
from typing import Callable

import store as S

log = logging.getLogger("autogive.outbox")


def run(platform: str, send: Callable[[str, str], None], actions: dict[str, Callable[[dict], None]] | None,
        stop: threading.Event, actions_enabled: Callable[[], bool] = lambda: True):
    """send(chat_id, text) отправляет сообщение; actions: {"mark_sent": fn(payload)}."""
    while not stop.is_set():
        try:
            for m in S.rows("SELECT * FROM outbox WHERE platform=? AND sent_at IS NULL AND tries<5 ORDER BY id LIMIT 10", (platform,)):
                try:
                    send(m["chat_id"], m["text"])
                    S.execute("UPDATE outbox SET sent_at=? WHERE id=?", (S.now(), m["id"]))
                except Exception as e:  # noqa: BLE001
                    S.execute("UPDATE outbox SET tries=tries+1, error=? WHERE id=?", (str(e)[:300], m["id"]))
                    log.warning("[%s] не отправилось сообщение #%s: %s", platform, m["id"], e)
                time.sleep(1.2)  # не спамим площадку
            for a in S.rows("SELECT * FROM actions WHERE platform=? AND done_at IS NULL AND tries<5 ORDER BY id LIMIT 5", (platform,)):
                fn = (actions or {}).get(a["kind"])
                if fn is None or not actions_enabled():
                    S.execute("UPDATE actions SET done_at=?, error='пропущено' WHERE id=?", (S.now(), a["id"]))
                    continue
                try:
                    fn(json.loads(a["payload"]))
                    S.execute("UPDATE actions SET done_at=? WHERE id=?", (S.now(), a["id"]))
                except Exception as e:  # noqa: BLE001
                    S.execute("UPDATE actions SET tries=tries+1, error=? WHERE id=?", (str(e)[:300], a["id"]))
                    log.warning("[%s] действие %s не выполнено: %s", platform, a["kind"], e)
        except Exception:  # noqa: BLE001
            log.exception("outbox %s", platform)
        stop.wait(2)
