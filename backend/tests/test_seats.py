"""座位邻接、推荐排序、留座占用与超时释放。"""
from datetime import timedelta

import pytest

from app import clock as clock_svc
from app.models import Order
from app.services.orders import SeatConflict, create_hold
from app.services.seats import recommend, seat_map, validate_contiguous


def _ids(seats, *rc):
    return [seats[(r, c)].id for r, c in rc]


def test_cross_aisle_not_contiguous(db, venue):
    perf, seats, _ = venue
    # 2 与 3 之间有纵向过道，不能拼连座
    ok, reason, _ = validate_contiguous(
        db, perf.id, _ids(seats, ("A", 2), ("A", 3))
    )
    assert ok is False
    assert "过道" in reason


def test_same_col_different_rows_not_neighbor(db, venue):
    perf, seats, _ = venue
    # 同列号跨排不算邻座
    ok, reason, _ = validate_contiguous(
        db, perf.id, _ids(seats, ("A", 4), ("B", 4))
    )
    assert ok is False


def test_blocked_seat_excluded(db, venue):
    perf, seats, _ = venue
    # B8 禁售
    view = {v.id: v for v in seat_map(db, perf.id)}
    assert view[seats[("B", 8)].id].status == "blocked"
    ok, reason, _ = validate_contiguous(
        db, perf.id, _ids(seats, ("B", 7), ("B", 8))
    )
    assert ok is False
    assert "禁售" in reason


def test_valid_contiguous(db, venue):
    perf, seats, _ = venue
    ok, reason, chosen = validate_contiguous(
        db, perf.id, _ids(seats, ("A", 3), ("A", 4), ("A", 5))
    )
    assert ok, reason
    assert len(chosen) == 3


def test_two_orderings_front_vs_center(db, venue):
    """题设：两人同价连座，A 排只空 1、2，C 排只空 4、5。"""
    perf, seats, _ = venue
    # 占 A3-A8
    create_hold(db, perf.id, _ids(seats, ("A", 3), ("A", 4)), "x")
    create_hold(db, perf.id, _ids(seats, ("A", 5), ("A", 6)), "x")
    create_hold(db, perf.id, _ids(seats, ("A", 7), ("A", 8)), "x")
    # 占 B1-B7（B8 禁售），使 B 排无可用连座
    create_hold(db, perf.id, _ids(seats, ("B", 1), ("B", 2)), "x")
    create_hold(db, perf.id, _ids(seats, ("B", 3), ("B", 4)), "x")
    create_hold(db, perf.id, _ids(seats, ("B", 5), ("B", 6)), "x")
    create_hold(db, perf.id, _ids(seats, ("B", 7),), "x")
    # 占 C1,2,3,6,7,8，仅留 C4,5
    for grp in [(("C", 1), ("C", 2)), (("C", 3),), (("C", 6),),
                (("C", 7), ("C", 8))]:
        create_hold(db, perf.id, _ids(seats, *grp), "x")

    res = recommend(db, perf.id, 2, "VIP")
    front = res["front_first"]
    center = res["center_first"]

    # 靠前优先：A 排（排距 0）在前
    assert front[0]["row"] == "A"
    assert front[0]["cols"] == [1, 2]
    assert front[0]["row_rank"] == 0
    assert front[0]["center_deviation"] == 3.0
    # 居中优先：C 排 4、5（偏离 0）在前
    assert center[0]["row"] == "C"
    assert center[0]["cols"] == [4, 5]
    assert center[0]["center_deviation"] == 0.0
    assert center[1]["row"] == "A"
    # 另一指标作次序裁决：两个候选在两种排序中都出现，仅次序不同
    assert {c["row"] for c in front} == {"A", "C"}


def test_no_half_segment_recommendation(db, venue):
    """同价可行区间长度不足人数时整体弃用，不推荐半截。"""
    perf, seats, _ = venue
    # A 排 [1,2] 区段只有 2 座；申请 3 人，A 排不应出现在结果
    res = recommend(db, perf.id, 3, "VIP")
    for cand in res["front_first"] + res["center_first"]:
        assert len(cand["cols"]) == 3
    # 没有人会推荐跨过道的组合
    for cand in res["front_first"]:
        cols = cand["cols"]
        for a, b in zip(cols, cols[1:]):
            assert b == a + 1


def test_hold_locks_all_or_nothing(db, venue):
    """确认时一次占住全部；任一已被占则整组退回。"""
    perf, seats, _ = venue
    # 先占 A4
    create_hold(db, perf.id, _ids(seats, ("A", 4),), "first")
    # 再申请 A3,A4,A5 —— 含已占座位，必须整组失败
    with pytest.raises(SeatConflict):
        create_hold(db, perf.id, _ids(seats, ("A", 3), ("A", 4), ("A", 5)), "second")
    # A3、A5 仍可单独/成组购买（没有被半占）
    ok, _, _ = validate_contiguous(db, perf.id, _ids(seats, ("A", 5), ("A", 6)))
    assert ok


def test_hold_expiry_releases_seats(db, venue):
    perf, seats, _ = venue
    order = create_hold(db, perf.id, _ids(seats, ("A", 1), ("A", 2)), "t")
    assert order.status == "created"
    # 未到期：仍占用
    view = {v.id: v for v in seat_map(db, perf.id)}
    assert view[seats[("A", 1)].id].status == "held"
    # 推进时钟超过留座期
    clock_svc.advance(db, 6)
    view = {v.id: v for v in seat_map(db, perf.id)}
    assert view[seats[("A", 1)].id].status == "available"
    db.expire_all()
    assert db.get(Order, order.id).status == "expired"


def test_paying_holds_survive_clock_expiry(db, venue):
    """进入支付中后，留座时钟到期也不转卖。"""
    perf, seats, _ = venue
    from app.services import payments as pay

    order = create_hold(db, perf.id, _ids(seats, ("A", 1), ("A", 2)), "t")
    pay.submit(db, order.id, "key-1")
    clock_svc.advance(db, 30)  # 远超 5 分钟留座
    view = {v.id: v for v in seat_map(db, perf.id)}
    assert view[seats[("A", 1)].id].status == "paying"
