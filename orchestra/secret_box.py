"""Encrypt small secrets (the Gmail app password) for the current Windows user.

Uses Windows DPAPI: only the same Windows account on the same PC can decrypt.
On other systems it falls back to base64 (obfuscation only) and says so.
"""
from __future__ import annotations

import base64
import sys

PREFIX_DPAPI = "dpapi:"
PREFIX_PLAIN = "b64:"


def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = BLOB()
    entropy_bytes = b"orchestra-personnel"
    ebuf = ctypes.create_string_buffer(entropy_bytes, len(entropy_bytes))
    entropy = BLOB(len(entropy_bytes), ctypes.cast(ebuf, ctypes.POINTER(ctypes.c_char)))
    CRYPTPROTECT_UI_FORBIDDEN = 0x1
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if protect:
        ok = fn(ctypes.byref(blob_in), "orchestra", ctypes.byref(entropy), None, None,
                CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out))
    else:
        ok = fn(ctypes.byref(blob_in), None, ctypes.byref(entropy), None, None,
                CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out))
    if not ok:
        raise OSError("Windows could not encrypt/decrypt the saved password")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def encrypt(plain: str) -> str:
    if not plain:
        return ""
    if sys.platform == "win32":
        return PREFIX_DPAPI + base64.b64encode(_dpapi(plain.encode(), True)).decode()
    return PREFIX_PLAIN + base64.b64encode(plain.encode()).decode()


def decrypt(stored: str) -> str:
    if not stored:
        return ""
    if stored.startswith(PREFIX_DPAPI):
        return _dpapi(base64.b64decode(stored[len(PREFIX_DPAPI):]), False).decode()
    if stored.startswith(PREFIX_PLAIN):
        return base64.b64decode(stored[len(PREFIX_PLAIN):]).decode()
    return stored
