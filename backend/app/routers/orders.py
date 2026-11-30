from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Order
from ..schemas import HoldRequest
from ..services import orders as order_svc
from ..services.orders import SeatConflict

router = APIRouter(tags=["orders"])


@router.post("/orders/hold")
def hold(req: HoldRequest, db: Session = Depends(get_db)):
    try:
        order = order_svc.create_hold(
            db, req.performance_id, req.seat_ids, req.customer_name
        )
    except SeatConflict as e:
        raise HTTPException(409, str(e))
    return order_svc.order_detail(db, order)


@router.get("/orders")
def list_orders(performance_id: int | None = None, db: Session = Depends(get_db)):
    orders = order_svc.list_orders(db, performance_id)
    return [order_svc.order_detail(db, o) for o in orders]


@router.get("/orders/{order_id}")
def get_order(order_id: int, db: Session = Depends(get_db)):
    order = order_svc.get_order(db, order_id)
    if order is None:
        raise HTTPException(404, "订单不存在")
    return order_svc.order_detail(db, order)


@router.post("/orders/{order_id}/cancel")
def cancel(order_id: int, db: Session = Depends(get_db)):
    try:
        order = order_svc.cancel_order(db, order_id)
    except SeatConflict as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(404, str(e))
    return order_svc.order_detail(db, order)
