from datetime import datetime, timezone
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, Field, StringConstraints, computed_field

from app.core import ticket_policy as tp
from app.models.ticket import TicketCategory, TicketPriority, TicketStatus

# Shared input limits (doc 14): trimmed, never empty.
TicketTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=tp.TITLE_MAX)]
TicketText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=tp.BODY_MAX)]


class TicketCreate(BaseModel):
    title: TicketTitle
    message: TicketText
    priority: TicketPriority = TicketPriority.medium
    category: TicketCategory = TicketCategory.general
    # Portal: link an existing customer of the same organization (else 422 invalid_customer).
    customer_id: Optional[str] = Field(default=None, max_length=64)


class TicketUpdate(BaseModel):
    status: Optional[TicketStatus] = None
    priority: Optional[TicketPriority] = None
    category: Optional[TicketCategory] = None
    # Doc 15: change the linked customer (null unlinks); same organization and environment.
    customer_id: Optional[str] = Field(default=None, max_length=64)


class TicketFilters(BaseModel):
    status: Optional[TicketStatus] = None
    priority: Optional[TicketPriority] = None
    category: Optional[TicketCategory] = None
    assignee_id: Optional[str] = None
    customer_id: Optional[str] = None
    environment: Optional[Literal["test", "production"]] = None
    search: Optional[str] = None
    created_from: Optional[datetime] = None
    created_to: Optional[datetime] = None
    sort: Optional[str] = None  # "created_at_asc" | "created_at_desc" | "updated_at_desc"
    page: int = 1
    page_size: int = 25


class MessageCreate(BaseModel):
    body: TicketText
    is_internal: bool = False
    # Deprecated (doc 14): ignored. The sender is always taken from the
    # authenticated caller; kept so existing clients don't break.
    sender_type: Optional[Literal["customer", "agent", "ai", "system"]] = None


class TicketResponse(BaseModel):
    id: str
    title: str
    message: str
    status: str
    priority: str
    category: str
    source: str
    environment: str = "production"
    sentiment: Optional[str]
    summary: Optional[str]
    organization_id: Optional[str]
    customer_id: Optional[str]
    assignee_id: Optional[str]
    sla_due_at: Optional[datetime]
    first_response_at: Optional[datetime]
    resolved_at: Optional[datetime]
    closed_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}

    def _now(self) -> datetime:
        now = datetime.now(timezone.utc)
        return now if (self.sla_due_at and self.sla_due_at.tzinfo) else now.replace(tzinfo=None)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def sla_breached(self) -> bool:
        if not self.sla_due_at or self.status in tp.DONE_STATUSES:
            return False
        return self._now() > self.sla_due_at

    @computed_field  # type: ignore[prop-decorator]
    @property
    def sla_remaining_seconds(self) -> Optional[int]:
        """Seconds until the SLA is due (negative when breached); null once resolved/closed."""
        if not self.sla_due_at or self.status in tp.DONE_STATUSES:
            return None
        return int((self.sla_due_at - self._now()).total_seconds())


class MessageResponse(BaseModel):
    id: str
    ticket_id: str
    sender_type: str
    sender_user_id: Optional[str]
    sender_customer_id: Optional[str]
    body: str
    is_internal: bool
    delivery_status: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class TicketEventResponse(BaseModel):
    id: str
    ticket_id: str
    actor_type: str
    actor_user_id: Optional[str]
    event_type: str
    old_value: Optional[str]
    new_value: Optional[str]
    metadata: Optional[dict] = Field(default=None, validation_alias="metadata_json")
    created_at: datetime

    model_config = {"from_attributes": True}


class PaginatedTickets(BaseModel):
    items: list[TicketResponse]
    total: int
    page: int
    page_size: int
    pages: int
