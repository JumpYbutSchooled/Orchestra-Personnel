"""Keep small secrets (the Gmail app password, a Google Maps key) out of the database in plain text.

- Windows: DPAPI. Only the same Windows account on the same PC can decrypt.
- macOS: the user's login Keychain. The database only holds "keychain:<id>". After an update
  macOS may ask once whether Orchestra Personnel may use it (the app isn't signed by Apple).
- Anything else (a server): base64, which is obfuscation only.
"""
from __future__ import annotations

import base64
import sys
import threading
import uuid

PREFIX_DPAPI = "dpapi:"
PREFIX_KEYCHAIN = "keychain:"
PREFIX_PLAIN = "b64:"
KEYCHAIN_SERVICE = "Orchestra Personnel"

_cache: dict[str, str] = {}         # stored value -> secret, so the Keychain is asked once per run
_cache_lock = threading.Lock()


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


def _keychain():
    """The macOS Keychain (keyring's macOS backend, used directly so no plugin lookup is needed)."""
    from keyring.backends import macOS
    return macOS.Keyring()


def encrypt(plain: str) -> str:
    if not plain:
        return ""
    if sys.platform == "win32":
        return PREFIX_DPAPI + base64.b64encode(_dpapi(plain.encode(), True)).decode()
    if sys.platform == "darwin":
        account = uuid.uuid4().hex
        try:
            _keychain().set_password(KEYCHAIN_SERVICE, account, plain)
        except Exception as e:      # keyring raises its own error types
            raise OSError(f"The Mac Keychain couldn't save it: {e}") from e
        stored = PREFIX_KEYCHAIN + account
        with _cache_lock:
            _cache[stored] = plain
        return stored
    return PREFIX_PLAIN + base64.b64encode(plain.encode()).decode()


def decrypt(stored: str) -> str:
    """Raises OSError if it can't be read here (another PC or user, or the Keychain said no)."""
    if not stored:
        return ""
    if stored.startswith(PREFIX_DPAPI):
        return _dpapi(base64.b64decode(stored[len(PREFIX_DPAPI):]), False).decode()
    if stored.startswith(PREFIX_KEYCHAIN):
        with _cache_lock:
            if stored in _cache:
                return _cache[stored]
        try:
            plain = _keychain().get_password(KEYCHAIN_SERVICE, stored[len(PREFIX_KEYCHAIN):])
        except Exception as e:
            raise OSError(f"The Mac Keychain didn't give the saved password back: {e}") from e
        if plain is None:
            raise OSError("The saved password isn't in this Mac's Keychain")
        with _cache_lock:
            _cache[stored] = plain
        return plain
    if stored.startswith(PREFIX_PLAIN):
        return base64.b64decode(stored[len(PREFIX_PLAIN):]).decode()
    return stored


def forget(stored: str) -> None:
    """Remove a secret that's being replaced or cleared (only Keychain entries need it)."""
    if not stored or not stored.startswith(PREFIX_KEYCHAIN):
        return
    with _cache_lock:
        _cache.pop(stored, None)
    try:
        _keychain().delete_password(KEYCHAIN_SERVICE, stored[len(PREFIX_KEYCHAIN):])
    except Exception:   # already gone, or the Keychain is locked: nothing to do
        pass
