/**
 * 关联实体图谱（Neo4j 邻居展开结果可视化）。
 *
 * 数据来源：GET /graph/neighbors → { root, nodes, edges, truncated, note, depth }
 * 设计约束：
 *  - 只做可视化，不做推断；「共享单一 IP 不构成已确认欺诈事实」等口径由调用方以 note 文案展示；
 *  - truncated=true 或接口给出 note 时必须显式提示，避免把截断结果当作完整证据；
 *  - 空数据返回 Empty，不渲染空画布。
 */
import { useMemo } from "react";
import ReactECharts from "echarts-for-react";
import { Alert, Empty, Space, Typography } from "antd";

export interface GraphNode {
  id: string;
  kind: string;
  value: string;
  label?: string | null;
  isRoot?: boolean;
  firstSeen?: string | null;
  lastSeen?: string | null;
}

export interface GraphEdge {
  source: string;
  target: string;
  rel: string;
  count?: number;
  firstSeen?: string | null;
  lastSeen?: string | null;
  sources?: string[];
}

interface GraphViewProps {
  nodes?: GraphNode[] | null;
  edges?: GraphEdge[] | null;
  truncated?: boolean;
  note?: string | null;
  /** 点击节点时回调，用于以该实体为中心继续展开（可选） */
  onExpand?: (node: GraphNode) => void;
}

const KIND_COLOR: Record<string, string> = {
  user: "#1668dc",
  device: "#722ed1",
  ip: "#13c2c2",
  phone: "#fa8c16",
  address: "#52c41a",
  order: "#eb2f96",
  coupon: "#faad14",
  refund: "#f5222d",
  payment: "#2f54eb",
};

const KIND_LABEL: Record<string, string> = {
  user: "用户",
  device: "设备",
  ip: "IP",
  phone: "手机号",
  address: "收货地址",
  order: "订单",
  coupon: "优惠券",
  refund: "退款单",
  payment: "支付单",
};

const DEFAULT_COLOR = "#8c8c8c";

interface TooltipParam {
  dataType?: string;
  name?: string;
  data?: Record<string, unknown>;
}

function str(value: unknown, fallback = "-"): string {
  return typeof value === "string" && value !== "" ? value : fallback;
}

function tooltipHtml(params: TooltipParam): string {
  const data = params.data ?? {};
  const row = (label: string, value: string) =>
    `<div style="display:flex;gap:12px;justify-content:space-between"><span style="color:#8c8c8c">${label}</span><span>${value}</span></div>`;
  if (params.dataType === "edge") {
    const sources = Array.isArray(data.sources) ? (data.sources as unknown[]) : [];
    return [
      `<div style="font-weight:600;margin-bottom:4px">${str(data.rel, "关联关系")}</div>`,
      row("关系类型", str(data.rel)),
      row("出现次数", str(data.count, "1")),
      row("首次出现", str(data.firstSeen)),
      row("最近出现", str(data.lastSeen)),
      row("来源事件", sources.length ? sources.map((s) => str(s)).join(", ") : "-"),
    ].join("");
  }
  return [
    `<div style="font-weight:600;margin-bottom:4px">${str(data.value, params.name ?? "实体")}</div>`,
    row("实体类型", `${KIND_LABEL[str(data.kind)] ?? str(data.kind)}（${str(data.kind)}）`),
    row("实体值", str(data.value)),
    row("首次出现", str(data.firstSeen)),
    row("最近出现", str(data.lastSeen)),
    data.isRoot ? '<div style="color:#1668dc">中心实体</div>' : "",
  ].join("");
}

export default function GraphView({ nodes, edges, truncated, note, onExpand }: GraphViewProps) {
  const nodeList = useMemo(() => nodes ?? [], [nodes]);
  const edgeList = useMemo(() => edges ?? [], [edges]);

  const option = useMemo(() => {
    const kinds = Array.from(new Set(nodeList.map((n) => n.kind)));
    const categories = kinds.map((kind) => ({ name: KIND_LABEL[kind] ?? kind }));
    const categoryIndex = new Map(kinds.map((kind, index) => [kind, index]));
    return {
      tooltip: {
        confine: true,
        formatter: (params: TooltipParam) => tooltipHtml(params),
      },
      legend: [
        {
          bottom: 0,
          type: "scroll",
          data: categories.map((c) => c.name),
          textStyle: { fontSize: 12 },
        },
      ],
      animationDuration: 600,
      series: [
        {
          type: "graph",
          layout: "force",
          roam: true,
          draggable: true,
          top: 20,
          bottom: 40,
          categories,
          force: { repulsion: 260, edgeLength: [90, 170], gravity: 0.08 },
          label: { show: true, position: "right", fontSize: 11, formatter: "{b}" },
          edgeSymbol: ["none", "arrow"],
          edgeSymbolSize: 6,
          lineStyle: { color: "#bfbfbf", width: 1, curveness: 0.06 },
          emphasis: { focus: "adjacency", label: { show: true, fontWeight: "bold" } },
          data: nodeList.map((node) => ({
            id: node.id,
            name: node.value,
            kind: node.kind,
            value: node.value,
            isRoot: node.isRoot === true,
            firstSeen: node.firstSeen ?? null,
            lastSeen: node.lastSeen ?? null,
            category: categoryIndex.get(node.kind) ?? 0,
            symbolSize: node.isRoot ? 46 : 26,
            itemStyle: {
              color: KIND_COLOR[node.kind] ?? DEFAULT_COLOR,
              borderColor: node.isRoot ? "#003a8c" : "#ffffff",
              borderWidth: node.isRoot ? 3 : 1,
            },
          })),
          links: edgeList.map((edge, index) => ({
            id: `edge-${index}`,
            source: edge.source,
            target: edge.target,
            rel: edge.rel,
            count: edge.count ?? 1,
            firstSeen: edge.firstSeen ?? null,
            lastSeen: edge.lastSeen ?? null,
            sources: edge.sources ?? [],
            lineStyle: { width: Math.min(1 + (edge.count ?? 1) * 0.4, 6) },
          })),
        },
      ],
    };
  }, [nodeList, edgeList]);

  if (nodeList.length === 0) {
    return <Empty description="暂无关联实体数据（该实体可能尚未写入图谱，或已超出查询时间范围）" />;
  }

  const handleClick = (params: TooltipParam) => {
    if (!onExpand || params.dataType !== "node") return;
    const id = typeof params.data?.id === "string" ? params.data.id : null;
    const node = nodeList.find((item) => item.id === id);
    if (node) onExpand(node);
  };

  return (
    <div>
      {truncated ? (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 8 }}
          message="结果达到接口上限，可能发生截断"
          description={note || "关联实体数量达到 limit，当前图谱只包含部分邻居，请缩小时间范围或降低展开层数后重试，以免遗漏证据。"}
        />
      ) : note ? (
        <Alert type="info" showIcon style={{ marginBottom: 8 }} message={note} />
      ) : null}
      <Space size={16} wrap style={{ marginBottom: 4 }}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          节点 {nodeList.length} 个 · 关系 {edgeList.length} 条
        </Typography.Text>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          颜色代表实体类型（见下方图例）；悬停节点/边可查看来源事件与首末出现时间
          {onExpand ? "，点击节点可以该实体为中心继续展开" : ""}
        </Typography.Text>
      </Space>
      <ReactECharts
        option={option}
        style={{ width: "100%", height: 460 }}
        onEvents={{ click: handleClick }}
        notMerge
      />
    </div>
  );
}
