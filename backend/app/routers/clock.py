from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from .. import clock as clock_svc
from ..database import get_db
from ..schemas import ClockAdvance, ClockSet

router = APIRouter(prefix="/clock", tags=["sim-clock"])


@router.get("")
def get_clock(db: Session = Depends(get_db)):
    cur = clock_svc.now(db)
    return {"now": cur.isoformat(), "frozen": db.get(clock_svc.SimClock, 1) is not None
            and db.get(clock_svc.SimClock, 1).now is not None}


@router.post("/set")
def set_clock(body: ClockSet, db: Session = Depends(get_db)):
    cur = clock_svc.set_clock(db, body.now)
    return {"now": cur.isoformat(), "frozen": body.now is not None}


@router.post("/advance")
def advance(body: ClockAdvance, db: Session = Depends(get_db)):
    cur = clock_svc.advance(db, body.minutes)
    return {"now": cur.isoformat(), "advanced_minutes": body.minutes}


@router.post("/reset")
def reset(db: Session = Depends(get_db)):
    from datetime import datetime, timezone

    cur = clock_svc.set_clock(db, None)
    return {"now": cur.isoformat(), "frozen": False,
            "real_now": datetime.now(timezone.utc).isoformat()}
