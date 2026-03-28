// 与后端 /api/v1 契约对应的类型定义（见 docs/api-contract.md）

export type Decision = "Pass" | "Challenge" | "Review" | "Reject";
export type RiskLevel = "low" | "medium" | "high";
export type EventType = "login" | "coupon_receive" | "order_create" | "order_pay" | "after_sale_apply";

export interface SessionUser {
  id: number;
  username: string;
  displayName: string;
  role: string;
  roleLabel: string;
  permissions: string[];
}

export interface DashboardData {
  window: { hours: number; from: string; to: string; environment: string | null; timeBasis: string; timeBasisNote: string };
  scopeNotes: Record<string, string>;
  cards: {
    totalEvents: number; rejected: number; reviewPending: number; reviewing: number;
    challengeTotal: number; invalidRequests: number;
  };
  rejectRate: number | null;
  challengeSuccessRate: number | null;
  decisionDistribution: Record<string, number>;
  riskLevelDistribution: Record<string, number>;
  scenarioDistribution: Record<string, number>;
  challengeDistribution: Record<string, number>;
  caseDistribution: Record<string, number>;
  ruleRanking: { code: string; name: string; hits: number; scoreSum: number; severity: string; shareOfEvents: number | null }[];
  protectedAmount: { currency: string; amount: number; documentCount: number }[];
  latency: { p50Ms: number | null; p95Ms: number | null; p99Ms: number | null };
  trend: {
    bucket: string; total: number; rejected: number; review: number; challenge: number;
    passed: number; rejectRate: number | null; avgLatencyMs: number;
  }[];
}

export interface CaseListItem {
  id: number; caseNo: string; decisionId: string; eventId: string; eventType: EventType;
  userId: string; scenarioTag: string | null; riskLevel: RiskLevel; decision: Decision;
  score: number; status: string; priority: number; assigneeId: number | null;
  assigneeName: string | null; claimedAt: string | null; conclusion: string | null;
  conclusionNote: string | null; disposedByName: string | null; disposedAt: string | null;
  archivedAt: string | null; createdAt: string; updatedAt: string; tags: string[];
}

export interface RuleHit {
  ruleId: number; code: string; name: string; scenario: string; score: number;
  severity: string; conditionExpr: string; description: string | null;
  actualValues: Record<string, unknown>; reason: string; version: number;
}

export interface CaseActionRow {
  id: number; actionType: string; targetType: string | null; targetValue: string | null;
  status: string; attempts: number; maxAttempts: number; lastError: string | null;
  result: any; history: any[]; operatorName: string | null; executedAt: string | null;
}

export interface CaseDetail extends CaseListItem {
  revision: number;
  evidenceFrozen: {
    decisionId: string; strategyVersion: number; featureVersion: string; modelVersion: string | null;
    finalScore: number; ruleScore: number; modelScore: number | null; scoreSource: string;
    ruleHits: RuleHit[]; listEvidence: any[]; modelEvidence: any; featureSnapshot: any;
    reasons: { code: string; text: string; weight: number | null; source: string }[];
    arbitration: any; frozenAt: string; note: string;
  };
  actions: CaseActionRow[];
  timeline: { action: string; operatorName: string | null; note: string | null; detail: any; at: string }[];
  profile?: UserProfile;
}

export interface UserProfile {
  userId: string;
  facts: {
    exists: boolean; nickname?: string; phone?: string; email?: string; registeredAt?: string;
    registerIp?: string; registerDeviceId?: string; registerSource?: string;
    accountStatus?: string; accountAgeDays?: number; riskTags?: string[];
    behaviour?: {
      decisionCount: number; rejectedCount: number; caseCount: number; confirmedFraudCases: number;
      orderCount: number; paidOrderCount: number; refundApplyCount: number; refundSuccessCount: number;
      couponGrantedCount: number;
    };
    listMemberships?: { listType: string; entityType: string; entityValue: string; reason: string | null; createdAt: string; effectiveTo: string | null }[];
    cases?: any[];
    recentDecisions?: { eventId: string; eventType: string; decision: Decision; riskLevel: RiskLevel; finalScore: number; decidedAt: string }[];
  };
  inferences: { riskLevelSuggestion?: string; basis?: string[]; note?: string; disclaimer?: string };
  generatedAt: string;
}

export interface Rule {
  id: number; code: string; name: string; scenario: string; description: string | null;
  condition: any; conditionExpr: string; score: number; severity: string; priority: number;
  enabled: boolean; challengeResolvable: boolean; version: number; retired: boolean;
  createdBy: string; updatedBy: string | null; createdAt: string; updatedAt: string;
}

export interface ListEntry {
  id: number; listType: string; entityType: string; entityValue: string; reason: string | null;
  source: string; effectiveFrom: string | null; effectiveTo: string | null; enabled: boolean;
  hitCount: number; createdBy: string; importBatchId: number | null; createdAt: string; updatedAt: string;
}

export interface ChallengeInfo {
  challengeId: string; userId: string; eventId: string; decisionId: string;
  businessActionId: string | null; method: string; status: string; maskedTarget: string;
  attempts: number; attemptsLeft: number; maxAttempts: number; expiresAt: string;
  verifiedAt: string | null; resolution: string | null; challengeRound: number;
  finalDecisionId: string | null; mailpitUrl?: string | null;
}

export interface DecisionResult {
  eventInfo: {
    eventId: string; eventType: EventType; userId: string; businessActionId: string | null;
    eventTime: string; receivedAt: string; traceId: string; environment: string; protocolVersion: string;
  };
  decision: {
    decisionId: string; decision: Decision; riskLevel: RiskLevel; finalScore: number;
    ruleScore: number; rawRuleScore: number; grayListScore: number; modelScore: number | null;
    scoreSource: string; reasons: { code: string; text: string; weight: number | null; source: string }[];
    arbitration: any; latencyMs: number;
  };
  listEvidence: { hits: any[]; blackHit: boolean; whiteHit: boolean; grayHit: boolean; decidedAction: string | null; conflictResolution: string; grayHitCount: number };
  ruleHits: RuleHit[];
  modelEvidence: { status: string; score: number | null; version: string | null; featureVersion: string; explanation: any[]; durationMs: number; error: string | null };
  featureSnapshot: { featureVersion: string; computedAt: string; source: string; latencyMs: number; values: Record<string, any>; validity: Record<string, string>; windows: Record<string, any> };
  challenge: (ChallengeInfo & { delivery?: any }) | null;
  caseId: string | null;
  businessAction: { applied: boolean; action: string; status: string; businessDocument?: any; detail: any };
  strategy: { versionId: number | null; version: number | null; name: string | null };
  idempotentReplay: boolean;
}

export interface SimulateResult {
  runNo: string;
  valid: boolean;
  isolated?: boolean;
  eventInfo?: any;
  decision?: any;
  ruleHits?: RuleHit[];
  modelEvidence?: any;
  featureSnapshot?: any;
  listEvidence?: any;
  strategy?: any;
  trace?: { steps: { name: string; status: string; detail: any }[] };
  notes?: string[];
}

export const DECISION_LABEL: Record<string, string> = {
  Pass: "放行", Challenge: "二次验证", Review: "转人工审核", Reject: "拦截",
};
export const RISK_LEVEL_LABEL: Record<string, string> = { low: "低风险", medium: "中风险", high: "高风险" };
export const EVENT_TYPE_LABEL: Record<string, string> = {
  login: "用户登录", coupon_receive: "营销领券", order_create: "订单创建",
  order_pay: "在线支付", after_sale_apply: "售后退款申请",
};
export const CASE_STATUS_LABEL: Record<string, string> = {
  pending: "待审核", reviewing: "审核中", disposed: "已处置", archived: "已归档",
};
export const LIST_TYPE_LABEL: Record<string, string> = { black: "黑名单", white: "白名单", gray: "灰名单" };
export const ENTITY_TYPE_LABEL: Record<string, string> = {
  user: "用户", phone: "手机号", ip: "IP 地址", device: "设备", address: "收货地址",
};
export const DISPOSAL_ACTION_LABEL: Record<string, string> = {
  pass_action: "放行本次业务动作", reject_action: "拒绝本次业务动作", cancel_order: "取消未支付订单",
  reject_refund: "驳回退款申请", approve_refund: "通过退款申请", blacklist_user: "拉黑账号",
  ban_device: "封禁设备", blacklist_ip: "拉黑 IP", blacklist_address: "拉黑地址",
  blacklist_phone: "拉黑手机号", revoke_coupon: "追回优惠券", freeze_account: "冻结登录",
};
export const CONCLUSION_OPTIONS = [
  { value: "confirmed_fraud", label: "确认违规（拦截并拉黑）" },
  { value: "false_positive", label: "误判，予以放行" },
  { value: "insufficient", label: "证据不足，转观察" },
  { value: "need_more_info", label: "需补充材料" },
];
