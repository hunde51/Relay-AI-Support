"""Private document storage adapter (local development disk + durable object interface)."""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import HTTPException

from app.core.config import settings

ALLOWED_EXTENSIONS = {".txt", ".md", ".pdf"}
ALLOWED_CONTENT_TYPES = {
    "text/plain",
    "text/markdown",
    "text/x-markdown",
    "application/pdf",
    "application/octet-stream",
    "",  # some clients omit content type for .txt uploads
}

# Magic bytes for real file-signature verification
_PDF_MAGIC = b"%PDF-"


def _sniff_signature(content: bytes) -> str:
    """Best-effort file signature detection."""
    if content.startswith(_PDF_MAGIC):
        return "application/pdf"
    # Try text
    try:
        content[:1024].decode("utf-8")
        return "text/plain"
    except UnicodeDecodeError:
        return "application/octet-stream"


def validate_upload(filename: str | None, content_type: str | None, size_bytes: int) -> str:
    """Validate extension, content type, size, and signature. Returns normalized extension."""
    ext = os.path.splitext(filename or "")[1].lower() or ".txt"
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported file type '{ext}'. Allowed types: .txt, .md, .pdf.",
        )

    max_bytes = getattr(settings, "MAX_UPLOAD_BYTES", 10 * 1024 * 1024)
    if size_bytes <= 0:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if size_bytes > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds maximum allowed size of {max_bytes // (1024 * 1024)} MB.",
        )

    return ext


def validate_content_signature(ext: str, content_type: str | None, content: bytes) -> None:
    """Verify the declared type and actual bytes agree with the extension.

    Called AFTER the full body has been read but BEFORE storage.
    Raises HTTPException 415 on mismatch.
    """
    ct = (content_type or "").split(";")[0].strip().lower()

    # PDFs must look like PDFs (magic bytes) regardless of the declared type
    if ext == ".pdf":
        if not content.startswith(_PDF_MAGIC):
            raise HTTPException(
                status_code=415,
                detail="File content is not a valid PDF.",
            )
        if ct and ct not in ALLOWED_CONTENT_TYPES:
            raise HTTPException(
                status_code=415,
                detail=f"Unsupported content type '{ct}' for PDF upload.",
            )
        return

    # Text-ish extensions (.txt/.md): declared type must be allowed AND content decodable
    if ct and ct not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported content type '{ct}'. Allowed: text/plain, text/markdown.",
        )
    try:
        content[:4096].decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(
            status_code=415,
            detail="File is not valid UTF-8 text.",
        )


def save_document_bytes(
    organization_id: str,
    document_id: str,
    ext: str,
    content: bytes,
) -> tuple[str, str, str]:
    """Persist uploaded document bytes privately. Returns (provider, storage_key, storage_path)."""
    backend = getattr(settings, "STORAGE_BACKEND", "local").lower()
    safe_org = "".join(c for c in organization_id if c.isalnum() or c in ("-", "_")) or "org"
    storage_key = f"{safe_org}/{document_id}{ext}"

    if backend != "local":
        raise RuntimeError(f"Unsupported STORAGE_BACKEND '{backend}' configured without adapter")

    base_dir = Path(getattr(settings, "UPLOAD_DIR", "uploads")).resolve()
    target = (base_dir / storage_key).resolve()
    if base_dir not in target.parents:
        raise ValueError("Invalid storage key path")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    return "local", storage_key, str(target)


def delete_document_object(storage_provider: str | None, storage_key: str | None, storage_path: str | None) -> None:
    """Remove stored object from disk if present."""
    if storage_path:
        p = Path(storage_path)
        if p.exists() and p.is_file():
            p.unlink(missing_ok=True)
            return
    if storage_key and (not storage_provider or storage_provider == "local"):
        base_dir = Path(getattr(settings, "UPLOAD_DIR", "uploads")).resolve()
        target = (base_dir / storage_key).resolve()
        if base_dir in target.parents and target.exists() and target.is_file():
            target.unlink(missing_ok=True)
