import { useMemo, useState } from "react";
import type { CSSProperties, ReactNode } from "react";
import {
  Alert, Badge, Button, Card, Col, Empty, Radio, Row, Segmented, Skeleton, Space,
  Statistic, Switch, Table, Tag, Tooltip,
} from "antd";
import type { TableColumnsType } from "antd";
import { InfoCircleOutlined, ReloadOutlined } from "@ant-design/icons";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import ReactECharts from "echarts-for-react";
import type { EChartsOption } from "echarts";
import { api, apiErrorMessage } from "../api/client";
import { useSession } from "../store/session";
import { DecisionTag, RiskLevelTag, SeverityTag } from "../components/DecisionTag";
import TrendChart from "../components/TrendChart";
import RuleRankingChart from "../components/RuleRankingChart";
import { fmtMoney, fmtNumber, fmtPercent, fmtTime } from "../utils/format";
import { DECISION_LABEL, EVENT_TYPE_LABEL, RISK_LEVEL_LABEL } from "../types";
import type { DashboardData, Decision, EventType, RiskLevel } from "../types";

/* ------------------------------- 类型与常量 ------------------------------- */

type TimeBasis = "event_time" | "decided_at";
type RuleRankRow = DashboardData["ruleRanking"][number];

/** GET /metrics/recent-decisions 的返回结构 */
interface RecentDecisionRow {
  decisionId: string;
  eventId: string;
  eventType: EventType;
  userId: string;
  decision: Decision;
  riskLevel: RiskLevel;
  finalScore: number;
  caseId: string | null;
  decidedAt: string;
  latencyMs: number;
}

/** GET /metrics/consistency 的返回结构 */
interface ConsistencyData {
  events: number;
  decisions: number;
  missingEvidence: number;
  outboxPending: number;
  outboxFailed: number;
  healthy: boolean;
}

const RANGE_OPTIONS: { label: string; value: number }[] = [
  { label: "近 1 小时", value: 1 },
  { label: "近 6 小时", value: 6 },
  { label: "近 24 小时", value: 24 },
  { label: "近 7 天", value: 168 },
  { label: "近 30 天", value: 720 },
];

/** 时间跨度越大，时间桶越粗，避免折线出现上千个点 */
function bucketFor(hours: number): number {
  if (hours <= 1) return 5;
  if (hours <= 6) return 15;
  if (hours <= 24) return 60;
  if (hours <= 168) return 240;
  return 720;
}

/** scopeNotes 的键 → 中文口径名 */
const SCOPE_LABEL: Record<string, string> = {
  eventVolume: "事件量",
  rejectRate: "初始拦截率",
  ruleRanking: "规则排行",
  protectedAmount: "预估防护金额",
  challengeRate: "挑战通过率",
};

const RISK_COLOR: Record<string, string> = { low: "#52c41a", medium: "#faad14", high: "#ff4d4f" };
const DECISION_COLOR: Record<string, string> = {
  Pass: "#52c41a", Challenge: "#faad14", Review: "#1677ff", Reject: "#ff4d4f",
};

/* --------------------------------- 小组件 --------------------------------- */

interface PieDatum {
  name: string;
  value: number;
  itemStyle: { color: string };
}

function DistributionPie({ data, height, emptyText }: { data: PieDatum[]; height: number; emptyText: string }) {
  if (data.length === 0) {
    return <Empty description={emptyText} style={{ padding: "40px 0" }} />;
  }
  const option: EChartsOption = {
    tooltip: { trigger: "item", formatter: "{b}：{c}（{d}%）" },
    legend: { bottom: 0, icon: "circle", itemWidth: 10, itemHeight: 10, textStyle: { fontSize: 12 } },
    series: [
      {
        type: "pie",
        radius: ["45%", "70%"],
        center: ["50%", "46%"],
        avoidLabelOverlap: true,
        itemStyle: { borderColor: "#fff", borderWidth: 2 },
        label: { formatter: "{b}\n{d}%", fontSize: 11 },
        labelLine: { length: 8, length2: 8 },
        data,
      },
    ],
  };
  return <ReactECharts option={option} style={{ height }} notMerge />;
}

function MetricCard({
  title, note, value, suffix, valueStyle, footer,
}: {
  title: string;
  note?: string;
  value: string | number;
  suffix?: ReactNode;
  valueStyle?: CSSProperties;
  footer?: ReactNode;
}) {
  return (
    <Card size="small" style={{ height: "100%" }}>
      <Statistic
        title={
          <Tooltip title={note}>
            <span style={{ borderBottom: "1px dashed #d9d9d9", cursor: "help" }}>
              {title} <InfoCircleOutlined style={{ fontSize: 11, color: "#bfbfbf" }} />
            </span>
          </Tooltip>
        }
        value={value}
        suffix={suffix}
        valueStyle={valueStyle}
      />
      {footer ? (
        <div style={{ marginTop: 6, fontSize: 12, color: "#8c8c8c", lineHeight: 1.7 }}>{footer}</div>
      ) : null}
    </Card>
  );
}

/* --------------------------------- 列定义 --------------------------------- */

const ruleColumns: TableColumnsType<RuleRankRow> = [
  {
    title: "规则编码", dataIndex: "code", width: 180,
    render: (v: string) => <span className="mono">{v}</span>,
  },
  { title: "规则名称", dataIndex: "name", ellipsis: true },
  {
    title: "命中次数", dataIndex: "hits", width: 110, align: "right",
    sorter: (a, b) => a.hits - b.hits,
    render: (v: number) => fmtNumber(v),
  },
  {
    title: "分值合计", dataIndex: "scoreSum", width: 110, align: "right",
    render: (v: number) => v.toFixed(2),
  },
  {
    title: "严重度", dataIndex: "severity", width: 100,
    render: (v: string) => <SeverityTag value={v} />,
  },
  {
    title: "占事件量比例", dataIndex: "shareOfEvents", width: 130, align: "right",
    render: (v: number | null) => fmtPercent(v),
  },
];

const recentColumns: TableColumnsType<RecentDecisionRow> = [
  {
    title: "决策时间", dataIndex: "decidedAt", width: 170,
    render: (v: string) => <span className="mono">{fmtTime(v)}</span>,
  },
  {
    title: "事件类型", dataIndex: "eventType", width: 120,
    render: (v: string) => EVENT_TYPE_LABEL[v] ?? v,
  },
  {
    title: "用户", dataIndex: "userId", width: 130,
    render: (v: string) => <span className="mono">{v}</span>,
  },
  { title: "决策", dataIndex: "decision", width: 100, render: (v: string) => <DecisionTag value={v} /> },
  { title: "风险等级", dataIndex: "riskLevel", width: 100, render: (v: string) => <RiskLevelTag value={v} /> },
  { title: "分值", dataIndex: "finalScore", width: 90, align: "right", render: (v: number) => v.toFixed(1) },
  {
    title: "案件号", dataIndex: "caseId", ellipsis: true,
    render: (v: string | null) => (v ? <span className="mono">{v}</span> : <span style={{ color: "#bfbfbf" }}>未建案</span>),
  },
];

/* ---------------------------------- 页面 ---------------------------------- */

export default function DashboardPage() {
  const canRead = useSession((s) => s.can("metric:read"));
  const queryClient = useQueryClient();

  const [hours, setHours] = useState<number>(24);
  const [timeBasis, setTimeBasis] = useState<TimeBasis>("event_time");
  const [autoRefresh, setAutoRefresh] = useState<boolean>(true);
  const [refreshing, setRefreshing] = useState<boolean>(false);

  const bucketMinutes = bucketFor(hours);

  const dashboard = useQuery({
    queryKey: ["metrics", "dashboard", hours, timeBasis, bucketMinutes],
    queryFn: async () =>
      (
        await api.get<DashboardData>("/metrics/dashboard", {
          params: { hours, timeBasis, bucketMinutes },
        })
      ).data,
    enabled: canRead,
    refetchInterval: autoRefresh ? 5000 : false,
  });

  const recent = useQuery({
    queryKey: ["metrics", "recent-decisions"],
    queryFn: async () =>
      (await api.get<{ items: RecentDecisionRow[] }>("/metrics/recent-decisions", { params: { limit: 40 } })).data,
    enabled: canRead,
    refetchInterval: 3000,
  });

  const consistency = useQuery({
    queryKey: ["metrics", "consistency", hours],
    queryFn: async () =>
      (await api.get<ConsistencyData>("/metrics/consistency", { params: { hours } })).data,
    enabled: canRead,
    refetchInterval: autoRefresh ? 5000 : false,
  });

  const refreshAll = async () => {
    setRefreshing(true);
    try {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["metrics", "dashboard"] }),
        queryClient.invalidateQueries({ queryKey: ["metrics", "recent-decisions"] }),
        queryClient.invalidateQueries({ queryKey: ["metrics", "consistency"] }),
      ]);
    } finally {
      setRefreshing(false);
    }
  };

  const riskPie = useMemo<PieDatum[]>(() => {
    const dist = dashboard.data?.riskLevelDistribution ?? {};
    return (["low", "medium", "high"] as RiskLevel[])
      .filter((k) => (dist[k] ?? 0) > 0)
      .map((k) => ({ name: RISK_LEVEL_LABEL[k] ?? k, value: dist[k] ?? 0, itemStyle: { color: RISK_COLOR[k] ?? "#8c8c8c" } }));
  }, [dashboard.data]);

  const decisionPie = useMemo<PieDatum[]>(() => {
    const dist = dashboard.data?.decisionDistribution ?? {};
    return (["Pass", "Challenge", "Review", "Reject"] as Decision[])
      .filter((k) => (dist[k] ?? 0) > 0)
      .map((k) => ({ name: DECISION_LABEL[k] ?? k, value: dist[k] ?? 0, itemStyle: { color: DECISION_COLOR[k] ?? "#8c8c8c" } }));
  }, [dashboard.data]);

  const header = (
    <>
      <h2 className="page-title">风控态势大盘</h2>
      <div className="page-desc">
        面向运营与审核员的实时风险态势总览：事件量、拦截率、审核积压、二次验证、规则命中排行与预估挽回资损。
        事件量按去重后的有效接入事件统计，拦截率为初始决策口径，预估金额为估算值而非实际挽回。
      </div>
    </>
  );

  if (!canRead) {
    return (
      <div>
        {header}
        <Alert
          type="warning"
          showIcon
          message="当前角色无「metric:read」权限，无法查看态势大盘"
          description="态势大盘仅对具备 metric:read 权限的角色开放（如风控审核员、风控策略师、系统管理员）。如需查看请联系管理员分配权限；即使绕过页面直接调用接口，服务端也会返回 403。"
        />
      </div>
    );
  }

  const data = dashboard.data;
  const latency = data?.latency;
  const cons = consistency.data;

  return (
    <div>
      {header}

      {/* 筛选条 */}
      <Card size="small" style={{ marginBottom: 16 }}>
        <Space wrap size={[20, 12]} align="center">
          <Space size={8}>
            <span style={{ color: "#8c8c8c", fontSize: 13 }}>时间范围</span>
            <Segmented size="small" options={RANGE_OPTIONS} value={hours} onChange={(v) => setHours(Number(v))} />
          </Space>

          <Space size={8}>
            <Tooltip title="业务发生时间：按事件真实发生时刻统计，含历史回放，反映业务节奏；系统决策时间：按系统完成决策的时刻统计，反映系统实际处理节奏。两者差异过大说明存在处理积压或历史数据回放。">
              <span style={{ color: "#8c8c8c", fontSize: 13, cursor: "help" }}>
                统计口径 <InfoCircleOutlined style={{ fontSize: 11 }} />
              </span>
            </Tooltip>
            <Radio.Group
              size="small"
              value={timeBasis}
              optionType="button"
              buttonStyle="solid"
              onChange={(e) => setTimeBasis(e.target.value as TimeBasis)}
            >
              <Radio.Button value="event_time">业务发生时间</Radio.Button>
              <Radio.Button value="decided_at">系统决策时间</Radio.Button>
            </Radio.Group>
          </Space>

          <Space size={12}>
            <Tooltip title={canRead ? "立即重新拉取大盘、实时事件与一致性自检数据" : "当前角色无此权限"}>
              <Button
                size="small"
                icon={<ReloadOutlined />}
                loading={refreshing || dashboard.isFetching}
                onClick={() => void refreshAll()}
              >
                刷新
              </Button>
            </Tooltip>
            <Space size={6}>
              <Tooltip title="开启后大盘与一致性自检每 5 秒自动刷新（实时事件列表固定每 3 秒刷新）">
                <Switch size="small" checked={autoRefresh} onChange={setAutoRefresh} />
              </Tooltip>
              <span style={{ fontSize: 13, color: "#8c8c8c" }}>自动刷新（每 5 秒）</span>
            </Space>
          </Space>

          <span style={{ fontSize: 12, color: "#8c8c8c" }}>
            统计粒度：每 {bucketMinutes} 分钟一个时间桶
            {data ? ` · 数据窗口 ${fmtTime(data.window.from)} ~ ${fmtTime(data.window.to)}` : ""}
          </span>
        </Space>
      </Card>

      {/* 加载 / 错误 / 正常 */}
      {dashboard.isLoading ? (
        <Card size="small">
          <Skeleton active paragraph={{ rows: 8 }} />
        </Card>
      ) : dashboard.error ? (
        <Alert
          type="error"
          showIcon
          message="大盘数据加载失败"
          description={apiErrorMessage(dashboard.error)}
          action={<Button size="small" onClick={() => void refreshAll()}>重试</Button>}
        />
      ) : !data ? (
        <Card size="small">
          <Empty description="所选条件下暂无大盘数据" />
        </Card>
      ) : (
        <>
          {/* 口径说明 */}
          <Alert
            style={{ marginBottom: 16 }}
            type="info"
            showIcon
            message={
              <span>
                统计口径：{data.window.timeBasisNote}
                <span style={{ color: "#8c8c8c" }}>
                  （timeBasis={data.window.timeBasis}
                  {data.window.environment ? ` · 环境 ${data.window.environment}` : " · 全环境"} · 最近 {data.window.hours} 小时）
                </span>
              </span>
            }
            description={
              <ul style={{ margin: 0, paddingLeft: 18, lineHeight: 1.9 }}>
                {Object.entries(data.scopeNotes || {}).map(([key, note]) => (
                  <li key={key}>
                    <b>{SCOPE_LABEL[key] ?? key}</b>：{note}
                  </li>
                ))}
              </ul>
            }
          />

          {/* 核心指标卡片 */}
          <Row gutter={[16, 16]}>
            <Col xs={24} sm={12} lg={8}>
              <MetricCard
                title="有效接入事件数"
                note={data.scopeNotes?.eventVolume}
                value={data.cards.totalEvents}
                footer={
                  <>
                    非法请求 <b>{fmtNumber(data.cards.invalidRequests)}</b> 条（另计，不计入事件量）
                  </>
                }
              />
            </Col>

            <Col xs={24} sm={12} lg={8}>
              <MetricCard
                title="初始拦截率"
                note={data.scopeNotes?.rejectRate}
                value={fmtPercent(data.rejectRate)}
                valueStyle={{ color: data.rejectRate === null ? "#8c8c8c" : "#ff4d4f" }}
                footer={
                  <>
                    初始拦截 <b>{fmtNumber(data.cards.rejected)}</b> 条 / 事件总量 {fmtNumber(data.cards.totalEvents)} 条
                  </>
                }
              />
            </Col>

            <Col xs={24} sm={12} lg={8}>
              <MetricCard
                title="待审案件积压"
                note="状态为「待审核（pending）」的案件数，即尚未被审核员领取的积压量；不含审核中与已处置案件。"
                value={data.cards.reviewPending}
                valueStyle={{ color: "#fa8c16" }}
                footer={
                  <>
                    审核中 <b>{fmtNumber(data.cards.reviewing)}</b> 件（已被领取、尚未出具结论）
                  </>
                }
              />
            </Col>

            <Col xs={24} sm={12} lg={8}>
              <MetricCard
                title="二次验证总数"
                note={data.scopeNotes?.challengeRate}
                value={data.cards.challengeTotal}
                footer="所选窗口内创建的挑战任务总数（验证通过 / 失败 / 超时均计入）"
              />
            </Col>

            <Col xs={24} sm={12} lg={8}>
              <MetricCard
                title="挑战通过率"
                note={data.scopeNotes?.challengeRate}
                value={fmtPercent(data.challengeSuccessRate)}
                valueStyle={{ color: data.challengeSuccessRate === null ? "#8c8c8c" : "#52c41a" }}
                footer="验证通过数 / 挑战总数（最终结果口径，不计入初始拦截率分母）"
              />
            </Col>

            <Col xs={24} sm={12} lg={8}>
              <Card size="small" style={{ height: "100%" }}>
                <Tooltip title={data.scopeNotes?.protectedAmount}>
                  <span style={{ borderBottom: "1px dashed #d9d9d9", cursor: "help", color: "rgba(0,0,0,0.45)", fontSize: 14 }}>
                    预估挽回资损 <InfoCircleOutlined style={{ fontSize: 11, color: "#bfbfbf" }} />
                  </span>
                </Tooltip>
                <Tag color="warning" style={{ marginLeft: 8, marginInlineEnd: 0 }}>
                  估算值，非实际挽回
                </Tag>
                <div style={{ marginTop: 8 }}>
                  {data.protectedAmount.length === 0 ? (
                    <span style={{ color: "#8c8c8c", fontSize: 13 }}>所选窗口内无被拦截的业务单据</span>
                  ) : (
                    data.protectedAmount.map((row) => (
                      <div key={row.currency} style={{ fontSize: 20, fontWeight: 600, color: "#d4380d", lineHeight: 1.5 }}>
                        {fmtMoney(row.amount, row.currency)}
                        <span style={{ fontSize: 12, fontWeight: 400, color: "#8c8c8c", marginLeft: 8 }}>
                          {row.currency} · {row.documentCount} 张单据
                        </span>
                      </div>
                    ))
                  )}
                </div>
                <div style={{ marginTop: 6, fontSize: 12, color: "#8c8c8c" }}>
                  按被拦截/取消的订单、券、退款单据面值估算，按币种分列不相加，不代表已实际挽回金额。
                </div>
              </Card>
            </Col>
          </Row>

          {/* 延迟与一致性 */}
          <Row gutter={[16, 16]} style={{ marginTop: 16 }}>
            <Col xs={24} lg={12}>
              <Card
                size="small"
                style={{ height: "100%" }}
                title="决策延迟分位"
                extra={
                  <Tooltip title="所选窗口内所有已完成决策的端到端耗时（含特征计算、规则、模型与仲裁）分位数。P95/P99 用于判断长尾抖动。">
                    <span style={{ fontSize: 12, color: "#8c8c8c", cursor: "help" }}>
                      口径说明 <InfoCircleOutlined />
                    </span>
                  </Tooltip>
                }
              >
                <Row gutter={16}>
                  <Col span={8}>
                    <Statistic title="P50 中位" value={fmtNumber(latency?.p50Ms ?? null)} suffix="ms" />
                  </Col>
                  <Col span={8}>
                    <Statistic title="P95" value={fmtNumber(latency?.p95Ms ?? null)} suffix="ms" valueStyle={{ color: "#fa8c16" }} />
                  </Col>
                  <Col span={8}>
                    <Statistic title="P99 长尾" value={fmtNumber(latency?.p99Ms ?? null)} suffix="ms" valueStyle={{ color: "#cf1322" }} />
                  </Col>
                </Row>
                <div style={{ marginTop: 8, fontSize: 12, color: "#8c8c8c" }}>
                  "—" 表示样本为空，无法计算分位数。
                </div>
              </Card>
            </Col>

            <Col xs={24} lg={12}>
              <Card
                size="small"
                style={{ height: "100%" }}
                title="数据一致性自检"
                extra={
                  consistency.isLoading ? null : cons ? (
                    <Badge
                      status={cons.healthy ? "success" : "error"}
                      text={cons.healthy ? "自检通过" : "存在异常"}
                    />
                  ) : null
                }
              >
                {consistency.isLoading ? (
                  <Skeleton active paragraph={{ rows: 4 }} />
                ) : consistency.error ? (
                  <Alert type="error" showIcon message="一致性自检加载失败" description={apiErrorMessage(consistency.error)} />
                ) : !cons ? (
                  <Empty description="暂无自检数据" />
                ) : (
                  <>
                    <div className="kv-grid">
                      <span className="k">接入事件数（{hours} 小时）</span>
                      <span>{fmtNumber(cons.events)}</span>
                      <span className="k">已完成决策数</span>
                      <span>{fmtNumber(cons.decisions)}</span>
                      <span className="k">缺失证据的决策</span>
                      <span style={{ color: cons.missingEvidence > 0 ? "#cf1322" : undefined, fontWeight: cons.missingEvidence > 0 ? 600 : undefined }}>
                        {fmtNumber(cons.missingEvidence)}
                      </span>
                      <span className="k">Outbox 待投递</span>
                      <span style={{ color: cons.outboxPending > 0 ? "#fa8c16" : undefined }}>{fmtNumber(cons.outboxPending)}</span>
                      <span className="k">Outbox 投递失败</span>
                      <span style={{ color: cons.outboxFailed > 0 ? "#cf1322" : undefined, fontWeight: cons.outboxFailed > 0 ? 600 : undefined }}>
                        {fmtNumber(cons.outboxFailed)}
                      </span>
                    </div>
                    {!cons.healthy && (
                      <Alert
                        style={{ marginTop: 10 }}
                        type="warning"
                        showIcon
                        message="自检未通过"
                        description="存在缺失证据的决策或投递失败的 Outbox 记录，请前往「审计与运行」页面排查，必要时重试投递。"
                      />
                    )}
                  </>
                )}
              </Card>
            </Col>
          </Row>

          {/* 趋势折线 */}
          <Card
            size="small"
            style={{ marginTop: 16 }}
            title="决策趋势（按时间桶）"
            extra={
              <span style={{ fontSize: 12, color: "#8c8c8c" }}>
                左轴为事件条数，右轴为初始拦截率 · 可拖动底部缩放条查看细节
              </span>
            }
          >
            <TrendChart data={data.trend} />
          </Card>

          {/* 分布环形图 */}
          <Row gutter={[16, 16]} style={{ marginTop: 16 }}>
            <Col xs={24} lg={12}>
              <Card
                size="small"
                style={{ height: "100%" }}
                title="风险等级分布"
                extra={
                  <Tooltip title="按初始决策给出的风险等级（低/中/高）统计事件占比，阈值由生效策略的 thresholds 配置决定。">
                    <span style={{ fontSize: 12, color: "#8c8c8c", cursor: "help" }}>
                      口径说明 <InfoCircleOutlined />
                    </span>
                  </Tooltip>
                }
              >
                <DistributionPie data={riskPie} height={260} emptyText="所选窗口内暂无风险等级数据" />
              </Card>
            </Col>
            <Col xs={24} lg={12}>
              <Card
                size="small"
                style={{ height: "100%" }}
                title="决策结果分布"
                extra={
                  <Tooltip title="初始决策四分类占比：Pass 放行 / Challenge 二次验证 / Review 转人工审核 / Reject 拦截。同一事件仅计一次初始决策。">
                    <span style={{ fontSize: 12, color: "#8c8c8c", cursor: "help" }}>
                      口径说明 <InfoCircleOutlined />
                    </span>
                  </Tooltip>
                }
              >
                <DistributionPie data={decisionPie} height={260} emptyText="所选窗口内暂无决策数据" />
              </Card>
            </Col>
          </Row>

          {/* 规则命中排行榜 */}
          <Card
            size="small"
            style={{ marginTop: 16 }}
            title="规则命中排行榜（Top 10）"
            extra={
              <Tooltip title={data.scopeNotes?.ruleRanking}>
                <span style={{ fontSize: 12, color: "#8c8c8c", cursor: "help" }}>
                  口径说明 <InfoCircleOutlined />
                </span>
              </Tooltip>
            }
          >
            <RuleRankingChart data={data.ruleRanking} />
            {data.ruleRanking.length > 0 && (
              <>
                <Alert
                  style={{ margin: "12px 0" }}
                  type="info"
                  showIcon
                  message="按去重事件的命中次数统计，一次事件可命中多条规则，命中次数之和可能大于事件量。"
                />
                <Table<RuleRankRow>
                  rowKey="code"
                  size="small"
                  columns={ruleColumns}
                  dataSource={data.ruleRanking.slice(0, 10)}
                  pagination={{ pageSize: 10, size: "small", hideOnSinglePage: true }}
                  scroll={{ x: 760 }}
                />
              </>
            )}
          </Card>

          {/* 实时事件滚屏 */}
          <Card
            size="small"
            style={{ marginTop: 16 }}
            title="实时事件滚屏"
            extra={
              <span style={{ fontSize: 12, color: "#8c8c8c" }}>
                <Badge status="processing" style={{ marginRight: 6 }} />
                最近 40 条决策 · 每 3 秒自动刷新
              </span>
            }
          >
            {recent.isLoading ? (
              <Skeleton active paragraph={{ rows: 6 }} />
            ) : recent.error ? (
              <Alert type="error" showIcon message="实时事件加载失败" description={apiErrorMessage(recent.error)} />
            ) : (recent.data?.items?.length ?? 0) === 0 ? (
              <Empty description="暂无实时决策事件，可在事件仿真或调用方提交事件后查看" />
            ) : (
              <div className="scroll-list">
                <Table<RecentDecisionRow>
                  rowKey="decisionId"
                  size="small"
                  columns={recentColumns}
                  dataSource={recent.data?.items ?? []}
                  pagination={false}
                  scroll={{ x: 900 }}
                />
              </div>
            )}
          </Card>
        </>
      )}
    </div>
  );
}
