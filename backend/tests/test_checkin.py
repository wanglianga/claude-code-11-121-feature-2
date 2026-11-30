"""检票：首次有效、重复返回原事实、旧场/停用票拦截、部分到场。"""
from datetime import datetime, timezone

from app.models import Performance, SeatPrice
from app.services import checkin as ci
from app.services import payments as pay
from app.services.orders import create_hold


def _ids(seats, *rc):
    return [seats[(r, c)].id for r, c in rc]


def _buy(db, perf, seats, rc, key):
    order = create_hold(db, perf.id, _ids(seats, *rc), "观众")
    r = pay.submit(db, order.id, key)
    pay.succeed(db, r["payment_no"])
    db.refresh(order)
    return order


def test_first_scan_allows_duplicate_returns_fact(db, venue):
    perf, seats, _ = venue
    order = _buy(db, perf, seats, (("A", 1), ("A", 2)), "k1")
    code = order.tickets[0].ticket_code

    first = ci.check_in(db, code, perf.id, "A")
    assert first["allowed"] is True
    assert first["already_checked"] is False
    assert first["seat"] == "A排1座"

    dup = ci.check_in(db, code, perf.id, "B")
    assert dup["allowed"] is True
    assert dup["already_checked"] is True
    # 重复扫码返回原检入事实（原闸口、原时间），不产生第二条记录
    assert dup["gate"] == "A"
    assert dup["checked_at"] == first["checked_at"]
    assert len(order.tickets[0].checkins) == 1


def test_old_performance_ticket_rejected(db, venue):
    perf, seats, vip = venue
    # 第二个场次，复用同一场馆座位与价区
    perf2 = Performance(
        title="另一场", show_time=datetime(2026, 12, 6, tzinfo=timezone.utc)
    )
    db.add(perf2)
    db.flush()
    for s in seats.values():
        db.add(SeatPrice(performance_id=perf2.id, seat_id=s.id, zone_id=vip.id))
    db.commit()

    order2 = _buy(db, perf2, seats, (("C", 1), ("C", 2)), "k-old")
    code = order2.tickets[0].ticket_code
    # 用 perf2 的票在 perf1 检票 -> 旧场次票拒绝
    res = ci.check_in(db, code, perf.id, "A")
    assert res["allowed"] is False
    assert "其他场次" in res["reason"]


def test_revoked_ticket_rejected(db, venue):
    perf, seats, _ = venue
    order = _buy(db, perf, seats, (("A", 3), ("A", 4)), "k-rev")
    code = order.tickets[0].ticket_code
    # 退款停用
    receipt = order.payments[0]
    pay.cancel(db, receipt.payment_no)
    res = ci.check_in(db, code, perf.id, "A")
    assert res["allowed"] is False
    assert "停用" in res["reason"]


def test_partial_attendance_not_all_arrived(db, venue):
    perf, seats, _ = venue
    order = _buy(db, perf, seats, (("A", 3), ("A", 4), ("A", 5), ("A", 6)), "k-att")
    codes = [t.ticket_code for t in order.tickets]

    # 只检 2 张（部分人入场）
    ci.check_in(db, codes[0], perf.id)
    ci.check_in(db, codes[1], perf.id)

    att = ci.attendance(db, perf.id)
    assert att["total_valid_tickets"] == 4
    assert att["total_checked"] == 2
    row = next(o for o in att["orders"] if o["order_id"] == order.id)
    assert row["arrival_status"] == "partial"
    assert row["checked_count"] == 2

    # 剩余全部检入后变为全部到齐
    for code in codes[2:]:
        ci.check_in(db, code, perf.id)
    att = ci.attendance(db, perf.id)
    row = next(o for o in att["orders"] if o["order_id"] == order.id)
    assert row["arrival_status"] == "all_arrived"
    assert att["total_checked"] == 4


def test_unknown_ticket_code(db, venue):
    perf, _, _ = venue
    res = ci.check_in(db, "NO-SUCH-CODE", perf.id)
    assert res["allowed"] is False
    assert "不存在" in res["reason"]
