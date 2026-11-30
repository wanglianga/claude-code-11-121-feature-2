"""订单与留座服务。确认时一次占住全部座位，任一已被占则整组退回。"""
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import clock as clock_svc
from ..config import HOLD_MINUTES
from ..models import Order, OrderSeat, PriceZone, SeatPrice
from .seats import seat_map, sweep_expired_holds, validate_contiguous


class SeatConflict(Exception):
    pass


def _gen_order_no() -> str:
    return "ORD" + uuid.uuid4().hex[:12].upper()


def create_hold(
    db: Session,
    performance_id: int,
    seat_ids: list[int],
    customer_name: str,
) -> Order:
    sweep_expired_holds(db)
    ok, reason, chosen = validate_contiguous(db, performance_id, seat_ids)
    if not ok:
        raise SeatConflict(reason)

    price_by_seat = {
        p.seat_id: p
        for p in db.scalars(
            select(SeatPrice).where(SeatPrice.performance_id == performance_id)
        ).all()
    }
    zone_price: dict[int, int] = {}
    total = 0
    line_specs = []
    for v in chosen:
        sp = price_by_seat.get(v.id)
        if sp is None:
            raise SeatConflict(f"座位 {v.row}{v.col} 本场未定价")
        if sp.zone_id not in zone_price:
            z = db.get(PriceZone, sp.zone_id)
            zone_price[sp.zone_id] = z.price_cents
        unit = zone_price[sp.zone_id]
        total += unit
        line_specs.append((v.id, sp.zone_id, unit))

    now = clock_svc.now(db)
    order = Order(
        order_no=_gen_order_no(),
        customer_name=customer_name or "观众",
        performance_id=performance_id,
        amount_cents=total,  # 价格在确认留座时固定
        status="created",
        created_at=now,
        hold_expires_at=now + timedelta(minutes=HOLD_MINUTES),
    )
    db.add(order)
    db.flush()  # 取得 order.id

    for seat_id, zone_id, unit in line_specs:
        db.add(
            OrderSeat(
                order_id=order.id,
                performance_id=performance_id,
                seat_id=seat_id,
                unit_price_cents=unit,
                zone_id=zone_id,
                active=True,
            )
        )
    try:
        db.commit()
    except IntegrityError:
        # 部分唯一索引冲突：同座位×场次已被活跃占用 -> 整组退回，一个都不占
        db.rollback()
        raise SeatConflict("所选座位中已有座位被他人抢先占用，整组未占用，请重新选择")
    db.refresh(order)
    return order


def cancel_order(db: Session, order_id: int) -> Order:
    order = db.get(Order, order_id)
    if order is None:
        raise ValueError("订单不存在")
    if order.status in ("canceled", "expired", "refunded"):
        return order
    if order.status == "paid":
        raise SeatConflict("已支付订单不能直接取消，请走退款流程")
    # created / paying 的主动取消：释放座位
    order.status = "canceled"
    order.canceled_at = clock_svc.now(db)
    for item in order.items:
        item.active = False
    db.commit()
    db.refresh(order)
    return order


def get_order(db: Session, order_id: int) -> Order | None:
    return db.get(Order, order_id)


def list_orders(db: Session, performance_id: int | None = None) -> list[Order]:
    stmt = select(Order).order_by(Order.id.desc())
    if performance_id is not None:
        stmt = stmt.where(Order.performance_id == performance_id)
    return list(db.scalars(stmt).all())


def order_detail(db: Session, order: Order) -> dict:
    views = {v.id: v for v in seat_map(db, order.performance_id)}
    items = []
    for it in order.items:
        v = views.get(it.seat_id)
        items.append(
            {
                "seat_id": it.seat_id,
                "row": v.row if v else None,
                "col": v.col if v else None,
                "zone_id": it.zone_id,
                "zone_code": v.zone_code if v else None,
                "unit_price_cents": it.unit_price_cents,
                "active": it.active,
            }
        )
    return {
        "id": order.id,
        "order_no": order.order_no,
        "customer_name": order.customer_name,
        "performance_id": order.performance_id,
        "amount_cents": order.amount_cents,
        "status": order.status,
        "created_at": order.created_at.isoformat() if order.created_at else None,
        "hold_expires_at": order.hold_expires_at.isoformat()
        if order.hold_expires_at
        else None,
        "paid_at": order.paid_at.isoformat() if order.paid_at else None,
        "canceled_at": order.canceled_at.isoformat()
        if order.canceled_at
        else None,
        "items": items,
        "tickets": [
            {
                "id": t.id,
                "ticket_code": t.ticket_code,
                "seat_id": t.seat_id,
                "revoked": t.revoked,
                "checked_in": bool(t.checkins),
                "checked_at": t.checkins[0].checked_at.isoformat()
                if t.checkins
                else None,
            }
            for t in sorted(order.tickets, key=lambda x: x.id)
        ],
        "refund_tasks": [
            {
                "id": r.id,
                "amount_cents": r.amount_cents,
                "status": r.status,
                "reason": r.reason,
            }
            for r in order.refund_tasks
        ],
    }
