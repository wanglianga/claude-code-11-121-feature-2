import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { formatCents } from "../format";
import type {
  Order,
  Performance,
  RecommendResult,
  Seat,
  Zone,
} from "../types";
import SeatMap from "../components/SeatMap";

interface Props {
  perfId: number;
  setPerfId: (id: number) => void;
  onClockTick: () => void;
}

export default function BookingPage({ perfId, setPerfId, onClockTick }: Props) {
  const [perfs, setPerfs] = useState<Performance[]>([]);
  const [zones, setZones] = useState<Zone[]>([]);
  const [partySize, setPartySize] = useState(2);
  const [zoneCode, setZoneCode] = useState<string>("");
  const [rec, setRec] = useState<RecommendResult | null>(null);
  const [selected, setSelected] = useState<number[]>([]);
  const [customer, setCustomer] = useState("观众甲");
  const [mapKey, setMapKey] = useState(0);
  const [error, setError] = useState("");
  const [heldOrder, setHeldOrder] = useState<Order | null>(null);

  useEffect(() => {
    api.performances().then(setPerfs);
    api.zones().then(setZones);
  }, []);

  const loadRec = useCallback(() => {
    api
      .recommend(perfId, partySize, zoneCode || null)
      .then(setRec)
      .catch((e) => setError(e.message));
  }, [perfId, partySize, zoneCode]);

  useEffect(() => {
    setSelected([]);
    setHeldOrder(null);
    loadRec();
  }, [loadRec, perfId]);

  const toggle = (seat: Seat) => {
    setError("");
    setSelected((prev) =>
      prev.includes(seat.id)
        ? prev.filter((id) => id !== seat.id)
        : [...prev, seat.id]
    );
  };

  const applyRec = (seatIds: number[]) => {
    setSelected(seatIds);
    setError("");
  };

  const doHold = async () => {
    setError("");
    if (selected.length === 0) {
      setError("请先在座位图点选座位，或点击推荐结果");
      return;
    }
    try {
      const order = await api.hold(perfId, selected, customer || "观众");
      setHeldOrder(order);
      setSelected([]);
      setMapKey((k) => k + 1);
      loadRec();
      onClockTick();
    } catch (e: any) {
      setError(e.message);
      setMapKey((k) => k + 1);
      loadRec();
    }
  };

  const recCard = (r: RecommendResult["front_first"][number]) => (
    <div key={r.seat_ids.join("-")} className="rec-item" onClick={() => applyRec(r.seat_ids)}>
      <strong>{r.row} 排 {r.cols.join("、")} 座</strong>
      <div className="metric">
        距舞台排距 <b>{r.row_rank}</b>（0 为最前） · 中心偏离 <b>{r.center_deviation}</b>
      </div>
      <div className="metric">
        {r.zone_code} 区 · {formatCents(r.price_cents)}/座 · 合计{" "}
        {formatCents(r.total_cents)}
      </div>
    </div>
  );

  return (
    <div>
      <div className="card">
        <h2>选择场次与购票条件</h2>
        <div className="row">
          <label>场次</label>
          <select value={perfId} onChange={(e) => setPerfId(Number(e.target.value))}>
            {perfs.map((p) => (
              <option key={p.id} value={p.id}>
                {p.title}
              </option>
            ))}
          </select>
          <label>人数</label>
          <input
            type="number"
            min={1}
            max={8}
            value={partySize}
            style={{ width: 70 }}
            onChange={(e) => setPartySize(Math.max(1, Number(e.target.value)))}
          />
          <label>价区</label>
          <select value={zoneCode} onChange={(e) => setZoneCode(e.target.value)}>
            <option value="">全部价区</option>
            {zones.map((z) => (
              <option key={z.id} value={z.code}>
                {z.name}（{formatCents(z.price_cents)}）
              </option>
            ))}
          </select>
          <button className="btn" onClick={loadRec}>
            申请推荐
          </button>
        </div>
        <p className="muted" style={{ marginBottom: 0 }}>
          两种排序只是建议，不是必选参数：靠前优先以排距为主、居中优先以中心偏离为主，
          另一指标作次序裁决，仍同分则按座位身份排序。同价区段不足人数时整体不推荐。
        </p>
      </div>

      <div className="card">
        <h2>相邻座位推荐（显示排距与中心偏离，便于决定）</h2>
        <div className="rec-grid">
          <div>
            <h3 style={{ fontSize: 13, color: "var(--accent)" }}>① 靠前优先</h3>
            {(rec?.front_first ?? []).slice(0, 5).map(recCard)}
            {(rec?.front_first.length ?? 0) === 0 && <p className="muted">无满足条件的连座</p>}
          </div>
          <div>
            <h3 style={{ fontSize: 13, color: "var(--accent-2)" }}>② 居中优先</h3>
            {(rec?.center_first ?? []).slice(0, 5).map(recCard)}
            {(rec?.center_first.length ?? 0) === 0 && <p className="muted">无满足条件的连座</p>}
          </div>
        </div>
      </div>

      <div className="card">
        <h2>可点击座图（绿色可选，点选后确认留座）</h2>
        <SeatMap
          perfId={perfId}
          zones={zones}
          selected={selected}
          onToggle={toggle}
          refreshKey={mapKey}
        />
        <div className="row" style={{ marginTop: 14 }}>
          <label>购票人</label>
          <input value={customer} onChange={(e) => setCustomer(e.target.value)} />
          <span className="tag">已选 {selected.length} 座</span>
          <button className="btn ok" onClick={doHold}>
            确认留座（一次占住全部）
          </button>
          <button className="btn ghost" onClick={() => setSelected([])}>
            清空选择
          </button>
        </div>
        {error && <p className="error" style={{ marginTop: 12 }}>{error}</p>}
        {heldOrder && (
          <div className="success" style={{ marginTop: 12 }}>
            留座成功：订单号 <b>{heldOrder.order_no}</b>，合计{" "}
            {formatCents(heldOrder.amount_cents)}，状态「已留座」。
            请到「观众订单」页支付或取消；留座 5 分钟内未进入支付将自动释放。
          </div>
        )}
      </div>
    </div>
  );
}
