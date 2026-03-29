import { Empty, Steps, Tag, Typography } from "antd";
import type { ReactNode } from "react";

export interface TraceStep {
  name: string;
  status: string;
  detail: unknown;
}

const STATUS_MAP: Record<string, "finish" | "process" | "error" | "wait"> = {
  ok: "finish",
  partial: "process",
  failed: "error",
  error: "error",
  skipped: "wait",
};

const STATUS_TAG: Record<string, { color: string; text: string }> = {
  ok: { color: "green", text: "通过" },
  partial: { color: "orange", text: "部分执行" },
  failed: { color: "red", text: "失败" },
  error: { color: "red", text: "异常" },
  skipped: { color: "default", text: "跳过" },
  not_published: { color: "orange", text: "模型未发布" },
  disabled: { color: "default", text: "已关闭" },
};

export default function TraceTimeline({
  steps,
  renderDetail,
}: {
  steps: TraceStep[];
  renderDetail?: (step: TraceStep, index: number) => ReactNode;
}) {
  if (!steps || steps.length === 0) {
    return <Empty description="暂无执行链路" />;
  }
  return (
    <Steps
      direction="vertical"
      size="small"
      current={steps.length}
      items={steps.map((s, i) => {
        const tag = STATUS_TAG[s.status] || { color: "default", text: s.status };
        return {
          status: STATUS_MAP[s.status] || "process",
          title: (
            <span>
              {i + 1}. {s.name} <Tag color={tag.color} style={{ marginLeft: 6 }}>{tag.text}</Tag>
            </span>
          ),
          description: renderDetail ? (
            renderDetail(s, i)
          ) : (
            <Typography.Paragraph style={{ marginBottom: 0 }}>
              <pre className="mono" style={{ maxHeight: 260, overflow: "auto", background: "#fafafa", padding: 8, borderRadius: 4, margin: 0 }}>
                {JSON.stringify(s.detail, null, 2)}
              </pre>
            </Typography.Paragraph>
          ),
        };
      })}
    />
  );
}
