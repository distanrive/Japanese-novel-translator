"""Windows DPAPI storage for the DeepSeek API key.

The key is encrypted with the current Windows user's credentials. It is never
written to disk in plaintext by the GUI. On non-Windows platforms the GUI asks
the user to provide ``DEEPSEEK_API_KEY`` through the environment instead.
"""

from __future__ import annotations

import ctypes
import sys

_CRYPTPROTECT_UI_FORBIDDEN = 0x01


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.c_void_p),
    ]


def _require_windows() -> None:
    if sys.platform != "win32":
        raise RuntimeError(
            "API Key 加密保存目前仅支持 Windows（DPAPI）。"
            "其他系统请使用环境变量 DEEPSEEK_API_KEY。"
        )


def protect_secret(plaintext: str) -> str:
    """Encrypt ``plaintext`` for the current Windows user and return hex."""

    if not plaintext:
        return ""
    _require_windows()
    raw = plaintext.encode("utf-8")
    buffer = ctypes.create_string_buffer(raw, len(raw))
    blob_in = _DataBlob(len(raw), ctypes.cast(buffer, ctypes.c_void_p))
    blob_out = _DataBlob()
    ok = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        "NovelTranslator API Key",
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise OSError("DPAPI 加密失败")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData).hex()
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def unprotect_secret(cipher_hex: str) -> str:
    """Decrypt a hex string previously returned by :func:`protect_secret`."""

    if not cipher_hex:
        return ""
    _require_windows()
    try:
        raw = bytes.fromhex(cipher_hex)
    except ValueError as exc:
        raise OSError("保存的 API Key 数据已损坏") from exc
    buffer = ctypes.create_string_buffer(raw, len(raw))
    blob_in = _DataBlob(len(raw), ctypes.cast(buffer, ctypes.c_void_p))
    blob_out = _DataBlob()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        _CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise OSError("DPAPI 解密失败")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData).decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))
