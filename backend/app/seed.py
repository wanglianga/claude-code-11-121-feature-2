"""初始化并写入演示数据（幂等：已存在则跳过）。

场地：4 排 × 8 列；两条纵向过道（第3列前、第7列前），
每排被切成 [1,2] / [3,4,5,6] / [7,8] 三个连续区段。
价区：A/B/C 排为贵宾区 VIP(8800 分)，D 排为普通区 STD(5800 分)。
场次1 预置占用，使 A 排仅空 1、2；C 排仅空 4、5（用于两种推荐排序对照）。
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from .database import Base, SessionLocal, engine
from .models import (
    Order,
    OrderSeat,
    Performance,
    PriceZone,
    SeatPrice,
    Ticket,
    VenueSeat,
)

ROWS = ["A", "B", "C", "D"]
COLS = list(range(1, 9))
AISLE_BEFORE_COLS = {3, 7}
BLOCKED = {("B", 8)}
VIP_ROWS = {"A", "B", "C"}


def init_schema():
    Base.metadata.create_all(bind=engine)


def seed():
    init_schema()
    db = SessionLocal()
    try:
        if db.scalars(select(VenueSeat).limit(1)).first():
            print("seed: 数据已存在，跳过")
            return

        vip = PriceZone(code="VIP", name="贵宾区", price_cents=8800, color="#d97706")
        std = PriceZone(code="STD", name="普通区", price_cents=5800, color="#2563eb")
        db.add_all([vip, std])
        db.flush()

        seats: dict[tuple[str, int], VenueSeat] = {}
        for r_idx, row in enumerate(ROWS):
            for col in COLS:
                s = VenueSeat(
                    row_label=row,
                    col_no=col,
                    aisle_before=col in AISLE_BEFORE_COLS,
                    blocked=(row, col) in BLOCKED,
                    seat_identity=(r_idx + 1) * 100 + col,
                )
                seats[(row, col)] = s
                db.add(s)
        db.flush()

        base_time = datetime(2026, 12, 5, 19, 30, tzinfo=timezone.utc)
        perf1 = Performance(title="《午夜独白》首场", show_time=base_time)
        perf2 = Performance(
            title="《午夜独白》次场", show_time=base_time + timedelta(days=1)
        )
        db.add_all([perf1, perf2])
        db.flush()

        for perf in (perf1, perf2):
            for (row, col), s in seats.items():
                zone = vip if row in VIP_ROWS else std
                db.add(
                    SeatPrice(
                        performance_id=perf.id, seat_id=s.id, zone_id=zone.id
                    )
                )
        db.flush()

        # 场次1 的预置占用（已支付订单 + 票），形成题目要求的空座格局
        def seat(row, col):
            return seats[(row, col)]

        occupied_groups = [
            # A 排：占 3-8，仅留 1、2
            [seat("A", 3), seat("A", 4)],
            [seat("A", 5), seat("A", 6)],
            [seat("A", 7), seat("A", 8)],
            # B 排：占 1-7（B8 禁售）
            [seat("B", 1), seat("B", 2)],
            [seat("B", 3), seat("B", 4)],
            [seat("B", 5), seat("B", 6)],
            [seat("B", 7)],
            # C 排：占 1、2、3、6、7、8，仅留 4、5
            [seat("C", 1), seat("C", 2)],
            [seat("C", 3)],
            [seat("C", 6)],
            [seat("C", 7), seat("C", 8)],
        ]
        zone_of = lambda s: vip if s.row_label in VIP_ROWS else std
        for idx, group in enumerate(occupied_groups, start=1):
            unit = zone_of(group[0]).price_cents
            order = Order(
                order_no=f"SEED{idx:04d}",
                customer_name="预置观众",
                performance_id=perf1.id,
                amount_cents=unit * len(group),
                status="paid",
                created_at=base_time - timedelta(days=2),
                paid_at=base_time - timedelta(days=1),
            )
            db.add(order)
            db.flush()
            for s in group:
                db.add(
                    OrderSeat(
                        order_id=order.id,
                        performance_id=perf1.id,
                        seat_id=s.id,
                        unit_price_cents=unit,
                        zone_id=zone_of(s).id,
                        active=True,
                    )
                )
                db.add(
                    Ticket(
                        ticket_code=f"SEEDTKT{order.id:04d}{s.id:04d}",
                        order_id=order.id,
                        performance_id=perf1.id,
                        seat_id=s.id,
                    )
                )
        db.commit()
        print("seed: 完成（4 排×8 座、2 价区、2 场次、场次1 预置占用）")
    finally:
        db.close()


if __name__ == "__main__":
    import sys

    if "--reset" in sys.argv:
        Base.metadata.drop_all(bind=engine)
        print("reset: 已清空全部表")
    seed()
