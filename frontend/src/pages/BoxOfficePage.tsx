import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import {
  formatCents,
  formatTime,
  PAY_STATUS_LABEL,
  STATUS_LABEL,
} from "../format";
import type { Order, PaymentReceipt, Performance } from "../types";

interface Props {
  perfId: number;
  setPerfId: (id: number) => void;
  onClockTick: () => void;
}

export default function BoxOfficePage({ perfId, setPerfId, onClockTick }: Props) {
  const [perfs, setPerfs] = useState<Performance[]>([]);
  const [orders, setOrders] = useState<Order[]>([]);
  const [receipts, setReceipts] = useState<PaymentReceipt[]>([]);
  const [refunds, setRefunds] = useState<any[]>([]);
  const [idemKey, setIdemKey] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  const load = useCallback(() => {
    api.listOrders(perfId).then(setOrders).catch(() => setOrders([]));
    api.listReceipts().then(setReceipts).catch(() => setReceipts([]));
    api.listRefunds().then(setRefunds).catch(() => setRefunds([]));
  }, [perfId]);

  useEffect(() => {
    api.performances().then(setPerfs);
  }, []);
  useEffect(load, [load]);

  const act = async (no: string, action: string, note?: string) => {
    setErr("");
    setMsg("");
    try {
      const r = await api.receiptAction(no, action, note);
      setMsg(`凭据 ${no} → ${PAY_STATUS_LABEL[r.status] ?? r.status}`);
      load();
      onClockTick();
    } catch (e: any) {
      setErr(e.message);
      load();
    }
  };

  const queryIdem = async () => {
    setErr("");
    setMsg("");
    if (!idemKey.trim()) {
      setErr("请输入幂等键");
      return;
    }
    try {
      const r = await api.findByIdempotency(idemKey.trim());
      setMsg(
        `查到原请求：凭据 ${r.payment_no}，状态 ${PAY_STATUS_LABEL[r.status] ?? r.status}，金额 ${formatCents(r.amount_cents)}`
      );
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const doRefund = async (id: number) => {
    await api.processRefund(id);
    setMsg(`退款待办 #${id} 已处理完成`);
    load();
  };

  const settleStats = () => {
    const counts: Record<string, number> = {};
    orders.forEach((o) => (counts[o.status] = (counts[o.status] ?? 0) + 1));
    return counts;
  };
  const stats = settleStats();

  return (
    <div>
      <div className="card">
        <h2>售票台 · 结算状态总览</h2>
        <div className="row">
          <label>场次</label>
          <select value={perfId} onChange={(e) => setPerfId(Number(e.target.value))}>
            {perfs.map((p) => (
              <option key={p.id} value={p.id}>{p.title}</option>
            ))}
          </select>
          <button className="btn ghost" onClick={load}>刷新</button>
          <span className="muted">
            {Object.entries(stats).map(([k, v]) => (
              <span key={k} className="tag" style={{ marginRight: 6 }}>
                {STATUS_LABEL[k] ?? k} {v}
              </span>
            ))}
          </span>
        </div>
      </div>

      <div className="card">
        <h2>支付模拟器控制台（不接真实票款）</h2>
        <div className="row">
          <label>按幂等键查询原请求（通知丢失场景）</label>
          <input
            value={idemKey}
            placeholder="如 web-order-3"
            onChange={(e) => setIdemKey(e.target.value)}
          />
          <button className="btn ghost" onClick={queryIdem}>查询原请求</button>
        </div>
        <p className="muted" style={{ marginBottom: 0 }}>
          受理后订单进入「支付中」，座位受保护；只有明确失败或确认撤销才释放。
          成功与取消交错时，以支付端最终事实为准，晚到成功不回写为从未售出，而是生成退款待办。
        </p>
      </div>

      {msg && <div className="card success">{msg}</div>}
      {err && <div className="card error">{err}</div>}

      <div className="card">
        <h2>支付凭据（受理凭据可查询）</h2>
        <table>
          <thead>
            <tr>
              <th>凭据号</th><th>订单</th><th>金额</th><th>状态</th>
              <th>幂等键</th><th>处理时间</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            {receipts.map((r) => (
              <tr key={r.id}>
                <td className="ticket-code">{r.payment_no}</td>
                <td>#{r.order_id}</td>
                <td>{formatCents(r.amount_cents)}</td>
                <td>{PAY_STATUS_LABEL[r.status] ?? r.status}</td>
                <td>{r.idempotency_key ?? "—"}</td>
                <td>{formatTime(r.processed_at)}</td>
                <td>
                  <div className="row" style={{ gap: 4 }}>
                    {["accepted", "processing"].includes(r.status) && (
                      <>
                        <button className="btn purple" style={{ padding: "4px 8px" }}
                          onClick={() => act(r.payment_no, "processing")}>支付中</button>
                        <button className="btn ok" style={{ padding: "4px 8px" }}
                          onClick={() => act(r.payment_no, "succeed", "模拟支付成功")}>成功</button>
                        <button className="btn danger" style={{ padding: "4px 8px" }}
                          onClick={() => act(r.payment_no, "fail", "模拟明确失败")}>失败</button>
                        <button className="btn ghost" style={{ padding: "4px 8px" }}
                          onClick={() => act(r.payment_no, "cancel", "模拟确认撤销")}>撤销</button>
                      </>
                    )}
                    {r.status === "succeeded" && (
                      <button className="btn ghost" style={{ padding: "4px 8px" }}
                        onClick={() => act(r.payment_no, "cancel", "支付后撤销→退款")}>撤销并退款</button>
                    )}
                  </div>
                </td>
              </tr>
            ))}
            {receipts.length === 0 && (
              <tr><td colSpan={7} className="muted">暂无支付凭据</td></tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="card">
        <h2>退款待办（成功/取消交错的最终事实处理）</h2>
        <table>
          <thead>
            <tr><th>#</th><th>订单</th><th>金额</th><th>原因</th><th>状态</th><th>操作</th></tr>
          </thead>
          <tbody>
            {refunds.map((rf) => (
              <tr key={rf.id}>
                <td>{rf.id}</td>
                <td>#{rf.order_id}</td>
                <td>{formatCents(rf.amount_cents)}</td>
                <td>{rf.reason}</td>
                <td>{rf.status === "done" ? "已退款" : "待处理"}</td>
                <td>
                  {rf.status !== "done" && (
                    <button className="btn ok" style={{ padding: "4px 8px" }}
                      onClick={() => doRefund(rf.id)}>办理退款</button>
                  )}
                </td>
              </tr>
            ))}
            {refunds.length === 0 && (
              <tr><td colSpan={6} className="muted">暂无退款待办</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
