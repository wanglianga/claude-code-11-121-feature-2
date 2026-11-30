from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Performance, PriceZone
from ..services import seats as seat_svc

router = APIRouter(tags=["catalog"])


@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/zones")
def list_zones(db: Session = Depends(get_db)):
    return [
        {
            "id": z.id,
            "code": z.code,
            "name": z.name,
            "price_cents": z.price_cents,
            "color": z.color,
        }
        for z in db.query(PriceZone).order_by(PriceZone.price_cents).all()
    ]


@router.get("/performances")
def list_performances(db: Session = Depends(get_db)):
    out = []
    for p in db.query(Performance).order_by(Performance.id).all():
        out.append(
            {
                "id": p.id,
                "title": p.title,
                "show_time": p.show_time.isoformat() if p.show_time else None,
            }
        )
    return out


@router.get("/performances/{perf_id}/seatmap")
def seatmap(perf_id: int, db: Session = Depends(get_db)):
    views = seat_svc.seat_map(db, perf_id)
    if not views and db.get(Performance, perf_id) is None:
        raise HTTPException(404, "场次不存在")
    return {
        "performance_id": perf_id,
        "seats": [v.__dict__ for v in views],
    }


@router.get("/performances/{perf_id}/recommend")
def recommend(
    perf_id: int,
    party_size: int = Query(..., ge=1),
    zone_code: str | None = Query(None),
    db: Session = Depends(get_db),
):
    if db.get(Performance, perf_id) is None:
        raise HTTPException(404, "场次不存在")
    result = seat_svc.recommend(db, perf_id, party_size, zone_code)
    return {"performance_id": perf_id, "party_size": party_size, **result}
