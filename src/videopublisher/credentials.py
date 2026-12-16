from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from typing import Protocol


class CredentialStore(Protocol):
    def save(self, target: str, username: str, password: str) -> None: ...

    def exists(self, target: str) -> bool: ...


class CredentialStoreError(RuntimeError):
    pass


class WindowsCredentialStore:
    """Store account passwords in Windows Credential Manager, never in SQLite."""

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2
    ERROR_NOT_FOUND = 1168

    def __init__(self) -> None:
        if os.name != "nt":
            raise CredentialStoreError("此登录资料存储仅支持 Windows Credential Manager")
        self._advapi = ctypes.WinDLL("Advapi32", use_last_error=True)
        self._lpbyte = ctypes.POINTER(ctypes.c_byte)

        class CredentialAttribute(ctypes.Structure):
            _fields_ = [("Keyword", wintypes.LPWSTR), ("Flags", wintypes.DWORD), ("ValueSize", wintypes.DWORD), ("Value", self._lpbyte)]

        class FileTime(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        class Credential(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR),
                ("LastWritten", FileTime),
                ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", self._lpbyte),
                ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.POINTER(CredentialAttribute)),
                ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR),
            ]

        self._credential = Credential
        self._advapi.CredWriteW.argtypes = [ctypes.POINTER(Credential), wintypes.DWORD]
        self._advapi.CredWriteW.restype = wintypes.BOOL
        self._advapi.CredReadW.argtypes = [wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(Credential))]
        self._advapi.CredReadW.restype = wintypes.BOOL
        self._advapi.CredFree.argtypes = [ctypes.c_void_p]

    def save(self, target: str, username: str, password: str) -> None:
        if not password:
            raise CredentialStoreError("密码不能为空")
        blob = password.encode("utf-16-le")
        buffer = ctypes.create_string_buffer(blob)
        credential = self._credential()
        credential.Type = self.CRED_TYPE_GENERIC
        credential.TargetName = target
        credential.CredentialBlobSize = len(blob)
        credential.CredentialBlob = ctypes.cast(buffer, self._lpbyte)
        credential.Persist = self.CRED_PERSIST_LOCAL_MACHINE
        credential.UserName = username
        if not self._advapi.CredWriteW(ctypes.byref(credential), 0):
            raise CredentialStoreError(str(ctypes.WinError(ctypes.get_last_error())))

    def exists(self, target: str) -> bool:
        credential = ctypes.POINTER(self._credential)()
        if not self._advapi.CredReadW(target, self.CRED_TYPE_GENERIC, 0, ctypes.byref(credential)):
            error = ctypes.get_last_error()
            if error == self.ERROR_NOT_FOUND:
                return False
            raise CredentialStoreError(str(ctypes.WinError(error)))
        self._advapi.CredFree(credential)
        return True
