"""The original agent endpoints, gone since P13 (docs/recovery/35-langgraph-p13-decommission.md).

They answer 410 for one release so that a forgotten caller gets an explanation; then this file goes.
"""
from fastapi import APIRouter, Depends, HTTPException

from app.api.auth import require_portal_user

router = APIRouter(prefix="/agent", tags=["agent"], deprecated=True)


def _gone(instead: str) -> HTTPException:
    return HTTPException(status_code=410, detail={"code": "endpoint_removed",
                                                  "message": f"This endpoint was removed. Use {instead}."})


@router.post("/process/{ticket_id}")
async def process_ticket(ticket_id: str, current_user: dict = Depends(require_portal_user)):
    raise _gone("POST /ai/tickets/{ticket_id}/run")


@router.get("/logs/{ticket_id}")
async def get_logs(ticket_id: str, current_user: dict = Depends(require_portal_user)):
    raise _gone("GET /ai/tickets/{ticket_id}/runs")
