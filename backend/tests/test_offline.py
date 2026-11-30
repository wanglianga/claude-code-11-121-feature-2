"""离线检票包全场景测试。

覆盖：签名/有效期/终端身份校验、同票重复扫、付款截图拒绝、旧代次包恢复、
移交中重启、票包过期、单调序号缺口待核与重传去重、T1 东门/西门两条路径、
票权不双发、退款守护与未同步本地记录、入口进度与财务结清分离。
"""
import json

import pytest

from app.offline import service as off
from app.offline.terminal_store import get_store
from app.services import payments as pay
from app.services.orders import create_hold

EAST = "GATE-EAST"
WEST = "GATE-WEST"


@pytest.fixture()
def terms(db):
    off.ensure_terminals(db)
    return EAST, WEST


def _buy(db, perf, seats, rc, key="k"):
    ids = [seats[(r, c)].id for r, c in rc]
    order = create_hold(db, perf.id, ids, "离线观众")
    r = pay.submit(db, order.id, key)
    pay.succeed(db, r["payment_no"])
    db.refresh(order)
    return order, r["payment_no"]


# ---------------------------------------------------------------- 签发与验签
def test_issue_package_signature_and_scope(db, venue, terms):
    perf, seats, _ = venue
    order, _ = _buy(db, perf, seats, (("A", 1), ("A", 2)), "sig")
    view = off.issue_package(db, EAST, perf.id, order_id=order.id, ttl_minutes=60)
    assert view["signature_ok"] is True
    assert view["terminal_code"] == EAST
    assert view["performance_id"] == perf.id
    assert view["generation"] == 1
    assert {t["ticket_code"] for t in view["payload"]["tickets"]} == {
        t.ticket_code for t in order.tickets
    }
    # 终端本地库已落票包，且只内置公钥可验
    local = get_store(EAST).list_packages()
    assert len(local) == 1 and local[0]["signature_ok"] is True


def test_cannot_issue_same_ticket_to_two_terminals(db, venue, terms):
    perf, seats, _ = venue
    order, _ = _buy(db, perf, seats, (("A", 1),), "dual")
    off.issue_package(db, EAST, perf.id, order_id=order.id)
    with pytest.raises(off.OfflineError):
        off.issue_package(db, WEST, perf.id, order_id=order.id)


def test_offline_terminal_cannot_download(db, venue, terms):
    perf, seats, _ = venue
    order, _ = _buy(db, perf, seats, (("A", 1),), "dl")
    off.set_offline(db, EAST, True)
    with pytest.raises(off.OfflineError):
        off.issue_package(db, EAST, perf.id, order_id=order.id)


# ---------------------------------------------------------------- 离线扫码
def test_offline_scan_first_then_duplicate_returns_local_fact(db, venue, terms):
    perf, seats, _ = venue
    order, _ = _buy(db, perf, seats, (("A", 1), ("A", 2)), "scan")
    t1, t2 = order.tickets
    off.issue_package(db, EAST, perf.id, order_id=order.id)
    off.set_offline(db, EAST, True)

    r1 = off.terminal_scan(db, EAST, t1.ticket_code, perf.id, "东门")
    assert r1["allowed"] is True and r1["already_checked"] is False
    assert r1["network"] == "offline" and r1["local_seq"] == 1

    r2 = off.terminal_scan(db, EAST, t1.ticket_code, perf.id, "东门")
    assert r2["allowed"] is True and r2["already_checked"] is True
    assert r2["local_seq"] == r1["local_seq"]  # 重复扫不产生第二条记录
    assert r2["checked_at"] == r1["checked_at"]

    # 第二张票独立序号
    r3 = off.terminal_scan(db, EAST, t2.ticket_code, perf.id, "东门")
    assert r3["allowed"] is True and r3["local_seq"] == 2
    assert get_store(EAST).max_local_seq() == 2


def test_payment_screenshot_and_unknown_code_rejected_with_exception(db, venue, terms):
    perf, seats, _ = venue
    order, _ = _buy(db, perf, seats, (("A", 1),), "shot")
    off.issue_package(db, EAST, perf.id, order_id=order.id)
    off.set_offline(db, EAST, True)

    for fake in ("PAY-SCREENSHOT-001", "NOT-A-REAL-TICKET"):
        r = off.terminal_scan(db, EAST, fake, perf.id, "东门")
        assert r["allowed"] is False
        assert "付款截图" in r["reason"] or "票包" in r["reason"]
    kinds = {e["kind"] for e in get_store(EAST).list_exceptions()}
    assert kinds == {"not_in_package"}


def test_package_expired_blocks_offline_release(db, venue, terms):
    perf, seats, _ = venue
    order, _ = _buy(db, perf, seats, (("A", 1),), "exp")
    off.issue_package(db, EAST, perf.id, order_id=order.id, ttl_minutes=30)
    off.set_offline(db, EAST, True)
    store = get_store(EAST)
    store.set_clock_offset(31)  # 终端本地时钟越过有效期
    r = off.terminal_scan(db, EAST, order.tickets[0].ticket_code, perf.id, "东门")
    assert r["allowed"] is False and "过期" in r["reason"]
    assert any(e["kind"] == "package_expired" for e in store.list_exceptions())


def test_tampered_signature_blocks_offline_release(db, venue, terms):
    perf, seats, _ = venue
    order, _ = _buy(db, perf, seats, (("A", 1),), "tamper")
    view = off.issue_package(db, EAST, perf.id, order_id=order.id)
    off.set_offline(db, EAST, True)
    store = get_store(EAST)
    # 篡改终端本地票包签名：终端只认内置公钥，验签失败
    store._conn.execute(
        "UPDATE package SET signature=? WHERE package_no=?",
        ("00" * 64, view["package_no"]),
    )
    store._conn.commit()
    r = off.terminal_scan(db, EAST, order.tickets[0].ticket_code, perf.id, "东门")
    assert r["allowed"] is False and "签名" in r["reason"]
    assert any(e["kind"] == "bad_signature" for e in store.list_exceptions())


def test_restart_persists_local_records_and_packages(db, venue, terms):
    perf, seats, _ = venue
    order, _ = _buy(db, perf, seats, (("A", 1),), "restart")
    off.issue_package(db, EAST, perf.id, order_id=order.id)
    off.set_offline(db, EAST, True)
    off.terminal_scan(db, EAST, order.tickets[0].ticket_code, perf.id, "东门")

    info = off.restart_terminal(db, EAST)
    assert info["packages"] == 1 and info["local_records"] == 1
    # 重启后重复扫仍命中本地原事实
    r = off.terminal_scan(db, EAST, order.tickets[0].ticket_code, perf.id, "东门")
    assert r["already_checked"] is True


def test_old_generation_package_superseded_and_cannot_release(db, venue, terms):
    perf, seats, _ = venue
    order, _ = _buy(db, perf, seats, (("A", 1), ("A", 2)), "gen")
    g1 = off.issue_package(db, EAST, perf.id, order_id=order.id, ttl_minutes=30)
    # 新一代票包（例如续期）下发，旧代次本地立即退场
    g2 = off.issue_package(db, EAST, perf.id, order_id=order.id, ttl_minutes=120)
    assert g2["generation"] == 2
    off.restart_terminal(db, EAST)
    statuses = {p["package_no"]: p["status"] for p in get_store(EAST).list_packages()}
    assert statuses[g1["package_no"]] == "superseded"
    assert statuses[g2["package_no"]] == "active"
    off.set_offline(db, EAST, True)
    # 旧代次包不再放行；当前有效包仍可放行
    r = off.terminal_scan(db, EAST, order.tickets[0].ticket_code, perf.id, "东门")
    assert r["allowed"] is True and r["generation"] == 2


# ---------------------------------------------------------------- 同步
def test_sync_lands_central_checkin_and_clears_after_ack(db, venue, terms):
    perf, seats, _ = venue
    order, _ = _buy(db, perf, seats, (("A", 1),), "sync1")
    ticket = order.tickets[0]
    off.issue_package(db, EAST, perf.id, order_id=order.id)
    off.set_offline(db, EAST, True)
    off.terminal_scan(db, EAST, ticket.ticket_code, perf.id, "东门")
    assert ticket.checkins == []  # 断网期间中央无检入事实

    off.set_offline(db, EAST, False)
    report = off.sync_terminal(db, EAST)
    assert report["accepted_max_seq"] == 1 and report["cleared_local_records"] == 1
    db.refresh(ticket)
    assert len(ticket.checkins) == 1
    chk = ticket.checkins[0]
    assert chk.terminal_id == EAST and chk.local_seq == 1
    # 回执后本地已确认记录被清理
    assert get_store(EAST).pending_records() == []


def test_sync_sequence_gap_keeps_pending_then_accepts_when_filled(db, venue, terms):
    perf, seats, _ = venue
    order, _ = _buy(db, perf, seats, (("A", 1), ("A", 2)), "gap")
    off.issue_package(db, EAST, perf.id, order_id=order.id)
    off.set_offline(db, EAST, True)
    store = get_store(EAST)
    for t in order.tickets:
        off.terminal_scan(db, EAST, t.ticket_code, perf.id, "东门")
    # 人为制造序号缺口：删掉序号 1 的本地记录
    store._conn.execute("DELETE FROM local_record WHERE seq=1")
    store._conn.commit()

    off.set_offline(db, EAST, False)
    report = off.sync_terminal(db, EAST)
    assert report["accepted_max_seq"] == 0  # 缺序号，seq=2 保持待核
    pending = [r for r in off.list_sync_records(db, EAST) if r["status"] == "pending"]
    assert pending and pending[0]["local_seq"] == 2
    assert len(order.tickets[0].checkins) == 0  # 未产生业务效果

    # 序号 1 补传后，连续序号逐条采信
    store._conn.execute(
        "INSERT INTO local_record(seq,kind,ticket_code,package_no,gate,event_time,"
        "payload_json,synced) VALUES(1,'checkin',?,?,?,?,?,0)",
        (
            order.tickets[0].ticket_code,
            report["results"][0].get("package_no", "") or "",
            "东门",
            store.local_now().isoformat(),
            json.dumps(
                {
                    "ticket_code": order.tickets[0].ticket_code,
                    "performance_id": perf.id,
                    "gate": "东门",
                    "generation": 1,
                    "terminal_code": EAST,
                },
                ensure_ascii=False,
            ),
        ),
    )
    store._conn.commit()
    report2 = off.sync_terminal(db, EAST)
    assert report2["accepted_max_seq"] == 2
    db.refresh(order.tickets[0])
    assert len(order.tickets[0].checkins) == 1


def test_sync_retransmit_counts_once(db, venue, terms):
    perf, seats, _ = venue
    order, _ = _buy(db, perf, seats, (("A", 1),), "dup")
    off.issue_package(db, EAST, perf.id, order_id=order.id)
    off.set_offline(db, EAST, True)
    off.terminal_scan(db, EAST, order.tickets[0].ticket_code, perf.id, "东门")
    off.set_offline(db, EAST, False)
    off.sync_terminal(db, EAST)
    # 模拟终端未收到回执、重传同一序号
    get_store(EAST)._conn.execute(
        "INSERT INTO local_record(seq,kind,ticket_code,gate,event_time,payload_json,synced) "
        "VALUES(1,'checkin',?, '东门', ?, '{}', 0)",
        (order.tickets[0].ticket_code, get_store(EAST).local_now().isoformat()),
    )
    get_store(EAST)._conn.commit()
    report = off.sync_terminal(db, EAST)
    assert report["duplicates"] == 1 and report["accepted_max_seq"] == 1
    db.refresh(order.tickets[0])
    assert len(order.tickets[0].checkins) == 1  # 重传只计一次


# ---------------------------------------------------------------- T1 两条路径
def test_t1_wrong_gate_guided_back_to_origin(db, venue, terms):
    """固定票权门：T1 归东门，观众到西门，联网时西门只引导回东门。"""
    perf, seats, _ = venue
    order, _ = _buy(db, perf, seats, (("A", 1), ("A", 2)), "t1a")
    t1 = order.tickets[0]
    off.issue_package(db, EAST, perf.id, order_id=order.id)

    west = off.terminal_scan(db, WEST, t1.ticket_code, perf.id, "西门")
    assert west["allowed"] is False
    assert west["guidance"] == "return_to_origin_gate"
    assert west["origin_gate"] == "东门"

    # 回到东门：联网可直接放行（中央检票），断网则票包放行
    east_online = off.terminal_scan(db, EAST, t1.ticket_code, perf.id, "东门")
    assert east_online["allowed"] is True


def test_t1_transfer_to_west_after_seal_and_no_dual_rights(db, venue, terms):
    """整组票权移交：东门封存 → 签发端核验 → 西门启用，全程不双发。"""
    perf, seats, _ = venue
    order, _ = _buy(db, perf, seats, (("A", 1), ("A", 2)), "t1b")
    t1, t2 = order.tickets
    east_pkg = off.issue_package(db, EAST, perf.id, order_id=order.id)

    tr = off.request_transfer(db, EAST, WEST, perf.id, "观众到西门")
    assert tr["status"] == "requested"

    # 未封存即要求启用：必须等待，目标包不启用
    with pytest.raises(off.OfflineError):
        off.issue_transfer(db, tr["id"])
    tr = next(x for x in off.list_transfers(db) if x["id"] == tr["id"])
    assert tr["waiting_rounds"] >= 1

    # 东门先离线用掉一张，再封存（剩余 1 张未使用票移交）
    off.set_offline(db, EAST, True)
    used = off.terminal_scan(db, EAST, t1.ticket_code, perf.id, "东门")
    assert used["allowed"] is True
    seal = off.seal_package(db, EAST, east_pkg["package_no"])
    assert seal["central_updated"] is False  # 断网封存仅落本地
    off.set_offline(db, EAST, False)
    off.sync_terminal(db, EAST)  # 检入 + 封存记录上传，中央才收回票权

    tr = next(x for x in off.list_transfers(db) if x["id"] == tr["id"])
    assert tr["status"] == "sealed"
    issued = off.issue_transfer(db, tr["id"])
    assert issued["status"] == "issued" and issued["ticket_count"] == 1

    # 西门离线可放行移交过来的 T2
    off.set_offline(db, WEST, True)
    ok = off.terminal_scan(db, WEST, t2.ticket_code, perf.id, "西门")
    assert ok["allowed"] is True and ok["network"] == "offline"
    # 东门已封存，同票在东门不可离线放行——不存在两份权利
    off.set_offline(db, EAST, True)
    denied = off.terminal_scan(db, EAST, t2.ticket_code, perf.id, "东门")
    assert denied["allowed"] is False


def test_transfer_restart_midway_then_complete(db, venue, terms):
    """移交申请后终端重启，本地状态持久，仍可完成封存与移交。"""
    perf, seats, _ = venue
    order, _ = _buy(db, perf, seats, (("A", 1),), "mid")
    east_pkg = off.issue_package(db, EAST, perf.id, order_id=order.id)
    tr = off.request_transfer(db, EAST, WEST, perf.id)
    info = off.restart_terminal(db, EAST)
    assert info["packages"] == 1
    assert get_store(EAST).list_transfers()[0]["status"] == "requested"

    off.seal_package(db, EAST, east_pkg["package_no"])
    issued = off.issue_transfer(db, tr["id"])
    assert issued["status"] == "issued"
    assert issued["rounds"] >= 2  # 含等待轮次与启用节点


# ---------------------------------------------------------------- 退款守护
def test_refund_blocked_until_offline_rights_reclaimed(db, venue, terms):
    perf, seats, _ = venue
    order, payment_no = _buy(db, perf, seats, (("A", 1), ("A", 2)), "ref1")
    t1, t2 = order.tickets
    off.issue_package(db, EAST, perf.id, order_id=order.id)

    # 退款请求碰到离线票包：进入守护，订单仍 paid、无退款待办、停止新下载
    res = pay.cancel(db, payment_no)
    assert res["refund_guard"]["status"] == "holding"
    db.refresh(order)
    assert order.status == "paid"
    assert pay.list_refunds(db) == []
    with pytest.raises(off.OfflineError):
        off.issue_package(db, EAST, perf.id, order_id=order.id)

    # 断网放行一张（本地记录未同步），退款仍不能办结
    off.set_offline(db, EAST, True)
    off.terminal_scan(db, EAST, t1.ticket_code, perf.id, "东门")
    off.seal_package(
        db, EAST, get_store(EAST).list_packages()[0]["package_no"]
    )
    guards = off.list_guards(db)
    assert guards[0]["status"] == "holding"  # 本地封存尚未同步，票权未回收

    # 恢复同步：检入事实落账、封存收回票权，守护转 ready 并生成退款待办
    off.set_offline(db, EAST, False)
    off.sync_terminal(db, EAST)
    guard = next(g for g in off.list_guards(db) if g["order_id"] == order.id)
    assert guard["status"] == "ready"
    assert "1/2 张已检入" in guard["note"]  # 核入场事实
    refunds = pay.list_refunds(db)
    assert len(refunds) == 1 and refunds[0]["status"] == "pending"

    # 财务结清：入口进度与财务分离，显式办理才停用票/释放座
    done = pay.process_refund(db, refunds[0]["id"])
    assert done["status"] == "done"
    db.refresh(t1)
    assert t1.revoked is True
    db.refresh(order)
    assert order.status == "refunded"
    assert off.list_guards(db)[0]["status"] == "done"


def test_refund_without_offline_package_keeps_original_flow(db, venue, terms):
    perf, seats, _ = venue
    order, payment_no = _buy(db, perf, seats, (("A", 1),), "ref2")
    pay.cancel(db, payment_no)
    db.refresh(order)
    assert order.status == "refunded"  # 无离线票包，即时退款不受影响
    assert off.list_guards(db) == []


def test_process_refund_rejected_while_guard_holding(db, venue, terms):
    perf, seats, _ = venue
    order, payment_no = _buy(db, perf, seats, (("A", 1),), "ref3")
    off.issue_package(db, EAST, perf.id, order_id=order.id)
    pay.cancel(db, payment_no)
    # 守护就绪前不会有退款待办；即便手工建单，办理也必须被拦
    from app.models import RefundTask

    task = RefundTask(
        order_id=order.id,
        payment_id=order.payments[0].id,
        amount_cents=order.amount_cents,
        status="pending",
    )
    db.add(task)
    db.commit()
    with pytest.raises(pay.PaymentError):
        pay.process_refund(db, task.id)


# ---------------------------------------------------------------- HTTP 全链路
def test_http_full_flow(client, venue, terms):
    perf, seats, _ = venue
    ids = [seats[("A", 1)].id, seats[("A", 2)].id]
    hold = client.post(
        "/orders/hold",
        json={"performance_id": perf.id, "seat_ids": ids, "customer_name": "HTTP"},
    ).json()
    pay_no = client.post(
        "/payments/submit", json={"order_id": hold["id"]}
    ).json()["payment_no"]
    client.post(f"/payments/receipts/{pay_no}/succeed", json={})
    ticket = client.get(f"/orders/{hold['id']}").json()["tickets"][0]["ticket_code"]

    pkg = client.post(
        "/offline/packages/issue",
        json={"terminal_code": EAST, "performance_id": perf.id, "order_id": hold["id"]},
    ).json()
    assert pkg["signature_ok"] is True
    client.post("/offline/mode", json={"terminal_code": EAST, "offline": True})
    scan = client.post(
        "/offline/scan",
        json={
            "terminal_code": EAST,
            "ticket_code": ticket,
            "performance_id": perf.id,
        },
    ).json()
    assert scan["allowed"] is True and scan["network"] == "offline"

    client.post("/offline/mode", json={"terminal_code": EAST, "offline": False})
    report = client.post("/offline/sync", json={"terminal_code": EAST}).json()
    assert report["accepted_max_seq"] == 1

    # 断网下重复签发冲突返回 409
    r = client.post(
        "/offline/packages/issue",
        json={"terminal_code": WEST, "performance_id": perf.id, "order_id": hold["id"]},
    )
    assert r.status_code == 409
