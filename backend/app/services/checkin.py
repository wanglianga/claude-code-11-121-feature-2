"""检票服务。每票仅首次有效检入一次；重复扫码返回原检入事实。

拦截：票不存在、旧场次票（与当前检票场次不符）、退款已停用票。
部分人入场不会把整单视为全部到齐——按票独立判定，订单层面聚合到场数。
"""
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import clock as clock_svc
from ..models import CheckIn, Order, Performance, Ticket, VenueSeat


def _iso(dt: datetime | None):
    return dt.isoformat() if dt else None


def check_in(db: Session, ticket_code: str, performance_id: int, gate: str = "A") -> dict:
    ticket = db.scalars(
        select(Ticket).where(Ticket.ticket_code == ticket_code)
    ).first()
    if ticket is None:
        return {"allowed": False, "reason": "票码不存在", "already_checked": False}

    seat = db.get(VenueSeat, ticket.seat_id)
    perf = db.get(Performance, ticket.performance_id)
    base = {
        "ticket_code": ticket.ticket_code,
        "performance_id": ticket.performance_id,
        "performance_title": perf.title if perf else None,
        "seat": f"{seat.row_label}排{seat.col_no}座" if seat else None,
        "order_id": ticket.order_id,
    }

    # 旧场次票：本场检票只放行本场有效票
    if ticket.performance_id != performance_id:
        cur = db.get(Performance, performance_id)
        return {
            **base,
            "allowed": False,
            "reason": f"该票属于其他场次（{perf.title if perf else ticket.performance_id}），"
            f"非本场（{cur.title if cur else performance_id}）",
            "already_checked": False,
        }

    if ticket.revoked:
        return {**base, "allowed": False, "reason": "该票已退款停用，禁止入场", "already_checked": False}

    existing = db.scalars(
        select(CheckIn).where(CheckIn.ticket_id == ticket.id)
    ).first()
    if existing is not None:
        # 重复扫码：返回原检入事实，不二次放行计数
        return {
            **base,
            "allowed": True,
            "already_checked": True,
            "reason": "重复扫码，该票此前已检入",
            "checked_at": _iso(existing.checked_at),
            "gate": existing.gate,
        }

    record = CheckIn(
        ticket_id=ticket.id,
        performance_id=performance_id,
        gate=gate,
        checked_at=clock_svc.now(db),
    )
    # 通过关系集合追加，保证同会话内 ticket.checkins 立即可见
    ticket.checkins.append(record)
    db.commit()
    db.refresh(record)
    return {
        **base,
        "allowed": True,
        "already_checked": False,
        "reason": "首次检入，放行",
        "checked_at": _iso(record.checked_at),
        "gate": record.gate,
    }


def attendance(db: Session, performance_id: int) -> dict:
    """按订单聚合到场状态：到场票数 / 总有效票数，区分部分到齐与全部到齐。"""
    orders = db.scalars(
        select(Order).where(
            Order.performance_id == performance_id, Order.status == "paid"
        )
    ).all()
    result = []
    total_tickets = total_checked = 0
    for o in orders:
        valid_tickets = [t for t in o.tickets if not t.revoked]
        checked = [t for t in valid_tickets if t.checkins]
        n_total = len(valid_tickets)
        n_checked = len(checked)
        total_tickets += n_total
        total_checked += n_checked
        if n_total == 0:
            arrival = "no_valid_ticket"
        elif n_checked == 0:
            arrival = "not_arrived"
        elif n_checked < n_total:
            arrival = "partial"  # 部分人入场，不算全部到齐
        else:
            arrival = "all_arrived"
        result.append(
            {
                "order_id": o.id,
                "order_no": o.order_no,
                "customer_name": o.customer_name,
                "valid_ticket_count": n_total,
                "checked_count": n_checked,
                "arrival_status": arrival,
                "tickets": [
                    {
                        "ticket_code": t.ticket_code,
                        "seat_id": t.seat_id,
                        "checked_in": bool(t.checkins),
                        "checked_at": _iso(t.checkins[0].checked_at)
                        if t.checkins
                        else None,
                    }
                    for t in sorted(o.tickets, key=lambda x: x.id)
                ],
            }
        )
    return {
        "performance_id": performance_id,
        "total_valid_tickets": total_tickets,
        "total_checked": total_checked,
        "orders": result,
    }
