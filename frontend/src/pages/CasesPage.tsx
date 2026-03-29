/**
 * 审核工作台（/cases）—— 面向风控审核员。
 *
 * 解决的问题：把「系统判定 → 冻结证据 → 人工研判 → 业务处置 → 审计留痕」闭环收敛到一个页面，
 * 审核员无需切换系统即可完成领取、查证与处置。
 *
 * 数据口径：
 *  - 左侧列表来自 GET /cases，服务端按 priority 升序、创建时间倒序返回，分页参数 page/page_size；
 *  - 右侧「冻结证据」（evidenceFrozen）是**决策当刻**的证据快照，与「实时画像」可能不同，两者分区展示；
 *  - 处置动作最终状态以服务端为准：success=已执行 / skipped=不适用（如订单已支付不能取消）/ failed=失败（案件不置为已处置）。
 */
import { useEffect, useMemo, useState } from "react";
import type { ComponentProps } from "react";
import axios from "axios";
import {
  Alert, Button, Card, Checkbox, Collapse, DatePicker, Descriptions, Divider, Empty, Input, Modal, Radio, Select, Skeleton, Space, Table, Tabs, Tag, Timeline, Tooltip, Typography,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { Dayjs } from "dayjs";
import { api, apiErrorMessage } from "../api/client";
import { notify } from "../api/notify";
import { useSession } from "../store/session";
import { DecisionTag, RiskLevelTag, SeverityTag, StatusTag } from "../components/DecisionTag";
import FeatureSnapshotTable from "../components/FeatureSnapshotTable";
import GraphView from "../components/GraphView";
import type { GraphEdge, GraphNode } from "../components/GraphView";
import LlmReviewPanel from "../components/LlmReviewPanel";
import { fmtTime } from "../utils/format";
import {
  CASE_STATUS_LABEL, CONCLUSION_OPTIONS, DECISION_LABEL, DISPOSAL_ACTION_LABEL, ENTITY_TYPE_LABEL,
  EVENT_TYPE_LABEL, LIST_TYPE_LABEL, RISK_LEVEL_LABEL,
} from "../types";
import type { CaseActionRow, CaseDetail, CaseListItem, RuleHit, UserProfile } from "../types";

/* ------------------------------------------------------------------ 常量 */

const CONCLUSION_LABEL: Record<string, string> = Object.fromEntries(
  CONCLUSION_OPTIONS.map((option) => [option.value, option.label] as const)
);

const RISK_LEVEL_OPTIONS = Object.entries(RISK_LEVEL_LABEL).map(([value, label]) => ({ value, label }));
const EVENT_TYPE_OPTIONS = Object.entries(EVENT_TYPE_LABEL).map(([value, label]) => ({ value, label }));
const CASE_STATUS_OPTIONS = Object.entries(CASE_STATUS_LABEL).map(([value, label]) => ({ value, label }));
const DECISION_OPTIONS = Object.entries(DECISION_LABEL).map(([value, label]) => ({ value, label }));
const DISPOSAL_ACTION_OPTIONS = Object.entries(DISPOSAL_ACTION_LABEL).map(([value, label]) => ({ value, label }));

/** 需要显式填写实体值的动作；未填写时服务端会直接把该动作记为失败 */
const ACTION_NEEDS_TARGET = new Set([
  "blacklist_user", "blacklist_ip", "blacklist_address", "blacklist_phone", "ban_device",
]);

const ACTION_TARGET_TYPE: Record<string, string> = {
  pass_action: "event", reject_action: "event", cancel_order: "order", reject_refund: "refund",
  approve_refund: "refund", blacklist_user: "user", ban_device: "device", blacklist_ip: "ip",
  blacklist_address: "address", blacklist_phone: "phone", revoke_coupon: "coupon",
  freeze_account: "user",
};

/** 业务单据由服务端按事件关联解析的动作，前端无需填写实体值 */
const ACTION_USES_EVENT_CONTEXT = new Set([
  "cancel_order", "reject_refund", "approve_refund", "revoke_coupon", "freeze_account",
]);

const ACTION_STATUS_LABEL: Record<string, string> = {
  pending: "待执行", running: "执行中", success: "成功", failed: "失败", skipped: "不适用（已跳过）",
};

const TIMELINE_ACTION_LABEL: Record<string, string> = {
  created: "系统自动建案",
  claimed: "领取案件",
  released: "释放案件",
  transferred: "转派案件",
  disposed: "提交处置结论",
  dispose_partial_failed: "处置部分失败",
  archived: "归档案件",
};

const TIMELINE_ACTION_COLOR: Record<string, string> = {
  created: "blue", claimed: "blue", released: "gray", transferred: "purple",
  disposed: "green", dispose_partial_failed: "red", archived: "gray",
};

const ACCOUNT_STATUS_LABEL: Record<string, string> = {
  active: "正常", normal: "正常", frozen: "已冻结", banned: "已封禁", closed: "已注销",
};

const GRAPH_KIND_LABEL: Record<string, string> = {
  ...ENTITY_TYPE_LABEL, order: "订单", coupon: "优惠券", refund: "退款单", payment: "支付单",
};

/** 图谱实体类型可选范围（与 GET /graph/neighbors 的 entityType 对齐） */
const GRAPH_ENTITY_TYPES = ["user", "device", "ip", "address", "phone"];

/* ------------------------------------------------------------------ 类型 */

interface CaseListResponse {
  total: number;
  page: number;
  pageSize: number;
  items: CaseListItem[];
}

interface CaseFilters {
  riskLevel?: string;
  eventType?: string;
  status?: string;
  decision?: string;
  keyword: string;
  range: [Dayjs, Dayjs] | null;
}

interface ListEvidenceRow {
  listType?: string;
  entityType?: string;
  entityValue?: string;
  reason?: string | null;
  effectiveFrom?: string | null;
  effectiveTo?: string | null;
}

interface ModelContribution {
  feature?: string;
  value?: number;
  baseline?: number;
  contribution?: number;
  globalImportance?: number;
}

interface ModelEvidence {
  status?: string;
  score?: number | null;
  version?: string | null;
  featureVersion?: string;
  explanation?: ModelContribution[];
  durationMs?: number;
  error?: string | null;
}

interface CaseHistoryRow {
  caseNo?: string;
  eventType?: string;
  riskLevel?: string;
  decision?: string;
  conclusion?: string | null;
  createdAt?: string;
}

interface NeighborsResponse {
  root?: string | null;
  nodes?: GraphNode[];
  edges?: GraphEdge[];
  truncated?: boolean;
  note?: string | null;
  depth?: number;
}

interface RingEntity {
  kind?: string;
  value?: string;
  count?: number;
  sources?: string[];
}

interface RingCandidate {
  userId: string;
  userValue?: string;
  sharedCount: number;
  sharedEntities?: RingEntity[];
}

interface RingsResponse {
  entity?: string;
  minShared?: number;
  candidates?: RingCandidate[];
  note?: string;
}

interface EventDetailResponse {
  eventId: string;
  eventType?: string;
  challengeId?: string | null;
  businessState?: Record<string, unknown> | null;
}

interface DisposalOutcome {
  actionType?: string;
  applied?: boolean;
  status?: string;
  detail?: Record<string, unknown>;
  attempts?: number;
  targetType?: string | null;
  targetValue?: string | null;
  idempotentReplay?: boolean;
}

interface DisposalActionInput {
  actionType: string;
  targetType: string;
  targetValue?: string;
}

interface DisposalPayload {
  conclusion: string;
  note: string;
  confirmed: boolean;
  actions: DisposalActionInput[];
  context?: Record<string, string>;
}

interface DisposalFeedback {
  kind: "success" | "partial_failure" | "error";
  message: string;
  outcomes: DisposalOutcome[];
}

interface ApiErrorInfo {
  status: number | null;
  code: string | null;
  message: string;
  detail: Record<string, unknown> | null;
}

/* ------------------------------------------------------------------ 工具 */

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function pickString(record: Record<string, unknown>, key: string): string | undefined {
  const value = record[key];
  return typeof value === "string" && value !== "" ? value : undefined;
}

function formatScalar(value: unknown): string {
  if (value === null || value === undefined) return "null";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  if (Array.isArray(value)) return value.map((item) => formatScalar(item)).join(",");
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

function readApiError(error: unknown): ApiErrorInfo {
  if (axios.isAxiosError(error)) {
    const body = asRecord(error.response?.data);
    const inner = asRecord(body.error);
    const detail = asRecord(inner.detail);
    return {
      status: error.response?.status ?? null,
      code: typeof inner.code === "string" ? inner.code : null,
      message: typeof inner.message === "string" && inner.message ? inner.message : error.message,
      detail: Object.keys(detail).length ? detail : null,
    };
  }
  return { status: null, code: null, message: apiErrorMessage(error), detail: null };
}

/**
 * 处置部分失败：兼容「error.code」与「error.detail.code」两种包装
 * （后端 routes_cases 当前把 DISPOSAL_PARTIAL_FAILURE 放在 error.detail.code，外层为 RISK_ERROR）。
 */
function readPartialFailure(
  info: ApiErrorInfo
): { outcomes: DisposalOutcome[]; caseDetail: CaseDetail | null } | null {
  const outer = info.detail;
  if (!outer) return null;
  const inner = asRecord(outer.detail);
  const codes = [
    info.code,
    typeof outer.code === "string" ? outer.code : null,
    typeof inner.code === "string" ? inner.code : null,
  ];
  if (!codes.includes("DISPOSAL_PARTIAL_FAILURE")) return null;
  const rawActions = inner.actions ?? outer.actions;
  const outcomes = Array.isArray(rawActions) ? (rawActions as DisposalOutcome[]) : [];
  const caseDetail = outer.case && typeof outer.case === "object" ? (outer.case as CaseDetail) : null;
  return { outcomes, caseDetail };
}

function outcomeFromActionRow(row: CaseActionRow): DisposalOutcome {
  const result = asRecord(row.result);
  return {
    actionType: row.actionType,
    applied: typeof result.applied === "boolean" ? result.applied : undefined,
    status: row.status,
    detail: asRecord(result.detail),
    attempts: row.attempts,
    targetType: row.targetType,
    targetValue: row.targetValue,
    idempotentReplay: false,
  };
}

function outcomeReason(outcome: DisposalOutcome): string | null {
  const reason = outcome.detail?.reason;
  if (typeof reason === "string" && reason) return reason;
  return null;
}

function outcomeStatus(outcome: DisposalOutcome): string {
  if (outcome.status) return outcome.status;
  if (outcome.applied === false) return "skipped";
  if (outcome.applied === true) return "success";
  return "pending";
}

/* ------------------------------------------------------------------ 小组件 */

type GuardedButtonProps = ComponentProps<typeof Button> & { allowed: boolean; tip: string };

/** 无权限时禁用并说明原因（服务端仍会做最终校验，403 由错误区展示） */
function GuardedButton({ allowed, tip, ...rest }: GuardedButtonProps) {
  if (allowed) return <Button {...rest} />;
  return (
    <Tooltip title={tip}>
      <span style={{ display: "inline-block" }}>
        <Button {...rest} disabled />
      </span>
    </Tooltip>
  );
}

function OutcomeStatusTag({ outcome }: { outcome: DisposalOutcome }) {
  return <StatusTag value={outcomeStatus(outcome)} labels={ACTION_STATUS_LABEL} />;
}

function ContributionBar({ value, max }: { value: number; max: number }) {
  const percent = max > 0 ? Math.min(100, (Math.abs(value) / max) * 100) : 0;
  const positive = value >= 0;
  return (
    <Space size={6} style={{ minWidth: 160 }}>
      <div style={{ width: 90, height: 8, background: "#f0f0f0", borderRadius: 4, overflow: "hidden" }}>
        <div style={{ width: percent + "%", height: "100%", background: positive ? "#ff4d4f" : "#52c41a" }} />
      </div>
      <span className="mono" style={{ color: positive ? "#cf1322" : "#389e0d", minWidth: 56, textAlign: "right" }}>
        {(positive ? "+" : "") + value.toFixed(2)}
      </span>
    </Space>
  );
}

function ActionOutcomeList({ outcomes }: { outcomes: DisposalOutcome[] }) {
  if (outcomes.length === 0) return <span>无动作执行记录</span>;
  return (
    <ul style={{ paddingLeft: 18, margin: 0 }}>
      {outcomes.map((outcome, index) => {
        const reason = outcomeReason(outcome);
        const status = outcomeStatus(outcome);
        return (
          <li key={(outcome.actionType ?? "action") + "-" + index} style={{ marginBottom: 4 }}>
            <Space size={6} wrap>
              <span>{DISPOSAL_ACTION_LABEL[outcome.actionType ?? ""] ?? outcome.actionType ?? "未知动作"}</span>
              <OutcomeStatusTag outcome={outcome} />
              {outcome.targetValue ? <span className="mono">目标：{outcome.targetValue}</span> : null}
              {outcome.attempts ? <span style={{ color: "#8c8c8c" }}>第 {outcome.attempts} 次尝试</span> : null}
              {outcome.idempotentReplay ? <Tag color="purple">幂等重放</Tag> : null}
            </Space>
            {reason ? (
              <div style={{ fontSize: 12, color: status === "failed" ? "#cf1322" : "#8c8c8c" }}>{reason}</div>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

function RuleHitsTable({ hits }: { hits: RuleHit[] }) {
  const columns: ColumnsType<RuleHit> = [
    { title: "规则编码", dataIndex: "code", width: 150, render: (v: string) => <span className="mono">{v}</span> },
    { title: "规则名称", dataIndex: "name", width: 180, ellipsis: true },
    { title: "严重级别", dataIndex: "severity", width: 100, render: (v: string) => <SeverityTag value={v} /> },
    { title: "分值贡献", dataIndex: "score", width: 90, render: (v: number) => <span className="mono">+{v}</span> },
    {
      title: "条件表达式", dataIndex: "conditionExpr", width: 280,
      render: (v: string) => (
        <Tooltip title={v}>
          <span className="mono" style={{ fontSize: 11 }}>{v}</span>
        </Tooltip>
      ),
    },
    {
      title: "实际取值", dataIndex: "actualValues",
      render: (values: Record<string, unknown>) => {
        const entries = Object.entries(values ?? {});
        if (entries.length === 0) return <span style={{ color: "#8c8c8c" }}>-</span>;
        return (
          <Space size={4} wrap>
            {entries.map(([key, value]) => (
              <Tooltip key={key} title={key + "=" + formatScalar(value)}>
                <Tag className="mono" style={{ marginInlineEnd: 0, fontSize: 11 }}>
                  {key}={formatScalar(value)}
                </Tag>
              </Tooltip>
            ))}
          </Space>
        );
      },
    },
    {
      title: "触发原因", dataIndex: "reason", width: 240,
      render: (v: string) => (
        <Tooltip title={v}>
          <span style={{ fontSize: 12 }}>{v}</span>
        </Tooltip>
      ),
    },
  ];
  if (hits.length === 0) return <Empty description="本案件没有命中的规则" />;
  return (
    <Table<RuleHit>
      rowKey={(row) => row.code + "-" + row.ruleId}
      size="small"
      columns={columns}
      dataSource={hits}
      pagination={false}
      scroll={{ x: 1100 }}
    />
  );
}

function ModelEvidenceBlock({ evidence }: { evidence: ModelEvidence | null }) {
  if (!evidence) return <Empty description="该决策没有模型证据（可能未启用模型）" />;
  const explanation = evidence.explanation ?? [];
  const maxContribution = explanation.reduce((acc, item) => Math.max(acc, Math.abs(item.contribution ?? 0)), 0);
  const columns: ColumnsType<ModelContribution> = [
    { title: "特征", dataIndex: "feature", width: 220, render: (v?: string) => <span className="mono">{v ?? "-"}</span> },
    { title: "实际取值", dataIndex: "value", width: 110, render: (v?: number) => (v === undefined ? "-" : String(v)) },
    { title: "基线值", dataIndex: "baseline", width: 110, render: (v?: number) => (v === undefined ? "-" : String(v)) },
    {
      title: "贡献度（正=提升风险）", dataIndex: "contribution", width: 220,
      render: (v?: number) => (v === undefined ? "-" : <ContributionBar value={v} max={maxContribution} />),
    },
    {
      title: "全局重要度", dataIndex: "globalImportance", width: 110,
      render: (v?: number) => (v === undefined ? "-" : v.toFixed(4)),
    },
  ];
  return (
    <Space direction="vertical" size={12} style={{ width: "100%" }}>
      {evidence.status !== "ok" ? (
        <Alert
          type="error"
          showIcon
          message={"模型不可用：status = " + (evidence.status ?? "unknown")}
          description={
            <div>
              <div>{evidence.error || "模型未发布或推理失败，本次决策未采用模型分值（分值来源字段会标注实际来源）。"}</div>
              <div style={{ marginTop: 4, color: "#8c8c8c" }}>
                处置时不应把模型结论作为唯一依据，请以规则命中、名单与实时画像为准。
              </div>
            </div>
          }
        />
      ) : null}
      <Descriptions
        size="small"
        bordered
        column={3}
        items={[
          {
            key: "status", label: "状态",
            children: evidence.status === "ok" ? <Tag color="green">ok</Tag> : <Tag color="red">{evidence.status ?? "-"}</Tag>,
          },
          { key: "version", label: "模型版本", children: <span className="mono">{evidence.version ?? "-"}</span> },
          {
            key: "score", label: "模型分",
            children: evidence.score === null || evidence.score === undefined ? "-" : evidence.score.toFixed(2),
          },
          { key: "featureVersion", label: "特征版本", children: <span className="mono">{evidence.featureVersion ?? "-"}</span> },
          {
            key: "duration", label: "推理耗时",
            children: typeof evidence.durationMs === "number" ? evidence.durationMs.toFixed(1) + " ms" : "-",
          },
          { key: "error", label: "错误信息", children: evidence.error || "-" },
        ]}
      />
      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
        贡献度由「遮挡法」局部解释得出：把该特征替换为训练基线后的分数变化，正值表示该特征抬高了风险分。
      </Typography.Text>
      {explanation.length === 0 ? (
        <Empty description="没有可用的模型解释数据" />
      ) : (
        <Table<ModelContribution>
          rowKey={(row) => row.feature ?? ""}
          size="small"
          columns={columns}
          dataSource={explanation}
          pagination={false}
        />
      )}
    </Space>
  );
}

function ProfileBlock({ profile }: { profile?: UserProfile }) {
  if (!profile) return <Empty description="暂无实时画像数据" />;
  const facts = profile.facts ?? { exists: false };
  const behaviour = facts.behaviour;
  const inferences = profile.inferences ?? {};
  const listMemberships = facts.listMemberships ?? [];
  const historyCases = (facts.cases ?? []) as CaseHistoryRow[];
  const recentDecisions = facts.recentDecisions ?? [];

  const behaviourItems = behaviour
    ? [
        { key: "decisionCount", label: "决策次数", value: behaviour.decisionCount },
        { key: "rejectedCount", label: "被拦截次数", value: behaviour.rejectedCount },
        { key: "caseCount", label: "历史案件数", value: behaviour.caseCount },
        { key: "confirmedFraudCases", label: "已确认违规", value: behaviour.confirmedFraudCases },
        { key: "orderCount", label: "订单数", value: behaviour.orderCount },
        { key: "paidOrderCount", label: "已支付订单", value: behaviour.paidOrderCount },
        { key: "refundApplyCount", label: "退款申请数", value: behaviour.refundApplyCount },
        { key: "refundSuccessCount", label: "退款成功数", value: behaviour.refundSuccessCount },
        { key: "couponGrantedCount", label: "已发放优惠券", value: behaviour.couponGrantedCount },
      ]
    : [];

  return (
    <Space direction="vertical" size={12} style={{ width: "100%" }}>
      <Card size="small" type="inner" title={<Space size={8}>事实<Tag color="blue">来自业务与决策数据</Tag></Space>}>
        {facts.exists === false ? (
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 8 }}
            message="该用户没有档案记录，可能为未注册或已清理账号"
          />
        ) : null}
        <Descriptions
          size="small"
          bordered
          column={2}
          items={[
            { key: "userId", label: "用户 ID", children: <span className="mono">{profile.userId}</span> },
            { key: "nickname", label: "昵称", children: facts.nickname || "-" },
            {
              key: "accountAgeDays", label: "账号年龄",
              children: facts.accountAgeDays === undefined ? "-" : facts.accountAgeDays + " 天",
            },
            { key: "registerSource", label: "注册来源", children: facts.registerSource || "-" },
            { key: "registeredAt", label: "注册时间", children: fmtTime(facts.registeredAt) },
            { key: "registerIp", label: "注册 IP", children: <span className="mono">{facts.registerIp || "-"}</span> },
            {
              key: "registerDeviceId", label: "注册设备",
              children: <span className="mono">{facts.registerDeviceId || "-"}</span>,
            },
            {
              key: "accountStatus", label: "账号状态",
              children: facts.accountStatus
                ? (
                  <Tag color={facts.accountStatus === "normal" ? "green" : "red"}>
                    {ACCOUNT_STATUS_LABEL[facts.accountStatus] ?? facts.accountStatus}
                  </Tag>
                )
                : "-",
            },
            { key: "phone", label: "手机号", children: facts.phone || "-" },
            { key: "email", label: "邮箱", children: facts.email || "-" },
            {
              key: "riskTags", label: "风险标签", span: 2,
              children: (facts.riskTags ?? []).length
                ? (facts.riskTags ?? []).map((tag) => <Tag key={tag} color="volcano">{tag}</Tag>)
                : "-",
            },
          ]}
        />
        <Divider style={{ margin: "12px 0 8px" }} orientation="left" plain>行为统计</Divider>
        {behaviourItems.length === 0 ? (
          <Empty description="暂无行为统计数据" />
        ) : (
          <Descriptions
            size="small"
            column={3}
            items={behaviourItems.map((item) => ({
              key: item.key,
              label: item.label,
              children: <span className="mono">{item.value}</span>,
            }))}
          />
        )}
        <Divider style={{ margin: "12px 0 8px" }} orientation="left" plain>名单归属</Divider>
        {listMemberships.length === 0 ? (
          <Empty description="该用户未命中任何名单" />
        ) : (
          <Table
            rowKey={(row) => row.listType + "-" + row.entityType + "-" + row.entityValue}
            size="small"
            pagination={false}
            dataSource={listMemberships}
            columns={[
              {
                title: "名单类型", dataIndex: "listType", width: 100,
                render: (v: string) => (
                  <Tag color={v === "black" ? "red" : v === "white" ? "green" : "orange"}>
                    {LIST_TYPE_LABEL[v] ?? v}
                  </Tag>
                ),
              },
              { title: "实体", dataIndex: "entityValue", render: (v: string) => <span className="mono">{v}</span> },
              { title: "原因", dataIndex: "reason", ellipsis: true, render: (v?: string | null) => v || "-" },
              { title: "生效截止", dataIndex: "effectiveTo", width: 160, render: (v?: string | null) => fmtTime(v) },
            ]}
          />
        )}
        <Divider style={{ margin: "12px 0 8px" }} orientation="left" plain>历史案件（最近 20 条）</Divider>
        {historyCases.length === 0 ? (
          <Empty description="该用户暂无历史案件" />
        ) : (
          <Table<CaseHistoryRow>
            rowKey={(row) => row.caseNo ?? String(row.createdAt)}
            size="small"
            pagination={{ pageSize: 5, size: "small", showSizeChanger: false }}
            dataSource={historyCases}
            columns={[
              { title: "案件号", dataIndex: "caseNo", width: 150, render: (v?: string) => <span className="mono">{v}</span> },
              { title: "场景", dataIndex: "eventType", width: 110, render: (v?: string) => (v ? EVENT_TYPE_LABEL[v] ?? v : "-") },
              { title: "风险等级", dataIndex: "riskLevel", width: 90, render: (v?: string) => <RiskLevelTag value={v} /> },
              { title: "决策", dataIndex: "decision", width: 100, render: (v?: string) => <DecisionTag value={v} /> },
              {
                title: "结论", dataIndex: "conclusion", width: 140,
                render: (v?: string | null) =>
                  v ? <Tag color={v === "confirmed_fraud" ? "red" : "default"}>{CONCLUSION_LABEL[v] ?? v}</Tag> : "-",
              },
              { title: "创建时间", dataIndex: "createdAt", width: 160, render: (v?: string) => fmtTime(v) },
            ]}
          />
        )}
        <Divider style={{ margin: "12px 0 8px" }} orientation="left" plain>最近决策（最近 15 条）</Divider>
        {recentDecisions.length === 0 ? (
          <Empty description="该用户暂无决策记录" />
        ) : (
          <Table
            rowKey={(row) => row.eventId}
            size="small"
            pagination={false}
            dataSource={recentDecisions}
            columns={[
              { title: "事件 ID", dataIndex: "eventId", width: 200, render: (v: string) => <span className="mono">{v}</span> },
              { title: "场景", dataIndex: "eventType", width: 110, render: (v: string) => EVENT_TYPE_LABEL[v] ?? v },
              { title: "决策", dataIndex: "decision", width: 100, render: (v: string) => <DecisionTag value={v} /> },
              { title: "风险等级", dataIndex: "riskLevel", width: 90, render: (v: string) => <RiskLevelTag value={v} /> },
              { title: "分值", dataIndex: "finalScore", width: 80, render: (v: number) => v.toFixed(1) },
              { title: "决策时间", dataIndex: "decidedAt", width: 160, render: (v: string) => fmtTime(v) },
            ]}
          />
        )}
      </Card>
      <Card size="small" type="inner" title={<Space size={8}>系统推断<Tag color="orange">非既成事实</Tag></Space>}>
        {inferences.disclaimer ? (
          <Alert type="warning" showIcon style={{ marginBottom: 8 }} message={inferences.disclaimer} />
        ) : null}
        <Descriptions
          size="small"
          bordered
          column={1}
          items={[
            {
              key: "riskLevelSuggestion", label: "风险等级建议",
              children: inferences.riskLevelSuggestion ? <RiskLevelTag value={inferences.riskLevelSuggestion} /> : "-",
            },
            {
              key: "basis", label: "推断依据",
              children: (inferences.basis ?? []).length
                ? (
                  <ul style={{ paddingLeft: 18, margin: 0 }}>
                    {(inferences.basis ?? []).map((item, index) => <li key={index}>{item}</li>)}
                  </ul>
                )
                : "-",
            },
            { key: "note", label: "补充说明", children: inferences.note || "-" },
          ]}
        />
      </Card>
      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
        实时画像生成时间：{fmtTime(profile.generatedAt)}（与决策时冻结证据可能不同）
      </Typography.Text>
    </Space>
  );
}

/* ------------------------------------------------------------------ 页面 */

export default function CasesPage() {
  const user = useSession((state) => state.user);
  const can = useSession((state) => state.can);
  const queryClient = useQueryClient();

  const canRead = can("case:read");
  const canClaim = can("case:claim");
  const canDispose = can("case:dispose");
  const canArchive = can("case:archive");
  const canGraph = can("graph:read");

  const [filters, setFilters] = useState<CaseFilters>({ keyword: "", range: null });
  const [onlyMine, setOnlyMine] = useState(false);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [selectedCaseNo, setSelectedCaseNo] = useState<string | null>(null);

  const [conclusion, setConclusion] = useState("");
  const [note, setNote] = useState("");
  const [actionsTouched, setActionsTouched] = useState(false);
  const [selectedActions, setSelectedActions] = useState<string[]>([]);
  const [targetValues, setTargetValues] = useState<Record<string, string>>({});
  const [feedback, setFeedback] = useState<DisposalFeedback | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [claimConflict, setClaimConflict] = useState<string | null>(null);

  const [graphType, setGraphType] = useState("user");
  const [graphValue, setGraphValue] = useState("");
  const [graphDepth, setGraphDepth] = useState(2);
  const [minShared, setMinShared] = useState(2);
  const [ringsParams, setRingsParams] = useState<
    { entityType: string; entityValue: string; minShared: number } | null
  >(null);

  /* ---------------- 列表查询 ---------------- */

  const keyword = filters.keyword.trim();
  const looksLikeCaseNo = /^RC/i.test(keyword);

  const listParams = useMemo(() => {
    const params: Record<string, string | number> = { page, page_size: pageSize };
    if (filters.riskLevel) params.risk_level = filters.riskLevel;
    if (filters.eventType) params.event_type = filters.eventType;
    if (filters.status) params.status = filters.status;
    if (filters.decision) params.decision = filters.decision;
    if (keyword && !looksLikeCaseNo) params.user_id = keyword;
    if (onlyMine && user) params.assignee_id = user.id;
    if (filters.range) {
      params.created_from = filters.range[0].toISOString();
      params.created_to = filters.range[1].toISOString();
    }
    return params;
  }, [page, pageSize, filters, keyword, looksLikeCaseNo, onlyMine, user]);

  const listQuery = useQuery({
    queryKey: ["cases", listParams],
    queryFn: async () => (await api.get<CaseListResponse>("/cases", { params: listParams })).data,
    enabled: canRead,
  });

  const listItems = useMemo(() => {
    const items = listQuery.data?.items ?? [];
    if (!looksLikeCaseNo || !keyword) return items;
    const upper = keyword.toUpperCase();
    return items.filter((item) => item.caseNo.toUpperCase().includes(upper));
  }, [listQuery.data, looksLikeCaseNo, keyword]);

  const statusCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const item of listItems) counts[item.status] = (counts[item.status] ?? 0) + 1;
    return counts;
  }, [listItems]);

  /* ---------------- 详情 / 业务单据 / 图谱查询 ---------------- */

  const detailQuery = useQuery({
    queryKey: ["case", selectedCaseNo],
    queryFn: async () => (await api.get<CaseDetail>("/cases/" + selectedCaseNo)).data,
    enabled: !!selectedCaseNo && canRead,
  });
  const detail = detailQuery.data;

  const eventQuery = useQuery({
    queryKey: ["case-event", detail?.eventId],
    queryFn: async () => (await api.get<EventDetailResponse>("/events/" + detail?.eventId)).data,
    enabled: !!detail?.eventId && canRead,
  });

  const businessState = useMemo(() => asRecord(eventQuery.data?.businessState), [eventQuery.data]);
  const businessIds = useMemo(
    () => ({
      couponId: pickString(businessState, "coupon_id"),
      orderId: pickString(businessState, "order_id"),
      refundId: pickString(businessState, "refund_id"),
      paymentId: pickString(businessState, "payment_id"),
      deviceId: pickString(businessState, "device_id"),
      status: pickString(businessState, "status"),
    }),
    [businessState]
  );

  const neighborsQuery = useQuery({
    queryKey: ["graph-neighbors", graphType, graphValue, graphDepth],
    queryFn: async () =>
      (await api.get<NeighborsResponse>("/graph/neighbors", {
        params: { entityType: graphType, entityValue: graphValue, depth: graphDepth, limit: 200 },
      })).data,
    enabled: canGraph && !!graphValue,
  });

  const ringsQuery = useQuery({
    queryKey: ["graph-rings", ringsParams],
    queryFn: async () => {
      const params = ringsParams;
      if (!params) throw new Error("缺少团伙筛查参数");
      return (await api.get<RingsResponse>("/graph/rings", {
        params: {
          entityType: params.entityType, entityValue: params.entityValue,
          minShared: params.minShared, limit: 50,
        },
      })).data;
    },
    enabled: canGraph && !!ringsParams,
  });

  const graphEntityOptions = useMemo(() => {
    const kinds = new Set<string>(GRAPH_ENTITY_TYPES);
    for (const node of neighborsQuery.data?.nodes ?? []) if (node.kind) kinds.add(node.kind);
    return Array.from(kinds).map((kind) => ({
      value: kind,
      label: (GRAPH_KIND_LABEL[kind] ?? kind) + "（" + kind + "）",
    }));
  }, [neighborsQuery.data]);

  /* ---------------- 处置建议（场景默认动作） ---------------- */

  const suggestActions = (target: CaseDetail | undefined, nextConclusion: string): string[] => {
    if (!target) return [];
    const result = new Set<string>();
    switch (target.eventType) {
      case "login":
        result.add("reject_action");
        break;
      case "coupon_receive":
        result.add("reject_action");
        if (businessIds.couponId) result.add("revoke_coupon");
        break;
      case "order_create":
        result.add("cancel_order");
        break;
      case "order_pay":
        result.add("reject_action");
        break;
      case "after_sale_apply":
        result.add("reject_refund");
        break;
      default:
        break;
    }
    if (nextConclusion === "confirmed_fraud") {
      result.add("blacklist_user");
      const deviceId = businessIds.deviceId ?? target.profile?.facts?.registerDeviceId;
      if (deviceId) result.add("ban_device");
    }
    return Array.from(result);
  };

  const defaultTargets = (target: CaseDetail | undefined): Record<string, string> => {
    if (!target) return {};
    const facts = target.profile?.facts;
    return {
      blacklist_user: target.userId,
      ban_device: businessIds.deviceId ?? facts?.registerDeviceId ?? "",
      blacklist_ip: facts?.registerIp ?? "",
      blacklist_phone: facts?.phone ?? "",
      blacklist_address: "",
    };
  };

  /** 切换案件时重置研判表单，并按场景 + 业务单据给出默认动作建议 */
  useEffect(() => {
    if (!detail?.caseNo) return;
    setConclusion("");
    setNote("");
    setActionsTouched(false);
    setTargetValues(defaultTargets(detail));
    setSelectedActions(suggestActions(detail, ""));
    setFeedback(null);
    setActionError(null);
    setClaimConflict(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detail?.caseNo]);

  /** 切换案件时把图谱中心实体重置为该案件的用户 */
  useEffect(() => {
    if (!detail?.caseNo) return;
    setGraphType("user");
    setGraphValue(detail.userId);
    setGraphDepth(2);
    setMinShared(2);
    setRingsParams(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detail?.caseNo]);

  const applyConclusion = (next: string) => {
    setConclusion(next);
    if (!detail) return;
    if (!actionsTouched) {
      setSelectedActions(suggestActions(detail, next));
      return;
    }
    // 人工已调整过勾选：仅在「确认违规」时补齐拉黑类动作，不擅自取消人工选择
    if (next === "confirmed_fraud") {
      const extra = suggestActions(detail, next);
      setSelectedActions((prev) => Array.from(new Set([...prev, ...extra])));
    }
  };

  const handleActionError = (error: unknown, options?: { claimConflict?: boolean }) => {
    const info = readApiError(error);
    if (options?.claimConflict && info.status === 409) {
      setClaimConflict(info.message || "案件已被其他审核员领取，请刷新后重试");
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["cases"] });
      if (selectedCaseNo) void queryClient.invalidateQueries({ queryKey: ["case", selectedCaseNo] });
      return;
    }
    setActionError(apiErrorMessage(error));
  };

  /* ---------------- 案件流转 ---------------- */

  const claimMutation = useMutation({
    mutationFn: async (caseNo: string) => (await api.post<CaseDetail>("/cases/" + caseNo + "/claim")).data,
    onSuccess: (data) => {
      queryClient.setQueryData(["case", data.caseNo], data);
      void queryClient.invalidateQueries({ queryKey: ["cases"] });
      notify.success("已领取案件 " + data.caseNo);
    },
    onError: (error) => handleActionError(error, { claimConflict: true }),
  });

  const releaseMutation = useMutation({
    mutationFn: async (caseNo: string) => (await api.post<CaseDetail>("/cases/" + caseNo + "/release")).data,
    onSuccess: (data) => {
      queryClient.setQueryData(["case", data.caseNo], data);
      void queryClient.invalidateQueries({ queryKey: ["cases"] });
      notify.success("已释放案件 " + data.caseNo);
    },
    onError: (error) => handleActionError(error),
  });

  const archiveMutation = useMutation({
    mutationFn: async (vars: { caseNo: string; note?: string }) =>
      (await api.post<CaseDetail>("/cases/" + vars.caseNo + "/archive", null, {
        params: vars.note ? { note: vars.note } : undefined,
      })).data,
    onSuccess: (data) => {
      queryClient.setQueryData(["case", data.caseNo], data);
      void queryClient.invalidateQueries({ queryKey: ["cases"] });
      notify.success("案件已归档");
    },
    onError: (error) => handleActionError(error),
  });

  const disposeMutation = useMutation({
    mutationFn: async (vars: { caseNo: string; payload: DisposalPayload }) =>
      (await api.post<CaseDetail>("/cases/" + vars.caseNo + "/dispose", vars.payload)).data,
    onSuccess: (data) => {
      queryClient.setQueryData(["case", data.caseNo], data);
      void queryClient.invalidateQueries({ queryKey: ["cases"] });
      setFeedback({
        kind: "success",
        message: "处置已提交，案件状态更新为「" + (CASE_STATUS_LABEL[data.status] ?? data.status) + "」",
        outcomes: data.actions.map(outcomeFromActionRow),
      });
      setActionError(null);
    },
    onError: (error) => {
      const info = readApiError(error);
      const partial = readPartialFailure(info);
      if (partial) {
        if (partial.caseDetail) queryClient.setQueryData(["case", partial.caseDetail.caseNo], partial.caseDetail);
        void queryClient.invalidateQueries({ queryKey: ["cases"] });
        const outcomes = partial.outcomes.length
          ? partial.outcomes
          : (partial.caseDetail?.actions ?? []).map(outcomeFromActionRow);
        setFeedback({ kind: "partial_failure", message: info.message, outcomes });
        return;
      }
      setFeedback({ kind: "error", message: apiErrorMessage(error), outcomes: [] });
    },
  });

  const confirmRelease = () => {
    if (!detail) return;
    Modal.confirm({
      title: "确认释放案件 " + detail.caseNo + "？",
      okText: "确认释放",
      cancelText: "取消",
      content: "释放后案件回到「待审核」，其他审核员可以重新领取。",
      onOk: () => releaseMutation.mutateAsync(detail.caseNo).catch(() => undefined),
    });
  };

  const confirmArchive = () => {
    if (!detail) return;
    const holder = { value: "" };
    Modal.confirm({
      title: "确认归档案件 " + detail.caseNo + "？",
      okText: "确认归档",
      cancelText: "取消",
      okType: "danger",
      width: 520,
      content: (
        <div>
          <p style={{ marginTop: 0 }}>
            归档后案件进入只读终态，<b>不可直接覆盖历史结论</b>；如需复核请发起新的操作链。归档备注会写入审计日志。
          </p>
          <Input.TextArea
            rows={3}
            maxLength={200}
            placeholder="归档备注（可选）：说明归档依据"
            onChange={(event) => {
              holder.value = event.target.value;
            }}
          />
        </div>
      ),
      onOk: () =>
        archiveMutation
          .mutateAsync({ caseNo: detail.caseNo, note: holder.value.trim() || undefined })
          .catch(() => undefined),
    });
  };

  const submitDisposal = () => {
    if (!detail) return;
    const trimmed = note.trim();
    if (!conclusion) {
      notify.warning("请先选择处理结论");
      return;
    }
    if (trimmed.length < 5) {
      notify.warning("处置原因备注至少 5 个字符：该备注是审计追溯依据，请写明判定理由");
      return;
    }
    if (selectedActions.length === 0) {
      notify.warning("请至少勾选一个处置动作");
      return;
    }
    const missing = selectedActions.filter(
      (action) => ACTION_NEEDS_TARGET.has(action) && !(targetValues[action] ?? "").trim()
    );
    if (missing.length > 0) {
      notify.warning("请填写以下动作的实体值：" + missing.map((a) => DISPOSAL_ACTION_LABEL[a] ?? a).join("、"));
      return;
    }

    const context: Record<string, string> = {};
    if (businessIds.couponId) context.coupon_id = businessIds.couponId;
    if (businessIds.orderId) context.order_id = businessIds.orderId;
    if (businessIds.refundId) context.refund_id = businessIds.refundId;
    if (businessIds.paymentId) context.payment_id = businessIds.paymentId;

    const payload: DisposalPayload = {
      conclusion,
      note: trimmed,
      confirmed: true,
      actions: selectedActions.map((action) => ({
        actionType: action,
        targetType: ACTION_TARGET_TYPE[action] ?? "event",
        targetValue: (targetValues[action] ?? "").trim() || undefined,
      })),
      context: Object.keys(context).length ? context : undefined,
    };

    Modal.confirm({
      title: "确认提交处置结论？",
      okText: "确认处置",
      cancelText: "取消",
      okType: "danger",
      width: 560,
      content: (
        <div>
          <p style={{ marginTop: 0 }}>
            处理结论：<b>{CONCLUSION_LABEL[conclusion] ?? conclusion}</b>
          </p>
          <p>处置原因：{trimmed}</p>
          <p style={{ marginBottom: 4 }}>将对业务系统执行以下动作（共 {payload.actions.length} 项）：</p>
          <ul style={{ paddingLeft: 18, margin: 0 }}>
            {payload.actions.map((action) => (
              <li key={action.actionType}>
                {DISPOSAL_ACTION_LABEL[action.actionType] ?? action.actionType}
                {action.targetValue ? (
                  <span className="mono">（目标：{action.targetValue}）</span>
                ) : ACTION_USES_EVENT_CONTEXT.has(action.actionType) ? (
                  <span style={{ color: "#8c8c8c" }}>（按事件关联的业务单据执行）</span>
                ) : null}
              </li>
            ))}
          </ul>
          <p style={{ marginTop: 8, color: "#8c8c8c" }}>
            提交后业务单据与名单会同步变更，操作全程写入审计日志；任一动作失败时案件不会标记为已处置。
          </p>
        </div>
      ),
      onOk: () => disposeMutation.mutateAsync({ caseNo: detail.caseNo, payload }).catch(() => undefined),
    });
  };

  /* ---------------- 左侧列表 ---------------- */

  const listColumns: ColumnsType<CaseListItem> = [
    {
      title: "案件号", dataIndex: "caseNo", width: 150, fixed: "left",
      render: (value: string) => (
        <Tooltip title={value}>
          <span className="mono">{value}</span>
        </Tooltip>
      ),
    },
    { title: "风险等级", dataIndex: "riskLevel", width: 90, render: (value: string) => <RiskLevelTag value={value} /> },
    { title: "决策", dataIndex: "decision", width: 100, render: (value: string) => <DecisionTag value={value} /> },
    { title: "场景", dataIndex: "eventType", width: 110, render: (value: string) => EVENT_TYPE_LABEL[value] ?? value },
    { title: "分值", dataIndex: "score", width: 80, render: (value: number) => <span className="mono">{value.toFixed(1)}</span> },
    {
      title: "状态", dataIndex: "status", width: 100,
      render: (value: string) => <StatusTag value={value} labels={CASE_STATUS_LABEL} />,
    },
    {
      title: "领取人", dataIndex: "assigneeName", width: 100,
      render: (value: string | null) => value || <span style={{ color: "#bfbfbf" }}>未领取</span>,
    },
    { title: "创建时间", dataIndex: "createdAt", width: 160, render: (value: string) => fmtTime(value) },
  ];

  const statusBadges = (
    <Space size={6} wrap>
      <Tag color="blue">共 {listQuery.data?.total ?? 0} 件</Tag>
      {CASE_STATUS_OPTIONS.map((option) => (
        <Tooltip key={option.value} title={"按「" + option.label + "」筛选（徽标为当前页数量）"}>
          <Tag
            color={filters.status === option.value ? "geekblue" : "default"}
            style={{ cursor: "pointer" }}
            onClick={() => {
              setFilters((prev) => ({
                ...prev,
                status: prev.status === option.value ? undefined : option.value,
              }));
              setPage(1);
            }}
          >
            {option.label} {statusCounts[option.value] ?? 0}
          </Tag>
        </Tooltip>
      ))}
    </Space>
  );

  const leftPanel = (
    <Card
      size="small"
      style={{ width: 380, flex: "0 0 380px" }}
      title="案件列表"
      extra={
        <Button size="small" type="link" onClick={() => void listQuery.refetch()} loading={listQuery.isFetching}>
          刷新
        </Button>
      }
    >
      <Space direction="vertical" size={8} style={{ width: "100%" }}>
        <Space size={6} wrap>
          <Select
            allowClear size="small" style={{ width: 110 }} placeholder="风险等级"
            options={RISK_LEVEL_OPTIONS} value={filters.riskLevel}
            onChange={(value) => {
              setFilters((prev) => ({ ...prev, riskLevel: value }));
              setPage(1);
            }}
          />
          <Select
            allowClear size="small" style={{ width: 120 }} placeholder="事件场景"
            options={EVENT_TYPE_OPTIONS} value={filters.eventType}
            onChange={(value) => {
              setFilters((prev) => ({ ...prev, eventType: value }));
              setPage(1);
            }}
          />
          <Select
            allowClear size="small" style={{ width: 110 }} placeholder="审核状态"
            options={CASE_STATUS_OPTIONS} value={filters.status}
            onChange={(value) => {
              setFilters((prev) => ({ ...prev, status: value }));
              setPage(1);
            }}
          />
        </Space>
        <Space size={6} wrap>
          <Select
            allowClear size="small" style={{ width: 120 }} placeholder="系统决策"
            options={DECISION_OPTIONS} value={filters.decision}
            onChange={(value) => {
              setFilters((prev) => ({ ...prev, decision: value }));
              setPage(1);
            }}
          />
          <DatePicker.RangePicker
            size="small"
            showTime
            style={{ width: 230 }}
            value={filters.range}
            placeholder={["触发时间起", "触发时间止"]}
            onChange={(dates) => {
              if (dates && dates[0] && dates[1]) {
                setFilters((prev) => ({ ...prev, range: [dates[0] as Dayjs, dates[1] as Dayjs] }));
              } else {
                setFilters((prev) => ({ ...prev, range: null }));
              }
              setPage(1);
            }}
          />
        </Space>
        <Space size={6} wrap>
          <Tooltip title="输入用户 ID 由服务端筛选；输入案件号（RC 开头）在当前页结果内过滤">
            <Input.Search
              allowClear size="small" style={{ width: 230 }} placeholder="案件号 / 用户 ID"
              value={filters.keyword}
              onChange={(event) => setFilters((prev) => ({ ...prev, keyword: event.target.value }))}
              onSearch={() => setPage(1)}
            />
          </Tooltip>
          <Checkbox
            checked={onlyMine}
            onChange={(event) => {
              setOnlyMine(event.target.checked);
              setPage(1);
            }}
          >
            只看我的案件
          </Checkbox>
          <Button
            size="small"
            onClick={() => {
              setFilters({ keyword: "", range: null });
              setOnlyMine(false);
              setPage(1);
            }}
          >
            重置
          </Button>
        </Space>
        {statusBadges}
      </Space>

      <div style={{ marginTop: 8 }}>
        {!canRead ? (
          <Alert type="warning" showIcon message="当前角色没有「case:read」权限，无法查看案件" />
        ) : listQuery.isLoading ? (
          <Skeleton active paragraph={{ rows: 8 }} />
        ) : listQuery.error ? (
          <Alert
            type="error"
            showIcon
            message="案件列表加载失败"
            description={apiErrorMessage(listQuery.error)}
            action={<Button size="small" onClick={() => void listQuery.refetch()}>重试</Button>}
          />
        ) : (
          <Table<CaseListItem>
            rowKey="caseNo"
            size="small"
            columns={listColumns}
            dataSource={listItems}
            loading={listQuery.isFetching}
            scroll={{ x: 890 }}
            locale={{ emptyText: <Empty description="没有符合条件的案件，请调整筛选条件" /> }}
            onRow={(record) => ({
              onClick: () => setSelectedCaseNo(record.caseNo),
              style: {
                cursor: "pointer",
                background: record.caseNo === selectedCaseNo ? "#e6f4ff" : undefined,
              },
            })}
            pagination={{
              current: page,
              pageSize,
              total: listQuery.data?.total ?? 0,
              size: "small",
              showSizeChanger: true,
              pageSizeOptions: [10, 20, 50],
              showTotal: (total) => "共 " + total + " 件",
              onChange: (nextPage, nextSize) => {
                setPage(nextPage);
                setPageSize(nextSize);
              },
            }}
          />
        )}
      </div>
    </Card>
  );

  /* ---------------- 右侧详情 ---------------- */

  const evidence = detail?.evidenceFrozen;
  const snapshotMeta = asRecord(evidence?.featureSnapshot);
  const snapshotComputedAt = pickString(snapshotMeta, "computedAt");
  const modelEvidence = (evidence?.modelEvidence ?? null) as ModelEvidence | null;
  const listEvidence = (evidence?.listEvidence ?? []) as ListEvidenceRow[];
  const ruleHits = evidence?.ruleHits ?? [];
  const reasons = evidence?.reasons ?? [];
  const timeline = detail?.timeline ?? [];

  const summaryBlock = detail ? (
    <Space direction="vertical" size={12} style={{ width: "100%" }}>
      {claimConflict ? (
        <Alert
          type="warning"
          showIcon
          closable
          onClose={() => setClaimConflict(null)}
          message="领取失败：案件已被其他审核员领取，请刷新后重试"
          description={claimConflict}
        />
      ) : null}
      {actionError ? (
        <Alert
          type="error"
          showIcon
          closable
          onClose={() => setActionError(null)}
          message="操作失败"
          description={actionError}
        />
      ) : null}
      <Descriptions
        size="small"
        bordered
        column={3}
        items={[
          { key: "caseNo", label: "案件号", children: <span className="mono">{detail.caseNo}</span> },
          { key: "status", label: "状态", children: <StatusTag value={detail.status} labels={CASE_STATUS_LABEL} /> },
          { key: "riskLevel", label: "风险等级", children: <RiskLevelTag value={detail.riskLevel} /> },
          { key: "decision", label: "系统决策", children: <DecisionTag value={detail.decision} /> },
          { key: "score", label: "风险分值", children: <span className="mono">{detail.score.toFixed(2)}</span> },
          { key: "eventType", label: "事件场景", children: EVENT_TYPE_LABEL[detail.eventType] ?? detail.eventType },
          { key: "eventId", label: "事件 ID", children: <span className="mono">{detail.eventId}</span> },
          { key: "decisionId", label: "决策 ID", children: <span className="mono">{detail.decisionId}</span> },
          { key: "userId", label: "涉事用户", children: <span className="mono">{detail.userId}</span> },
          { key: "createdAt", label: "创建时间", children: fmtTime(detail.createdAt) },
          { key: "claimedAt", label: "领取时间", children: fmtTime(detail.claimedAt) },
          { key: "assigneeName", label: "领取人", children: detail.assigneeName || "未领取" },
          { key: "disposedAt", label: "处置时间", children: fmtTime(detail.disposedAt) },
          { key: "disposedByName", label: "处置人", children: detail.disposedByName || "-" },
          { key: "archivedAt", label: "归档时间", children: fmtTime(detail.archivedAt) },
          {
            key: "conclusion", label: "人工结论",
            children: detail.conclusion ? (CONCLUSION_LABEL[detail.conclusion] ?? detail.conclusion) : "-",
          },
          { key: "conclusionNote", label: "结论备注", span: 2, children: detail.conclusionNote || "-" },
        ]}
      />
      {eventQuery.data ? (
        <Descriptions
          size="small"
          column={3}
          items={[
            {
              key: "businessDoc", label: "关联业务单据",
              children: businessIds.couponId
                ? <span className="mono">优惠券 {businessIds.couponId}</span>
                : businessIds.orderId
                  ? <span className="mono">订单 {businessIds.orderId}</span>
                  : businessIds.refundId
                    ? <span className="mono">退款单 {businessIds.refundId}</span>
                    : businessIds.paymentId
                      ? <span className="mono">支付单 {businessIds.paymentId}</span>
                      : "-",
            },
            { key: "businessStatus", label: "业务单据状态", children: businessIds.status || "-" },
            {
              key: "challengeId", label: "二次验证",
              children: eventQuery.data.challengeId
                ? <span className="mono">{eventQuery.data.challengeId}</span>
                : "无",
            },
          ]}
        />
      ) : null}
      <Space wrap>
        <GuardedButton
          allowed={canClaim}
          tip="当前角色无此权限（需要 case:claim）"
          type="primary"
          size="small"
          loading={claimMutation.isPending}
          disabled={detail.status !== "pending"}
          onClick={() => claimMutation.mutate(detail.caseNo)}
        >
          领取案件
        </GuardedButton>
        <GuardedButton
          allowed={canClaim && (detail.assigneeId === user?.id || user?.role === "admin")}
          tip={canClaim ? "只有领取人本人或管理员可以释放案件" : "当前角色无此权限（需要 case:claim）"}
          size="small"
          loading={releaseMutation.isPending}
          disabled={detail.status !== "reviewing"}
          onClick={confirmRelease}
        >
          释放案件
        </GuardedButton>
        <GuardedButton
          allowed={canArchive}
          tip="当前角色无此权限（需要 case:archive）"
          size="small"
          danger
          loading={archiveMutation.isPending}
          disabled={!(detail.status === "disposed" || (detail.status === "reviewing" && !!detail.conclusion))}
          onClick={confirmArchive}
        >
          归档案件
        </GuardedButton>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          当前状态：{CASE_STATUS_LABEL[detail.status] ?? detail.status}
          {detail.status === "pending" ? "（可领取）" : null}
          {detail.status === "reviewing" && !detail.conclusion ? "（需先提交复核结论才能归档）" : null}
        </Typography.Text>
      </Space>
    </Space>
  ) : (
    <Empty description="暂无案件数据" />
  );

  const decisionBlock = evidence ? (
    <Space direction="vertical" size={12} style={{ width: "100%" }}>
      <Descriptions
        size="small"
        bordered
        column={3}
        items={[
          { key: "finalScore", label: "最终分值", children: <span className="mono">{evidence.finalScore}</span> },
          { key: "ruleScore", label: "规则分", children: <span className="mono">{evidence.ruleScore}</span> },
          {
            key: "modelScore", label: "模型分",
            children: (
              <span className="mono">
                {evidence.modelScore === null || evidence.modelScore === undefined
                  ? "无（模型未参与）"
                  : evidence.modelScore}
              </span>
            ),
          },
          { key: "scoreSource", label: "分值来源", children: <Tag color="blue">{evidence.scoreSource || "-"}</Tag> },
          { key: "strategyVersion", label: "策略版本", children: <span className="mono">v{evidence.strategyVersion}</span> },
          { key: "featureVersion", label: "特征版本", children: <span className="mono">{evidence.featureVersion}</span> },
          { key: "modelVersion", label: "模型版本", children: <span className="mono">{evidence.modelVersion ?? "未启用"}</span> },
          { key: "frozenAt", label: "证据冻结时间", children: fmtTime(evidence.frozenAt) },
          { key: "decisionId", label: "决策 ID", children: <span className="mono">{evidence.decisionId}</span> },
        ]}
      />
      <div>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          判定理由（系统决策时记录的仲裁理由）
        </Typography.Text>
        {reasons.length === 0 ? (
          <Empty description="没有记录判定理由" />
        ) : (
          <Table
            // 用「编码 + 来源 + 文案」组合保证唯一：同一编码可能对应多条命中（如多个黑名单实体），
            // antd v5 已弃用 rowKey 的 index 参数，因此不能依赖序号。
            rowKey={(row) => `${row.code}|${row.source}|${row.text}`}
            size="small"
            style={{ marginTop: 6 }}
            pagination={false}
            dataSource={reasons}
            columns={[
              { title: "理由编码", dataIndex: "code", width: 200, render: (v: string) => <span className="mono">{v}</span> },
              { title: "说明", dataIndex: "text" },
              {
                title: "权重", dataIndex: "weight", width: 90,
                render: (v: number | null) => (v === null || v === undefined ? "-" : v.toFixed(2)),
              },
              { title: "来源", dataIndex: "source", width: 110, render: (v: string) => <Tag>{v}</Tag> },
            ]}
          />
        )}
      </div>
      <Collapse
        size="small"
        items={[
          {
            key: "arbitration",
            label: "仲裁明细（原始 JSON：阈值、融合口径、挑战资格等）",
            children: (
              <pre style={{ maxHeight: 320, overflow: "auto", fontSize: 12, margin: 0 }}>
                {JSON.stringify(evidence.arbitration ?? {}, null, 2)}
              </pre>
            ),
          },
        ]}
      />
    </Space>
  ) : (
    <Empty description="没有冻结的系统判定摘要" />
  );

  const frozenNote = (evidence?.note ?? "").trim();
  const frozenWarning = "该快照为决策时冻结证据，与实时画像可能不同";

  const featuresBlock = evidence ? (
    <Space direction="vertical" size={10} style={{ width: "100%" }}>
      <Alert
        type="warning"
        showIcon
        message={frozenWarning}
        description={
          <div>
            <div>
              {frozenNote && frozenNote !== frozenWarning
                ? frozenNote
                : "请以冻结证据判断当时的系统依据；实时画像只代表当前状态，不能替换决策时的证据。"}
            </div>
            <div style={{ marginTop: 4 }}>
              特征版本：<span className="mono">{evidence.featureVersion || "-"}</span>
              {" · "}计算时间：{fmtTime(snapshotComputedAt)}
              {" · "}证据冻结时间：{fmtTime(evidence.frozenAt)}
            </div>
          </div>
        }
      />
      <FeatureSnapshotTable snapshot={evidence.featureSnapshot} />
    </Space>
  ) : (
    <Empty description="没有冻结的特征快照" />
  );

  const listBlock = (
    <Space direction="vertical" size={10} style={{ width: "100%" }}>
      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
        命中名单是决策时的强证据之一：黑名单直达拦截、白名单仅供放行参考、灰名单按信号分累加。
      </Typography.Text>
      {listEvidence.length === 0 ? (
        <Empty description="本案件没有命中任何名单" />
      ) : (
        <Table<ListEvidenceRow>
          rowKey={(row) =>
            [row.listType ?? "", row.entityType ?? "", row.entityValue ?? "", row.effectiveTo ?? ""].join("|")
          }
          size="small"
          pagination={false}
          dataSource={listEvidence}
          columns={[
            {
              title: "名单类型", dataIndex: "listType", width: 110,
              render: (value?: string) => (
                <Tag color={value === "black" ? "red" : value === "white" ? "green" : "orange"}>
                  {LIST_TYPE_LABEL[value ?? ""] ?? value ?? "-"}
                </Tag>
              ),
            },
            {
              title: "实体类型", dataIndex: "entityType", width: 110,
              render: (value?: string) => ENTITY_TYPE_LABEL[value ?? ""] ?? value ?? "-",
            },
            {
              title: "实体值", dataIndex: "entityValue", width: 200,
              render: (value?: string) => <span className="mono">{value ?? "-"}</span>,
            },
            { title: "命中原因", dataIndex: "reason", ellipsis: true, render: (value?: string | null) => value || "-" },
            {
              title: "有效期", width: 220,
              render: (_: unknown, row: ListEvidenceRow) =>
                row.effectiveTo ? fmtTime(row.effectiveFrom) + " ~ " + fmtTime(row.effectiveTo) : "长期有效",
            },
          ]}
        />
      )}
    </Space>
  );

  const graphBlock = (
    <Space direction="vertical" size={12} style={{ width: "100%" }}>
      {!canGraph ? (
        <Alert type="warning" showIcon message="当前角色无「graph:read」权限，无法查询关联图谱" />
      ) : null}
      <Space wrap size={8}>
        <Select
          size="small" style={{ width: 170 }} value={graphType} options={graphEntityOptions}
          onChange={(value) => {
            setGraphType(value);
            setRingsParams(null);
          }}
        />
        <Input
          size="small" style={{ width: 220 }} placeholder="实体值（默认取案件用户 ID）"
          value={graphValue}
          onChange={(event) => setGraphValue(event.target.value)}
        />
        <Select
          size="small" style={{ width: 120 }} value={graphDepth}
          options={[
            { value: 1, label: "展开 1 层" },
            { value: 2, label: "展开 2 层" },
            { value: 3, label: "展开 3 层" },
          ]}
          onChange={(value) => setGraphDepth(value)}
        />
        <Button
          size="small" type="primary" disabled={!canGraph || !graphValue}
          loading={neighborsQuery.isFetching} onClick={() => void neighborsQuery.refetch()}
        >
          查询关联
        </Button>
        <Select
          size="small" style={{ width: 140 }} value={minShared}
          options={[
            { value: 1, label: "共享 ≥1 个实体" },
            { value: 2, label: "共享 ≥2 个实体" },
            { value: 3, label: "共享 ≥3 个实体" },
          ]}
          onChange={(value) => setMinShared(value)}
        />
        <GuardedButton
          allowed={canGraph}
          tip="当前角色无此权限（需要 graph:read）"
          size="small"
          danger
          disabled={!graphValue}
          loading={ringsQuery.isFetching}
          onClick={() => setRingsParams({ entityType: graphType, entityValue: graphValue, minShared })}
        >
          团伙筛查
        </GuardedButton>
      </Space>

      {neighborsQuery.isLoading ? (
        <Skeleton active paragraph={{ rows: 6 }} />
      ) : neighborsQuery.error ? (
        <Alert type="error" showIcon message="关联图谱查询失败" description={apiErrorMessage(neighborsQuery.error)} />
      ) : (
        <GraphView
          nodes={neighborsQuery.data?.nodes}
          edges={neighborsQuery.data?.edges}
          truncated={neighborsQuery.data?.truncated}
          note={neighborsQuery.data?.note}
          onExpand={(node: GraphNode) => {
            setGraphType(node.kind);
            setGraphValue(node.value);
            setRingsParams(null);
          }}
        />
      )}

      <Divider style={{ margin: "4px 0" }} orientation="left" plain>团伙筛查结果</Divider>
      {!ringsParams ? (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          点击「团伙筛查」基于共享设备 / IP / 收货地址 / 手机号查找关联账号。共享单一 IP 不构成已确认欺诈事实，需结合行为特征与人工核查判断。
        </Typography.Text>
      ) : ringsQuery.isLoading ? (
        <Skeleton active paragraph={{ rows: 4 }} />
      ) : ringsQuery.error ? (
        <Alert type="error" showIcon message="团伙筛查失败" description={apiErrorMessage(ringsQuery.error)} />
      ) : (
        <Space direction="vertical" size={8} style={{ width: "100%" }}>
          {ringsQuery.data?.note ? (
            <Alert type="info" showIcon message="筛查口径说明" description={ringsQuery.data.note} />
          ) : null}
          <Table<RingCandidate>
            rowKey="userId"
            size="small"
            pagination={false}
            dataSource={ringsQuery.data?.candidates ?? []}
            locale={{ emptyText: <Empty description="未发现共享实体的关联账号" /> }}
            columns={[
              {
                title: "关联账号", dataIndex: "userId", width: 200,
                render: (value: string, row: RingCandidate) => (
                  <Tooltip title={row.userValue ?? value}>
                    <span className="mono">{row.userValue ?? value}</span>
                  </Tooltip>
                ),
              },
              {
                title: "共享实体数", dataIndex: "sharedCount", width: 120,
                render: (value: number) => (
                  <Tag color={value >= 3 ? "red" : value >= 2 ? "orange" : "default"}>{value}</Tag>
                ),
              },
              {
                title: "共同实体",
                render: (_: unknown, row: RingCandidate) => (
                  <Space size={4} wrap>
                    {(row.sharedEntities ?? []).map((entity, index) => (
                      <Tag key={(entity.kind ?? "") + (entity.value ?? "") + index} className="mono">
                        {(GRAPH_KIND_LABEL[entity.kind ?? ""] ?? entity.kind ?? "-") + "：" + (entity.value ?? "-")}
                        {entity.count ? "（" + entity.count + " 次）" : ""}
                      </Tag>
                    ))}
                  </Space>
                ),
              },
            ]}
          />
        </Space>
      )}
    </Space>
  );

  const timelineBlock = (
    <Space direction="vertical" size={10} style={{ width: "100%" }}>
      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
        案件操作时间线（与审计日志同源）：谁在什么时间对案件做了什么、依据是什么。
      </Typography.Text>
      {timeline.length === 0 ? (
        <Empty description="暂无操作时间线" />
      ) : (
        <Timeline
          items={timeline.map((event, index) => ({
            key: String(index),
            color: TIMELINE_ACTION_COLOR[event.action] ?? "blue",
            label: fmtTime(event.at),
            children: (
              <div>
                <Space size={6} wrap>
                  <b>{TIMELINE_ACTION_LABEL[event.action] ?? event.action}</b>
                  <span style={{ color: "#8c8c8c", fontSize: 12 }}>操作者：{event.operatorName || "system"}</span>
                </Space>
                {event.note ? <div style={{ fontSize: 12 }}>{event.note}</div> : null}
              </div>
            ),
          }))}
        />
      )}
    </Space>
  );

  const detailTabs = [
    { key: "summary", label: "案件概要", children: summaryBlock },
    { key: "decision", label: "系统风险判定", children: decisionBlock },
    { key: "rules", label: "规则命中明细（" + ruleHits.length + "）", children: <RuleHitsTable hits={ruleHits} /> },
    { key: "features", label: "特征上下文快照", children: featuresBlock },
    { key: "lists", label: "名单证据（" + listEvidence.length + "）", children: listBlock },
    { key: "model", label: "模型证据", children: <ModelEvidenceBlock evidence={modelEvidence} /> },
    { key: "profile", label: "实时画像", children: <ProfileBlock profile={detail?.profile} /> },
    { key: "graph", label: "关联实体图谱", children: graphBlock },
    { key: "timeline", label: "处置时间线", children: timelineBlock },
    // 案件详情尚未加载完成时不挂载该标签页，避免读取 undefined
    ...(detail
      ? [{ key: "llm", label: "LLM 辅助研判", children: <LlmReviewPanel caseNo={detail.caseNo} /> }]
      : []),
  ];

  const disposalBlock = detail ? (
    <Space direction="vertical" size={12} style={{ width: "100%" }}>
      {feedback ? (
        <Alert
          type={feedback.kind === "success" ? "success" : feedback.kind === "partial_failure" ? "warning" : "error"}
          showIcon
          closable
          onClose={() => setFeedback(null)}
          message={
            feedback.kind === "success"
              ? "处置已提交"
              : feedback.kind === "partial_failure"
                ? "处置部分失败：案件未标记为已处置，可重试"
                : "处置提交失败"
          }
          description={
            <div>
              <div>{feedback.message}</div>
              {feedback.outcomes.length > 0 ? (
                <div style={{ marginTop: 6 }}>
                  <div style={{ marginBottom: 2 }}>动作执行结果：</div>
                  <ActionOutcomeList outcomes={feedback.outcomes} />
                </div>
              ) : null}
              {feedback.kind === "partial_failure" ? (
                <div style={{ marginTop: 6 }}>
                  失败动作已保留执行轨迹与失败原因，可在修正后重试；处置未完成时不得按成功处理。
                </div>
              ) : null}
            </div>
          }
        />
      ) : null}

      <div>
        <Typography.Text strong>处理结论</Typography.Text>
        <div style={{ marginTop: 6 }}>
          <Radio.Group
            value={conclusion}
            options={CONCLUSION_OPTIONS}
            onChange={(event) => applyConclusion(String(event.target.value))}
          />
        </div>
      </div>

      <div>
        <Typography.Text strong>处置原因备注（审计依据，至少 5 个字符）</Typography.Text>
        <Input.TextArea
          style={{ marginTop: 6 }}
          rows={3}
          maxLength={500}
          showCount
          value={note}
          placeholder="例如：该账号 24 小时内使用 5 台设备领取同一张券，且注册当天即大量领券，判定为薅券行为"
          onChange={(event) => setNote(event.target.value)}
        />
        <div style={{ fontSize: 12, color: note.trim().length >= 5 ? "#8c8c8c" : "#d4380d" }}>
          当前 {note.trim().length} 个字符{note.trim().length >= 5 ? "" : "，不足 5 个字符将无法提交"}
        </div>
      </div>

      <div>
        <Space size={8} wrap style={{ marginBottom: 6 }}>
          <Typography.Text strong>处置动作</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            已按案件场景与结论给出默认建议
          </Typography.Text>
          <Button
            size="small"
            type="link"
            onClick={() => {
              setActionsTouched(false);
              setSelectedActions(suggestActions(detail, conclusion));
            }}
          >
            恢复默认建议
          </Button>
        </Space>
        <Checkbox.Group
          value={selectedActions}
          options={DISPOSAL_ACTION_OPTIONS}
          onChange={(values) => {
            setActionsTouched(true);
            setSelectedActions(values.map(String));
          }}
        />
        {selectedActions.filter((action) => ACTION_NEEDS_TARGET.has(action)).length > 0 ? (
          <Space direction="vertical" size={6} style={{ width: "100%", marginTop: 8 }}>
            {selectedActions
              .filter((action) => ACTION_NEEDS_TARGET.has(action))
              .map((action) => (
                <Space key={action} size={8} style={{ width: "100%", maxWidth: 460 }}>
                  <span style={{ minWidth: 96, fontSize: 12, color: "#595959" }}>
                    {DISPOSAL_ACTION_LABEL[action] ?? action}
                  </span>
                  <Input
                    size="small"
                    style={{ width: 300 }}
                    placeholder="请输入实体值（例如用户 ID / 设备号 / IP）"
                    value={targetValues[action] ?? ""}
                    onChange={(event) =>
                      setTargetValues((prev) => ({ ...prev, [action]: event.target.value }))
                    }
                  />
                </Space>
              ))}
          </Space>
        ) : null}
      </div>

      <Space wrap>
        <GuardedButton
          allowed={canDispose}
          tip="当前角色无此权限（需要 case:dispose）"
          type="primary"
          danger
          loading={disposeMutation.isPending}
          disabled={detail.status === "disposed" || detail.status === "archived"}
          onClick={submitDisposal}
        >
          提交处置结论（二次确认）
        </GuardedButton>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {detail.status === "disposed"
            ? "案件已处置完成，如需变更请先归档后发起复核流程"
            : detail.status === "archived"
              ? "案件已归档，不可直接覆盖历史结论"
              : "提交前会弹窗确认将执行的动作与目标；任一动作失败时案件不会标记为已处置"}
        </Typography.Text>
      </Space>

      <div>
        <Typography.Text strong>本案件处置动作执行记录</Typography.Text>
        {detail.actions.length === 0 ? (
          <Empty description="尚未执行任何处置动作" />
        ) : (
          <Table<CaseActionRow>
            rowKey="id"
            size="small"
            style={{ marginTop: 6 }}
            pagination={false}
            dataSource={detail.actions}
            columns={[
              {
                title: "动作", dataIndex: "actionType", width: 150,
                render: (value: string) => DISPOSAL_ACTION_LABEL[value] ?? value,
              },
              {
                title: "目标", width: 190,
                render: (_: unknown, row: CaseActionRow) => (
                  <span className="mono">{row.targetValue || row.targetType || "-"}</span>
                ),
              },
              {
                title: "状态", dataIndex: "status", width: 130,
                render: (value: string) => <StatusTag value={value} labels={ACTION_STATUS_LABEL} />,
              },
              {
                title: "尝试次数", width: 100,
                render: (_: unknown, row: CaseActionRow) => row.attempts + "/" + row.maxAttempts,
              },
              {
                title: "说明", ellipsis: true,
                render: (_: unknown, row: CaseActionRow) => {
                  const reason = outcomeReason(outcomeFromActionRow(row));
                  return (
                    <Tooltip title={reason ?? row.lastError ?? "-"}>
                      <span style={{ fontSize: 12 }}>{reason ?? row.lastError ?? "-"}</span>
                    </Tooltip>
                  );
                },
              },
              { title: "执行时间", dataIndex: "executedAt", width: 160, render: (value: string | null) => fmtTime(value) },
              { title: "操作者", dataIndex: "operatorName", width: 110, render: (value: string | null) => value || "-" },
            ]}
          />
        )}
      </div>
    </Space>
  ) : null;

  const rightPanel = selectedCaseNo ? (
    detailQuery.isLoading ? (
      <Card size="small">
        <Skeleton active paragraph={{ rows: 10 }} />
      </Card>
    ) : detailQuery.error ? (
      <Card size="small">
        <Alert
          type="error"
          showIcon
          message="案件详情加载失败"
          description={apiErrorMessage(detailQuery.error)}
          action={<Button size="small" onClick={() => void detailQuery.refetch()}>重试</Button>}
        />
      </Card>
    ) : detail ? (
      <Space direction="vertical" size={12} style={{ width: "100%" }}>
        <Card
          size="small"
          title={
            <Space size={8} wrap>
              <span className="mono">{detail.caseNo}</span>
              <StatusTag value={detail.status} labels={CASE_STATUS_LABEL} />
              <RiskLevelTag value={detail.riskLevel} />
              <DecisionTag value={detail.decision} />
            </Space>
          }
          extra={
            <Button size="small" type="link" onClick={() => void detailQuery.refetch()} loading={detailQuery.isFetching}>
              刷新详情
            </Button>
          }
        >
          <Tabs items={detailTabs} size="small" />
        </Card>
        <Card
          size="small"
          title="研判与处置"
          extra={
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              结论 + 原因 + 动作三者缺一不可，提交后写入审计
            </Typography.Text>
          }
        >
          {disposalBlock}
        </Card>
      </Space>
    ) : (
      <Card size="small">
        <Empty description="案件不存在或已被删除" />
      </Card>
    )
  ) : (
    <Card size="small">
      <Empty description="请从左侧列表选择一个案件，查看冻结证据链、实时画像与处置操作" />
    </Card>
  );

  return (
    <div>
      <h2 className="page-title">审核工作台</h2>
      <div className="page-desc">
        面向风控审核员：筛选并领取案件，核对「决策时冻结证据」与「实时画像」，录入研判结论与处置动作，完成业务处置闭环。
        左侧列表按优先级与创建时间排序；右侧冻结证据为决策当刻快照，与实时画像可能不同，请以冻结证据判断当时的系统依据。
      </div>
      {!canRead ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          message="当前角色没有「case:read」权限，无法使用审核工作台"
        />
      ) : null}
      <div style={{ display: "flex", gap: 12, alignItems: "flex-start" }}>
        {leftPanel}
        <div style={{ flex: 1, minWidth: 0 }}>{rightPanel}</div>
      </div>
    </div>
  );
}
