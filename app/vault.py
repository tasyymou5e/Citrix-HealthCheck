"""Encrypts saved passwords with AES-256-GCM. The key lives in its own volume, not in the database."""

from __future__ import annotations

import json
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.models import Secret

NONCE = 12


class VaultError(Exception):
    """The stored secret does not belong to this key or this account."""


class Vault:
    def __init__(self, key: bytes) -> None:
        if len(key) != 32:
            raise ValueError("The vault key must be 32 bytes")
        self._aes = AESGCM(key)

    def encrypt(self, secret: Secret, *bound_to: object) -> bytes:
        """`bound_to` (site, kind, user name, targets) must be the same when it is decrypted."""
        nonce = os.urandom(NONCE)
        return nonce + self._aes.encrypt(nonce, secret.reveal().encode(), _context(bound_to))

    def decrypt(self, blob: bytes, *bound_to: object) -> Secret:
        blob = bytes(blob)
        try:
            return Secret(self._aes.decrypt(blob[:NONCE], blob[NONCE:], _context(bound_to)).decode())
        except (InvalidTag, ValueError):
            raise VaultError("The saved password cannot be read. Enter it again.") from None


def _context(parts: tuple[object, ...]) -> bytes:
    return json.dumps([str(p) for p in parts]).encode()
