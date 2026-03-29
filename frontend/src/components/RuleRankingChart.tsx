import ReactECharts from "echarts-for-react";
import type { EChartsOption } from "echarts";
import { Empty } from "antd";
import type { DashboardData } from "../types";

type RuleRankRow = DashboardData["ruleRanking"][number];

const SEVERITY_COLOR: Record<string, string> = {
  low: "#52c41a",
  medium: "#faad14",
  high: "#fa8c16",
  critical: "#ff4d4f",
};

interface TooltipParam {
  seriesName?: string;
  marker?: string;
  name?: string;
  dataIndex?: number;
  value?: unknown;
}

function toNumber(v: unknown): number | null {
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  if (typeof v === "string" && v.trim() !== "") {
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

function buildTooltip(rows: RuleRankRow[]) {
  return (params: unknown): string => {
    const list: TooltipParam[] = Array.isArray(params) ? (params as TooltipParam[]) : [params as TooltipParam];
    const p = list[0];
    if (!p) return "";
    const hits = toNumber(p.value);
    const row = typeof p.dataIndex === "number" ? rows[p.dataIndex] : undefined;
    const lines = [
      `<div style="font-weight:600;margin-bottom:4px">${p.name ?? ""}</div>`,
      `命中次数：${hits === null ? "—" : hits.toLocaleString("zh-CN")} 次`,
    ];
    if (row) {
      lines.push(`规则编码：${row.code}`);
      lines.push(`分值合计：${row.scoreSum.toFixed(2)}`);
      lines.push(`严重度：${row.severity}`);
      lines.push(`占事件量比例：${row.shareOfEvents === null || row.shareOfEvents === undefined ? "不可计算" : `${(row.shareOfEvents * 100).toFixed(2)}%`}`);
    }
    return lines.join("<br/>");
  };
}

export default function RuleRankingChart({ data }: { data: DashboardData["ruleRanking"] }) {
  if (!data || data.length === 0) {
    return <Empty description="所选时间范围内暂无规则命中记录" style={{ padding: "48px 0" }} />;
  }

  const top = data.slice(0, 10);
  // echarts 类目轴自下而上排列，倒序后命中次数最多的规则显示在最上方
  const ordered = [...top].reverse();
  const height = Math.max(240, top.length * 28);

  const option: EChartsOption = {
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "shadow" },
      formatter: buildTooltip(ordered),
    },
    grid: { left: 8, right: 56, top: 8, bottom: 8, containLabel: true },
    xAxis: {
      type: "value",
      name: "命中次数",
      nameTextStyle: { fontSize: 11, color: "#8c8c8c" },
      minInterval: 1,
      axisLabel: { fontSize: 11 },
      splitLine: { lineStyle: { type: "dashed" } },
    },
    yAxis: {
      type: "category",
      data: ordered.map((r) => `${r.code} ${r.name}`),
      axisLabel: { fontSize: 11, width: 220, overflow: "truncate" },
      axisTick: { show: false },
    },
    series: [
      {
        name: "命中次数",
        type: "bar",
        barMaxWidth: 16,
        data: ordered.map((r) => ({
          value: r.hits,
          itemStyle: { color: SEVERITY_COLOR[r.severity] ?? "#1668dc", borderRadius: [0, 4, 4, 0] },
        })),
        label: { show: true, position: "right", fontSize: 11, formatter: "{c}" },
      },
    ],
  };

  return <ReactECharts option={option} style={{ height }} notMerge />;
}
