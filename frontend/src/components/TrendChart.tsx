import ReactECharts from "echarts-for-react";
import type { EChartsOption } from "echarts";
import { Empty } from "antd";
import dayjs from "dayjs";
import type { DashboardData } from "../types";

/** 与后端 trend[] 一一对应的系列定义（顺序即图例顺序） */
const SERIES_META: { key: "total" | "rejected" | "review" | "challenge" | "passed"; name: string; color: string }[] = [
  { key: "total", name: "事件总量", color: "#1668dc" },
  { key: "rejected", name: "拦截数", color: "#ff4d4f" },
  { key: "review", name: "转人工数", color: "#722ed1" },
  { key: "challenge", name: "二次验证数", color: "#faad14" },
  { key: "passed", name: "放行数", color: "#52c41a" },
];

const RATE_SERIES_NAME = "初始拦截率";

interface TooltipParam {
  seriesName?: string;
  marker?: string;
  axisValueLabel?: string;
  name?: string;
  value?: unknown;
}

function toNumber(v: unknown): number | null {
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  if (typeof v === "string" && v.trim() !== "") {
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }
  if (Array.isArray(v) && v.length > 0) return toNumber(v[v.length - 1]);
  return null;
}

function tooltipFormatter(params: unknown): string {
  const list: TooltipParam[] = Array.isArray(params) ? (params as TooltipParam[]) : [params as TooltipParam];
  if (list.length === 0) return "";
  const head = list[0];
  const title = head?.axisValueLabel || head?.name || "";
  const rows = list.map((p) => {
    const n = toNumber(p.value);
    const isRate = p.seriesName === RATE_SERIES_NAME;
    const text = n === null ? "—" : isRate ? `${n.toFixed(2)}%` : n.toLocaleString("zh-CN");
    return `${p.marker ?? ""}${p.seriesName ?? ""}：${text}`;
  });
  return [`<div style="font-weight:600;margin-bottom:4px">${title}</div>`, ...rows].join("<br/>");
}

export default function TrendChart({ data }: { data: DashboardData["trend"] }) {
  if (!data || data.length === 0) {
    return <Empty description="所选时间范围内暂无趋势数据" style={{ padding: "64px 0" }} />;
  }

  // 时间桶粒度决定 X 轴标签精度：跨度小于 20 小时才显示到分钟
  const bucketHours =
    data.length > 1 ? Math.abs(dayjs(data[1].bucket).diff(dayjs(data[0].bucket), "hour", true)) : 0;
  const labelFormat = bucketHours >= 20 ? "MM-DD" : "MM-DD HH:mm";
  const axisData = data.map((d) => dayjs(d.bucket).format(labelFormat));

  const option: EChartsOption = {
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "cross" },
      formatter: tooltipFormatter,
    },
    legend: {
      top: 0,
      itemWidth: 12,
      itemHeight: 8,
      textStyle: { fontSize: 11 },
      data: [...SERIES_META.map((s) => s.name), RATE_SERIES_NAME],
    },
    grid: { left: 8, right: 8, top: 44, bottom: 56, containLabel: true },
    xAxis: {
      type: "category",
      boundaryGap: false,
      data: axisData,
      axisLabel: { hideOverlap: true, fontSize: 11 },
      axisTick: { show: false },
    },
    yAxis: [
      {
        type: "value",
        name: "事件数",
        nameTextStyle: { fontSize: 11, color: "#8c8c8c" },
        minInterval: 1,
        axisLabel: { fontSize: 11 },
        splitLine: { lineStyle: { type: "dashed" } },
      },
      {
        type: "value",
        name: "拦截率",
        nameTextStyle: { fontSize: 11, color: "#8c8c8c" },
        axisLabel: { formatter: "{value}%", fontSize: 11 },
        splitLine: { show: false },
      },
    ],
    dataZoom: [
      { type: "inside", start: 0, end: 100 },
      { type: "slider", height: 16, bottom: 8, start: 0, end: 100 },
    ],
    series: [
      ...SERIES_META.map((s) => ({
        name: s.name,
        type: "line" as const,
        smooth: true,
        showSymbol: false,
        symbolSize: 5,
        lineStyle: { width: 1.8, color: s.color },
        itemStyle: { color: s.color },
        emphasis: { focus: "series" as const },
        data: data.map((d) => d[s.key]),
      })),
      {
        name: RATE_SERIES_NAME,
        type: "line" as const,
        yAxisIndex: 1,
        smooth: true,
        showSymbol: false,
        connectNulls: true,
        lineStyle: { width: 1.6, type: "dashed" as const, color: "#13c2c2" },
        itemStyle: { color: "#13c2c2" },
        data: data.map((d) => (d.rejectRate === null || d.rejectRate === undefined ? null : Number((d.rejectRate * 100).toFixed(2)))),
      },
    ],
  };

  return <ReactECharts option={option} style={{ height: 320 }} notMerge={false} lazyUpdate />;
}
