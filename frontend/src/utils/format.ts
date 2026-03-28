import dayjs from "dayjs";

export function fmtTime(v?: string | null): string {
  return v ? dayjs(v).format("YYYY-MM-DD HH:mm:ss") : "-";
}

export function fmtDate(v?: string | null): string {
  return v ? dayjs(v).format("YYYY-MM-DD") : "-";
}

export function fmtMoney(v?: number | null, currency = "CNY"): string {
  if (v === null || v === undefined) return "-";
  return `${currency === "CNY" ? "¥" : currency + " "}${v.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function fmtPercent(v?: number | null, digits = 2): string {
  if (v === null || v === undefined) return "不可计算";
  return `${(v * 100).toFixed(digits)}%`;
}

export function fmtNumber(v?: number | null): string {
  return v === null || v === undefined ? "-" : v.toLocaleString("zh-CN");
}
