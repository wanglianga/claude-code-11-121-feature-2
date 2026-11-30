import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { formatTime } from "./format";
import BookingPage from "./pages/BookingPage";
import OrdersPage from "./pages/OrdersPage";
import BoxOfficePage from "./pages/BoxOfficePage";
import CheckInPage from "./pages/CheckInPage";
import OfflinePage from "./pages/OfflinePage";

type Tab = "booking" | "orders" | "boxoffice" | "checkin" | "offline";

const TABS: { key: Tab; label: string }[] = [
  { key: "booking", label: "观众购票·座图" },
  { key: "orders", label: "观众订单" },
  { key: "boxoffice", label: "售票台" },
  { key: "checkin", label: "检票" },
  { key: "offline", label: "离线检票台" },
];

export default function App() {
  const [tab, setTab] = useState<Tab>("booking");
  const [clock, setClock] = useState<{ now: string; frozen: boolean } | null>(null);
  const [perfId, setPerfId] = useState<number>(1);

  const refreshClock = useCallback(() => {
    api.clock().then(setClock).catch(() => {});
  }, []);

  useEffect(() => {
    refreshClock();
    const t = setInterval(refreshClock, 5000);
    return () => clearInterval(t);
  }, [refreshClock]);

  const advance = async (minutes: number) => {
    await api.advanceClock(minutes);
    refreshClock();
  };
  const reset = async () => {
    await api.resetClock();
    refreshClock();
  };

  return (
    <div className="app">
      <div className="topbar">
        <h1>🎭 小剧场票务</h1>
        {TABS.map((t) => (
          <button
            key={t.key}
            className={"nav-btn" + (tab === t.key ? " active" : "")}
            onClick={() => setTab(t.key)}
          >
            {t.label}
          </button>
        ))}
        <span className="clock-pill">
          模拟时钟：{clock ? formatTime(clock.now) : "…"}
          {clock?.frozen ? "（已冻结）" : "（真实时间）"}
        </span>
      </div>

      <div className="card">
        <div className="row">
          <label>可推进支付时钟：</label>
          <button className="btn ghost" onClick={() => advance(1)}>+1 分</button>
          <button className="btn ghost" onClick={() => advance(5)}>+5 分（过留座期）</button>
          <button className="btn ghost" onClick={() => advance(30)}>+30 分</button>
          <button className="btn ghost" onClick={reset}>重置为真实时间</button>
          <span className="muted">
            留座 5 分钟到期；进入支付中后不会因时钟到期被转卖。
          </span>
        </div>
      </div>

      {tab === "booking" && (
        <BookingPage perfId={perfId} setPerfId={setPerfId} onClockTick={refreshClock} />
      )}
      {tab === "orders" && <OrdersPage perfId={perfId} setPerfId={setPerfId} />}
      {tab === "boxoffice" && <BoxOfficePage perfId={perfId} setPerfId={setPerfId} onClockTick={refreshClock} />}
      {tab === "checkin" && <CheckInPage perfId={perfId} setPerfId={setPerfId} />}
      {tab === "offline" && <OfflinePage perfId={perfId} setPerfId={setPerfId} />}
    </div>
  );
}
