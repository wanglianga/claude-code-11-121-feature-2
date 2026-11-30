"""座位邻接、推荐与留座占用服务。

邻座规则：
- 仅同排、列号连续的座位可连座；同列号跨排不算邻座。
- 任一座位 aisle_before=True 表示它与同排前一列之间有过道，过道两侧不得拼为连座。
- blocked 禁售座位不参与售卖与推荐。
- 推荐按价区限定，同价可行区间必须整体满足人数与连续性，不推荐半截区间。
排序：
- front  靠前优先：(排距升序, 中心偏离升序, 座位身份升序)
- center 居中优先：(中心偏离升序, 排距升序, 座位身份升序)
"""
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import clock as clock_svc
from ..models import Order, OrderSeat, Performance, PriceZone, SeatPrice, VenueSeat

# 视为「占座中」的订单状态（已取消/超时/退款不挡座）
OCCUPYING_STATUSES = ("created", "paying", "paid")


@dataclass
class SeatView:
    id: int
    row: str
    col: int
    aisle_before: bool
    blocked: bool
    seat_identity: int
    zone_id: int | None
    zone_code: str | None
    zone_name: str | None
    price_cents: int | None
    status: str  # blocked / available / held / paying / sold
    order_id: int | None


def row_order(db: Session) -> dict[str, int]:
    """排标签 -> 距舞台排距（0 为最前排）。按座位身份最小值定序。"""
    seats = db.scalars(select(VenueSeat)).all()
    first_identity: dict[str, int] = {}
    for s in seats:
        cur = first_identity.get(s.row_label)
        if cur is None or s.seat_identity < cur:
            first_identity[s.row_label] = s.seat_identity
    ordered = sorted(first_identity, key=lambda r: first_identity[r])
    return {label: idx for idx, label in enumerate(ordered)}


def sweep_expired_holds(db: Session) -> int:
    """留座到期且未进入支付的订单释放座位；支付中/已支付不受时钟到期影响。"""
    now = clock_svc.now(db)
    expired = db.scalars(
        select(Order).where(
            Order.status == "created",
            Order.hold_expires_at.is_not(None),
            Order.hold_expires_at <= now,
        )
    ).all()
    for o in expired:
        o.status = "expired"
        for item in o.items:
            item.active = False
    if expired:
        db.commit()
    return len(expired)


def _effective_occupancy(db: Session, performance_id: int) -> dict[int, str]:
    """seat_id -> 占用状态（held/paying/sold），仅含当前有效占用。"""
    now = clock_svc.now(db)
    occupancy: dict[int, str] = {}
    rows = db.execute(
        select(OrderSeat, Order.status, Order.hold_expires_at)
        .join(Order, Order.id == OrderSeat.order_id)
        .where(
            OrderSeat.performance_id == performance_id,
            OrderSeat.active.is_(True),
        )
    ).all()
    for item, status, hold_exp in rows:
        if status == "created":
            # 留座已到期则视为空闲（交由 sweep 落库）
            if hold_exp is not None and hold_exp <= now:
                continue
            occupancy[item.seat_id] = "held"
        elif status == "paying":
            occupancy[item.seat_id] = "paying"
        elif status == "paid":
            occupancy[item.seat_id] = "sold"
    return occupancy


def seat_map(db: Session, performance_id: int) -> list[SeatView]:
    sweep_expired_holds(db)
    perf = db.get(Performance, performance_id)
    if perf is None:
        return []
    price_rows = db.scalars(
        select(SeatPrice).where(SeatPrice.performance_id == performance_id)
    ).all()
    zone_cache: dict[int, tuple[str, str, int]] = {}
    price_by_seat: dict[int, SeatPrice] = {p.seat_id: p for p in price_rows}
    occupancy = _effective_occupancy(db, performance_id)

    views: list[SeatView] = []
    for s in db.scalars(select(VenueSeat).order_by(VenueSeat.seat_identity)).all():
        sp = price_by_seat.get(s.id)
        zone_code = zone_name = None
        price = None
        zone_id = None
        if sp is not None:
            zone_id = sp.zone_id
            if zone_id not in zone_cache:
                z = db.get(PriceZone, zone_id)
                zone_cache[zone_id] = (z.code, z.name, z.price_cents)
            zone_code, zone_name, price = zone_cache[zone_id]
        if s.blocked:
            status = "blocked"
        else:
            status = occupancy.get(s.id, "available")
        views.append(
            SeatView(
                id=s.id,
                row=s.row_label,
                col=s.col_no,
                aisle_before=s.aisle_before,
                blocked=s.blocked,
                seat_identity=s.seat_identity,
                zone_id=zone_id,
                zone_code=zone_code,
                zone_name=zone_name,
                price_cents=price,
                status=status,
                order_id=None,
            )
        )
    return views


def _row_center(seat_views: list[SeatView]) -> float:
    cols = [v.col for v in seat_views]
    return (min(cols) + max(cols)) / 2.0


def _segments(views: list[SeatView], zone_code: str | None):
    """按排切出「可售、连续、无过道、同价区」的区段。返回 (rank, row, center, segment_views)。"""
    ranks = None
    by_row: dict[str, list[SeatView]] = {}
    for v in views:
        by_row.setdefault(v.row, []).append(v)
    segments = []
    # 排距按座位身份推导，保证稳定
    row_rank: dict[str, int] = {}
    for row, seats in by_row.items():
        row_rank[row] = min(s.seat_identity for s in seats)
    ordered_rows = sorted(by_row, key=lambda r: row_rank[r])
    rank_of = {label: i for i, label in enumerate(ordered_rows)}

    for row in ordered_rows:
        seats = sorted(by_row[row], key=lambda v: v.col)
        center = _row_center(seats)
        current: list[SeatView] = []
        prev_col: int | None = None

        def flush():
            if len(current) >= 1:
                segments.append((rank_of[row], row, center, list(current)))

        for v in seats:
            breaks = False
            if v.blocked or v.status != "available":
                breaks = True
            elif zone_code is not None and v.zone_code != zone_code:
                breaks = True
            elif prev_col is not None and (v.aisle_before or v.col != prev_col + 1):
                # 过道或列号不连续 -> 断区
                breaks = True
            if breaks:
                flush()
                current = []
            else:
                current.append(v)
            prev_col = v.col
        flush()
    return segments


@dataclass
class Recommendation:
    row: str
    row_rank: int          # 距舞台排距（0 起）
    cols: list[int]
    seat_ids: list[int]
    zone_code: str
    price_cents: int
    total_cents: int
    center_deviation: float  # 连座中心相对本排中心的偏离
    window_center: float


def recommend(
    db: Session,
    performance_id: int,
    party_size: int,
    zone_code: str | None = None,
) -> dict:
    views = seat_map(db, performance_id)
    if party_size <= 0:
        return {"front_first": [], "center_first": []}
    segments = _segments(views, zone_code)
    candidates: list[Recommendation] = []
    for rank, row, row_center, seg in segments:
        # 同价可行区间必须整体满足人数，长度不足直接弃用，不截半
        if len(seg) < party_size:
            continue
        for start in range(0, len(seg) - party_size + 1):
            window = seg[start : start + party_size]
            cols = [w.col for w in window]
            win_center = (cols[0] + cols[-1]) / 2.0
            deviation = abs(win_center - row_center)
            price = window[0].price_cents or 0
            candidates.append(
                Recommendation(
                    row=row,
                    row_rank=rank,
                    cols=cols,
                    seat_ids=[w.id for w in window],
                    zone_code=window[0].zone_code or "",
                    price_cents=price,
                    total_cents=price * party_size,
                    center_deviation=round(deviation, 3),
                    window_center=win_center,
                )
            )

    def identity_tuple(r: Recommendation):
        return tuple(sorted(r.seat_ids))

    front_first = sorted(
        candidates,
        key=lambda r: (r.row_rank, r.center_deviation, identity_tuple(r)),
    )
    center_first = sorted(
        candidates,
        key=lambda r: (r.center_deviation, r.row_rank, identity_tuple(r)),
    )
    return {
        "front_first": [r.__dict__ for r in front_first],
        "center_first": [r.__dict__ for r in center_first],
    }


def validate_contiguous(
    db: Session, performance_id: int, seat_ids: list[int]
) -> tuple[bool, str, list[SeatView]]:
    """校验自选座位是否为一组真正连座（同排、连续、无过道、未占、非禁售）。"""
    if not seat_ids:
        return False, "未选择座位", []
    views = {v.id: v for v in seat_map(db, performance_id)}
    chosen = [views.get(sid) for sid in seat_ids]
    if any(v is None for v in chosen):
        return False, "存在无效座位", []
    chosen = sorted(chosen, key=lambda v: (v.row, v.col))
    rows = {v.row for v in chosen}
    if len(rows) != 1:
        return False, "连座必须在同一排（跨排/同列号不算邻座）", chosen
    if any(v.blocked for v in chosen):
        return False, "包含禁售座位", chosen
    if any(v.status != "available" for v in chosen):
        return False, "包含已被占用的座位", chosen
    zones = {v.zone_code for v in chosen}
    if len(zones) != 1:
        return False, "连座必须处于同一价区", chosen
    prev = chosen[0]
    for v in chosen[1:]:
        if v.aisle_before or v.col != prev.col + 1:
            return False, "所选座位跨越过道或列号不连续，不能拼为连座", chosen
        prev = v
    return True, "", chosen
