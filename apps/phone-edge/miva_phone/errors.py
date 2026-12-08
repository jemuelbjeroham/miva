"""The one error type the desk raises: an HTTP status and a short reason the caller (MIVA) can act on."""

from __future__ import annotations


class PhoneError(Exception):
    def __init__(self, status: int, detail: str, *, extra: dict | None = None) -> None:
        super().__init__(detail)
        self.status, self.detail, self.extra = status, detail, extra or {}


class DbusError(Exception):
    """A D-Bus method returned an error (name like org.bluez.Error.Failed)."""

    def __init__(self, name: str, message: str = "") -> None:
        super().__init__(f"{name}: {message}" if message else name)
        self.name, self.message = name, message
