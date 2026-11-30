import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { formatTime } from "../format";
import type {
  GateTerminalInfo,
  LocalView,
  OfflinePackage,
  OfflineScanResult,
  Order,
  Performance,
  RefundGuard,
  SyncRecord,
  SyncReport,
  TicketTransfer,
} from "../types";

const PKG_STATUS_LABEL: Record<string, string> = {
  active: "启用中",
  sealed: "已封存",
  superseded: "已被取代",
  revoked: "已回收",
};
const TRANSFER_STATUS_LABEL: Record<string, string> = {
  requested: "待封存",
  sealed: "已封存待启用",
  issued: "目标包已启用",
  rejected: "核验拒绝",
  canceled: "已取消",
};
const GUARD_STATUS_LABEL: Record<string, string> = {
  holding: "等待票权回收",
  ready: "可办理退款",
  done: "已办结",
};

export default function OfflinePage({
  perfId,
  setPerfId,
}: {
  perfId: number;
  setPerfId: (id: number) => void;
}) {
  const [perfs, setPerfs] = useState<Performance[]>([]);
  const [terminals, setTerminals] = useState<GateTerminalInfo[]>([]);
  const [terminal, setTerminal] = useState("GATE-EAST");
  const [local, setLocal] = useState<LocalView | null>(null);
  const [packages, setPackages] = useState<OfflinePackage[]>([]);
  const [orders, setOrders] = useState<Order[]>([]);
  const [transfers, setTransfers] = useState<TicketTransfer[]>([]);
  const [syncRecords, setSyncRecords] = useState<SyncRecord[]>([]);
  const [guards, setGuards] = useState<RefundGuard[]>([]);
  const [scanCode, setScanCode] = useState("");
  const [scanResult, setScanResult] = useState<OfflineScanResult | null>(null);
  const [ttl, setTtl] = useState(30);
  const [targetTerminal, setTargetTerminal] = useState("GATE-WEST");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  const load = useCallback(() => {
    api.offlineTerminals().then(setTerminals).catch(() => {});
    api.localView(terminal).then(setLocal).catch(() => setLocal(null));
    api.offlinePackages(perfId).then(setPackages).catch(() => setPackages([]));
    api.listOrders(perfId).then(setOrders).catch(() => setOrders([]));
    api.listTransfers().then(setTransfers).catch(() => setTransfers([]));
    api.syncRecords().then(setSyncRecords).catch(() => setSyncRecords([]));
    api.refundGuards().then(setGuards).catch(() => setGuards([]));
  }, [terminal, perfId]);

  useEffect(() => {
    api.performances().then(setPerfs);
  }, []);
  useEffect(load, [load]);

  const flash = (ok: string, bad?: string) => {
    setMsg(ok);
    setErr(bad ?? "");
  };
  const fail = (e: any) => {
    setMsg("");
    setErr(e?.message ?? String(e));
  };

  const cur = terminals.find((t) => t.terminal_code === terminal);
  const isOffline = local?.local_offline_flag ?? cur?.offline ?? false;

  const toggleOffline = async () => {
    try {
      await api.setOfflineMode(terminal, !isOffline);
      flash(`终端 ${terminal} 已${!isOffline ? "断开网络（仅本地票包检票）" : "恢复联网"}`);
      load();
    } catch (e: any) {
      fail(e);
    }
  };

  const issueForOrder = async (orderId: number) => {
    try {
      const pkg = await api.issuePackage({
        terminal_code: terminal,
        performance_id: perfId,
        order_id: orderId,
        ttl_minutes: ttl,
      });
      flash(`已签发票包 ${pkg.package_no}（代次 ${pkg.generation}，${pkg.ticket_count} 张票）`);
      load();
    } catch (e: any) {
      fail(e);
    }
  };

  const scan = async () => {
    if (!scanCode.trim()) return;
    try {
      const r = await api.offlineScan({
        terminal_code: terminal,
        ticket_code: scanCode.trim(),
        performance_id: perfId,
      });
      setScanResult(r);
      setScanCode("");
      load();
    } catch (e: any) {
      fail(e);
    }
  };

  const seal = async (packageNo: string) => {
    try {
      const r: any = await api.sealPackage(terminal, packageNo);
      flash(
        `已封存 ${packageNo}，本地序号 ${r.local_seq}，剩余未使用票 ${r.unused_tickets?.length ?? 0} 张` +
          (r.central_updated ? "（中央票权即时收回）" : "（断网封存仅落本地，待同步）")
      );
      load();
    } catch (e: any) {
      fail(e);
    }
  };

  const requestTransfer = async () => {
    try {
      const tr = await api.requestTransfer({
        source_terminal: terminal,
        target_terminal: targetTerminal,
        performance_id: perfId,
        reason: "观众走错门，整组票权移交",
      });
      flash(`已发起移交 ${tr.transfer_no}，等待源终端封存`);
      load();
    } catch (e: any) {
      fail(e);
    }
  };

  const issueTransfer = async (id: number) => {
    try {
      const tr = await api.issueTransfer(id);
      flash(`移交完成：目标票包已启用（轮次 ${tr.rounds}，等待 ${tr.waiting_rounds} 轮）`);
      load();
    } catch (e: any) {
      fail(e);
    }
  };

  const sync = async () => {
    try {
      const r: SyncReport = await api.syncTerminal(terminal);
      flash(
        `同步完成：上传 ${r.transmitted} 条，重传 ${r.duplicates} 条，` +
          `已采信至序号 ${r.accepted_max_seq}，清理本地 ${r.cleared_local_records} 条，` +
          `剩余待传 ${r.remaining_local_records} 条`
      );
      load();
    } catch (e: any) {
      fail(e);
    }
  };

  const restart = async () => {
    try {
      const r: any = await api.restartTerminal(terminal);
      flash(
        `终端已重启：本地票包 ${r.packages} 个、本地记录 ${r.local_records} 条、异常 ${r.exceptions} 条均保留`
      );
      load();
    } catch (e: any) {
      fail(e);
    }
  };

  const advanceLocal = async (minutes: number) => {
    try {
      const r: any = await api.advanceLocalClock(terminal, minutes);
      flash(`终端本地时钟推进到 ${formatTime(r.local_now)}`);
      load();
    } catch (e: any) {
      fail(e);
    }
  };

  const resolveExc = async (id: number) => {
    try {
      await api.resolveException(terminal, id);
      load();
    } catch (e: any) {
      fail(e);
    }
  };

  const otherTerminals = terminals.filter((t) => t.terminal_code !== terminal);
  // 中央票包视图合并当前终端本地状态（已用量、本地过期、下载时间）
  const localByNo = new Map((local?.packages ?? []).map((p) => [p.package_no, p]));
  const displayPackages = packages.map((p) => {
    const lp = localByNo.get(p.package_no);
    return lp
      ? { ...p, used_count: lp.used_count, expired_locally: lp.expired_locally, downloaded_at: lp.downloaded_at }
      : { ...p, expired_locally: undefined };
  });

  return (
    <div>
      {msg && <div className="card success">{msg}</div>}
      {err && <div className="card error">{err}</div>}

      <div className="card">
        <h2>入口终端 · 断网模拟与身份</h2>
        <div className="row">
          <label>场次</label>
          <select value={perfId} onChange={(e) => setPerfId(Number(e.target.value))}>
            {perfs.map((p) => (
              <option key={p.id} value={p.id}>{p.title}</option>
            ))}
          </select>
          <label>终端</label>
          <select value={terminal} onChange={(e) => setTerminal(e.target.value)}>
            {terminals.map((t) => (
              <option key={t.terminal_code} value={t.terminal_code}>
                {t.name}（{t.gate}）
              </option>
            ))}
          </select>
          <button className={"btn " + (isOffline ? "ok" : "ghost")} onClick={toggleOffline}>
            {isOffline ? "当前断网：点击恢复联网" : "当前联网：点击模拟断网"}
          </button>
          <button className="btn ghost" onClick={restart}>模拟重启</button>
          <button className="btn ghost" onClick={() => advanceLocal(31)}>本地时钟 +31 分（过期演练）</button>
          <button className="btn ghost" onClick={load}>刷新</button>
        </div>
        <div className="row" style={{ marginTop: 10 }}>
          <span className="tag">本地时间：{local ? formatTime(local.local_now) : "…"}</span>
          <span className="tag">待同步本地记录：{cur?.pending_local_records ?? 0}</span>
          <span className="tag">最大本地序号：{cur?.max_local_seq ?? 0}</span>
          <span className="tag">
            网络状态：{isOffline ? "断网（无逐票联网往返）" : "联网（中央检票）"}
          </span>
        </div>
        <p className="muted" style={{ marginBottom: 0 }}>
          终端只内置签发端验证公钥；票包到期或签名不符一律不得离线放行，付款截图不能通行。
        </p>
      </div>

      <div className="card">
        <h2>离线扫码检票（先原子写本地已用记录，再显示通过）</h2>
        <div className="row">
          <input
            value={scanCode}
            placeholder="输入/粘贴票码（付款截图码会被拒绝）"
            style={{ flex: 1, minWidth: 280 }}
            onChange={(e) => setScanCode(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && scan()}
          />
          <button className="btn ok" onClick={scan}>扫码</button>
        </div>
        {scanResult && (
          <div className={"scan-result " + (scanResult.allowed ? "allow" : "deny")}>
            <strong>
              {scanResult.allowed
                ? scanResult.already_checked
                  ? "✅ 重复扫码（返回本地原检入事实，不重复计数）"
                  : "✅ 放行"
                : "⛔ 拒绝入场"}
            </strong>
            <div style={{ marginTop: 6 }}>{scanResult.reason}</div>
            <div className="muted" style={{ marginTop: 4 }}>
              网络：{scanResult.network === "offline" ? "断网本地票包" : "联网中央检票"}
              {scanResult.seat && <> · 座位：{scanResult.seat}</>}
              {scanResult.generation != null && <> · 代次：{scanResult.generation}</>}
              {scanResult.local_seq != null && <> · 本地序号：{scanResult.local_seq}</>}
              {scanResult.checked_at && <> · 时间：{formatTime(scanResult.checked_at)}</>}
            </div>
          </div>
        )}
      </div>

      <div className="card">
        <h2>票包状态（固定场次 / 终端 / 有效期 / 可验票集合）</h2>
        <div className="row" style={{ marginBottom: 8 }}>
          <label>新包有效期（分钟）</label>
          <input
            type="number"
            value={ttl}
            style={{ width: 100 }}
            onChange={(e) => setTtl(Number(e.target.value))}
          />
        </div>
        <table>
          <thead>
            <tr>
              <th>票包</th><th>终端</th><th>代次</th><th>状态</th><th>票量(已用)</th>
              <th>有效期至</th><th>验签</th><th>本地是否过期</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            {displayPackages.map((p) => (
              <tr key={p.package_no}>
                <td className="ticket-code">{p.package_no.slice(-8)}</td>
                <td>{p.terminal_code}</td>
                <td>{p.generation}</td>
                <td>{PKG_STATUS_LABEL[p.status] ?? p.status}</td>
                <td>{p.ticket_count}{p.used_count != null ? `(${p.used_count})` : ""}</td>
                <td>{formatTime(p.valid_until)}</td>
                <td>{p.signature_ok ? "✅ 通过" : "⛔ 不符"}</td>
                <td>
                  {p.expired_locally == null
                    ? "—（非本机）"
                    : p.expired_locally
                    ? "已过期"
                    : "未过期"}
                </td>
                <td>
                  {p.status === "active" && p.terminal_code === terminal && (
                    <button className="btn purple" style={{ padding: "4px 8px" }}
                      onClick={() => seal(p.package_no)}>封存</button>
                  )}
                </td>
              </tr>
            ))}
            {displayPackages.length === 0 && (
              <tr><td colSpan={9} className="muted">本场暂无离线票包</td></tr>
            )}
          </tbody>
        </table>
        <h2 style={{ marginTop: 16 }}>按订单签发到当前终端（{terminal}）</h2>
        <table>
          <thead>
            <tr><th>订单</th><th>购票人</th><th>有效票</th><th>状态</th><th>操作</th></tr>
          </thead>
          <tbody>
            {orders
              .filter((o) => o.status === "paid" && o.tickets.some((t) => !t.revoked))
              .map((o) => (
                <tr key={o.id}>
                  <td>{o.order_no}</td>
                  <td>{o.customer_name}</td>
                  <td>{o.tickets.filter((t) => !t.revoked).length}</td>
                  <td>{o.status}</td>
                  <td>
                    <button className="btn ghost" style={{ padding: "4px 8px" }}
                      onClick={() => issueForOrder(o.id)} disabled={isOffline}>
                      签发离线票包
                    </button>
                  </td>
                </tr>
              ))}
          </tbody>
        </table>
      </div>

      <div className="card">
        <h2>整组票权移交（封存 → 核验 → 目标包启用，不双发）</h2>
        <div className="row">
          <label>源终端</label>
          <strong>{terminal}</strong>
          <label>目标终端</label>
          <select value={targetTerminal} onChange={(e) => setTargetTerminal(e.target.value)}>
            {otherTerminals.map((t) => (
              <option key={t.terminal_code} value={t.terminal_code}>
                {t.name}（{t.gate}）
              </option>
            ))}
          </select>
          <button className="btn ok" onClick={requestTransfer}>发起移交（源端需随后封存）</button>
        </div>
        <table style={{ marginTop: 10 }}>
          <thead>
            <tr>
              <th>移交单</th><th>源 → 目标</th><th>票数</th><th>状态</th>
              <th>轮次/等待</th><th>时间线（办理等待与现场引导）</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            {transfers.map((tr) => (
              <tr key={tr.id}>
                <td className="ticket-code">{tr.transfer_no.slice(-8)}</td>
                <td>{tr.source_terminal} → {tr.target_terminal}</td>
                <td>{tr.ticket_count}</td>
                <td>{TRANSFER_STATUS_LABEL[tr.status] ?? tr.status}</td>
                <td>{tr.rounds} 轮 / 等待 {tr.waiting_rounds} 轮</td>
                <td style={{ maxWidth: 380 }}>
                  {tr.events.map((e, i) => (
                    <div key={i} className="muted" style={{ fontSize: 12 }}>
                      {i + 1}. {e.event}：{e.detail}
                      {e.guidance && (
                        <div style={{ color: "#fcd34d" }}>↳ {e.guidance}</div>
                      )}
                    </div>
                  ))}
                </td>
                <td>
                  {tr.status !== "issued" && (
                    <button className="btn purple" style={{ padding: "4px 8px" }}
                      onClick={() => issueTransfer(tr.id)}>
                      {tr.status === "requested" ? "尝试启用（应被拦）" : "核验并启用目标包"}
                    </button>
                  )}
                </td>
              </tr>
            ))}
            {transfers.length === 0 && (
              <tr><td colSpan={7} className="muted">暂无移交单</td></tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="card">
        <h2>同步办理（单调本地序号，重传只计一次，缺序号待核，回执后清本地）</h2>
        <div className="row">
          <button className="btn ok" onClick={sync} disabled={isOffline}>
            恢复联网后上传 {terminal} 本地记录
          </button>
          <span className="muted">断网时不可同步；先恢复联网。</span>
        </div>
        <div className="rec-grid" style={{ marginTop: 12 }}>
          <div>
            <h2 style={{ fontSize: 13 }}>终端本地记录（{local?.local_records.length ?? 0}）</h2>
            <table>
              <thead><tr><th>序号</th><th>类型</th><th>票码</th><th>已上传</th></tr></thead>
              <tbody>
                {local?.local_records.map((r) => (
                  <tr key={r.seq}>
                    <td>{r.seq}</td>
                    <td>{r.kind === "checkin" ? "检入" : "封存"}</td>
                    <td className="ticket-code">{r.ticket_code ?? "—"}</td>
                    <td>{r.synced ? "是" : "否"}</td>
                  </tr>
                ))}
                {(!local || local.local_records.length === 0) && (
                  <tr><td colSpan={4} className="muted">无本地记录</td></tr>
                )}
              </tbody>
            </table>
          </div>
          <div>
            <h2 style={{ fontSize: 13 }}>中央同步记录（{syncRecords.length}）</h2>
            <table>
              <thead><tr><th>终端</th><th>序号</th><th>类型</th><th>状态/说明</th></tr></thead>
              <tbody>
                {syncRecords.map((r) => (
                  <tr key={r.id}>
                    <td>{r.terminal_code}</td>
                    <td>{r.local_seq}</td>
                    <td>{r.record_type}</td>
                    <td>{r.status}：{r.note}</td>
                  </tr>
                ))}
                {syncRecords.length === 0 && (
                  <tr><td colSpan={4} className="muted">暂无同步记录</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div className="card">
        <h2>异常队列（过期 / 签名不符 / 非票包票码 / 重复扫）</h2>
        <table>
          <thead>
            <tr><th>#</th><th>类型</th><th>票码</th><th>原因</th><th>时间</th><th>操作</th></tr>
          </thead>
          <tbody>
            {local?.exceptions.map((e) => (
              <tr key={e.id}>
                <td>{e.id}</td>
                <td>{e.kind}</td>
                <td className="ticket-code">{e.ticket_code ?? "—"}</td>
                <td>{e.reason}</td>
                <td>{formatTime(e.event_time)}</td>
                <td>
                  <button className="btn ghost" style={{ padding: "4px 8px" }}
                    onClick={() => resolveExc(e.id)}>标记处理</button>
                </td>
              </tr>
            ))}
            {(!local || local.exceptions.length === 0) && (
              <tr><td colSpan={6} className="muted">暂无异常</td></tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="card">
        <h2>退款守护（入口进度与财务结清分离）</h2>
        <table>
          <thead>
            <tr><th>#</th><th>订单</th><th>涉及终端</th><th>状态</th><th>说明</th></tr>
          </thead>
          <tbody>
            {guards.map((g) => (
              <tr key={g.id}>
                <td>{g.id}</td>
                <td>#{g.order_id}</td>
                <td>{g.terminals}</td>
                <td>{GUARD_STATUS_LABEL[g.status] ?? g.status}</td>
                <td>{g.note}</td>
              </tr>
            ))}
            {guards.length === 0 && (
              <tr><td colSpan={5} className="muted">暂无退款守护（无离线票包的退款走售票台即时流程）</td></tr>
            )}
          </tbody>
        </table>
        <p className="muted" style={{ marginBottom: 0 }}>
          已发离线票包的订单申请退款时，先停止新下载并等待票权终端回收确认，再核入场事实；
          财务退款在售票台显式办理，不与入口检入进度混为一项。
        </p>
      </div>
    </div>
  );
}
