import { Tag } from "antd";
import { DECISION_LABEL, RISK_LEVEL_LABEL } from "../types";

const COLORS: Record<string, string> = {
  Pass: "success", Challenge: "warning", Review: "processing", Reject: "error",
};
const RISK_COLORS: Record<string, string> = { low: "green", medium: "orange", high: "red" };

export function DecisionTag({ value }: { value?: string | null }) {
  if (!value) return <Tag>-</Tag>;
  return <Tag color={COLORS[value] || "default"}>{DECISION_LABEL[value] || value}</Tag>;
}

export function RiskLevelTag({ value }: { value?: string | null }) {
  if (!value) return <Tag>-</Tag>;
  return <Tag color={RISK_COLORS[value] || "default"}>{RISK_LEVEL_LABEL[value] || value}</Tag>;
}

export function SeverityTag({ value }: { value?: string | null }) {
  const map: Record<string, string> = { low: "default", medium: "orange", high: "volcano", critical: "red" };
  return <Tag color={map[value || ""] || "default"}>{value || "-"}</Tag>;
}

export function StatusTag({ value, labels }: { value?: string | null; labels: Record<string, string> }) {
  const map: Record<string, string> = {
    pending: "orange", reviewing: "blue", disposed: "green", archived: "default",
    verified: "green", failed: "red", expired: "default", cancelled: "default",
    success: "green", skipped: "default", running: "blue",
  };
  return <Tag color={map[value || ""] || "default"}>{labels[value || ""] || value || "-"}</Tag>;
}
