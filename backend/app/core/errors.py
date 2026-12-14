"""Standard API error envelope helper.

Raises FastAPI ``HTTPException`` with a structured ``detail``:

    {"detail": {"code": ..., "message": ..., "field_errors": {...}, "request_id": ...}}

This keeps FastAPI's existing ``detail`` convention (the frontend's
``getApiErrorMessage`` already reads ``detail.message``) instead of adding a
second, global error-handling system that would change unrelated endpoints.
"""
from __future__ import annotations

from fastapi import HTTPException, Request


def api_error(
    request: Request | None,
    status_code: int,
    code: str,
    message: str,
    field_errors: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> HTTPException:
    request_id = getattr(request.state, "request_id", None) if request is not None else None
    return HTTPException(
        status_code=status_code,
        detail={
            "code": code,
            "message": message,
            "field_errors": field_errors or {},
            "request_id": request_id,
        },
        headers=headers,
    )
