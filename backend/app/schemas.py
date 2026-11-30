from datetime import datetime

from pydantic import BaseModel, Field


class HoldRequest(BaseModel):
    performance_id: int
    seat_ids: list[int] = Field(min_length=1)
    customer_name: str = "观众"


class RecommendQuery(BaseModel):
    party_size: int = Field(ge=1)
    zone_code: str | None = None


class PaymentSubmit(BaseModel):
    order_id: int
    idempotency_key: str | None = None


class PaymentAction(BaseModel):
    note: str | None = None


class CheckInRequest(BaseModel):
    ticket_code: str
    performance_id: int
    gate: str = "A"


class ClockSet(BaseModel):
    now: datetime | None = None  # null = 跟随真实时间


class ClockAdvance(BaseModel):
    minutes: int = Field(ge=1)


# ---------------- 离线检票 ----------------
class OfflineModeRequest(BaseModel):
    terminal_code: str
    offline: bool


class IssuePackageRequest(BaseModel):
    terminal_code: str
    performance_id: int
    ticket_codes: list[str] | None = None
    order_id: int | None = None
    ttl_minutes: int | None = Field(default=None, ge=1)


class OfflineScanRequest(BaseModel):
    terminal_code: str
    ticket_code: str
    performance_id: int
    gate: str | None = None


class SealRequest(BaseModel):
    terminal_code: str
    package_no: str


class TransferRequest(BaseModel):
    source_terminal: str
    target_terminal: str
    performance_id: int
    reason: str | None = None


class TerminalRequest(BaseModel):
    terminal_code: str


class LocalClockRequest(BaseModel):
    terminal_code: str
    minutes: int = Field(ge=1)


class ResolveExceptionRequest(BaseModel):
    terminal_code: str
    exception_id: int
