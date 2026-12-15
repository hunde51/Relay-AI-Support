"""Symmetric encryption for OAuth tokens at rest.

Uses Fernet (AES-128-CBC + HMAC-SHA256) with a key derived from
EMAIL_ENCRYPTION_KEY (or JWT_SECRET as fallback).
"""
from base64 import urlsafe_b64decode, urlsafe_b64encode

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import settings


EMAIL_TOKEN_INFO = b"relayai-email-token-encryption"
WEBHOOK_SECRET_INFO = b"relayai-webhook-secret"


def _derive_key(info: bytes = EMAIL_TOKEN_INFO) -> bytes:
    raw = (settings.EMAIL_ENCRYPTION_KEY or settings.JWT_SECRET).encode()
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=info,
    )
    return urlsafe_b64encode(hkdf.derive(raw))


_fernet: Fernet | None = None


def _get_cipher() -> Fernet:
    global _fernet
    if _fernet is None:
        _fernet = Fernet(_derive_key())
    return _fernet


def encrypt_token(plain: str) -> str:
    """Encrypt a plaintext token string. Returns a base64-encoded ciphertext."""
    return _get_cipher().encrypt(plain.encode()).decode()


def decrypt_token(cipher: str) -> str:
    """Decrypt a ciphertext token string back to plaintext."""
    return _get_cipher().decrypt(cipher.encode()).decode()


# ── Webhook signing secrets (doc 17) ─────────────────────────────────────────
# Same root key, separate HKDF label: a webhook secret ciphertext can't be decrypted
# with the email-token key and vice versa.

_webhook_fernet: Fernet | None = None


def _webhook_cipher() -> Fernet:
    global _webhook_fernet
    if _webhook_fernet is None:
        _webhook_fernet = Fernet(_derive_key(WEBHOOK_SECRET_INFO))
    return _webhook_fernet


def encrypt_webhook_secret(plain: str) -> str:
    return _webhook_cipher().encrypt(plain.encode()).decode()


def decrypt_webhook_secret(cipher: str) -> str:
    return _webhook_cipher().decrypt(cipher.encode()).decode()
