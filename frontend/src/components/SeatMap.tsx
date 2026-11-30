import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import type { Seat, Zone } from "../types";

interface Props {
  perfId: number;
  zones: Zone[];
  selected: number[];
  onToggle: (seat: Seat) => void;
  refreshKey?: number;
  highlightIds?: number[];
}

export default function SeatMap({
  perfId,
  zones,
  selected,
  onToggle,
  refreshKey,
  highlightIds,
}: Props) {
  const [seats, setSeats] = useState<Seat[]>([]);

  const load = useCallback(() => {
    api.seatMap(perfId).then((d) => setSeats(d.seats)).catch(() => setSeats([]));
  }, [perfId]);

  useEffect(() => {
    load();
  }, [load, refreshKey]);

  const zoneColor = (code: string | null) =>
    zones.find((z) => z.code === code)?.color ?? "#888";

  const rows = Array.from(new Set(seats.map((s) => s.row)));
  const highlight = new Set(highlightIds ?? []);

  return (
    <div>
      <div className="stage">舞 台</div>
      {rows.map((row) => (
        <div className="seat-row" key={row}>
          <span className="row-label">{row}</span>
          {seats
            .filter((s) => s.row === row)
            .sort((a, b) => a.col - b.col)
            .map((s) => {
              const isSelected = selected.includes(s.id);
              const isHi = highlight.has(s.id);
              const cls = [
                "seat",
                s.status,
                s.aisle_before ? "aisle" : "",
                isSelected || isHi ? "selected" : "",
              ]
                .filter(Boolean)
                .join(" ");
              return (
                <div
                  key={s.id}
                  className={cls}
                  title={
                    `${row}排${s.col}座 · ${s.zone_name ?? ""} · ` +
                    `¥${((s.price_cents ?? 0) / 100).toFixed(2)} · ${s.status}`
                  }
                  onClick={() => s.status === "available" && onToggle(s)}
                >
                  {s.blocked ? "禁" : s.col}
                  {!s.blocked && s.zone_code && (
                    <span
                      className="zone-dot"
                      style={{ background: zoneColor(s.zone_code) }}
                    />
                  )}
                </div>
              );
            })}
        </div>
      ))}
      <div className="legend">
        <span><i className="swatch" style={{ background: "#166534" }} />可选</span>
        <span><i className="swatch" style={{ background: "#f59e0b" }} />留座中</span>
        <span><i className="swatch" style={{ background: "#a855f7" }} />支付中</span>
        <span><i className="swatch" style={{ background: "#64748b" }} />已售</span>
        <span><i className="swatch" style={{ background: "#3f3f46" }} />禁售</span>
        {zones.map((z) => (
          <span key={z.id}>
            <i className="swatch" style={{ background: z.color }} />
            {z.name} ¥{(z.price_cents / 100).toFixed(0)}
          </span>
        ))}
      </div>
    </div>
  );
}
