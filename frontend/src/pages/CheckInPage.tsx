import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { ARRIVAL_LABEL, formatTime } from "../format";
import type {
  Attendance,
  CheckInResult,
  Order,
  Performance,
} from "../types";

interface Props {
  perfId: number;
  setPerfId: (id: number) => void;
}

export default function CheckInPage({ perfId, setPerfId }: Props) {
  const [perfs, setPerfs] = useState<Performance[]>([]);
  const [code, setCode] = useState("");
  const [gate, setGate] = useState("A");
  const [result, setResult] = useState<CheckInResult | null>(null);
  const [att, setAtt] = useState<Attendance | null>(null);
  const [orders, setOrders] = useState<Order[]>([]);

  const loadAttendance = useCallback(() => {
    api.attendance(perfId).then(setAtt).catch(() => setAtt(null));
    api.listOrders(perfId).then(setOrders).catch(() => setOrders([]));
  }, [perfId]);

  useEffect(() => {
    api.performances().then(setPerfs);
  }, []);
  useEffect(loadAttendance, [loadAttendance]);

  const scan = async () => {
    if (!code.trim()) return;
    try {
      const r = await api.scan(code.trim(), perfId, gate);
      setResult(r);
      setCode("");
      loadAttendance();
    } catch (e: any) {
      setResult({ allowed: false, already_checked: false, reason: e.message });
    }
  };

  // 占用追溯：从座位 -> 订单 -> 票 -> 真实检入
  const trace = orders
    .filter((o) => o.items.some((i) => i.active))
    .flatMap((o) =>
      o.items.map((it) => {
        const ticket = o.tickets.find((t) => t.seat_id === it.seat_id);
        return { o, it, ticket };
      })
    )
    .sort((a, b) =>
      (a.it.row ?? "").localeCompare(b.it.row ?? "") ||
      (a.it.col ?? 0) - (b.it.col ?? 0)
    );

  return (
    <div>
      <div className="card">
        <h2>检票口 · 仅放行本场有效票</h2>
        <div className="row">
          <label>本场次</label>
          <select value={perfId} onChange={(e) => setPerfId(Number(e.target.value))}>
            {perfs.map((p) => (
              <option key={p.id} value={p.id}>{p.title}</option>
            ))}
          </select>
          <label>闸口</label>
          <select value={gate} onChange={(e) => setGate(e.target.value)}>
            {["A", "B", "C"].map((g) => (
              <option key={g} value={g}>{g} 闸口</option>
            ))}
          </select>
          <input
            value={code}
            placeholder="输入/粘贴票码后扫码"
            style={{ flex: 1, minWidth: 240 }}
            onChange={(e) => setCode(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && scan()}
          />
          <button className="btn ok" onClick={scan}>扫码检入</button>
          <button className="btn ghost" onClick={loadAttendance}>刷新</button>
        </div>

        {result && (
          <div className={"scan-result " + (result.allowed ? "allow" : "deny")}>
            <strong>
              {result.allowed
                ? result.already_checked
                  ? "✅ 重复扫码（返回原检入事实，不重复计数）"
                  : "✅ 放行"
                : "⛔ 拒绝入场"}
            </strong>
            <div style={{ marginTop: 6 }}>{result.reason}</div>
            {result.seat && (
              <div className="muted" style={{ marginTop: 4 }}>
                场次：{result.performance_title} · 座位：{result.seat}
                {result.checked_at && <> · 首次检入：{formatTime(result.checked_at)} · 闸口 {result.gate}</>}
              </div>
            )}
          </div>
        )}
      </div>

      <div className="card">
        <h2>
          到场状态（按订单聚合，部分人入场不算全部到齐）
          {att && (
            <span className="tag" style={{ marginLeft: 8 }}>
              已检 {att.total_checked} / 有效票 {att.total_valid_tickets}
            </span>
          )}
        </h2>
        <table>
          <thead>
            <tr><th>订单</th><th>购票人</th><th>有效票</th><th>已检</th><th>到场状态</th></tr>
          </thead>
          <tbody>
            {att?.orders.map((o) => (
              <tr key={o.order_id}>
                <td>{o.order_no}</td>
                <td>{o.customer_name}</td>
                <td>{o.valid_ticket_count}</td>
                <td>{o.checked_count}</td>
                <td>
                  <span
                    className="pill"
                    style={{
                      background:
                        o.arrival_status === "all_arrived"
                          ? "#14532d"
                          : o.arrival_status === "partial"
                          ? "#78350f"
                          : "#374151",
                    }}
                  >
                    {ARRIVAL_LABEL[o.arrival_status] ?? o.arrival_status}
                  </span>
                </td>
              </tr>
            ))}
            {(!att || att.orders.length === 0) && (
              <tr><td colSpan={5} className="muted">本场暂无已支付订单</td></tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="card">
        <h2>占用追溯：座图占用 → 订单 → 票 → 真实检入</h2>
        <table>
          <thead>
            <tr><th>座位</th><th>订单</th><th>票码</th><th>票状态</th><th>检入事实</th></tr>
          </thead>
          <tbody>
            {trace.map(({ o, it, ticket }, idx) => (
              <tr key={idx}>
                <td>{it.row} 排 {it.col} 座</td>
                <td>{o.order_no}（{o.customer_name}）</td>
                <td>{ticket ? <span className="ticket-code">{ticket.ticket_code}</span> : "未出票"}</td>
                <td>{!ticket ? "—" : ticket.revoked ? "已退款停用" : "有效"}</td>
                <td>
                  {ticket?.checked_in
                    ? `✅ ${formatTime(ticket.checked_at)}`
                    : ticket?.revoked
                    ? "—（停用）"
                    : "未检入"}
                </td>
              </tr>
            ))}
            {trace.length === 0 && (
              <tr><td colSpan={5} className="muted">本场暂无有效占用</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
