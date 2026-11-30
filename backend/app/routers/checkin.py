from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Performance
from ..schemas import CheckInRequest
from ..services import checkin as checkin_svc

router = APIRouter(prefix="/checkin", tags=["checkin"])


@router.post("/scan")
def scan(req: CheckInRequest, db: Session = Depends(get_db)):
    if db.get(Performance, req.performance_id) is None:
        raise HTTPException(404, "检票场次不存在")
    return checkin_svc.check_in(db, req.ticket_code, req.performance_id, req.gate)


@router.get("/attendance/{performance_id}")
def attendance(performance_id: int, db: Session = Depends(get_db)):
    if db.get(Performance, performance_id) is None:
        raise HTTPException(404, "场次不存在")
    return checkin_svc.attendance(db, performance_id)
