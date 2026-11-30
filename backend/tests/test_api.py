"""HTTP 层端到端：座图占用 -> 订单 -> 支付凭据 -> 票 -> 检票到场全链路。"""
def _ids(seats, *rc):
    return [seats[(r, c)].id for r, c in rc]


def test_full_flow_over_http(client, venue):
    perf, seats, _ = venue

    # 推荐
    rec = client.get(
        f"/performances/{perf.id}/recommend",
        params={"party_size": 2, "zone_code": "VIP"},
    ).json()
    assert rec["front_first"], "应至少有一个推荐"
    target = rec["front_first"][0]["seat_ids"]

    # 留座
    hold = client.post(
        "/orders/hold",
        json={"performance_id": perf.id, "seat_ids": target, "customer_name": "网络观众"},
    ).json()
    assert hold["status"] == "created"
    order_id = hold["id"]
    assert hold["amount_cents"] == 8800 * 2

    # 座图上对应座位应显示 held
    sm = client.get(f"/performances/{perf.id}/seatmap").json()["seats"]
    by_id = {s["id"]: s["status"] for s in sm}
    assert all(by_id[s] == "held" for s in target)

    # 跨过道申请必被拒
    cross = client.post(
        "/orders/hold",
        json={
            "performance_id": perf.id,
            "seat_ids": _ids(seats, ("A", 2), ("A", 3)),
            "customer_name": "跨道",
        },
    )
    assert cross.status_code == 409

    # 支付受理（带幂等键），重复提交返回同一凭据
    r1 = client.post(
        "/payments/submit",
        json={"order_id": order_id, "idempotency_key": "http-key-1"},
    ).json()
    r2 = client.post(
        "/payments/submit",
        json={"order_id": order_id, "idempotency_key": "http-key-1"},
    ).json()
    assert r1["payment_no"] == r2["payment_no"]

    # 支付成功 -> 出票
    ok = client.post(f"/payments/receipts/{r1['payment_no']}/succeed").json()
    assert ok["status"] == "succeeded"
    order = client.get(f"/orders/{order_id}").json()
    assert order["status"] == "paid"
    assert len(order["tickets"]) == 2

    # 第一张票首次检入、重复扫码
    code = order["tickets"][0]["ticket_code"]
    first = client.post(
        "/checkin/scan",
        json={"ticket_code": code, "performance_id": perf.id, "gate": "A"},
    ).json()
    assert first["allowed"] is True and first["already_checked"] is False
    dup = client.post(
        "/checkin/scan",
        json={"ticket_code": code, "performance_id": perf.id, "gate": "B"},
    ).json()
    assert dup["already_checked"] is True and dup["gate"] == "A"

    # 部分到场：只检了 1/2
    att = client.get(f"/checkin/attendance/{perf.id}").json()
    row = next(o for o in att["orders"] if o["order_id"] == order_id)
    assert row["arrival_status"] == "partial"
    assert att["total_checked"] == 1 and att["total_valid_tickets"] == 2


def test_clock_advance_expires_hold(client, venue):
    perf, seats, _ = venue
    hold = client.post(
        "/orders/hold",
        json={
            "performance_id": perf.id,
            "seat_ids": _ids(seats, ("A", 1), ("A", 2)),
            "customer_name": "计时",
        },
    ).json()
    client.post("/clock/advance", json={"minutes": 6})
    sm = client.get(f"/performances/{perf.id}/seatmap").json()["seats"]
    by_id = {s["id"]: s["status"] for s in sm}
    assert all(by_id[s] == "available" for s in _ids(seats, ("A", 1), ("A", 2)))
    order = client.get(f"/orders/{hold['id']}").json()
    assert order["status"] == "expired"
