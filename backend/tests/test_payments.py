"""支付模拟器：受理凭据、丢响应查询、支付中保护、晚成功、退款待办、争座。"""
import pytest

from app import clock as clock_svc
from app.services import payments as pay
from app.services.orders import SeatConflict, create_hold
from app.services.seats import seat_map


def _ids(seats, *rc):
    return [seats[(r, c)].id for r, c in rc]


def test_price_fixed_at_hold(db, venue):
    perf, seats, vip = venue
    order = create_hold(db, perf.id, _ids(seats, ("A", 1), ("A", 2)), "甲")
    assert order.amount_cents == vip.price_cents * 2
    # 单价固定在订单行
    for it in order.items:
        assert it.unit_price_cents == vip.price_cents


def test_submit_returns_queryable_receipt(db, venue):
    perf, seats, _ = venue
    order = create_hold(db, perf.id, _ids(seats, ("A", 1), ("A", 2)), "甲")
    r = pay.submit(db, order.id, "idem-1")
    assert r["status"] == "accepted"
    assert r["payment_no"].startswith("PAY")
    # 可凭凭据号查询
    again = pay.get_receipt(db, r["payment_no"])
    assert again["id"] == r["id"]


def test_lost_notification_idempotent_requery(db, venue):
    """通知丢失：用同一幂等键重发，返回原请求，不重复建单。"""
    perf, seats, _ = venue
    order = create_hold(db, perf.id, _ids(seats, ("A", 1), ("A", 2)), "甲")
    r1 = pay.submit(db, order.id, "idem-lost")
    r2 = pay.submit(db, order.id, "idem-lost")
    assert r1["payment_no"] == r2["payment_no"]
    found = pay.find_by_idempotency(db, "idem-lost")
    assert found["payment_no"] == r1["payment_no"]
    assert len(pay.list_receipts(db, order.id)) == 1


def test_success_issues_one_ticket_per_seat(db, venue):
    perf, seats, _ = venue
    order = create_hold(db, perf.id, _ids(seats, ("A", 3), ("A", 4), ("A", 5)), "甲")
    r = pay.submit(db, order.id, "k")
    pay.succeed(db, r["payment_no"])
    db.refresh(order)
    assert order.status == "paid"
    assert len(order.tickets) == 3
    codes = {t.ticket_code for t in order.tickets}
    assert len(codes) == 3  # 每票独立码


def test_explicit_fail_releases_seats(db, venue):
    perf, seats, _ = venue
    order = create_hold(db, perf.id, _ids(seats, ("A", 1), ("A", 2)), "甲")
    r = pay.submit(db, order.id, "k")
    pay.fail(db, r["payment_no"], "余额不足")
    view = {v.id: v for v in seat_map(db, perf.id)}
    assert view[seats[("A", 1)].id].status == "available"


def test_late_success_after_expiry_creates_refund_not_resell(db, venue):
    """超时释放后晚到的成功：记成功事实 + 退款待办，不回写为从未售出、不重占座。"""
    perf, seats, _ = venue
    order = create_hold(db, perf.id, _ids(seats, ("A", 1), ("A", 2)), "甲")
    r = pay.submit(db, order.id, "k")
    # 支付中先撤销（释放座位），随后支付端成功通知才到
    pay.cancel(db, r["payment_no"], "用户放弃")
    view = {v.id: v for v in seat_map(db, perf.id)}
    assert view[seats[("A", 1)].id].status == "available"

    out = pay.succeed(db, r["payment_no"], "成功通知晚到")
    assert out["status"] == "succeeded"
    db.refresh(order)
    # 座位未被重新占用
    view = {v.id: v for v in seat_map(db, perf.id)}
    assert view[seats[("A", 1)].id].status == "available"
    # 订单进入退款态而非干净未售
    assert order.status == "refunded"
    refunds = pay.list_refunds(db)
    assert len(refunds) == 1
    assert refunds[0]["amount_cents"] == order.amount_cents
    # 处理退款待办
    done = pay.process_refund(db, refunds[0]["id"])
    assert done["status"] == "done"


def test_cancel_after_paid_revokes_tickets_and_refunds(db, venue):
    perf, seats, _ = venue
    order = create_hold(db, perf.id, _ids(seats, ("A", 1), ("A", 2)), "甲")
    r = pay.submit(db, order.id, "k")
    pay.succeed(db, r["payment_no"])
    # 已支付后撤销
    pay.cancel(db, r["payment_no"])
    assert order.status == "refunded"
    assert len(order.tickets) == 2
    assert all(t.revoked for t in order.tickets)
    assert len(pay.list_refunds(db)) == 1
    view = {v.id: v for v in seat_map(db, perf.id)}
    assert view[seats[("A", 1)].id].status == "available"


def test_two_buyers_contend_last_contiguous_group(db, venue):
    """两个浏览器争最后一组连座：只有一个成功，另一个整组退回。"""
    perf, seats, _ = venue
    # 占满除 A1,A2 外的座位，使 A1,A2 成为最后一组
    create_hold(db, perf.id, _ids(seats, ("A", 3), ("A", 4)), "x")
    create_hold(db, perf.id, _ids(seats, ("A", 5), ("A", 6)), "x")
    create_hold(db, perf.id, _ids(seats, ("A", 7), ("A", 8)), "x")
    # 买家 1 拿下 A1,A2
    o1 = create_hold(db, perf.id, _ids(seats, ("A", 1), ("A", 2)), "买家1")
    assert o1.status == "created"
    # 买家 2 同时申请同一组 -> 冲突，整组退回
    with pytest.raises(SeatConflict):
        create_hold(db, perf.id, _ids(seats, ("A", 1), ("A", 2)), "买家2")


def test_paying_protected_through_hold_timeout_then_success(db, venue):
    perf, seats, _ = venue
    order = create_hold(db, perf.id, _ids(seats, ("A", 1), ("A", 2)), "甲")
    r = pay.submit(db, order.id, "k")
    clock_svc.advance(db, 30)
    # 时钟跨过留座期，支付中座位仍在；此时成功仍正常发票
    out = pay.succeed(db, r["payment_no"])
    assert out["status"] == "succeeded"
    db.refresh(order)
    assert order.status == "paid"
    view = {v.id: v for v in seat_map(db, perf.id)}
    assert view[seats[("A", 1)].id].status == "sold"
