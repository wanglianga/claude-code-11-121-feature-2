from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class VenueSeat(Base):
    """场馆座位身份。排/列/过道/禁售分别保存。"""

    __tablename__ = "venue_seat"

    id: Mapped[int] = mapped_column(primary_key=True)
    row_label: Mapped[str] = mapped_column(String(8), index=True)
    col_no: Mapped[int] = mapped_column(Integer)
    # 过道标记：该座位与同排前一列号之间存在过道（首列可为 False）
    aisle_before: Mapped[bool] = mapped_column(Boolean, default=False)
    # 禁售（如视线受阻/设备位），永不参与售卖与推荐
    blocked: Mapped[bool] = mapped_column(Boolean, default=False)
    # 用于稳定排序的座位身份序号（同排即列号；全局唯一兜底）
    seat_identity: Mapped[int] = mapped_column(Integer, unique=True)

    __table_args__ = (
        UniqueConstraint("row_label", "col_no", name="uq_venue_seat_row_col"),
    )


class PriceZone(Base):
    __tablename__ = "price_zone"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(64))
    price_cents: Mapped[int] = mapped_column(Integer)  # 整数分
    color: Mapped[str] = mapped_column(String(16), default="#888")


class Performance(Base):
    __tablename__ = "performance"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(128))
    show_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # 每个座位在本场的价区（座位身份 × 场次共同决定售卖属性）
    seat_prices: Mapped[list["SeatPrice"]] = relationship(
        back_populates="performance", cascade="all, delete-orphan"
    )


class SeatPrice(Base):
    __tablename__ = "seat_price"

    id: Mapped[int] = mapped_column(primary_key=True)
    performance_id: Mapped[int] = mapped_column(
        ForeignKey("performance.id", ondelete="CASCADE"), index=True
    )
    seat_id: Mapped[int] = mapped_column(ForeignKey("venue_seat.id"), index=True)
    zone_id: Mapped[int] = mapped_column(ForeignKey("price_zone.id"))

    performance: Mapped[Performance] = relationship(back_populates="seat_prices")

    __table_args__ = (
        UniqueConstraint("performance_id", "seat_id", name="uq_seat_price_perf_seat"),
    )


class Order(Base):
    __tablename__ = "ticket_order"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_no: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    customer_name: Mapped[str] = mapped_column(String(64))
    performance_id: Mapped[int] = mapped_column(
        ForeignKey("performance.id"), index=True
    )
    # 留座时固定的总价（整数分）
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    # created 已留座 -> paying 支付中 -> paid 已支付 -> refunded 已退款
    #                 └ canceled 用户取消；expired 留座超时释放
    status: Mapped[str] = mapped_column(String(16), default="created", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    hold_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    paid_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    canceled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    items: Mapped[list["OrderSeat"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    payments: Mapped[list["PaymentReceipt"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    tickets: Mapped[list["Ticket"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    refund_tasks: Mapped[list["RefundTask"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )


class OrderSeat(Base):
    """座位以「场馆座位身份 × 场次」共同占用。"""

    __tablename__ = "order_seat"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("ticket_order.id", ondelete="CASCADE"), index=True
    )
    performance_id: Mapped[int] = mapped_column(ForeignKey("performance.id"))
    seat_id: Mapped[int] = mapped_column(ForeignKey("venue_seat.id"))
    # 留座时固定的单价（整数分）
    unit_price_cents: Mapped[int] = mapped_column(Integer)
    zone_id: Mapped[int] = mapped_column(ForeignKey("price_zone.id"))

    order: Mapped[Order] = relationship(back_populates="items")

    __table_args__ = (
        # 仅活跃占用（留座/支付中/已支付）参与唯一约束，
        # 已取消/已超时/已退款的历史行不再挡座，可被再次售出。
        Index(
            "uq_active_seat_perf",
            "performance_id",
            "seat_id",
            unique=True,
            postgresql_where="active",
        ),
    )

    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)


class PaymentReceipt(Base):
    """支付模拟器受理凭据，可凭原请求查询。"""

    __tablename__ = "payment_receipt"

    id: Mapped[int] = mapped_column(primary_key=True)
    payment_no: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("ticket_order.id"), index=True)
    amount_cents: Mapped[int] = mapped_column(Integer)
    # accepted 已受理 -> processing 支付中 -> succeeded / failed / canceled
    status: Mapped[str] = mapped_column(String(16), default="accepted", index=True)
    idempotency_key: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)

    order: Mapped[Order] = relationship(back_populates="payments")


class RefundTask(Base):
    """成功与取消交错时，以支付端最终事实生成的退款待办（不回写成从未售出）。"""

    __tablename__ = "refund_task"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("ticket_order.id"), index=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("payment_receipt.id"))
    amount_cents: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending/done
    reason: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    done_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    order: Mapped[Order] = relationship(back_populates="refund_tasks")


class Ticket(Base):
    """成功订单按座位生成独立票，每票独立码、独立检入。"""

    __tablename__ = "ticket"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("ticket_order.id"), index=True)
    performance_id: Mapped[int] = mapped_column(ForeignKey("performance.id"), index=True)
    seat_id: Mapped[int] = mapped_column(ForeignKey("venue_seat.id"))
    # 退款后停用，检票拒绝
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    order: Mapped[Order] = relationship(back_populates="tickets")
    checkins: Mapped[list["CheckIn"]] = relationship(
        back_populates="ticket", cascade="all, delete-orphan"
    )


class CheckIn(Base):
    __tablename__ = "checkin"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("ticket.id", ondelete="CASCADE"), index=True
    )
    performance_id: Mapped[int] = mapped_column(ForeignKey("performance.id"))
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    gate: Mapped[str] = mapped_column(String(32), default="A")
    # 由哪个终端在哪个离线代次离线放行（在线检票为空），用于离线同步溯源
    terminal_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    generation: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 终端本地单调序号（离线记录），同步去重与缺口核查依据
    local_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)

    ticket: Mapped[Ticket] = relationship(back_populates="checkins")

    __table_args__ = (
        UniqueConstraint("ticket_id", name="uq_one_checkin_per_ticket"),
    )


class GateTerminal(Base):
    """入口终端身份。终端只持有验证公钥，私钥仅在模拟签发端。"""

    __tablename__ = "gate_terminal"

    id: Mapped[int] = mapped_column(primary_key=True)
    terminal_code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(64))
    gate: Mapped[str] = mapped_column(String(32), index=True)
    # 离线开关：True 表示该终端处于断网状态，只走本地票包检票
    offline: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OfflinePackage(Base):
    """模拟签发端签给终端的离线检票包（固定场次/终端/有效期/可验票集合）。

    代次 generation 单调递增；同一票在一个代次中只归属一个终端
    （由 OfflineTicketEntitlement 的部分唯一索引保证）。
    """

    __tablename__ = "offline_package"

    id: Mapped[int] = mapped_column(primary_key=True)
    package_no: Mapped[str] = mapped_column(String(48), unique=True, index=True)
    terminal_id: Mapped[int] = mapped_column(
        ForeignKey("gate_terminal.id"), index=True
    )
    terminal_code: Mapped[str] = mapped_column(String(32), index=True)
    performance_id: Mapped[int] = mapped_column(
        ForeignKey("performance.id"), index=True
    )
    generation: Mapped[int] = mapped_column(Integer, index=True)
    # active 已启用 / sealed 已封存（等待移交或回收）/ superseded 已被新一代取代 /
    # revoked 回收作废
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    ticket_count: Mapped[int] = mapped_column(Integer, default=0)
    # 签发端对包载荷的 Ed25519 签名（hex）
    signature: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    entitlements: Mapped[list["OfflineTicketEntitlement"]] = relationship(
        back_populates="package", cascade="all, delete-orphan"
    )


class OfflineTicketEntitlement(Base):
    """票权归属：票身份 × 离线代次 → 唯一终端/票包。

    活跃归属（active=True）在同代次内对票唯一，杜绝两份权利同时启用。
    """

    __tablename__ = "offline_ticket_entitlement"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("ticket.id"), index=True)
    ticket_code: Mapped[str] = mapped_column(String(40), index=True)
    performance_id: Mapped[int] = mapped_column(ForeignKey("performance.id"), index=True)
    package_id: Mapped[int] = mapped_column(
        ForeignKey("offline_package.id", ondelete="CASCADE"), index=True
    )
    generation: Mapped[int] = mapped_column(Integer, index=True)
    terminal_code: Mapped[str] = mapped_column(String(32), index=True)
    # 是否已在该终端本地使用（离线放行）。封存时必须仍为未使用才可移交
    used: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    # active=True 表示当前有效归属；封存/移交/回收后置 False，成为历史行
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)

    package: Mapped[OfflinePackage] = relationship(back_populates="entitlements")

    __table_args__ = (
        # 同代次内，一张票只能有一个活跃归属终端
        Index(
            "uq_entitlement_ticket_generation",
            "ticket_id",
            "generation",
            unique=True,
            postgresql_where="active",
        ),
    )


class TicketTransfer(Base):
    """整组票权移交：源终端封存 → 签发端核验 → 目标包启用。"""

    __tablename__ = "ticket_transfer"

    id: Mapped[int] = mapped_column(primary_key=True)
    transfer_no: Mapped[str] = mapped_column(String(48), unique=True, index=True)
    performance_id: Mapped[int] = mapped_column(ForeignKey("performance.id"), index=True)
    source_terminal: Mapped[str] = mapped_column(String(32), index=True)
    target_terminal: Mapped[str] = mapped_column(String(32), index=True)
    generation: Mapped[int] = mapped_column(Integer)
    ticket_count: Mapped[int] = mapped_column(Integer, default=0)
    # requested 源端已申请（等待封存确认）/ sealed 源端已封存 /
    # issued 签发端已核验并签发目标包 / rejected 核验失败 / canceled 取消
    status: Mapped[str] = mapped_column(String(16), default="requested", index=True)
    source_package_id: Mapped[int | None] = mapped_column(
        ForeignKey("offline_package.id"), nullable=True
    )
    target_package_id: Mapped[int | None] = mapped_column(
        ForeignKey("offline_package.id"), nullable=True
    )
    reason: Mapped[str] = mapped_column(String(255), default="")
    # 时间线事件 JSON：记录申请、各轮等待、封存、签发等节点与现场引导
    events: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sealed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    issued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class OfflineSyncRecord(Base):
    """终端恢复后上传的检入/封存记录。单调本地序号去重，缺序号保持待核。"""

    __tablename__ = "offline_sync_record"

    id: Mapped[int] = mapped_column(primary_key=True)
    terminal_code: Mapped[str] = mapped_column(String(32), index=True)
    # 终端本地单调序号
    local_seq: Mapped[int] = mapped_column(Integer, index=True)
    generation: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # checkin 检入 / seal 封存
    record_type: Mapped[str] = mapped_column(String(16))
    ticket_code: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    payload: Mapped[str] = mapped_column(Text, default="{}")
    # pending 待核（序号缺口）/ accepted 已采信并落账 / duplicate 重传只计一次 /
    # rejected 核验拒绝
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    note: Mapped[str] = mapped_column(String(255), default="")

    __table_args__ = (
        UniqueConstraint(
            "terminal_code", "local_seq", name="uq_sync_terminal_seq"
        ),
    )


class OfflineRefundGuard(Base):
    """退款守护：存在已发离线票包的订单，退款须先回收票权并核入场事实。"""

    __tablename__ = "offline_refund_guard"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("ticket_order.id"), index=True)
    # holding 已停止新下载、等待终端回收 / ready 票权已回收且入场事实已核 / done 退款已办结
    status: Mapped[str] = mapped_column(String(16), default="holding", index=True)
    # 涉及的终端（逗号分隔），用于等待回收确认
    terminals: Mapped[str] = mapped_column(String(255), default="")
    note: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ready_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    done_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class SimClock(Base):
    """单行可推进的模拟时钟。now 为空表示跟随真实 UTC。"""

    __tablename__ = "sim_clock"

    id: Mapped[int] = mapped_column(primary_key=True)
    now: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
