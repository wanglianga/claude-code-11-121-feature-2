export type SeatStatus =
  | "blocked"
  | "available"
  | "held"
  | "paying"
  | "sold";

export interface Seat {
  id: number;
  row: string;
  col: number;
  aisle_before: boolean;
  blocked: boolean;
  seat_identity: number;
  zone_id: number | null;
  zone_code: string | null;
  zone_name: string | null;
  price_cents: number | null;
  status: SeatStatus;
  order_id: number | null;
}

export interface Zone {
  id: number;
  code: string;
  name: string;
  price_cents: number;
  color: string;
}

export interface Performance {
  id: number;
  title: string;
  show_time: string;
}

export interface Recommendation {
  row: string;
  row_rank: number;
  cols: number[];
  seat_ids: number[];
  zone_code: string;
  price_cents: number;
  total_cents: number;
  center_deviation: number;
  window_center: number;
}

export interface RecommendResult {
  performance_id: number;
  party_size: number;
  front_first: Recommendation[];
  center_first: Recommendation[];
}

export interface OrderTicket {
  id: number;
  ticket_code: string;
  seat_id: number;
  revoked: boolean;
  checked_in: boolean;
  checked_at: string | null;
}

export interface OrderItem {
  seat_id: number;
  row: string | null;
  col: number | null;
  zone_id: number;
  zone_code: string | null;
  unit_price_cents: number;
  active: boolean;
}

export interface RefundTask {
  id: number;
  amount_cents: number;
  status: string;
  reason: string;
}

export interface Order {
  id: number;
  order_no: string;
  customer_name: string;
  performance_id: number;
  amount_cents: number;
  status: string;
  created_at: string | null;
  hold_expires_at: string | null;
  paid_at: string | null;
  canceled_at: string | null;
  items: OrderItem[];
  tickets: OrderTicket[];
  refund_tasks: RefundTask[];
}

export interface PaymentReceipt {
  id: number;
  payment_no: string;
  order_id: number;
  amount_cents: number;
  status: string;
  idempotency_key: string | null;
  note: string | null;
  created_at: string | null;
  processed_at: string | null;
}

export interface CheckInResult {
  allowed: boolean;
  already_checked: boolean;
  reason: string;
  ticket_code?: string;
  performance_title?: string;
  seat?: string;
  order_id?: number;
  checked_at?: string;
  gate?: string;
}

export interface AttendanceOrder {
  order_id: number;
  order_no: string;
  customer_name: string;
  valid_ticket_count: number;
  checked_count: number;
  arrival_status: string;
  tickets: {
    ticket_code: string;
    seat_id: number;
    checked_in: boolean;
    checked_at: string | null;
  }[];
}

export interface Attendance {
  performance_id: number;
  total_valid_tickets: number;
  total_checked: number;
  orders: AttendanceOrder[];
}

// ---------------- 离线检票 ----------------
export interface GateTerminalInfo {
  terminal_code: string;
  name: string;
  gate: string;
  offline: boolean;
  local_offline_flag: boolean;
  local_now: string;
  pending_local_records: number;
  max_local_seq: number;
}

export interface OfflinePackage {
  package_no: string;
  terminal_code: string;
  performance_id: number;
  generation: number;
  status: string;
  valid_from: string;
  valid_until: string;
  ticket_count: number;
  used_count?: number;
  signature: string;
  signature_ok: boolean;
  expired_locally?: boolean;
  downloaded_at?: string;
  payload?: {
    tickets: { ticket_code: string; seat_label: string | null }[];
  };
}

export interface OfflineScanResult {
  allowed: boolean;
  already_checked: boolean;
  reason: string;
  ticket_code: string;
  network: "online" | "offline";
  terminal_code: string;
  gate?: string;
  seat?: string;
  generation?: number;
  package_no?: string;
  local_seq?: number;
  checked_at?: string;
  guidance?: string;
  origin_gate?: string;
}

export interface LocalRecord {
  seq: number;
  kind: string;
  ticket_code: string | null;
  package_no: string | null;
  gate: string | null;
  event_time: string;
  synced: number;
}

export interface LocalException {
  id: number;
  kind: string;
  ticket_code: string | null;
  reason: string;
  event_time: string;
  resolved: number;
}

export interface TransferEvent {
  at: string;
  event: string;
  detail: string;
  round: number;
  guidance?: string;
}

export interface TicketTransfer {
  id: number;
  transfer_no: string;
  performance_id: number;
  source_terminal: string;
  target_terminal: string;
  generation: number;
  ticket_count: number;
  status: string;
  reason: string;
  rounds: number;
  waiting_rounds: number;
  events: TransferEvent[];
  created_at: string;
  sealed_at: string | null;
  issued_at: string | null;
}

export interface SyncReport {
  terminal_code: string;
  transmitted: number;
  duplicates: number;
  accepted_max_seq: number;
  cleared_local_records: number;
  remaining_local_records: number;
  results: { local_seq: number; status: string; note: string }[];
}

export interface SyncRecord {
  id: number;
  terminal_code: string;
  local_seq: number;
  generation: number | null;
  record_type: string;
  ticket_code: string | null;
  status: string;
  note: string;
  created_at: string;
  processed_at: string | null;
}

export interface RefundGuard {
  id: number;
  order_id: number;
  status: string;
  terminals: string;
  note: string;
  created_at: string;
  ready_at: string | null;
  done_at: string | null;
}

export interface LocalView {
  terminal_code: string;
  name: string;
  gate: string;
  central_offline: boolean;
  local_offline_flag: boolean;
  local_now: string;
  packages: OfflinePackage[];
  local_records: LocalRecord[];
  exceptions: LocalException[];
  transfers: { transfer_no: string; status: string; updated_at: string }[];
}
