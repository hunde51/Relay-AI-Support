"""Private document storage adapter (local development disk + durable object interface)."""
from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path

from fastapi import HTTPException

from app.core.config import settings

ALLOWED_EXTENSIONS = {".txt", ".md", ".pdf", ".docx"}
DOCX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
# Declared types accepted for .docx: the DOCX type or a generic one (doc 21, D4).
DOCX_CONTENT_TYPES = {DOCX_CONTENT_TYPE, "application/octet-stream", ""}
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


_UNSUPPORTED = "This file format is not supported."
_ALLOWED_LIST = "Allowed types: .txt, .md, .pdf, .docx."
_ZIP_MAGIC = b"PK\x03\x04"
_DOCX_REQUIRED = ("word/document.xml", "[Content_Types].xml")


def docx_archive_problem(content: bytes) -> str | None:
    """Why a DOCX archive is unsafe or invalid, or ``None`` (doc 21, stage 4).

    Reads only the ZIP directory (nothing is extracted): entry count, declared uncompressed
    size, per-entry and overall compression ratio, path traversal, encryption and the two
    entries every DOCX has. Also re-run by the worker before parsing.
    """
    max_entries = int(getattr(settings, "KNOWLEDGE_DOCX_MAX_ENTRIES", 1000))
    max_total = int(getattr(settings, "KNOWLEDGE_DOCX_MAX_UNCOMPRESSED_BYTES", 50 * 1024 * 1024))
    max_ratio = float(getattr(settings, "KNOWLEDGE_DOCX_MAX_COMPRESSION_RATIO", 100.0))
    if not content.startswith(_ZIP_MAGIC):
        return "File content is not a valid DOCX document."
    buffer = io.BytesIO(content)
    if not zipfile.is_zipfile(buffer):
        return "File content is not a valid DOCX document."
    try:
        with zipfile.ZipFile(buffer) as archive:
            entries = archive.infolist()
    except (zipfile.BadZipFile, ValueError, OSError):
        return "File content is not a valid DOCX document."
    if len(entries) > max_entries:
        return "The DOCX document contains too many parts."
    names = set()
    total = 0
    for info in entries:
        name = info.filename
        if name.startswith(("/", "\\")) or ".." in name.replace("\\", "/").split("/") or ":" in name.split("/")[0]:
            return "The DOCX document contains an invalid file path."
        if info.flag_bits & 0x1:
            return "Encrypted DOCX documents are not supported."
        if info.file_size / max(info.compress_size, 1) > max_ratio:
            return "The DOCX document is compressed too heavily to process safely."
        total += info.file_size
        names.add(name)
    if total > max_total:
        return "The DOCX document is too large when uncompressed."
    if total / max(len(content), 1) > max_ratio:
        return "The DOCX document is compressed too heavily to process safely."
    if not all(required in names for required in _DOCX_REQUIRED):
        return "File content is not a valid DOCX document."
    return None


def _reject(status_code: int, code: str, message: str) -> HTTPException:
    """Customer-safe upload rejection in the standard ``{code, message}`` shape."""
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


def validate_upload(filename: str | None, content_type: str | None, size_bytes: int) -> str:
    """Validate extension, content type, size, and signature. Returns normalized extension."""
    ext = os.path.splitext(filename or "")[1].lower() or ".txt"
    if ext not in ALLOWED_EXTENSIONS:
        raise _reject(415, "unsupported_format", f"{_UNSUPPORTED} {_ALLOWED_LIST}")

    max_bytes = getattr(settings, "MAX_UPLOAD_BYTES", 10 * 1024 * 1024)
    if size_bytes <= 0:
        raise _reject(400, "empty_file", "Uploaded file is empty.")
    if size_bytes > max_bytes:
        raise _reject(413, "file_too_large",
                      f"File exceeds maximum allowed size of {max_bytes // (1024 * 1024)} MB.")

    return ext


def validate_content_signature(ext: str, content_type: str | None, content: bytes) -> None:
    """Verify the declared type and actual bytes agree with the extension.

    Called AFTER the full body has been read but BEFORE storage.
    Raises HTTPException 415 on mismatch.
    """
    ct = (content_type or "").split(";")[0].strip().lower()

    # PDFs must look like PDFs (magic bytes) regardless of the declared type
    if ext == ".pdf":
        if not content.startswith(_PDF_MAGIC) or (ct and ct not in ALLOWED_CONTENT_TYPES):
            raise _reject(415, "unsupported_format", "File content is not a valid PDF.")
        return

    # DOCX: a ZIP archive checked without extracting it (doc 21, stage 4)
    if ext == ".docx":
        if ct not in DOCX_CONTENT_TYPES:
            raise _reject(415, "unsupported_format", f"{_UNSUPPORTED} {_ALLOWED_LIST}")
        problem = docx_archive_problem(content)
        if problem:
            raise _reject(415, "unsupported_format", problem)
        return

    # Text-ish extensions (.txt/.md): declared type must be allowed AND content decodable
    if ct and ct not in ALLOWED_CONTENT_TYPES:
        raise _reject(415, "unsupported_format", f"{_UNSUPPORTED} {_ALLOWED_LIST}")
    try:
        content[:4096].decode("utf-8")
    except UnicodeDecodeError as exc:
        # A multi-byte character cut at the 4096-byte sample edge is fine.
        if not (len(content) > 4096 and exc.reason == "unexpected end of data" and exc.start >= 4093):
            raise _reject(415, "unsupported_format", "File is not valid UTF-8 text.")


def save_document_bytes(
    organization_id: str,
    document_id: str,
    ext: str,
    content: bytes,
    version_id: str | None = None,
) -> tuple[str, str, str]:
    """Persist uploaded document bytes privately. Returns (provider, storage_key, storage_path).

    Keys are ``<org>/<document>/<version><ext>`` (``<org>/<document><ext>``
    for files stored before versions existed), so every path is tenant-scoped.
    """
    backend = getattr(settings, "STORAGE_BACKEND", "local").lower()
    safe_org = _safe(organization_id) or "org"
    safe_doc = _safe(document_id) or "doc"
    if version_id:
        storage_key = f"{safe_org}/{safe_doc}/{_safe(version_id) or 'version'}{ext}"
    else:
        storage_key = f"{safe_org}/{safe_doc}{ext}"

    if backend != "local":
        raise RuntimeError(f"Unsupported STORAGE_BACKEND '{backend}' configured without adapter")

    base_dir = Path(getattr(settings, "UPLOAD_DIR", "uploads")).resolve()
    target = (base_dir / storage_key).resolve()
    if base_dir not in target.parents:
        raise ValueError("Invalid storage key path")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    return "local", storage_key, str(target)


def _safe(value: str) -> str:
    return "".join(c for c in (value or "") if c.isalnum() or c in ("-", "_"))


def delete_document_object_strict(
    storage_provider: str | None, storage_key: str | None, storage_path: str | None,
) -> None:
    """Remove a stored object. A missing object counts as removed.

    Raises ``OSError`` when the object exists but cannot be removed, so
    callers keep the document in ``deleting`` and retry (doc 13).
    """
    if storage_provider and storage_provider != "local":
        raise OSError(f"no adapter for storage provider {storage_provider!r}")
    base_dir = Path(getattr(settings, "UPLOAD_DIR", "uploads")).resolve()
    targets = []
    if storage_path:
        targets.append(Path(storage_path))
    if storage_key:
        target = (base_dir / storage_key).resolve()
        if base_dir in target.parents:
            targets.append(target)
    for target in targets:
        if target.is_dir():
            raise OSError("storage target is a directory")
        target.unlink(missing_ok=True)
        if target.exists():
            raise OSError("storage object still present after delete")


def delete_document_object(storage_provider: str | None, storage_key: str | None, storage_path: str | None) -> None:
    """Best-effort removal (upload rollback paths). Use the strict variant for deletion."""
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


# ── Company data exports (doc 20) ────────────────────────────────────────────

def _export_target(storage_key: str) -> Path:
    base_dir = Path(getattr(settings, "UPLOAD_DIR", "uploads")).resolve()
    target = (base_dir / storage_key).resolve()
    if base_dir not in target.parents:
        raise ValueError("Invalid storage key path")
    return target


def save_export_bytes(organization_id: str, export_id: str, content: bytes) -> str:
    """Store an export zip privately under ``exports/<org>/<export>.zip``. Returns the key."""
    backend = getattr(settings, "STORAGE_BACKEND", "local").lower()
    if backend != "local":
        raise RuntimeError(f"Unsupported STORAGE_BACKEND '{backend}' configured without adapter")
    key = f"exports/{_safe(organization_id) or 'org'}/{_safe(export_id) or 'export'}.zip"
    target = _export_target(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    return key


def read_export_bytes(storage_key: str) -> bytes:
    return _export_target(storage_key).read_bytes()


def delete_export_object(storage_key: str | None) -> None:
    if storage_key:
        _export_target(storage_key).unlink(missing_ok=True)


def read_document_bytes(storage_key: str | None, storage_path: str | None) -> bytes | None:
    """A stored knowledge file's bytes, or None when missing (exports)."""
    candidates = []
    if storage_path:
        candidates.append(Path(storage_path))
    if storage_key:
        try:
            candidates.append(_export_target(storage_key))
        except ValueError:
            pass
    for p in candidates:
        if p.exists() and p.is_file():
            return p.read_bytes()
    return None
