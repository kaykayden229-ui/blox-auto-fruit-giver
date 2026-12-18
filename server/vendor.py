"""Скачивает библиотеку FunPayAPI (из проекта FunPayCardinal) при первом запуске.

У FunPayAPI нет пакета в pip, поэтому берём папку FunPayAPI из закреплённой версии репозитория.
"""
import io
import logging
import os
import shutil
import sys
import urllib.request
import zipfile

log = logging.getLogger("autogive.vendor")

VENDOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
FUNPAY_COMMIT = "d813d29a0f2a6ca3476c682945c4070a8aceef50"  # проверенная версия, декабрь 2026
FUNPAY_URL = f"https://github.com/sidor0912/FunPayCardinal/archive/{FUNPAY_COMMIT}.zip"


def ensure_funpayapi():
    target = os.path.join(VENDOR_DIR, "FunPayAPI")
    marker = os.path.join(target, ".commit")
    current = open(marker).read().strip() if os.path.exists(marker) else ""
    if current != FUNPAY_COMMIT:
        log.info("Скачиваю FunPayAPI (%s)...", FUNPAY_COMMIT[:7])
        with urllib.request.urlopen(FUNPAY_URL, timeout=60) as r:
            data = r.read()
        shutil.rmtree(target, ignore_errors=True)
        os.makedirs(target, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            prefix = None
            for name in z.namelist():
                parts = name.split("/", 2)
                if len(parts) == 3 and parts[1] == "FunPayAPI" and parts[2] and not name.endswith("/"):
                    prefix = parts[0]
                    out = os.path.join(target, *parts[2].split("/"))
                    os.makedirs(os.path.dirname(out), exist_ok=True)
                    with z.open(name) as src, open(out, "wb") as dst:
                        dst.write(src.read())
            if prefix is None:
                raise RuntimeError("В архиве FunPayCardinal нет папки FunPayAPI")
        with open(marker, "w") as f:
            f.write(FUNPAY_COMMIT)
    if VENDOR_DIR not in sys.path:
        sys.path.insert(0, VENDOR_DIR)
