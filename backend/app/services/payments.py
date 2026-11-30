"""支付模拟器（不接真实票款）。

要点：
- 接受请求即返回可查询的受理凭据 payment_no；进入支付中(paying)后，座位不再因留座时钟到期被转卖。
- 通知丢失：凭 idempotency_key 或 payment_no 查询原请求，重复提交不重复扣款/占座。
- 只有明确失败或确认撤销才释放座位。
- 成功与取消交错：以支付端最终事实为准，晚到的成功不回写成从未售出，而是生成退款待办。
"""
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import clock as clock_svc
from ..models import Order, OrderSeat, PaymentReceipt, RefundTask, Ticket
from ..offline import service as off_service


class PaymentError(Exception):
    pass


def _gen(prefix: str) -> str:
    return prefix + uuid.uuid4().hex[:16].upper()


def _receipt_dict(r: PaymentReceipt) -> dict:
    return {
        "id": r.id,
        "payment_no": r.payment_no,
        "order_id": r.order_id,
        "amount_cents": r.amount_cents,
        "status": r.status,
        "idempotency_key": r.idempotency_key,
        "note": r.note,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "processed_at": r.processed_at.isoformat() if r.processed_at else None,
    }


def submit(db: Session, order_id: int, idempotency_key: str | None = None) -> dict:
    """受理支付请求。重复键直接返回原凭据（通知丢失场景）。"""
    order = db.get(Order, order_id)
    if order is None:
        raise PaymentError("订单不存在")

    if idempotency_key:
        existing = db.scalars(
            select(PaymentReceipt).where(
                PaymentReceipt.idempotency_key == idempotency_key
            )
        ).first()
        if existing is not None:
            return _receipt_dict(existing)  # 查询原请求，幂等返回

    if order.status == "paid":
        # 已有成功支付，返回该凭据而非新建
        prev = db.scalars(
            select(PaymentReceipt).where(
                PaymentReceipt.order_id == order_id,
                PaymentReceipt.status == "succeeded",
            )
        ).first()
        if prev:
            return _receipt_dict(prev)
        raise PaymentError("订单已支付但缺少成功凭据")
    if order.status in ("canceled", "expired", "refunded", "failed"):
        raise PaymentError(f"订单当前状态 {order.status}，不能发起支付")

    receipt = PaymentReceipt(
        payment_no=_gen("PAY"),
        order_id=order.id,
        amount_cents=order.amount_cents,
        status="accepted",
        idempotency_key=idempotency_key,
    )
    db.add(receipt)
    # 进入支付中：留座时钟到期也不释放
    order.status = "paying"
    db.commit()
    db.refresh(receipt)
    return _receipt_dict(receipt)


def mark_processing(db: Session, payment_no: str) -> dict:
    r = _get_receipt(db, payment_no)
    if r.status == "accepted":
        r.status = "processing"
        db.commit()
        db.refresh(r)
    return _receipt_dict(r)


def _get_receipt(db: Session, payment_no: str) -> PaymentReceipt:
    r = db.scalars(
        select(PaymentReceipt).where(PaymentReceipt.payment_no == payment_no)
    ).first()
    if r is None:
        raise PaymentError("支付凭据不存在")
    return r


def _issue_tickets(db: Session, order: Order) -> None:
    existing = {t.seat_id for t in order.tickets}
    for item in order.items:
        if item.seat_id in existing:
            continue
        # 通过关系集合追加，保证同会话内 order.tickets 立即可见
        order.tickets.append(
            Ticket(
                ticket_code=_gen("TKT"),
                order_id=order.id,
                performance_id=order.performance_id,
                seat_id=item.seat_id,
                revoked=False,
            )
        )


def succeed(db: Session, payment_no: str, note: str | None = None) -> dict:
    """支付端确认成功（可能晚到）。"""
    r = _get_receipt(db, payment_no)
    order = db.get(Order, r.order_id)
    now = clock_svc.now(db)

    if r.status == "succeeded":
        return _receipt_dict(r)  # 幂等

    if order.status == "paid":
        r.status = "succeeded"
        r.processed_at = now
        r.note = note or r.note
        db.commit()
        db.refresh(r)
        return _receipt_dict(r)

    if order.status in ("canceled", "expired", "failed"):
        # 晚到的成功：座位可能已释放/转售。不回写成从未售出，
        # 记支付成功事实并生成退款待办，不重新占座、不发票。
        r.status = "succeeded"
        r.processed_at = now
        r.note = note or "成功通知晚到，座位此前已释放"
        order.status = "refunded"
        db.add(
            RefundTask(
                order_id=order.id,
                payment_id=r.id,
                amount_cents=r.amount_cents,
                status="pending",
                reason="支付成功晚于释放/撤销，款项需退还，座位不回收",
            )
        )
        db.commit()
        db.refresh(r)
        return _receipt_dict(r)

    # 正常成功：created/paying -> paid，按座位发票
    r.status = "succeeded"
    r.processed_at = now
    r.note = note
    order.status = "paid"
    order.paid_at = now
    _issue_tickets(db, order)
    db.commit()
    db.refresh(r)
    return _receipt_dict(r)


def fail(db: Session, payment_no: str, note: str | None = None) -> dict:
    """明确失败：释放座位。"""
    r = _get_receipt(db, payment_no)
    order = db.get(Order, r.order_id)
    if r.status in ("failed", "canceled"):
        return _receipt_dict(r)
    if order.status == "paid" or r.status == "succeeded":
        raise PaymentError("支付已成功，不能改为失败")
    r.status = "failed"
    r.processed_at = clock_svc.now(db)
    r.note = note
    if order.status in ("created", "paying"):
        order.status = "failed"
        for item in order.items:
            item.active = False
    db.commit()
    db.refresh(r)
    return _receipt_dict(r)


def cancel(db: Session, payment_no: str, note: str | None = None) -> dict:
    """确认撤销。未支付则释放座位；已支付则走退款（停用票、释放座位、退款待办）。

    已支付订单若发过离线票包：退款请求先进入守护（停止新下载、等待终端回收票权、
    核入场事实），不在此立即停用票或释放座位，避免“在线退完款却承诺不了离线旧票作废”。
    """
    r = _get_receipt(db, payment_no)
    order = db.get(Order, r.order_id)
    now = clock_svc.now(db)

    if order.status == "paid":
        # 离线票包守护：有离线票权在途时，退款延后到票权回收之后
        guard = off_service.register_guard_if_offline(db, order)
        if guard is not None:
            if guard.status == "holding":
                off_service._evaluate_all_guards(db)
                db.refresh(guard)
            if guard.status == "holding":
                r.note = (r.note or "") + "；退款在途：等待离线票权终端回收确认"
                db.commit()
                db.refresh(r)
                view = _receipt_dict(r)
                view["refund_guard"] = {
                    "status": guard.status,
                    "terminals": guard.terminals,
                    "note": guard.note,
                }
                return view
            # guard 已 ready（票权此前已全部回收）：落入正常退款流程
            if not any(
                t.revoked for t in order.tickets
            ):
                return _do_paid_refund(db, r, order, now, note or "离线票权已回收，办理退款")
            view = _receipt_dict(r)
            view["refund_guard"] = {
                "status": guard.status,
                "terminals": guard.terminals,
                "note": guard.note,
            }
            return view

        return _do_paid_refund(db, r, order, now, note)

    r.status = "canceled"
    r.processed_at = now
    r.note = note
    if order.status in ("created", "paying"):
        order.status = "canceled"
        order.canceled_at = now
        for item in order.items:
            item.active = False
    db.commit()
    db.refresh(r)
    return _receipt_dict(r)


def _do_paid_refund(
    db: Session, r: PaymentReceipt, order: Order, now, note: str | None
) -> dict:
    """已支付订单的标准退款：票停用、座位释放、登记退款待办。"""
    r.status = "canceled"
    r.processed_at = now
    r.note = note or "支付后撤销，办理退款"
    order.status = "refunded"
    order.canceled_at = now
    for t in order.tickets:
        t.revoked = True
    for item in order.items:
        item.active = False
    # 守护转 ready 时可能已登记退款待办，避免重复建单
    exists_task = db.scalars(
        select(RefundTask).where(RefundTask.order_id == order.id)
    ).first()
    if exists_task is None:
        db.add(
            RefundTask(
                order_id=order.id,
                payment_id=r.id,
                amount_cents=r.amount_cents,
                status="pending",
                reason="确认撤销已支付订单，退款并停用票、释放座位",
            )
        )
    db.commit()
    db.refresh(r)
    return _receipt_dict(r)


def get_receipt(db: Session, payment_no: str) -> dict:
    return _receipt_dict(_get_receipt(db, payment_no))


def find_by_idempotency(db: Session, key: str) -> dict | None:
    r = db.scalars(
        select(PaymentReceipt).where(PaymentReceipt.idempotency_key == key)
    ).first()
    return _receipt_dict(r) if r else None


def list_receipts(db: Session, order_id: int | None = None) -> list[dict]:
    stmt = select(PaymentReceipt).order_by(PaymentReceipt.id.desc())
    if order_id is not None:
        stmt = stmt.where(PaymentReceipt.order_id == order_id)
    return [_receipt_dict(r) for r in db.scalars(stmt).all()]


def process_refund(db: Session, refund_id: int) -> dict:
    task = db.get(RefundTask, refund_id)
    if task is None:
        raise PaymentError("退款待办不存在")
    # 入口进度与财务结清分离：守护仍在等待票权回收时，财务不得办结
    blocking = off_service.guard_blocks_refund(db, task.order_id)
    if blocking is not None:
        raise PaymentError(
            f"订单 {task.order_id} 的离线票权尚未回收（{blocking.note}），"
            "请先封存/回收终端票包并同步，再办理退款"
        )
    if task.status != "done":
        task.status = "done"
        task.done_at = clock_svc.now(db)
        # 财务结清时才落退款效果：停用票、释放座位、订单转退款（幂等）
        order = db.get(Order, task.order_id)
        if order is not None and order.status != "refunded":
            order.status = "refunded"
            order.canceled_at = task.done_at
            for t in order.tickets:
                t.revoked = True
            for item in order.items:
                item.active = False
        db.commit()
        db.refresh(task)
        # 财务结清后关闭对应守护
        off_service.mark_guard_done(db, task.order_id)
    return {
        "id": task.id,
        "order_id": task.order_id,
        "payment_id": task.payment_id,
        "amount_cents": task.amount_cents,
        "status": task.status,
        "reason": task.reason,
        "done_at": task.done_at.isoformat() if task.done_at else None,
    }


def list_refunds(db: Session) -> list[dict]:
    out = []
    for t in db.scalars(select(RefundTask).order_by(RefundTask.id.desc())).all():
        out.append(
            {
                "id": t.id,
                "order_id": t.order_id,
                "payment_id": t.payment_id,
                "amount_cents": t.amount_cents,
                "status": t.status,
                "reason": t.reason,
                "created_at": t.created_at.isoformat() if t.created_at else None,
                "done_at": t.done_at.isoformat() if t.done_at else None,
            }
        )
    return out
