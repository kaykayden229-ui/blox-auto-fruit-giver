"""Шифрование куки аккаунтов Roblox. На Windows через DPAPI: расшифровать может только
этот же пользователь Windows на этом же компьютере. На других системах только base64 (без шифрования)."""
import base64
import ctypes
import sys

IS_WIN = sys.platform == "win32"

if IS_WIN:
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _call(fn, data: bytes) -> bytes:
        buf = ctypes.create_string_buffer(data, len(data))
        blob_in = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = _Blob()
        if not fn(ctypes.byref(blob_in), None, None, None, None, 0x01, ctypes.byref(blob_out)):  # UI_FORBIDDEN
            raise ctypes.WinError()
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(blob_out.pbData)

    def _protect(data: bytes) -> bytes:
        return _call(ctypes.windll.crypt32.CryptProtectData, data)

    def _unprotect(data: bytes) -> bytes:
        return _call(ctypes.windll.crypt32.CryptUnprotectData, data)


def encrypt(text: str) -> str:
    if not text:
        return ""
    raw = text.encode()
    if IS_WIN:
        return "dpapi:" + base64.b64encode(_protect(raw)).decode()
    return "plain:" + base64.b64encode(raw).decode()


def decrypt(blob: str) -> str:
    if not blob:
        return ""
    kind, _, data = blob.partition(":")
    raw = base64.b64decode(data)
    if kind == "dpapi":
        if not IS_WIN:
            raise RuntimeError("Куки зашифрованы на Windows и здесь не читаются")
        return _unprotect(raw).decode()
    return raw.decode()
