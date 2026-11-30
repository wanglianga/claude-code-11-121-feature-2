"""离线检票中央服务（模拟签发端）。

职责边界：
- 票包固定场次/终端/有效期/可验票集合，由签发端 Ed25519 签名，终端只验签；
- 一个票身份在一个离线代次中只归一个终端（活跃归属部分唯一索引兜底）；
- 整组票权移交：源终端封存 → 签发端核验 → 目标包启用，绝不两份权利同时有效；
- 恢复同步：单调本地序号去重，缺序号保持待核，回执后终端才可清本地记录；
- 退款守护：已发离线票包的订单先停新下载、等票权回收、核入场事实，再办退款。
"""
import json
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import clock as clock_svc
from ..config import PACKAGE_TTL_MINUTES
from ..models import (
    CheckIn,
    GateTerminal,
    OfflinePackage,
    OfflineRefundGuard,
    OfflineSyncRecord,
    OfflineTicketEntitlement,
    Order,
    Performance,
    Ticket,
    TicketTransfer,
    VenueSeat,
)
from . import crypto
from .terminal_store import TerminalError, get_store

# 预置演示终端（东门/西门）
DEFAULT_TERMINALS = [
    ("GATE-EAST", "东门检票终端", "东门"),
    ("GATE-WEST", "西门检票终端", "西门"),
]


class OfflineError(Exception):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _gen(prefix: str) -> str:
    return prefix + uuid.uuid4().hex[:16].upper()


# ---------------------------------------------------------------- 终端
def ensure_terminals(db: Session) -> list[GateTerminal]:
    existing = {t.terminal_code: t for t in db.scalars(select(GateTerminal)).all()}
    created = False
    for code, name, gate in DEFAULT_TERMINALS:
        if code not in existing:
            db.add(GateTerminal(terminal_code=code, name=name, gate=gate, offline=False))
            created = True
    if created:
        db.commit()
    return list(db.scalars(select(GateTerminal).order_by(GateTerminal.id)).all())


def _get_terminal(db: Session, code: str) -> GateTerminal:
    t = db.scalars(
        select(GateTerminal).where(GateTerminal.terminal_code == code)
    ).first()
    if t is None:
        raise OfflineError(f"终端 {code} 不存在")
    return t


def list_terminals(db: Session) -> list[dict]:
    ensure_terminals(db)
    out = []
    for t in db.scalars(select(GateTerminal).order_by(GateTerminal.id)).all():
        store = get_store(t.terminal_code)
        out.append(
            {
                "terminal_code": t.terminal_code,
                "name": t.name,
                "gate": t.gate,
                "offline": t.offline,
                "local_offline_flag": store.is_offline(),
                "local_now": store.local_now().isoformat(),
                "pending_local_records": len(
                    [r for r in store.pending_records() if not r["synced"]]
                ),
                "max_local_seq": store.max_local_seq(),
            }
        )
    return out


def set_offline(db: Session, code: str, offline: bool) -> dict:
    t = _get_terminal(db, code)
    t.offline = offline
    db.commit()
    store = get_store(code)
    store.set_offline(offline)
    return {"terminal_code": code, "offline": offline}


def restart_terminal(db: Session, code: str) -> dict:
    """模拟终端重启：关闭并重新打开本地库，验证本地记录持久化。"""
    _get_terminal(db, code)
    from .terminal_store import _STORES

    if code in _STORES:
        _STORES[code].close()
        del _STORES[code]
    store = get_store(code)  # 重新打开，SQLite 数据应完整保留
    return {
        "terminal_code": code,
        "restarted": True,
        "packages": len(store.list_packages()),
        "local_records": len(store.pending_records()),
        "exceptions": len(store.list_exceptions()),
        "max_local_seq": store.max_local_seq(),
    }


# ---------------------------------------------------------------- 票包签发
def _next_generation(db: Session, terminal_code: str, performance_id: int) -> int:
    row = db.scalars(
        select(OfflinePackage)
        .where(
            OfflinePackage.terminal_code == terminal_code,
            OfflinePackage.performance_id == performance_id,
        )
        .order_by(OfflinePackage.generation.desc())
        .limit(1)
    ).first()
    return (row.generation + 1) if row else 1


def _seat_label(db: Session, seat_id: int) -> str:
    s = db.get(VenueSeat, seat_id)
    return f"{s.row_label}排{s.col_no}座" if s else f"座位#{seat_id}"


def _holding_guard_order_ids(db: Session, ticket_ids: list[int]) -> set[int]:
    if not ticket_ids:
        return set()
    orders = {
        t.order_id
        for t in db.scalars(
            select(Ticket).where(Ticket.id.in_(ticket_ids))
        ).all()
    }
    if not orders:
        return set()
    guards = db.scalars(
        select(OfflineRefundGuard).where(
            OfflineRefundGuard.order_id.in_(orders),
            OfflineRefundGuard.status == "holding",
        )
    ).all()
    return {g.order_id for g in guards}


def issue_package(
    db: Session,
    terminal_code: str,
    performance_id: int,
    ticket_codes: list[str] | None = None,
    order_id: int | None = None,
    ttl_minutes: int | None = None,
) -> dict:
    terminal = _get_terminal(db, terminal_code)
    if terminal.offline:
        raise OfflineError("终端处于断网状态，无法下载票包，请先恢复联网")
    perf = db.get(Performance, performance_id)
    if perf is None:
        raise OfflineError("检票场次不存在")

    # 汇总可发票的票：显式票码 或 订单下全部有效票
    stmt = select(Ticket).where(
        Ticket.performance_id == performance_id, Ticket.revoked.is_(False)
    )
    if ticket_codes:
        stmt = stmt.where(Ticket.ticket_code.in_(ticket_codes))
    if order_id is not None:
        stmt = stmt.where(Ticket.order_id == order_id)
    tickets = list(db.scalars(stmt).all())
    if not tickets:
        raise OfflineError("没有可签发离线票包的有效票")
    if ticket_codes:
        found = {t.ticket_code for t in tickets}
        missing = [c for c in ticket_codes if c not in found]
        if missing:
            raise OfflineError(f"票码无效或已停用：{', '.join(missing)}")

    # 退款守护：持有中的订单停止新下载
    blocked_orders = _holding_guard_order_ids(db, [t.id for t in tickets])
    if blocked_orders:
        raise OfflineError(
            f"订单 {sorted(blocked_orders)} 有退款在途（票权待回收），已停止新的离线票包下载"
        )

    # 票权冲突：同代次活跃归属若在别的终端，必须先走移交
    for t in tickets:
        active_other = db.scalars(
            select(OfflineTicketEntitlement).where(
                OfflineTicketEntitlement.ticket_id == t.id,
                OfflineTicketEntitlement.active.is_(True),
                OfflineTicketEntitlement.terminal_code != terminal_code,
            )
        ).first()
        if active_other is not None:
            raise OfflineError(
                f"票 {t.ticket_code} 当前离线票权归属 {active_other.terminal_code}，"
                "需先在该终端封存并移交，不能重复签发"
            )

    generation = _next_generation(db, terminal_code, performance_id)
    now = _utcnow()
    valid_until = now + timedelta(minutes=ttl_minutes or PACKAGE_TTL_MINUTES)
    package_no = _gen("PKG")

    ticket_views = [
        {
            "ticket_code": t.ticket_code,
            "seat_label": _seat_label(db, t.seat_id),
            "seat_id": t.seat_id,
            "order_id": t.order_id,
        }
        for t in sorted(tickets, key=lambda x: x.id)
    ]
    payload = {
        "package_no": package_no,
        "terminal_code": terminal_code,
        "performance_id": performance_id,
        "generation": generation,
        "valid_from": now.isoformat(),
        "valid_until": valid_until.isoformat(),
        "issued_at": now.isoformat(),
        "tickets": [
            {"ticket_code": v["ticket_code"], "seat_label": v["seat_label"]}
            for v in ticket_views
        ],
    }
    signature = crypto.sign_payload(payload)

    package = OfflinePackage(
        package_no=package_no,
        terminal_id=terminal.id,
        terminal_code=terminal_code,
        performance_id=performance_id,
        generation=generation,
        status="active",
        valid_from=now,
        valid_until=valid_until,
        ticket_count=len(tickets),
        signature=signature,
        created_at=now,  # 与签名载荷 issued_at 同一时刻，保证重建载荷可验签
    )
    db.add(package)
    db.flush()

    # 同终端旧代次的活跃归属与旧包一并退场（被新一代取代）
    old_entitlements = db.scalars(
        select(OfflineTicketEntitlement).where(
            OfflineTicketEntitlement.ticket_id.in_([t.id for t in tickets]),
            OfflineTicketEntitlement.terminal_code == terminal_code,
            OfflineTicketEntitlement.active.is_(True),
        )
    ).all()
    old_pkg_ids = {e.package_id for e in old_entitlements}
    for e in old_entitlements:
        e.active = False
    for pid in old_pkg_ids:
        old_pkg = db.get(OfflinePackage, pid)
        if old_pkg and old_pkg.status == "active":
            old_pkg.status = "superseded"

    for t in tickets:
        db.add(
            OfflineTicketEntitlement(
                ticket_id=t.id,
                ticket_code=t.ticket_code,
                performance_id=performance_id,
                package_id=package.id,
                generation=generation,
                terminal_code=terminal_code,
                used=False,
                active=True,
            )
        )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise OfflineError("票权归属冲突（同代次已归其他终端），整包未签发")
    db.refresh(package)

    # 下发到终端本地库
    view = package_view(db, package)
    store = get_store(terminal_code)
    store.save_package(view)
    # 同场次旧代次本地包立即退场，杜绝旧代次包在断网/重启后继续放行
    store.supersede_older(performance_id, package.package_no)
    return view


def package_view(db: Session, package: OfflinePackage) -> dict:
    entitlements = db.scalars(
        select(OfflineTicketEntitlement).where(
            OfflineTicketEntitlement.package_id == package.id
        )
    ).all()
    tickets = []
    for e in sorted(entitlements, key=lambda x: x.id):
        t = db.get(Ticket, e.ticket_id)
        tickets.append(
            {
                "ticket_code": e.ticket_code,
                "seat_label": _seat_label(db, t.seat_id) if t else None,
            }
        )
    payload = {
        "package_no": package.package_no,
        "terminal_code": package.terminal_code,
        "performance_id": package.performance_id,
        "generation": package.generation,
        "valid_from": package.valid_from.isoformat(),
        "valid_until": package.valid_until.isoformat(),
        "issued_at": package.created_at.isoformat(),
        "tickets": tickets,
    }
    return {
        "package_no": package.package_no,
        "terminal_code": package.terminal_code,
        "performance_id": package.performance_id,
        "generation": package.generation,
        "status": package.status,
        "valid_from": payload["valid_from"],
        "valid_until": payload["valid_until"],
        "ticket_count": package.ticket_count,
        "signature": package.signature,
        "payload": payload,
        "signature_ok": crypto.verify_payload(payload, package.signature),
    }


def list_packages(
    db: Session, performance_id: int | None = None, terminal_code: str | None = None
) -> list[dict]:
    stmt = select(OfflinePackage).order_by(
        OfflinePackage.performance_id, OfflinePackage.terminal_code, OfflinePackage.generation
    )
    if performance_id is not None:
        stmt = stmt.where(OfflinePackage.performance_id == performance_id)
    if terminal_code:
        stmt = stmt.where(OfflinePackage.terminal_code == terminal_code)
    return [package_view(db, p) for p in db.scalars(stmt).all()]


# ---------------------------------------------------------------- 扫码
def terminal_scan(
    db: Session, code: str, ticket_code: str, performance_id: int, gate: str | None
) -> dict:
    terminal = _get_terminal(db, code)
    use_gate = gate or terminal.gate
    store = get_store(code)
    if terminal.offline or store.is_offline():
        # 断网：只走本地票包，无任何逐票联网往返
        result = store.offline_scan(ticket_code, performance_id, use_gate)
        result["network"] = "offline"
        return result
    # 联网：若该票离线票权固定在别的终端，走错门只引导回原门，不就地放行
    ticket = db.scalars(
        select(Ticket).where(Ticket.ticket_code == ticket_code)
    ).first()
    if ticket is not None:
        ent = db.scalars(
            select(OfflineTicketEntitlement).where(
                OfflineTicketEntitlement.ticket_id == ticket.id,
                OfflineTicketEntitlement.active.is_(True),
            )
        ).first()
        if ent is not None and ent.terminal_code != code:
            owner = db.get(GateTerminal, _terminal_id_by_code(db, ent.terminal_code))
            owner_gate = owner.gate if owner else ent.terminal_code
            return {
                "allowed": False,
                "already_checked": False,
                "reason": (
                    f"该票离线票权固定归属 {ent.terminal_code}（{owner_gate}），"
                    f"本终端 {code} 无权放行，请引导观众回原门（{owner_gate}）检票"
                ),
                "guidance": "return_to_origin_gate",
                "origin_terminal": ent.terminal_code,
                "origin_gate": owner_gate,
                "ticket_code": ticket_code,
                "performance_id": performance_id,
                "network": "online",
                "terminal_code": code,
            }
    # 联网：走中央检票（既有规则），同时保证本地离线开关一致
    from ..services import checkin as checkin_svc

    result = checkin_svc.check_in(db, ticket_code, performance_id, use_gate)
    result["network"] = "online"
    result["terminal_code"] = code
    # 在线放行同样占用票权：标记归属已用，避免已入场票被当作未使用票移交
    if result.get("allowed") and not result.get("already_checked") and ticket is not None:
        ent = db.scalars(
            select(OfflineTicketEntitlement).where(
                OfflineTicketEntitlement.ticket_id == ticket.id,
                OfflineTicketEntitlement.active.is_(True),
            )
        ).first()
        if ent is not None:
            ent.used = True
            db.commit()
    return result


def _unused_entitlements(db: Session, package: OfflinePackage) -> list[OfflineTicketEntitlement]:
    """未使用票：票权未标记已用，且中央也无检入事实。"""
    ents = db.scalars(
        select(OfflineTicketEntitlement).where(
            OfflineTicketEntitlement.package_id == package.id,
            OfflineTicketEntitlement.used.is_(False),
        )
    ).all()
    out = []
    for e in ents:
        t = db.get(Ticket, e.ticket_id)
        if t is not None and not t.checkins:
            out.append(e)
    return out


def _terminal_id_by_code(db: Session, code: str) -> int:
    t = db.scalars(
        select(GateTerminal).where(GateTerminal.terminal_code == code)
    ).first()
    return t.id if t else -1


# ---------------------------------------------------------------- 封存与移交
def seal_package(db: Session, code: str, package_no: str) -> dict:
    terminal = _get_terminal(db, code)
    store = get_store(code)
    local = store.seal_package(package_no)  # 本地先封存（断网也可执行）

    central_updated = False
    if not terminal.offline:
        # 联网：中央票权即时收回；断网时延迟到同步阶段凭本地封存记录落账
        package = db.scalars(
            select(OfflinePackage).where(OfflinePackage.package_no == package_no)
        ).first()
        if package is not None and package.terminal_code == code:
            if package.status == "active":
                package.status = "sealed"
                # 封存即收回该包全部票权（含已使用与未使用），活跃归属全部失效
                for e in package.entitlements:
                    e.active = False
                db.commit()
            central_updated = True
            # 若该包对应一个待封存移交，中央状态推进
            tr = db.scalars(
                select(TicketTransfer).where(
                    TicketTransfer.source_package_id == package.id,
                    TicketTransfer.status.in_(["requested", "sealed"]),
                )
            ).first()
            if tr is not None and tr.status == "requested":
                tr.status = "sealed"
                tr.sealed_at = _utcnow()
                _append_transfer_event(
                    tr,
                    "源终端封存票包",
                    f"封存 {package_no}，本地序号 {local['local_seq']}",
                )
                db.commit()
        _evaluate_all_guards(db)
    return {
        **local,
        "central_updated": central_updated,
        "network": "offline" if terminal.offline else "online",
        "note": "断网封存仅落本地，恢复联网同步后中央才收回票权"
        if terminal.offline
        else "",
    }


def request_transfer(
    db: Session, source_code: str, target_code: str, performance_id: int, reason: str = ""
) -> dict:
    source = _get_terminal(db, source_code)
    target = _get_terminal(db, target_code)
    if source_code == target_code:
        raise OfflineError("源终端与目标终端相同，无需移交")
    if source.offline or target.offline:
        raise OfflineError("移交申请需双方联网；断网终端请先恢复联网")
    perf = db.get(Performance, performance_id)
    if perf is None:
        raise OfflineError("检票场次不存在")

    package = db.scalars(
        select(OfflinePackage).where(
            OfflinePackage.terminal_code == source_code,
            OfflinePackage.performance_id == performance_id,
            OfflinePackage.status == "active",
        ).order_by(OfflinePackage.generation.desc()).limit(1)
    ).first()
    if package is None:
        raise OfflineError("源终端没有可移交的活跃离线票包")
    unused = _unused_entitlements(db, package)
    if not unused:
        raise OfflineError("该票包已无未使用票可移交")

    transfer = TicketTransfer(
        transfer_no=_gen("TRF"),
        performance_id=performance_id,
        source_terminal=source_code,
        target_terminal=target_code,
        generation=package.generation,
        ticket_count=len(unused),
        status="requested",
        source_package_id=package.id,
        reason=reason or "观众走错门，整组票权移交",
        events=json.dumps(
            [
                {
                    "at": _iso(_utcnow()),
                    "event": "发起移交申请",
                    "detail": f"{source.name}（{source.gate}）→ {target.name}（{target.gate}），"
                    f"待移交 {len(unused)} 张未使用票",
                    "round": 1,
                    "guidance": (
                        f"现场引导：告知观众该批票原固定在{source.gate}，"
                        f"正在封存并移交到{target.gate}；源终端封存确认前请观众在{target.gate}等候，"
                        "封存未完成不可在目标门放行"
                    ),
                }
            ],
            ensure_ascii=False,
        ),
    )
    db.add(transfer)
    db.commit()
    db.refresh(transfer)
    get_store(source_code).upsert_transfer(
        transfer.transfer_no, "requested",
        {"target": target_code, "package_no": package.package_no, "round": 1},
    )
    return transfer_view(db, transfer)


def _append_transfer_event(tr: TicketTransfer, event: str, detail: str) -> None:
    events = json.loads(tr.events or "[]")
    events.append(
        {
            "at": _iso(_utcnow()),
            "event": event,
            "detail": detail,
            "round": len(events) + 1,
        }
    )
    tr.events = json.dumps(events, ensure_ascii=False)


def transfer_view(db: Session, tr: TicketTransfer) -> dict:
    events = json.loads(tr.events or "[]")
    waits = [e for e in events if "等待" in e.get("event", "")]
    return {
        "id": tr.id,
        "transfer_no": tr.transfer_no,
        "performance_id": tr.performance_id,
        "source_terminal": tr.source_terminal,
        "target_terminal": tr.target_terminal,
        "generation": tr.generation,
        "ticket_count": tr.ticket_count,
        "status": tr.status,
        "reason": tr.reason,
        "rounds": len(events),
        "waiting_rounds": len(waits),
        "events": events,
        "created_at": _iso(tr.created_at),
        "sealed_at": _iso(tr.sealed_at),
        "issued_at": _iso(tr.issued_at),
    }


def list_transfers(db: Session) -> list[dict]:
    return [
        transfer_view(db, tr)
        for tr in db.scalars(select(TicketTransfer).order_by(TicketTransfer.id.desc())).all()
    ]


def issue_transfer(db: Session, transfer_id: int) -> dict:
    tr = db.get(TicketTransfer, transfer_id)
    if tr is None:
        raise OfflineError("移交单不存在")
    target = _get_terminal(db, tr.target_terminal)
    if target.offline:
        raise OfflineError("目标终端断网中，无法启用目标票包，请等待其恢复联网")
    if tr.status == "issued":
        pkg = db.get(OfflinePackage, tr.target_package_id)
        return transfer_view(db, tr) if pkg is None else transfer_view(db, tr)
    if tr.status != "sealed":
        # 源端失联或尚未封存：登记一轮等待，目标包不得启用
        _append_transfer_event(
            tr,
            "等待源终端封存",
            f"当前状态 {tr.status}，源终端封存确认未到达，目标包暂不启用",
        )
        db.commit()
        db.refresh(tr)
        raise OfflineError(
            f"源终端尚未完成封存确认（状态 {tr.status}）；源端失联时必须等待，"
            "不能同时启用两份权利"
        )

    source_pkg = db.get(OfflinePackage, tr.source_package_id)
    if source_pkg is None or source_pkg.status != "sealed":
        raise OfflineError("源票包未封存，签发端核验不通过")
    # 签发端核验：源包票权已全部收回，且仅未使用票进入目标包
    active_left = db.scalars(
        select(OfflineTicketEntitlement).where(
            OfflineTicketEntitlement.package_id == source_pkg.id,
            OfflineTicketEntitlement.active.is_(True),
        )
    ).all()
    if active_left:
        raise OfflineError("源票包仍有活跃票权，核验失败，拒绝启用目标包")
    # 仅未使用且中央无检入事实的票进入目标包
    unused_codes = [e.ticket_code for e in _unused_entitlements(db, source_pkg)]
    if len(unused_codes) != tr.ticket_count:
        tr.ticket_count = len(unused_codes)

    target_pkg_view = issue_package(
        db,
        tr.target_terminal,
        tr.performance_id,
        ticket_codes=unused_codes,
    )
    target_pkg = db.scalars(
        select(OfflinePackage).where(
            OfflinePackage.package_no == target_pkg_view["package_no"]
        )
    ).first()
    tr.status = "issued"
    tr.target_package_id = target_pkg.id
    tr.issued_at = _utcnow()
    _append_transfer_event(
        tr,
        "签发端核验通过，目标包启用",
        f"目标票包 {target_pkg.package_no} 代次 {target_pkg.generation}，"
        f"含 {len(unused_codes)} 张票",
    )
    db.commit()
    db.refresh(tr)
    get_store(tr.target_terminal).upsert_transfer(
        tr.transfer_no, "issued",
        {"package_no": target_pkg.package_no, "round": len(json.loads(tr.events))},
    )
    return transfer_view(db, tr)


# ---------------------------------------------------------------- 同步
def sync_terminal(db: Session, code: str) -> dict:
    terminal = _get_terminal(db, code)
    if terminal.offline:
        raise OfflineError("终端仍处于断网状态，请先恢复联网再同步")
    store = get_store(code)
    records = store.pending_records()

    # 服务器已采信的最大连续序号
    accepted_max = (
        db.scalars(
            select(OfflineSyncRecord)
            .where(
                OfflineSyncRecord.terminal_code == code,
                OfflineSyncRecord.status == "accepted",
            )
            .order_by(OfflineSyncRecord.local_seq.desc())
            .limit(1)
        ).first()
    )
    accepted_max = accepted_max.local_seq if accepted_max else 0
    known_seqs = {
        r.local_seq: r
        for r in db.scalars(
            select(OfflineSyncRecord).where(OfflineSyncRecord.terminal_code == code)
        ).all()
    }

    results = []
    transmitted_seqs = []
    duplicates = 0
    for rec in records:
        seq = rec["seq"]
        transmitted_seqs.append(seq)
        payload = json.loads(rec["payload_json"] or "{}")
        if seq in known_seqs:
            existing = known_seqs[seq]
            if existing.status == "pending" and seq == accepted_max + 1:
                # 此前因序号缺口待核，缺口已补齐：重新采信
                status, note = _apply_sync_record(db, code, rec, payload)
                existing.status = status
                existing.note = note
                existing.processed_at = _utcnow()
                if status == "accepted":
                    accepted_max = seq
                results.append({"local_seq": seq, "status": status, "note": note})
                continue
            # 已处理过的序号重传：只计一次
            if existing.status != "duplicate":
                existing.note = (existing.note or "") + "；终端重传，只计一次"
            results.append(
                {"local_seq": seq, "status": "duplicate", "note": "重传只计一次"}
            )
            duplicates += 1
            continue
        if seq != accepted_max + 1:
            # 缺序号：本条及之后保持待核，不产生业务效果
            row = OfflineSyncRecord(
                terminal_code=code,
                local_seq=seq,
                generation=payload.get("generation"),
                record_type=rec["kind"],
                ticket_code=rec["ticket_code"],
                payload=rec["payload_json"],
                status="pending",
                note=f"序号缺口：期望 {accepted_max + 1}，实际 {seq}，保持待核",
            )
            db.add(row)
            known_seqs[seq] = row
            results.append(
                {"local_seq": seq, "status": "pending", "note": row.note}
            )
            continue

        status, note = _apply_sync_record(db, code, rec, payload)
        row = OfflineSyncRecord(
            terminal_code=code,
            local_seq=seq,
            generation=payload.get("generation"),
            record_type=rec["kind"],
            ticket_code=rec["ticket_code"],
            payload=rec["payload_json"],
            status=status,
            note=note,
            processed_at=_utcnow(),
        )
        db.add(row)
        known_seqs[seq] = row
        if status == "accepted":
            accepted_max = seq
        results.append({"local_seq": seq, "status": status, "note": note})
    db.commit()

    # 回执：终端标记已上传，并只清理已确认连续序号的本地记录
    store.mark_uploaded(transmitted_seqs)
    cleared = store.clear_acknowledged(accepted_max)

    # 同步后重新评估退款守护
    _evaluate_all_guards(db)
    return {
        "terminal_code": code,
        "transmitted": len(transmitted_seqs),
        "duplicates": duplicates,
        "accepted_max_seq": accepted_max,
        "cleared_local_records": cleared,
        "results": results,
        "remaining_local_records": len(store.pending_records()),
    }


def _apply_sync_record(db: Session, code: str, rec: dict, payload: dict) -> tuple[str, str]:
    """把单条连续序号记录落到中央账。返回 (状态, 说明)。"""
    kind = rec["kind"]
    if kind == "checkin":
        ticket_code = rec["ticket_code"]
        ticket = db.scalars(
            select(Ticket).where(Ticket.ticket_code == ticket_code)
        ).first()
        if ticket is None:
            return "rejected", "票码不存在，拒绝采信"
        if ticket.revoked:
            return "rejected", "票已退款停用，离线放行记录不予采信"
        event_time = datetime.fromisoformat(rec["event_time"])
        if event_time.tzinfo is None:
            event_time = event_time.replace(tzinfo=timezone.utc)
        existing = db.scalars(
            select(CheckIn).where(CheckIn.ticket_id == ticket.id)
        ).first()
        # 标记票权已使用
        ent = db.scalars(
            select(OfflineTicketEntitlement).where(
                OfflineTicketEntitlement.ticket_id == ticket.id,
                OfflineTicketEntitlement.terminal_code == code,
                OfflineTicketEntitlement.generation == payload.get("generation"),
            )
        ).first()
        if ent is not None:
            ent.used = True
        if existing is not None:
            return (
                "accepted",
                f"中央已有检入事实（{existing.gate}，{_iso(existing.checked_at)}），以原事实为准",
            )
        db.add(
            CheckIn(
                ticket_id=ticket.id,
                performance_id=ticket.performance_id,
                checked_at=event_time,
                gate=rec["gate"] or code,
                terminal_id=code,
                generation=payload.get("generation"),
                local_seq=rec["seq"],
            )
        )
        db.flush()
        return "accepted", "离线检入已落中央账"

    if kind == "seal":
        package = db.scalars(
            select(OfflinePackage).where(
                OfflinePackage.package_no == rec["package_no"]
            )
        ).first()
        if package is None:
            return "rejected", "封存记录对应票包不存在"
        if package.terminal_code != code:
            return "rejected", "封存记录终端与票包归属不符"
        if package.status == "active":
            package.status = "sealed"
            for e in package.entitlements:
                e.active = False
        tr = db.scalars(
            select(TicketTransfer).where(
                TicketTransfer.source_package_id == package.id,
                TicketTransfer.status == "requested",
            )
        ).first()
        if tr is not None:
            tr.status = "sealed"
            tr.sealed_at = _utcnow()
            _append_transfer_event(
                tr, "源终端封存记录同步到达", f"本地封存序号 {rec['seq']}"
            )
        return "accepted", f"票包 {package.package_no} 封存已落中央账"

    return "rejected", f"未知记录类型 {kind}"


def list_sync_records(db: Session, code: str | None = None) -> list[dict]:
    stmt = select(OfflineSyncRecord).order_by(
        OfflineSyncRecord.terminal_code, OfflineSyncRecord.local_seq
    )
    if code:
        stmt = stmt.where(OfflineSyncRecord.terminal_code == code)
    return [
        {
            "id": r.id,
            "terminal_code": r.terminal_code,
            "local_seq": r.local_seq,
            "generation": r.generation,
            "record_type": r.record_type,
            "ticket_code": r.ticket_code,
            "status": r.status,
            "note": r.note,
            "created_at": _iso(r.created_at),
            "processed_at": _iso(r.processed_at),
        }
        for r in db.scalars(stmt).all()
    ]


# ---------------------------------------------------------------- 退款守护
def register_guard_if_offline(db: Session, order: Order) -> OfflineRefundGuard | None:
    """退款请求碰到已发离线票包：停新下载、等待票权终端回收确认。"""
    ticket_ids = [t.id for t in order.tickets]
    if not ticket_ids:
        return None
    entitlements = db.scalars(
        select(OfflineTicketEntitlement).where(
            OfflineTicketEntitlement.ticket_id.in_(ticket_ids)
        )
    ).all()
    if not entitlements:
        return None  # 从未发过离线票包，走原即时退款流程
    existing = db.scalars(
        select(OfflineRefundGuard).where(
            OfflineRefundGuard.order_id == order.id,
            OfflineRefundGuard.status.in_(["holding", "ready"]),
        )
    ).first()
    if existing is not None:
        return existing
    terminals = sorted({e.terminal_code for e in entitlements})
    guard = OfflineRefundGuard(
        order_id=order.id,
        status="holding",
        terminals=",".join(terminals),
        note="退款请求已受理：停止新下载，等待票权终端回收确认后再核入场事实",
    )
    db.add(guard)
    db.commit()
    db.refresh(guard)
    return guard


def _evaluate_all_guards(db: Session) -> None:
    """票权全部回收（无活跃归属）后，守护转 ready 并核入场事实、生成退款待办。"""
    guards = db.scalars(
        select(OfflineRefundGuard).where(OfflineRefundGuard.status == "holding")
    ).all()
    for guard in guards:
        order = db.get(Order, guard.order_id)
        if order is None:
            continue
        ticket_ids = [t.id for t in order.tickets]
        active = db.scalars(
            select(OfflineTicketEntitlement).where(
                OfflineTicketEntitlement.ticket_id.in_(ticket_ids),
                OfflineTicketEntitlement.active.is_(True),
            )
        ).all()
        if active:
            guard.note = (
                f"等待 {len(active)} 条活跃票权回收（终端："
                f"{sorted({a.terminal_code for a in active})}）"
            )
            continue
        # 票权已全部回收：核入场事实
        checked = db.scalars(
            select(CheckIn).where(CheckIn.ticket_id.in_(ticket_ids))
        ).all()
        guard.status = "ready"
        guard.ready_at = _utcnow()
        guard.note = (
            f"票权已全部回收；核入场事实：{len(checked)}/{len(ticket_ids)} 张已检入，"
            "检入事实保留，可办理退款"
        )
        # 生成退款待办（财务结清仍由售票台显式办理，入口进度与财务不混为一项）
        from ..models import PaymentReceipt, RefundTask

        receipt = db.scalars(
            select(PaymentReceipt)
            .where(
                PaymentReceipt.order_id == order.id,
                PaymentReceipt.status == "succeeded",
            )
            .order_by(PaymentReceipt.id.desc())
            .limit(1)
        ).first()
        exists_task = db.scalars(
            select(RefundTask).where(RefundTask.order_id == order.id)
        ).first()
        if receipt is not None and exists_task is None:
            db.add(
                RefundTask(
                    order_id=order.id,
                    payment_id=receipt.id,
                    amount_cents=receipt.amount_cents,
                    status="pending",
                    reason="离线票权回收后办理退款（入场事实已核）",
                )
            )
        db.commit()


def list_guards(db: Session) -> list[dict]:
    return [
        {
            "id": g.id,
            "order_id": g.order_id,
            "status": g.status,
            "terminals": g.terminals,
            "note": g.note,
            "created_at": _iso(g.created_at),
            "ready_at": _iso(g.ready_at),
            "done_at": _iso(g.done_at),
        }
        for g in db.scalars(
            select(OfflineRefundGuard).order_by(OfflineRefundGuard.id.desc())
        ).all()
    ]


def mark_guard_done(db: Session, order_id: int) -> None:
    guard = db.scalars(
        select(OfflineRefundGuard).where(
            OfflineRefundGuard.order_id == order_id,
            OfflineRefundGuard.status == "ready",
        )
    ).first()
    if guard is not None:
        guard.status = "done"
        guard.done_at = _utcnow()
        db.commit()


def guard_blocks_refund(db: Session, order_id: int) -> OfflineRefundGuard | None:
    return db.scalars(
        select(OfflineRefundGuard).where(
            OfflineRefundGuard.order_id == order_id,
            OfflineRefundGuard.status == "holding",
        )
    ).first()


# ---------------------------------------------------------------- 终端本地视图
def local_view(db: Session, code: str) -> dict:
    terminal = _get_terminal(db, code)
    store = get_store(code)
    return {
        "terminal_code": code,
        "name": terminal.name,
        "gate": terminal.gate,
        "central_offline": terminal.offline,
        "local_offline_flag": store.is_offline(),
        "local_now": store.local_now().isoformat(),
        "packages": store.list_packages(),
        "local_records": store.pending_records(),
        "exceptions": store.list_exceptions(),
        "transfers": store.list_transfers(),
    }


def resolve_exception(db: Session, code: str, exc_id: int) -> dict:
    _get_terminal(db, code)
    store = get_store(code)
    store.resolve_exception(exc_id)
    return {"terminal_code": code, "exception_id": exc_id, "resolved": True}


def advance_local_clock(db: Session, code: str, minutes: int) -> dict:
    _get_terminal(db, code)
    store = get_store(code)
    return {"terminal_code": code, "local_now": store.set_clock_offset(
        _offset(store) + minutes
    )}


def _offset(store) -> int:
    row = store._conn.execute(
        "SELECT value FROM kv WHERE key='clock_offset_minutes'"
    ).fetchone()
    return int(row["value"]) if row else 0
