/**
 * 特征上下文快照表格（决策时冻结证据）。
 *
 * 数据来源：案件详情 evidenceFrozen.featureSnapshot（与决策响应 featureSnapshot 同构）：
 *   { featureVersion, computedAt, source, latencyMs, values, validity, windows }
 *
 * 注意：快照是「决策当刻」冻结的证据，与实时画像可能不同；调用方应同时展示
 * evidenceFrozen.note 的警示文案（本组件负责快照本身的元信息与取值明细）。
 */
import { useMemo, useState } from "react";
import { Empty, Input, Space, Table, Tag, Tooltip, Typography } from "antd";
import type { ColumnsType } from "antd/es/table";
import { fmtTime } from "../utils/format";

/** 单个特征的计算窗口元信息（后端 windows[name]） */
interface FeatureWindow {
  window?: string | null;
  from?: string | null;
  to?: string | null;
  entityValue?: string | null;
}

/** 冻结快照结构：后端字段随特征版本演进，全部按可选处理并在运行时校验 */
interface FeatureSnapshotShape {
  featureVersion?: string | null;
  computedAt?: string | null;
  source?: string | null;
  latencyMs?: number | null;
  values?: Record<string, unknown> | null;
  validity?: Record<string, string> | null;
  windows?: Record<string, FeatureWindow> | null;
}

interface FeatureRow {
  key: string;
  name: string;
  value: unknown;
  validity?: string;
  window?: FeatureWindow;
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

/** 取值格式化：空值不伪装成 0，对象转 JSON，字符串保持原样 */
function formatValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "boolean") return value ? "是" : "否";
  if (typeof value === "number") {
    if (Number.isInteger(value)) return String(value);
    return String(Math.round(value * 10000) / 10000);
  }
  if (typeof value === "string") return value === "" ? "(空字符串)" : value;
  if (Array.isArray(value)) return value.map((item) => formatValue(item)).join(", ");
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

function ValidityTag({ value }: { value?: string }) {
  if (value === "valid") return <Tag color="green">有效</Tag>;
  if (value === "not_applicable") return <Tag color="default">不可计算</Tag>;
  // 事件上下文类取值（如 user_id / quantity）不在 validity 映射中，单独标注而不是伪装成有效
  if (!value) return <Tag color="default">未标记</Tag>;
  return <Tag color="blue">{value}</Tag>;
}

function windowText(window?: FeatureWindow): string {
  if (!window) return "—";
  const name = window.window ?? "";
  if (!name || name === "none") return "无窗口（即时快照）";
  const from = window.from ? fmtTime(window.from) : "-";
  const to = window.to ? fmtTime(window.to) : "-";
  const entity = window.entityValue ? ` · ${window.entityValue}` : "";
  return `${name} · ${from} ~ ${to}${entity}`;
}

const columns: ColumnsType<FeatureRow> = [
  {
    title: "特征名",
    dataIndex: "name",
    width: 240,
    render: (value: string) => <span className="mono">{value}</span>,
  },
  {
    title: "取值",
    dataIndex: "value",
    ellipsis: true,
    render: (value: unknown) => {
      const text = formatValue(value);
      return (
        <Tooltip title={text}>
          <span>{text}</span>
        </Tooltip>
      );
    },
  },
  {
    title: "有效性",
    dataIndex: "validity",
    width: 100,
    render: (value?: string) => <ValidityTag value={value} />,
  },
  {
    title: "窗口",
    dataIndex: "window",
    width: 260,
    render: (value?: FeatureWindow) => {
      const text = windowText(value);
      return (
        <Tooltip title={text}>
          <span style={{ fontSize: 12, color: "#595959" }}>{text}</span>
        </Tooltip>
      );
    },
  },
];

/**
 * 冻结特征快照明细表：特征名 / 取值 / 有效性 / 窗口，支持按特征名搜索。
 * 传入 unknown 以兼容后端结构演进：非对象或缺少 values 时降级为空态。
 */
export default function FeatureSnapshotTable({ snapshot }: { snapshot: unknown }) {
  const [keyword, setKeyword] = useState("");
  const snap = (snapshot ?? null) as FeatureSnapshotShape | null;

  const rows = useMemo<FeatureRow[]>(() => {
    const values = asRecord(snap?.values);
    const validity = asRecord(snap?.validity);
    const windows = asRecord(snap?.windows);
    return Object.keys(values).map((name) => {
      const valid = validity[name];
      const win = windows[name];
      return {
        key: name,
        name,
        value: values[name],
        validity: typeof valid === "string" ? valid : undefined,
        window: win && typeof win === "object" ? (win as FeatureWindow) : undefined,
      };
    });
  }, [snap]);

  const filtered = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    if (!kw) return rows;
    return rows.filter((row) => row.name.toLowerCase().includes(kw));
  }, [rows, keyword]);

  if (!snap || rows.length === 0) {
    return <Empty description="暂无特征快照数据（该决策可能未计算特征，或快照缺失）" />;
  }

  const meta: string[] = [
    `特征版本 ${snap.featureVersion || "-"}`,
    `计算时间 ${fmtTime(snap.computedAt)}`,
  ];
  if (snap.source) meta.push(`数据来源 ${snap.source}`);
  if (typeof snap.latencyMs === "number") meta.push(`计算耗时 ${snap.latencyMs.toFixed(1)} ms`);
  meta.push(`共 ${rows.length} 项特征`);

  return (
    <div>
      <Space
        wrap
        size={12}
        style={{ width: "100%", justifyContent: "space-between", marginBottom: 8 }}
      >
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {meta.join(" · ")}
        </Typography.Text>
        <Input.Search
          allowClear
          size="small"
          placeholder="按特征名搜索"
          style={{ width: 220 }}
          value={keyword}
          onChange={(e) => setKeyword(e.target.value)}
        />
      </Space>
      <Table<FeatureRow>
        rowKey="key"
        size="small"
        columns={columns}
        dataSource={filtered}
        pagination={{ pageSize: 10, size: "small", showSizeChanger: false }}
        scroll={{ y: 360 }}
        locale={{ emptyText: <Empty description="没有匹配的特征名" /> }}
      />
    </div>
  );
}
