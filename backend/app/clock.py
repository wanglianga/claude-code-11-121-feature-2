"""可推进的模拟时钟。SimClock.now 为空时跟随真实 UTC。"""
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from .models import SimClock


def now(db: Session) -> datetime:
    clk = db.get(SimClock, 1)
    if clk is not None and clk.now is not None:
        return clk.now
    return datetime.now(timezone.utc)


def set_clock(db: Session, value: datetime | None) -> datetime:
    clk = db.get(SimClock, 1)
    if clk is None:
        clk = SimClock(id=1)
        db.add(clk)
    if value is not None and value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    clk.now = value
    db.commit()
    db.refresh(clk)
    return clk.now if clk.now is not None else datetime.now(timezone.utc)


def advance(db: Session, minutes: int) -> datetime:
    base = now(db)
    return set_clock(db, base + timedelta(minutes=minutes))
