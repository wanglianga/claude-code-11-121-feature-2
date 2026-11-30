import type {
  Attendance,
  CheckInResult,
  LocalView,
  OfflinePackage,
  OfflineScanResult,
  Order,
  PaymentReceipt,
  Performance,
  RecommendResult,
  RefundGuard,
  Seat,
  SyncRecord,
  SyncReport,
  TicketTransfer,
  Zone,
  GateTerminalInfo,
} from "./types";

const BASE = "/api";

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(BASE + path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) {
    throw new Error(data?.detail ?? `请求失败 ${res.status}`);
  }
  return data as T;
}

export const api = {
  zones: () => request<Zone[]>("/zones"),
  performances: () => request<Performance[]>("/performances"),

  seatMap: (perfId: number) =>
    request<{ performance_id: number; seats: Seat[] }>(
      `/performances/${perfId}/seatmap`
    ),

  recommend: (
    perfId: number,
    partySize: number,
    zoneCode: string | null
  ) => {
    const params = new URLSearchParams({ party_size: String(partySize) });
    if (zoneCode) params.set("zone_code", zoneCode);
    return request<RecommendResult>(
      `/performances/${perfId}/recommend?${params.toString()}`
    );
  },

  hold: (performance_id: number, seat_ids: number[], customer_name: string) =>
    request<Order>("/orders/hold", {
      method: "POST",
      body: JSON.stringify({ performance_id, seat_ids, customer_name }),
    }),

  listOrders: (perfId?: number) =>
    request<Order[]>(
      "/orders" + (perfId ? `?performance_id=${perfId}` : "")
    ),
  getOrder: (id: number) => request<Order>(`/orders/${id}`),
  cancelOrder: (id: number) =>
    request<Order>(`/orders/${id}/cancel`, { method: "POST" }),

  submitPayment: (order_id: number, idempotency_key?: string) =>
    request<PaymentReceipt>("/payments/submit", {
      method: "POST",
      body: JSON.stringify({ order_id, idempotency_key: idempotency_key || null }),
    }),
  listReceipts: (orderId?: number) =>
    request<PaymentReceipt[]>(
      "/payments/receipts" + (orderId ? `?order_id=${orderId}` : "")
    ),
  receiptAction: (paymentNo: string, action: string, note?: string) =>
    request<PaymentReceipt>(
      `/payments/receipts/${paymentNo}/${action}`,
      { method: "POST", body: JSON.stringify({ note: note ?? null }) }
    ),
  findByIdempotency: (key: string) =>
    request<PaymentReceipt>(`/payments/idempotency/${encodeURIComponent(key)}`),
  listRefunds: () => request<any[]>("/payments/refunds"),
  processRefund: (id: number) =>
    request<any>(`/payments/refunds/${id}/process`, { method: "POST" }),

  scan: (ticket_code: string, performance_id: number, gate: string) =>
    request<CheckInResult>("/checkin/scan", {
      method: "POST",
      body: JSON.stringify({ ticket_code, performance_id, gate }),
    }),
  attendance: (perfId: number) =>
    request<Attendance>(`/checkin/attendance/${perfId}`),

  clock: () => request<{ now: string; frozen: boolean }>("/clock"),
  advanceClock: (minutes: number) =>
    request<{ now: string }>("/clock/advance", {
      method: "POST",
      body: JSON.stringify({ minutes }),
    }),
  resetClock: () =>
    request<{ now: string }>("/clock/reset", { method: "POST" }),

  // ---------------- 离线检票 ----------------
  offlineTerminals: () => request<GateTerminalInfo[]>("/offline/terminals"),
  offlinePublicKey: () =>
    request<{ algorithm: string; public_key_pem: string }>("/offline/public-key"),
  setOfflineMode: (terminal_code: string, offline: boolean) =>
    request<{ terminal_code: string; offline: boolean }>("/offline/mode", {
      method: "POST",
      body: JSON.stringify({ terminal_code, offline }),
    }),
  restartTerminal: (terminal_code: string) =>
    request<Record<string, unknown>>("/offline/restart", {
      method: "POST",
      body: JSON.stringify({ terminal_code }),
    }),
  advanceLocalClock: (terminal_code: string, minutes: number) =>
    request<{ terminal_code: string; local_now: string }>(
      "/offline/local-clock/advance",
      {
        method: "POST",
        body: JSON.stringify({ terminal_code, minutes }),
      }
    ),
  offlinePackages: (performance_id?: number, terminal_code?: string) => {
    const p = new URLSearchParams();
    if (performance_id) p.set("performance_id", String(performance_id));
    if (terminal_code) p.set("terminal_code", String(terminal_code));
    const qs = p.toString();
    return request<OfflinePackage[]>(
      "/offline/packages" + (qs ? `?${qs}` : "")
    );
  },
  issuePackage: (body: {
    terminal_code: string;
    performance_id: number;
    ticket_codes?: string[];
    order_id?: number;
    ttl_minutes?: number;
  }) =>
    request<OfflinePackage>("/offline/packages/issue", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  offlineScan: (body: {
    terminal_code: string;
    ticket_code: string;
    performance_id: number;
    gate?: string;
  }) =>
    request<OfflineScanResult>("/offline/scan", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  sealPackage: (terminal_code: string, package_no: string) =>
    request<Record<string, unknown>>("/offline/seal", {
      method: "POST",
      body: JSON.stringify({ terminal_code, package_no }),
    }),
  requestTransfer: (body: {
    source_terminal: string;
    target_terminal: string;
    performance_id: number;
    reason?: string;
  }) =>
    request<TicketTransfer>("/offline/transfers/request", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listTransfers: () => request<TicketTransfer[]>("/offline/transfers"),
  issueTransfer: (transfer_id: number) =>
    request<TicketTransfer>(`/offline/transfers/${transfer_id}/issue`, {
      method: "POST",
    }),
  syncTerminal: (terminal_code: string) =>
    request<SyncReport>("/offline/sync", {
      method: "POST",
      body: JSON.stringify({ terminal_code }),
    }),
  syncRecords: (terminal_code?: string) =>
    request<SyncRecord[]>(
      "/offline/sync-records" +
        (terminal_code ? `?terminal_code=${terminal_code}` : "")
    ),
  localView: (terminal_code: string) =>
    request<LocalView>(`/offline/local/${terminal_code}`),
  resolveException: (terminal_code: string, exception_id: number) =>
    request<Record<string, unknown>>("/offline/exceptions/resolve", {
      method: "POST",
      body: JSON.stringify({ terminal_code, exception_id }),
    }),
  refundGuards: () => request<RefundGuard[]>("/offline/refund-guards"),
};
