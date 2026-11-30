export function formatCents(cents: number): string {
  return `¥${(cents / 100).toFixed(2)}`;
}

export function formatTime(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return d.toLocaleString("zh-CN", { hour12: false });
}

export const STATUS_LABEL: Record<string, string> = {
  created: "已留座",
  paying: "支付中",
  paid: "已支付",
  refunded: "已退款",
  canceled: "已取消",
  expired: "留座超时",
  failed: "支付失败",
};

export const PAY_STATUS_LABEL: Record<string, string> = {
  accepted: "已受理",
  processing: "支付中",
  succeeded: "成功",
  failed: "失败",
  canceled: "已撤销",
};

export const ARRIVAL_LABEL: Record<string, string> = {
  not_arrived: "未到场",
  partial: "部分到场",
  all_arrived: "全部到齐",
  no_valid_ticket: "无有效票",
};
