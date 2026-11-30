import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { formatCents, formatTime, STATUS_LABEL } from "../format";
import type { Order, Performance } from "../types";

interface Props {
  perfId: number;
  setPerfId: (id: number) => void;
}

function useCountdown() {
  const [, tick] = useState(0);
  useEffect(() => {
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, []);
}

function remain(expire: string | null): string {
  if (!expire) return "";
  const ms = new Date(expire).getTime() - Date.now();
  if (ms <= 0) return "已到期（刷新后释放）";
  const s = Math.floor(ms / 1000);
  return `剩余 ${Math.floor(s / 60)} 分 ${s % 60} 秒`;
}

export default function OrdersPage({ perfId, setPerfId }: Props) {
  const [perfs, setPerfs] = useState<Performance[]>([]);
  const [orders, setOrders] = useState<Order[]>([]);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  useCountdown();

  const load = useCallback(() => {
    api.listOrders(perfId).then(setOrders).catch(() => setOrders([]));
  }, [perfId]);

  useEffect(() => {
    api.performances().then(setPerfs);
  }, []);
  useEffect(load, [load]);

  const pay = async (o: Order) => {
    setErr("");
    setMsg("");
    // 观众端固定一个幂等键，模拟「响应丢失后重发」也只产生一笔受理
    const idem = `web-order-${o.id}`;
    try {
      const receipt = await api.submitPayment(o.id, idem);
      setMsg(
        `支付已受理，凭据 ${receipt.payment_no}（状态：已受理/支付中）。` +
          `座位已受保护，不会因留座到期被转卖。请到售票台推进支付结果，或用下方按钮模拟。`
      );
      load();
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const cancel = async (o: Order) => {
    setErr("");
    try {
      await api.cancelOrder(o.id);
      setMsg(`订单 ${o.order_no} 已取消，座位释放。`);
      load();
    } catch (e: any) {
      setErr(e.message);
    }
  };

  return (
    <div>
      <div className="card">
        <div className="row">
          <label>场次</label>
          <select value={perfId} onChange={(e) => setPerfId(Number(e.target.value))}>
            {perfs.map((p) => (
              <option key={p.id} value={p.id}>{p.title}</option>
            ))}
          </select>
          <button className="btn ghost" onClick={load}>刷新</button>
        </div>
      </div>

      {msg && <div className="card success">{msg}</div>}
      {err && <div className="card error">{err}</div>}

      {orders.length === 0 && <div className="card muted">本场暂无订单。</div>}

      {orders.map((o) => (
        <div className="card" key={o.id}>
          <div className="row" style={{ justifyContent: "space-between" }}>
            <div>
              <strong>订单 {o.order_no}</strong>{" "}
              <span className={"pill " + o.status}>{STATUS_LABEL[o.status] ?? o.status}</span>
              <span className="tag" style={{ marginLeft: 8 }}>{o.customer_name}</span>
            </div>
            <strong>{formatCents(o.amount_cents)}</strong>
          </div>

          <table style={{ marginTop: 8 }}>
            <thead>
              <tr><th>座位</th><th>价区</th><th>单价</th><th>占用</th></tr>
            </thead>
            <tbody>
              {o.items.map((it) => (
                <tr key={it.seat_id}>
                  <td>{it.row} 排 {it.col} 座</td>
                  <td>{it.zone_code}</td>
                  <td>{formatCents(it.unit_price_cents)}</td>
                  <td>{it.active ? "有效占用" : "已释放"}</td>
                </tr>
              ))}
            </tbody>
          </table>

          <div className="muted" style={{ margin: "8px 0" }}>
            下单 {formatTime(o.created_at)}
            {o.status === "created" && (
              <> · <span className="countdown">{remain(o.hold_expires_at)}</span></>
            )}
            {o.paid_at && <> · 支付 {formatTime(o.paid_at)}</>}
          </div>

          <div className="row">
            {(o.status === "created" || o.status === "paying") && (
              <button className="btn ok" onClick={() => pay(o)}>
                {o.status === "paying" ? "查询/继续支付（幂等）" : "发起支付（模拟器）"}
              </button>
            )}
            {(o.status === "created" || o.status === "paying") && (
              <button className="btn danger" onClick={() => cancel(o)}>取消留座</button>
            )}
          </div>

          {o.tickets.length > 0 && (
            <div style={{ marginTop: 10 }}>
              <strong>票（按座位独立生成，检票页扫码使用）：</strong>
              <table>
                <thead>
                  <tr><th>票码</th><th>座位</th><th>状态</th><th>检入</th></tr>
                </thead>
                <tbody>
                  {o.tickets.map((t) => {
                    const it = o.items.find((i) => i.seat_id === t.seat_id);
                    return (
                      <tr key={t.id}>
                        <td className="ticket-code">{t.ticket_code}</td>
                        <td>{it?.row} 排 {it?.col} 座</td>
                        <td>{t.revoked ? "已退款停用" : "有效"}</td>
                        <td>{t.checked_in ? `已检入 ${formatTime(t.checked_at)}` : "未检入"}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          {o.refund_tasks.length > 0 && (
            <div className="muted" style={{ marginTop: 8 }}>
              退款待办：{o.refund_tasks.map((r) => `#${r.id} ${formatCents(r.amount_cents)}（${r.status === "done" ? "已退款" : "待处理"}）`).join("；")}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}
