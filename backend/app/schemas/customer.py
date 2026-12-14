"""Customer request bodies (doc 15). Field rules are enforced again in
``app/core/customer_policy.py`` (normalisation, metadata size), so every entry point
— including internal callers — gets the same result."""
from __future__ import annotations

from typing import Annotated, Any, Literal, Optional

from pydantic import BaseModel, Field, StringConstraints

from app.core import customer_policy as cp

CustomerName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=cp.NAME_MAX)]
CustomerEmail = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=320)]
ExternalId = Annotated[str, StringConstraints(strip_whitespace=True, max_length=cp.EXTERNAL_ID_MAX)]
Company = Annotated[str, StringConstraints(strip_whitespace=True, max_length=cp.COMPANY_MAX)]


class CustomerCreate(BaseModel):
    email: CustomerEmail
    name: Optional[CustomerName] = None           # default: the part of the email before @
    company: Optional[Company] = None
    external_id: Optional[ExternalId] = None
    metadata: Optional[dict[str, Any]] = None
    environment: Literal["test", "production"] = "production"


class ExternalCustomerCreate(BaseModel):
    """``POST /v1/customers``: the key's environment is used."""

    email: CustomerEmail
    name: Optional[CustomerName] = None
    company: Optional[Company] = None
    external_id: Optional[ExternalId] = None
    metadata: Optional[dict[str, Any]] = None


class CustomerUpdate(BaseModel):
    """Only the fields present in the body change. ``null`` clears company/external_id/metadata."""

    name: Optional[CustomerName] = None
    email: Optional[CustomerEmail] = None
    company: Optional[Company] = None
    external_id: Optional[ExternalId] = None
    metadata: Optional[dict[str, Any]] = None

    def changes(self) -> dict:
        data = {k: getattr(self, k) for k in self.model_fields_set}
        for required in ("name", "email"):
            if required in data and data[required] is None:
                data.pop(required)
        return data


class CustomerMerge(BaseModel):
    source_customer_id: str = Field(min_length=1, max_length=64)


class CustomerRef(BaseModel):
    """``/v1/tickets`` ``customer`` object: resolved or created in the key's environment."""

    email: CustomerEmail
    name: Optional[CustomerName] = None
    external_id: Optional[ExternalId] = None
